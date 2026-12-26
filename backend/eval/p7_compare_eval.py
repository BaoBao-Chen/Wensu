# -*- coding: utf-8 -*-
"""P7 跨文档对比生成策略评测：21 题跨文档对比，新三阶段策略双评 vs 旧基线。

口径与 ``dual_full193.py`` 对齐：
- 生成侧：进程内直接调 ``CompareService.compare_detail``（04 屏在线链路），
  答案 + 引用证据落本地 answer cache，重跑不重复生成；
- 评审侧：主评复用 ``LLM_*``，副评 ``JUDGE_*``，各自独立盲评，同题 2 次自洽；
- 指标：共识正确率（两侧均 correct）、均分（correct=1/partial=0.5/wrong=0）、
  主副评一致率、κ；逐题与基线 ``dual_full193.jsonl`` 做 diff；
- 归因：逐题记录每篇 gold 文档的证据召回（gold chunk 是否进了本篇候选）、
  成稿是否覆盖该篇，区分"证据没召回 / 合并策略 / 模型能力"。

用法（在 ``backend/`` 目录下）::

    # 全量 21 题：生成 + 双评
    F:\\project\\smartkb-rag\\.venv\\Scripts\\python.exe -m eval.p7_compare_eval

    # 仅跑 1 题冒烟
    python -m eval.p7_compare_eval --limit 1

    # 只用已有 jsonl 重算指标（不再调 LLM）
    python -m eval.p7_compare_eval --report-only

    # 强制重新生成答案（忽略 answer cache）
    python -m eval.p7_compare_eval --regenerate

约束：不改 ``eval/datasets/`` 题与标签；模型 / 端点 / 预算全部来自配置与 .env。
"""
from __future__ import annotations

import argparse
import json
import math
import time
from collections import Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in __import__("sys").path:
    __import__("sys").path.insert(0, str(ROOT))

from eval.gold import load_dataset
from eval.judge_clients import (
    SCORE_MAP,
    VERDICTS,
    BudgetTracker,
    HttpJudge,
    JudgeCallError,
    build_judge_prompt,
    read_dotenv_file,
    resolve_judge_configs,
)

DATASET_PATH = ROOT / "eval" / "datasets" / "eval_qa_all.jsonl"
BASELINE_JSONL = ROOT / "eval" / "results" / "dual_full193" / "dual_full193.jsonl"
OUT_DIR = ROOT / "eval" / "results" / "p7_compare"
ENV_PATH = ROOT / ".env"

GEN_INPUT_CHARS_PER_TOKEN = 1.5
GEN_OUTPUT_CHARS_PER_TOKEN = 1.0
MAX_JUDGE_OUTPUT_TOKENS = 1200
DEFAULT_BUDGET_CNY = 3.5
DEFAULT_WARN_CNY = 3.0
KAPPA_MIN_N = 10


# --------------------------------------------------------------------------- #
# 指标
# --------------------------------------------------------------------------- #


def wilson_interval(k: int, n: int, z: float = 1.96) -> Tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (round(center - half, 4), round(center + half, 4))


def cohen_kappa(labels_a: List[str], labels_b: List[str],
                categories: List[str]) -> Optional[float]:
    n = len(labels_a)
    if n == 0:
        return None
    agree = sum(a == b for a, b in zip(labels_a, labels_b)) / n
    pe = 0.0
    for c in categories:
        pe += (sum(x == c for x in labels_a) / n) * (
            sum(x == c for x in labels_b) / n)
    return 1.0 if pe >= 1.0 else round((agree - pe) / (1 - pe), 4)


# --------------------------------------------------------------------------- #
# 基线读取
# --------------------------------------------------------------------------- #


