# -*- coding: utf-8 -*-
"""评审器真实小样冒烟（默认 5 题）：responses + json_schema，同题多次自洽。

- 不跑全量双评、不走 RAG 管线；答案取评测集现有 ``answer`` 字段，缺省时用
  ``gold_answer`` 摘要占位并在产物中注明 ``answer_is_placeholder=true``；
- 主评 / 副评各自独立调用，提示词互不可见对方结论（盲评，见 ``build_judge_prompt``）；
- 每题输出：verdict / reason / protocol_used / tokens（含 reasoning_tokens）/
  多次是否自洽；预算闸按含 reasoning 的总 tokens 计价，超预算立即停止并落盘；
- 本模块不读取、不打印任何密钥；错误信息经 ``judge_clients`` 脱敏。
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from eval.judge_clients import (
    HttpJudge,
    JudgeCallError,
    BudgetTracker,
    build_judge_prompt,
    read_dotenv_file,
    resolve_judge_configs,
)

ROOT = Path(__file__).resolve().parents[1]
DATASET_PATH = ROOT / "eval" / "datasets" / "eval_qa.jsonl"
ENV_PATH = ROOT / ".env"
OUT_DIR = ROOT / "eval" / "datasets"

GEN_INPUT_CHARS_PER_TOKEN: float = 1.5
MAX_JUDGE_OUTPUT_TOKENS: int = 1200


def _load_dataset(path: Path, limit: int) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as fp:
        for line in fp:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
            if len(rows) >= limit:
                break
    return rows


def _judge_n_times(judge: HttpJudge, prompt: str, passes: int) -> Dict[str, Any]:
    """同题多次自洽；单侧异常记 error，不中断其余题目。"""
    try:
        return judge.judge_n_times(prompt, passes)
    except JudgeCallError as exc:
        return {"error": str(exc), "self_consistent": False, "passes": {}, "verdicts": []}


def _usage_sum(results: List[Dict[str, Any]]) -> Dict[str, float]:
    tot: Dict[str, float] = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
                              "reasoning_tokens": 0, "total_tokens": 0}
    for item in results:
        passes = item.get("passes") or {}
        for one in passes.values():
            if not one:
                continue
            tot["calls"] += 1
            usage = one.get("usage") or {}
            for k in ("prompt_tokens", "completion_tokens", "reasoning_tokens", "total_tokens"):
                tot[k] += int(usage.get(k, 0) or 0)
    tot["cost_cny_est"] = 0.0
    return tot


def run_smoke(
    n: int = 5,
    consistency: int = 2,
    budget_cny: float = 3.0,
    cli: Optional[Dict[str, str]] = None,
    write_artifact: bool = True,
) -> Dict[str, Any]:
    file_env = read_dotenv_file(ENV_PATH)
    main_cfg, sec_cfg, mode = resolve_judge_configs(
        cli=cli or {},
        file_env=file_env,
        fallback_llm_model=file_env.get("LLM_MODEL", ""),
        fallback_llm_base_url=file_env.get("LLM_BASE_URL", ""),
        fallback_llm_api_key=file_env.get("LLM_API_KEY", ""),
    )
    judges: List[HttpJudge] = [HttpJudge(main_cfg), HttpJudge(sec_cfg)]
    budget = BudgetTracker(cap_cny=budget_cny)

    dataset = _load_dataset(DATASET_PATH, n)
    rows: List[Dict[str, Any]] = []
    t0 = time.perf_counter()
    stopped = False

    for idx, q in enumerate(dataset, start=1):
        if stopped:
            break
        answer = (q.get("answer") or "").strip()
        answer_is_placeholder = not answer
        if answer_is_placeholder:
            answer_for_prompt = f"（占位答案，取自 gold 摘要）{q.get('gold_answer') or ''}"
        else:
            answer_for_prompt = answer
        prompt = build_judge_prompt(q, answer_for_prompt, citations=[])

        # 预算闸：按本次输入 token 估算 + 输出上限预估费用，超闸不再发起评审调用
        est_in_tokens = len(prompt) / GEN_INPUT_CHARS_PER_TOKEN
        proj_cost = budget.estimate(int(est_in_tokens), MAX_JUDGE_OUTPUT_TOKENS)
        if budget.total_cost_est + proj_cost > budget.cap_cny:
            budget.stopped_reason = (
                f"费用触顶：估算 {budget.total_cost_est} 元 + 预计 {round(proj_cost, 4)} 元 "
                f"> 上限 {budget.cap_cny} 元"
            )
            stopped = True
            print(f"[judge-smoke] 预算闸停止：{budget.stopped_reason}")
            break

        row: Dict[str, Any] = {
            "id": str(q.get("id")),
            "type": q.get("type"),
            "type_cn": q.get("type_cn"),
            "answerable": bool(q.get("answerable", True)),
            "question": q.get("question"),
            "gold_answer": q.get("gold_answer"),
            "answer": answer or answer_for_prompt,
            "answer_is_placeholder": answer_is_placeholder,
        }
        per_judge: Dict[str, Any] = {}
        for judge, role in zip(judges, ("main", "secondary")):
            outcome = _judge_n_times(judge, prompt, consistency)
            per_judge[role] = outcome
            # 计入真实 usage（含 reasoning），用于预算闸
            for one in (outcome.get("passes") or {}).values():
                if one:
                    budget.add(one.get("usage") or {})
        row["judge_main"] = main_cfg.descriptor()
        row["judge_secondary"] = sec_cfg.descriptor()
        row["main"] = per_judge["main"]
        row["secondary"] = per_judge["secondary"]
        rows.append(row)

        p1 = (per_judge["main"].get("passes") or {}).get("pass1") or {}
        s1 = (per_judge["secondary"].get("passes") or {}).get("pass1") or {}
        print(f"  [{idx}/{len(dataset)}] {row['id']} "
              f"主评={p1.get('verdict', '-')}({p1.get('protocol_used', '-')}) "
              f"副评={s1.get('verdict', '-')}({s1.get('protocol_used', '-')})")

    main_sum = _usage_sum([r["main"] for r in rows])
    sec_sum = _usage_sum([r["secondary"] for r in rows])
    main_sum["cost_cny_est"] = round(
        main_sum["prompt_tokens"] / 1e6 * budget.input_price_per_m
        + main_sum["completion_tokens"] / 1e6 * budget.output_price_per_m, 4)
    sec_sum["cost_cny_est"] = round(
        sec_sum["prompt_tokens"] / 1e6 * budget.input_price_per_m
        + sec_sum["completion_tokens"] / 1e6 * budget.output_price_per_m, 4)

    def _consistency(role: str) -> Optional[float]:
        vals = [r[role].get("self_consistent") for r in rows if r[role].get("passes")]
        if not vals:
            return None
        return round(sum(1 for v in vals if v) / len(vals), 4)

    # 主副评一致题数（按首次 verdict 比对）
    compared = [r for r in rows if r["main"].get("passes") and r["secondary"].get("passes")]
    agree_n = sum(
        1 for r in compared
        if r["main"]["passes"]["pass1"]["verdict"] == r["secondary"]["passes"]["pass1"]["verdict"]
    )

    summary: Dict[str, Any] = {
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "mode": mode,
        "n": len(rows),
        "consistency_passes": consistency,
        "judges": [main_cfg.descriptor(), sec_cfg.descriptor()],
        "same_provider": bool(main_cfg.model and sec_cfg.model
                              and _same_vendor(main_cfg.model, sec_cfg.model)),
        "agreement": {"compared": len(compared), "agree_n": agree_n,
                       "agree_rate": round(agree_n / len(compared), 4) if compared else None},
        "self_consistency": {
            "main": _consistency("main"),
            "secondary": _consistency("secondary"),
        },
        "usage": {"main": main_sum, "secondary": sec_sum},
        "budget": budget.as_dict(),
        "elapsed_s": round(time.perf_counter() - t0, 1),
    }

    artifact: Dict[str, Any] = {"summary": summary, "rows": rows}
    if write_artifact:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        date_str = datetime.now(timezone(timedelta(hours=8))).strftime("%Y%m%d")
        jsonl_path = OUT_DIR / f"judge_smoke_{date_str}.jsonl"
        summary_path = OUT_DIR / f"judge_smoke_{date_str}_summary.json"
        with open(jsonl_path, "w", encoding="utf-8") as fp:
            for r in rows:
                fp.write(json.dumps(r, ensure_ascii=False) + "\n")
        summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        artifact["jsonl_path"] = str(jsonl_path)
        artifact["summary_path"] = str(summary_path)

    _print_smoke_report(rows, summary)
    return artifact


def _same_vendor(a: str, b: str) -> bool:
    from eval.judge_clients import same_provider

    return same_provider(a, b)


def _print_smoke_report(rows: List[Dict[str, Any]], summary: Dict[str, Any]) -> None:
    print("\n[judge-smoke] 小样冒烟结果")
    hdr = (f"{'题号':<6} {'主评':<8} {'主协议':<16} {'主自洽':<6} "
           f"{'副评':<8} {'副协议':<16} {'副自洽':<6} 备注")
    print(hdr)
    for r in rows:
        m, s = r["main"], r["secondary"]
        mp = (m.get("passes") or {}).get("pass1") or {}
        sp = (s.get("passes") or {}).get("pass1") or {}
        note = "占位答案" if r["answer_is_placeholder"] else ""
        if m.get("error"):
            note += f" 主评错误: {m['error'][:60]}"
        if s.get("error"):
            note += f" 副评错误: {s['error'][:60]}"
        print(f"{r['id']:<6} {mp.get('verdict', '-'):<8} {mp.get('protocol_used', '-'):<16} "
              f"{'是' if m.get('self_consistent') else '否':<6} "
              f"{sp.get('verdict', '-'):<8} {sp.get('protocol_used', '-'):<16} "
              f"{'是' if s.get('self_consistent') else '否':<6} {note}")

    for role, label in (("main", "主评"), ("secondary", "副评")):
        u = summary["usage"][role]
        print(f"[judge-smoke] {label}：调用 {u['calls']} 次，输入 {u['prompt_tokens']} / "
              f"输出 {u['completion_tokens']}（含 reasoning {u['reasoning_tokens']}）/ "
              f"合计 {u['total_tokens']} tokens，估算费用 {u['cost_cny_est']} 元，"
              f"自洽率 {summary['self_consistency'][role]}")
    ag = summary["agreement"]
    print(f"[judge-smoke] 主副评一致：{ag['agree_n']}/{ag['compared']}（{ag['agree_rate']}）；"
          f"同厂：{summary['same_provider']}；"
          f"预算实际 {summary['budget']['actual_cost_cny']} 元 / 上限 {summary['budget']['cap_cny']} 元，"
          f"超闸={summary['budget']['budget_exceeded']}；耗时 {summary['elapsed_s']}s")