def _load_jsonl(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    rows = []
    with open(path, "r", encoding="utf-8") as fp:
        for line in fp:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _first_verdict(outcome: Dict[str, Any]) -> Optional[str]:
    first = next(iter((outcome.get("passes") or {}).values()), None)
    return first.get("verdict") if first else None


def load_baseline() -> Dict[str, Dict[str, Any]]:
    registry: Dict[str, Dict[str, Any]] = {}
    for r in _load_jsonl(BASELINE_JSONL):
        if r.get("bucket") != "跨文档对比":
            continue
        registry[str(r["id"])] = {
            "main": _first_verdict(r.get("main") or {}),
            "secondary": _first_verdict(r.get("secondary") or {}),
            "answer": r.get("answer") or "",
            "citations": r.get("citations") or [],
            "keyword_coverage": r.get("keyword_coverage_fresh"),
            "main_reason": ((r.get("main", {}).get("passes") or {})
                            .get("pass1") or {}).get("reason"),
            "secondary_reason": ((r.get("secondary", {}).get("passes") or {})
                                 .get("pass1") or {}).get("reason"),
        }
    return registry


# --------------------------------------------------------------------------- #
# 生成侧：进程内对比服务
# --------------------------------------------------------------------------- #


def _compose_answer(result: Dict[str, Any]) -> Tuple[str, List[Dict[str, Any]]]:
    """把 compare_detail 响应拼成评审用答案文本 + 归一化引用证据。"""
    blocks: List[str] = []
    citations: List[Dict[str, Any]] = []
    for doc in result.get("docs", []):
        name = doc.get("doc_name") or doc["doc_id"]
        blocks.append(f"【{name}】{doc.get('summary') or ''}")
        for ev in doc.get("evidences", []):
            citations.append({
                "doc_id": doc["doc_id"],
                "section_title": ev.get("section_title"),
                "text_snippet": (ev.get("text") or "")[:300],
            })
    conclusion = result.get("conclusion") or ""
    if conclusion:
        blocks.append(f"【总体结论】{conclusion}")
    differences = result.get("differences") or []
    if differences:
        blocks.append("【差异点】" + "；".join(differences))
    return "\n".join(b for b in blocks if b), citations[:6]


def _retrieval_attribution(q: Dict[str, Any], result: Dict[str, Any]) -> Dict[str, Any]:
    """逐篇 gold 文档：gold chunk 是否被本篇检索召回（证据召回归因）。"""
    gold_by_doc: Dict[str, List[str]] = {}
    for ev in q.get("gold_evidence") or []:
        gold_by_doc.setdefault(str(ev.get("doc_id") or ""), []).append(
            str(ev.get("chunk_id") or ""))
    retrieved_by_doc: Dict[str, set] = {}
    for doc in result.get("docs", []):
        retrieved_by_doc[doc["doc_id"]] = {
            ev.get("chunk_id") for ev in doc.get("evidences", [])
        }
    per_doc: Dict[str, Any] = {}
    for doc_id, chunks in gold_by_doc.items():
        if not doc_id:
            continue
        hit = [c for c in chunks if c in retrieved_by_doc.get(doc_id, set())]
        per_doc[doc_id] = {
            "gold_chunks": chunks,
            "retrieved": sorted(retrieved_by_doc.get(doc_id, set())),
            "gold_chunk_hit": bool(hit),
        }
    return per_doc


_EMPTY_MARKERS = ("未提及", "未出现", "未说明", "无法判断", "不足以", "未收录")


def _single_doc_only(q: Dict[str, Any], result: Dict[str, Any]) -> Dict[str, Any]:
    """判定是否"只答到一篇"：某篇摘要为空 / 空态话术 / 否定性表述，且其引用证据缺失。"""
    gold_docs = [str(d) for d in q.get("gold_doc_ids") or []]
    covered: Dict[str, bool] = {}
    for doc in result.get("docs", []):
        summary = doc.get("summary") or ""
        empty = (not summary) or any(m in summary for m in _EMPTY_MARKERS)
        covered[doc["doc_id"]] = not empty
    missing = [d for d in gold_docs if not covered.get(d, False)]
    return {
        "gold_docs": gold_docs,
        "covered_docs": [d for d, ok in covered.items() if ok],
        "missing_docs": missing,
        "single_doc_only": len(gold_docs) >= 2 and len(missing) == len(gold_docs) - 1,
    }


def generate_one(service: Any, q: Dict[str, Any]) -> Dict[str, Any]:
    started = time.perf_counter()
    result = service.compare_detail(
        doc_ids=[str(d) for d in q["gold_doc_ids"]],
        question=q.get("question") or "",
    )
    latency_ms = (time.perf_counter() - started) * 1000
    answer, citations = _compose_answer(result)
    debug = getattr(service, "_last_detail_debug", None) or {}
    gen_meta = debug.get("generation_meta", {}) or {}

    def _meta_invalid(meta: Dict[str, Any]) -> bool:
        return bool(meta.get("invalid_generation")) or bool(meta.get("extract_error"))

    invalid = any(
        _meta_invalid(m) for m in gen_meta.get("extract", [])
    ) or _meta_invalid(gen_meta.get("align", {})) or _meta_invalid(gen_meta.get("compose", {}))

    def _meta_brief(meta: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "finish_reason": meta.get("finish_reason"),
            "reasoning_tokens": meta.get("reasoning_tokens"),
            "body_len": meta.get("body_len"),
            "invalid_generation": meta.get("invalid_generation"),
            "retried": meta.get("retried"),
        }

    return {
        "answer": answer,
        "citations": citations,
        "latency_ms": round(latency_ms, 1),
        "stage_ms": debug.get("stages", {}),
        "conflicts": debug.get("conflicts", []),
        "degraded_docs": debug.get("degraded_docs", []),
        "retrieval": _retrieval_attribution(q, result),
        "single_doc": _single_doc_only(q, result),
        "generation_meta": {
            "extract": [_meta_brief(m) for m in gen_meta.get("extract", [])],
            "align": _meta_brief(gen_meta.get("align", {})),
            "compose": _meta_brief(gen_meta.get("compose", {})),
        },
        "invalid_generation": invalid,
        "raw_docs": [
            {"doc_id": d["doc_id"], "found": d["found"],
             "evidence_count": d["evidence_count"], "summary": d["summary"]}
            for d in result.get("docs", [])
        ],
        "conclusion": result.get("conclusion") or "",
        "differences": result.get("differences") or [],
    }


# --------------------------------------------------------------------------- #
# 评审
# --------------------------------------------------------------------------- #


def _judge_once(judge: HttpJudge, prompt: str, passes: int) -> Dict[str, Any]:
    try:
        outcome = judge.judge_n_times(prompt, passes)
        outcome["error"] = None
        return outcome
    except JudgeCallError as exc:
        return {"error": str(exc), "self_consistent": False,
                "passes": {}, "verdicts": []}
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"[:160],
                "self_consistent": False, "passes": {}, "verdicts": []}


def aggregate(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    # 生成失败 / 无效生成（空正文、截断）不纳入对错与一致率指标，单独计数
    invalid_rows = [r for r in rows if r.get("invalid_generation")
                    or r.get("answer_source") == "generation_failed"]
    judged = [r for r in rows if (r.get("main") or {}).get("passes")
              and (r.get("secondary") or {}).get("passes")
              and not r.get("invalid_generation")]
    n = len(judged)
    m_labels = [_first_verdict(r["main"]) for r in judged]
    s_labels = [_first_verdict(r["secondary"]) for r in judged]
    agree = sum(a == b for a, b in zip(m_labels, s_labels))
    consensus = sum(m == "correct" and s == "correct"
                    for m, s in zip(m_labels, s_labels))
    avg = round(
        sum((SCORE_MAP[a] + SCORE_MAP[b]) / 2 for a, b in zip(m_labels, s_labels)) / n,
        4) if n else None
    single = sum(1 for r in judged if r.get("single_doc", {}).get("single_doc_only"))
    return {
        "n_total": len(rows),
        "n_invalid": len(invalid_rows),
        "invalid_ids": [r.get("id") for r in invalid_rows],
        "n_judged": n,
        "agreement": {"k": agree, "n": n, "rate": round(agree / n, 4) if n else None,
                      "wilson95": list(wilson_interval(agree, n))},
        "kappa": cohen_kappa(m_labels, s_labels, list(VERDICTS)),
        "consensus_correct": {"k": consensus, "n": n,
                              "rate": round(consensus / n, 4) if n else None,
                              "wilson95": list(wilson_interval(consensus, n))},
        "avg_score": avg,
        "single_doc_only_n": single,
        "main_correct": sum(v == "correct" for v in m_labels),
        "secondary_correct": sum(v == "correct" for v in s_labels),
    }


def _usage_sum(rows: List[Dict[str, Any]], role: str) -> Dict[str, Any]:
    tot: Dict[str, Any] = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
                           "reasoning_tokens": 0, "total_tokens": 0, "cost_cny": 0.0}
    for r in rows:
        for one in ((r.get(role) or {}).get("passes") or {}).values():
            if not one:
                continue
            tot["calls"] += 1
            usage = one.get("usage") or {}
            for k in ("prompt_tokens", "completion_tokens", "reasoning_tokens", "total_tokens"):
                tot[k] += int(usage.get(k, 0) or 0)
    return tot


def run(args: argparse.Namespace) -> int:
    file_env = read_dotenv_file(ENV_PATH)
    main_cfg, sec_cfg, mode = resolve_judge_configs(
        cli={},
        file_env=file_env,
        fallback_llm_model=file_env.get("LLM_MODEL", ""),
        fallback_llm_base_url=file_env.get("LLM_BASE_URL", ""),
        fallback_llm_api_key=file_env.get("LLM_API_KEY", ""),
    )
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    jsonl_path = OUT_DIR / "p7_compare.jsonl"
    cache_path = OUT_DIR / "answer_cache.jsonl"
    summary_path = OUT_DIR / "p7_compare_summary.json"

    dataset = [q for q in load_dataset(DATASET_PATH)
               if q.get("type") == "cross_doc_compare"]
    if args.limit > 0:
        dataset = dataset[: args.limit]
    baseline = load_baseline()

    # 已有判定结论的历史行：续跑时复用，避免对缓存答案重复计费评审
    prior_by_id = {str(r["id"]): r for r in _load_jsonl(jsonl_path)} if jsonl_path.exists() else {}
    answer_cache = {str(r["id"]): r for r in _load_jsonl(cache_path)}
    judges = [HttpJudge(main_cfg), HttpJudge(sec_cfg)]
    budget = BudgetTracker(cap_cny=args.budget_cny)

    service = None
    rows: List[Dict[str, Any]] = []
    stopped = ""
    gen_prompt_est = gen_completion_est = 0.0
    n_reused = n_generated = 0

    for idx, q in enumerate(dataset, start=1):
        qid = str(q["id"])
        row: Dict[str, Any] = {
            "id": qid,
            "question": q.get("question"),
            "gold_answer": q.get("gold_answer"),
            "gold_keywords": q.get("gold_answer_keywords"),
            "gold_doc_ids": q.get("gold_doc_ids"),
            "baseline": baseline.get(qid),
        }

        cached = answer_cache.get(qid)
        prior = prior_by_id.get(qid) or {}
        if cached and not args.regenerate:
            row.update({k: cached[k] for k in cached if k != "id"})
            row["answer_source"] = "reused"
            if prior.get("main", {}).get("passes") and prior.get("secondary", {}).get("passes"):
                row["main"] = prior["main"]
                row["secondary"] = prior["secondary"]
                row["verdict_reused"] = True
            n_reused += 1
        else:
            if service is None:
                from app.services.compare_service import get_compare_service
                service = get_compare_service()
            try:
                produced = generate_one(service, q)
                row.update(produced)
                row["answer_source"] = "generated"
                n_generated += 1
                gen_prompt_est += sum(
                    len(c.get("text_snippet") or "") for c in produced["citations"]
                ) / GEN_INPUT_CHARS_PER_TOKEN
                gen_completion_est += len(produced["answer"]) / GEN_OUTPUT_CHARS_PER_TOKEN
                answer_cache[qid] = {"id": qid, **produced}
                _write_jsonl(cache_path, list(answer_cache.values()))
            except Exception as exc:  # noqa: BLE001
                row["answer_source"] = "generation_failed"
                row["generation_error"] = f"{type(exc).__name__}: {exc}"[:200]
                rows.append(row)
                _write_jsonl(jsonl_path, rows)
                print(f"  [{idx}/{len(dataset)}] {qid} 生成失败：{type(exc).__name__}")
                continue

        if row.get("verdict_reused"):
            rows.append(row)
            _write_jsonl(jsonl_path, rows)
            m = _first_verdict(row["main"])
            s = _first_verdict(row["secondary"])
            print(f"  [{idx}/{len(dataset)}] {qid} (reused verdict) 主={m} 副={s}")
            continue

        prompt = build_judge_prompt(q, row["answer"], row.get("citations"))
        est_in = len(prompt) / GEN_INPUT_CHARS_PER_TOKEN
        proj = budget.estimate(int(est_in), MAX_JUDGE_OUTPUT_TOKENS) * args.consistency * 2
        if budget.total_cost_est + proj > args.warn_cny:
            stopped = (f"费用触及告警线：已计 {budget.total_cost_est} 元 + 本题预计 "
                       f"{round(proj, 4)} 元 > 告警 {args.warn_cny} 元")
            row["stop_note"] = stopped
            rows.append(row)
            _write_jsonl(jsonl_path, rows)
            print(f"[p7] {stopped}")
            break

        outcomes = []
        for judge in judges:
            outcome = _judge_once(judge, prompt, args.consistency)
            outcomes.append(outcome)
            for one in (outcome.get("passes") or {}).values():
                if one:
                    budget.add(one.get("usage") or {})
        row["main"] = outcomes[0]
        row["secondary"] = outcomes[1]
        rows.append(row)
        _write_jsonl(jsonl_path, rows)

        m = _first_verdict(outcomes[0])
        s = _first_verdict(outcomes[1])
        print(f"  [{idx}/{len(dataset)}] {qid} ({row['answer_source']}) "
              f"主={m or '-'} 副={s or '-'} 累计 {budget.total_cost_est} 元")

    # 基线指标
    base_rows = [baseline[r["id"]] for r in rows if baseline.get(r["id"])]
    base_metrics = _baseline_metrics(base_rows)
    after = aggregate(rows)

    main_usage = _usage_sum(rows, "main")
    sec_usage = _usage_sum(rows, "secondary")
    price = budget.input_price_per_m, budget.output_price_per_m
    for u in (main_usage, sec_usage):
        u["cost_cny"] = round(
            u["prompt_tokens"] / 1e6 * price[0] + u["completion_tokens"] / 1e6 * price[1], 4)
    judge_cost = round(main_usage["cost_cny"] + sec_usage["cost_cny"], 4)
    gen_cost = round(gen_prompt_est / 1e6 * price[0] + gen_completion_est / 1e6 * price[1], 4)

    # 逐题 diff
    per_question = build_per_question(rows)

    summary = {
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "mode": mode,
        "consistency_passes": args.consistency,
        "judges": [main_cfg.descriptor(), sec_cfg.descriptor()],
        "sample": {"total": len(rows), "reused": n_reused, "generated": n_generated},
        "metrics_after": after,
        "metrics_before": base_metrics,
        "per_question": per_question,
        "usage": {
            "main": main_usage,
            "secondary": sec_usage,
            "judge_cost_cny": judge_cost,
            "generation_estimate": {
                "prompt_tokens_est": round(gen_prompt_est, 1),
                "completion_tokens_est": round(gen_completion_est, 1),
                "cost_cny_est": gen_cost,
                "note": "生成侧按字符长度估算；真实 usage 分片若返回则以评审 usage 同口径记录。",
            },
            "total_cost_cny": round(judge_cost + gen_cost, 4),
            "budget": {"cap_cny": args.budget_cny, "warn_cny": args.warn_cny,
                       "exceeded": budget.exceeded, "stopped_reason": stopped or "正常跑完"},
        },
    }
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[p7] 完成：评审 {after['n_judged']} 题，费用 {summary['usage']['total_cost_cny']} 元；"
          f"明细 {jsonl_path}；汇总 {summary_path}")
    return 0


def build_per_question(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    per_question: List[Dict[str, Any]] = []
    for r in rows:
        b = r.get("baseline") or {}
        main_out = r.get("main") or {}
        sec_out = r.get("secondary") or {}
        main_v = _first_verdict(main_out)
        sec_v = _first_verdict(sec_out)
        per_question.append({
            "id": r["id"],
            "question": r["question"],
            "before": {"main": b.get("main"), "secondary": b.get("secondary")},
            "after": {"main": main_v, "secondary": sec_v},
            "before_consensus": b.get("main") == "correct" and b.get("secondary") == "correct",
            "after_consensus": main_v == "correct" and sec_v == "correct",
            "single_doc": r.get("single_doc"),
            "retrieval": r.get("retrieval"),
            "degraded_docs": r.get("degraded_docs"),
            "conflicts": r.get("conflicts"),
            "invalid_generation": r.get("invalid_generation"),
            "generation_meta": r.get("generation_meta"),
            "latency_ms": r.get("latency_ms"),
            "stage_ms": r.get("stage_ms"),
            "answer": (r.get("answer") or "")[:600],
            "main_reason": ((main_out.get("passes") or {}).get("pass1") or {}).get("reason"),
            "secondary_reason": ((sec_out.get("passes") or {}).get("pass1") or {}).get("reason"),
            "generation_error": r.get("generation_error"),
        })
    return per_question


def _baseline_metrics(base_rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    n = len(base_rows)
    if not n:
        return {"n": 0}
    m = [r.get("main") for r in base_rows]
    s = [r.get("secondary") for r in base_rows]
    agree = sum(a == b for a, b in zip(m, s))
    consensus = sum(a == "correct" and b == "correct" for a, b in zip(m, s))
    avg = round(
        sum((SCORE_MAP[a] + SCORE_MAP[b]) / 2 for a, b in zip(m, s)) / n, 4)
    return {
        "n": n,
        "agreement": {"k": agree, "n": n, "rate": round(agree / n, 4)},
        "consensus_correct": {"k": consensus, "n": n, "rate": round(consensus / n, 4)},
        "avg_score": avg,
    }


def _write_jsonl(path: Path, rows: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fp:
        for r in rows:
            fp.write(json.dumps(r, ensure_ascii=False) + "\n")


def report_only(args: argparse.Namespace) -> int:
    rows = _load_jsonl(OUT_DIR / "p7_compare.jsonl")
    summary_path = OUT_DIR / "p7_compare_summary.json"
    old = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.exists() else {}
    baseline = load_baseline()
    base_rows = [baseline[r["id"]] for r in rows if baseline.get(r["id"])]
    judged_rows = [r for r in rows if (r.get("main") or {}).get("passes")
                   and (r.get("secondary") or {}).get("passes")]
    old["metrics_after"] = aggregate(rows)
    old["metrics_before"] = _baseline_metrics(
        [baseline[r["id"]] for r in judged_rows if baseline.get(r["id"])])
    old["metrics_before_full21"] = _baseline_metrics(
        [baseline[r["id"]] for r in rows if baseline.get(r["id"])])
    old["per_question"] = build_per_question(rows)
    old["sample"] = {"total": len(rows),
                     "judged": old["metrics_after"]["n_judged"],
                     "generated": sum(1 for r in rows if r.get("answer_source") == "generated"),
                     "reused": sum(1 for r in rows if r.get("answer_source") == "reused"),
                     "generation_failed": sum(1 for r in rows if r.get("generation_error"))}
    # 重新汇总评审侧真实 usage（report-only 不再走网络）
    main_u = _usage_sum(rows, "main")
    sec_u = _usage_sum(rows, "secondary")
    from eval.judge_clients import INPUT_PRICE_PER_M, OUTPUT_PRICE_PER_M
    for u in (main_u, sec_u):
        u["cost_cny"] = round(
            u["prompt_tokens"] / 1e6 * INPUT_PRICE_PER_M
            + u["completion_tokens"] / 1e6 * OUTPUT_PRICE_PER_M, 4)
    old["usage"]["main"] = main_u
    old["usage"]["secondary"] = sec_u
    old["usage"]["judge_cost_cny"] = round(main_u["cost_cny"] + sec_u["cost_cny"], 4)
    gen_in = sum(len(c.get("text_snippet") or "") for r in rows for c in (r.get("citations") or []))
    gen_out = sum(len(r.get("answer") or "") for r in rows)
    gen_cost = round(gen_in / GEN_INPUT_CHARS_PER_TOKEN / 1e6 * INPUT_PRICE_PER_M
                     + gen_out / GEN_OUTPUT_CHARS_PER_TOKEN / 1e6 * OUTPUT_PRICE_PER_M, 4)
    old["usage"]["generation_estimate"] = {
        "prompt_tokens_est": round(gen_in / GEN_INPUT_CHARS_PER_TOKEN, 1),
        "completion_tokens_est": round(gen_out / GEN_OUTPUT_CHARS_PER_TOKEN, 1),
        "cost_cny_est": gen_cost,
        "note": "生成侧按字符长度估算；真实 usage 分片未随响应返回。",
    }
    old["usage"]["total_cost_cny"] = round(old["usage"]["judge_cost_cny"] + gen_cost, 4)
    summary_path.write_text(json.dumps(old, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[p7] report-only：{OUT_DIR / 'p7_compare.jsonl'}")
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="P7 跨文档对比策略 21 题双评")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--report-only", action="store_true")
    ap.add_argument("--regenerate", action="store_true")
    ap.add_argument("--consistency", type=int, default=2)
    ap.add_argument("--budget-cny", type=float, default=DEFAULT_BUDGET_CNY)
    ap.add_argument("--warn-cny", type=float, default=DEFAULT_WARN_CNY)
    return ap


def main() -> int:
    args = build_arg_parser().parse_args()
    if args.report_only:
        return report_only(args)
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
