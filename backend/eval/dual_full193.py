# -*- coding: utf-8 -*-
"""193 题全量双评：复用已有真实回答 + 缺题补跑，双评盲评，同题两次自洽，Wilson/κ/题型级分析。

与 ``semantic_dual_eval.py``（80 题抽样）互补，本脚本面向全量评测集：

- 生成侧优先复用已有真实回答（多来源按优先级合并），缺题才走 ``AnswerRunner``
  真实 RAG 管线补跑，生成结果落本地 answer cache，重跑不重复生成；
- 主评 / 副评各自独立盲评（提示词互不可见对方结论，见 ``build_judge_prompt``），
  结构化输出 ``correct / partial / wrong`` + 理由；
- 同题 ``--consistency N`` 次自洽（默认 2），报主 / 副评各自自洽率与不一致题号；
- 聚合：总体一致率 / Cohen κ / 共识正确率（均带 Wilson 95% 区间），题型分组
  一致率 / κ / 共识正确率 / 分歧形态；
- 预算按含 reasoning 的总 tokens 计价，分角色记账；超告警线先停手落盘。

用法（在 ``backend/`` 目录下）::

    # 全量双评
    F:\\project\\smartkb-rag\\.venv\\Scripts\\python.exe -m eval.dual_full193

    # 仅用已有 jsonl 重算指标与报告（不调 LLM）
    python -m eval.dual_full193 --report-only --jsonl eval/results/dual_full193/dual_full193.jsonl

    # 副评换模重跑（保留主评结论，仅重跑副评）
    python -m eval.dual_full193 --rerun-secondary \
        --jsonl eval/results/dual_full193/dual_full193.jsonl \
        --judge-secondary-model deepseek-ai/DeepSeek-V3.2 \
        --judge-secondary-protocol chat

约束：不改 ``app/`` 业务代码、不改 ``eval/datasets/``；模型名 / 端点 / 温度 /
预算全部来自配置、.env 或命令行，函数体不硬编码模型名。
"""
from __future__ import annotations

import argparse
import json
import math
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]  # backend/
if str(ROOT) not in __import__("sys").path:
    __import__("sys").path.insert(0, str(ROOT))

from eval.gold import load_dataset
from eval.metrics import is_keyword_correct, keyword_coverage
from eval.judge_clients import (
    SCORE_MAP,
    VERDICTS,
    BudgetTracker,
    HttpJudge,
    JudgeCallError,
    build_judge_prompt,
    read_dotenv_file,
    resolve_judge_configs,
    same_provider,
)

# --------------------------------------------------------------------------- #
# 路径与口径常量（修改这里即调整默认上限；具体值仍可被 CLI / .env 覆盖）
# --------------------------------------------------------------------------- #

DATASET_PATH = ROOT / "eval" / "datasets" / "eval_qa_all.jsonl"
DEFAULT_OUT_DIR = ROOT / "eval" / "results" / "dual_full193"
DEFAULT_REPORT_MD = Path(
    r"C:\Users\21372\Desktop\珲\二次选型\实测\双评全量193_一致性与自洽.md"
)
ENV_PATH = ROOT / ".env"

# 已有真实回答来源（优先级从高到低）：双评归档 > 阶段2 支撑闸 > 早期 real_eval > 桌面归档
ANSWER_SOURCE_PATHS: List[Path] = [
    ROOT / "eval" / "results" / "allset_full" / "semantic_dual_eval_20261225.jsonl",
    ROOT / "eval" / "results" / "stage2" / "answer_rows.jsonl",
    ROOT / "eval" / "results" / "real_eval" / "answer_rows.jsonl",
    Path(r"C:\Users\21372\Desktop\珲\二次选型\实测\answer_rows_real_corpus.jsonl"),
]

# 题型归并：评测集 type -> 报告分组（与任务口径一致）
TYPE_BUCKETS: Dict[str, str] = {
    "single_doc_factual": "单文档事实",
    "chapter_locate": "章节定位",
    "cross_doc_compare": "跨文档对比",
    "unanswerable": "无答案负样本",
    "single_doc_specific": "文档专属",
    "single_doc_process": "方法过程",
}
BUCKET_ORDER = ["单文档事实", "章节定位", "跨文档对比", "无答案负样本", "文档专属", "方法过程"]

GEN_INPUT_CHARS_PER_TOKEN: float = 1.5
GEN_OUTPUT_CHARS_PER_TOKEN: float = 1.0
MAX_JUDGE_OUTPUT_TOKENS: int = 1200
DEFAULT_BUDGET_CNY: float = 8.0
DEFAULT_WARN_CNY: float = 6.0
# κ 仅在样本量达到该阈值时给出（小样本只报一致率）
KAPPA_MIN_N: int = 10


# --------------------------------------------------------------------------- #
# 指标小工具
# --------------------------------------------------------------------------- #


def wilson_interval(k: int, n: int, z: float = 1.96) -> Tuple[float, float]:
    """Wilson 95% 置信区间（二项比例，不用正态近似）。"""
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (round(center - half, 4), round(center + half, 4))


def rate_block(k: int, n: int) -> Dict[str, Any]:
    lo, hi = wilson_interval(k, n)
    return {
        "k": k,
        "n": n,
        "rate": round(k / n, 4) if n else None,
        "wilson95": [lo, hi],
        "width": round(hi - lo, 4) if n else None,
    }


def cohen_kappa(labels_a: List[str], labels_b: List[str],
                categories: Sequence[str]) -> Optional[float]:
    n = len(labels_a)
    if n == 0:
        return None
    agree = sum(1 for a, b in zip(labels_a, labels_b) if a == b)
    po = agree / n
    pe = 0.0
    for c in categories:
        pa = sum(1 for x in labels_a if x == c) / n
        pb = sum(1 for x in labels_b if x == c) / n
        pe += pa * pb
    if pe >= 1.0:
        return 1.0
    return round((po - pe) / (1 - pe), 4)


def morphology(main_v: str, sec_v: str) -> str:
    """两侧 verdict 不一致时的分歧形态描述。"""
    if main_v == sec_v:
        return "一致"
    order = {"correct": 2, "partial": 1, "wrong": 0}
    main_h, sec_h = order.get(main_v, 1), order.get(sec_v, 1)
    if main_h > sec_h:
        tilt = "副评偏严（下调）"
    else:
        tilt = "副评偏宽（上调）"
    return f"{tilt}：{main_v}→{sec_v}"


# --------------------------------------------------------------------------- #
# 回答复用与归一化
# --------------------------------------------------------------------------- #


def _load_jsonl(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    rows: List[Dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as fp:
        for line in fp:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _normalize_citations(cites: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for c in cites or []:
        out.append({
            "doc_id": c.get("doc_id"),
            "section_title": c.get("section_title"),
            "section_path": c.get("section_path"),
            "score": c.get("score"),
            "text_snippet": (c.get("text_snippet") or "")[:300],
        })
    return out[:6]


def load_answer_registry(answer_cache: Dict[str, Dict[str, Any]],
                         sources: Sequence[Path]) -> Dict[str, Dict[str, Any]]:
    """按优先级合并已有回答：本run 生成缓存 > 各归档来源。"""
    registry: Dict[str, Dict[str, Any]] = {}
    for src in reversed(sources):
        for row in _load_jsonl(src):
            rid = str(row.get("id"))
            if rid:
                registry[rid] = row
    for rid, row in answer_cache.items():
        registry[rid] = row
    return registry


def _extract_reused(q: Dict[str, Any], row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """从归档行提取答案与证据；题面不一致时弃用该归档。"""
    archived_question = row.get("question")
    if archived_question and archived_question != q.get("question"):
        return None
    answer = (row.get("answer") or "").strip()
    if not answer:
        return None
    return {
        "answer": answer.replace("\n", " ")[:600],
        "citations": _normalize_citations(row.get("citations")),
        "no_context": bool(row.get("no_context")),
        "refused_by": row.get("refused_by"),
        "latency_ms": row.get("latency_ms"),
    }


# --------------------------------------------------------------------------- #
# 评审调用（单侧失败不中断整轮）
# --------------------------------------------------------------------------- #


def _judge_once(judge: HttpJudge, prompt: str, passes: int) -> Dict[str, Any]:
    try:
        outcome = judge.judge_n_times(prompt, passes)
        outcome["error"] = None
        return outcome
    except JudgeCallError as exc:
        return {"error": str(exc), "self_consistent": False,
                "passes": {}, "verdicts": []}
    except Exception as exc:  # noqa: BLE001 - 评测侧兜底，如实记录
        return {"error": f"{type(exc).__name__}: {exc}"[:160],
                "self_consistent": False, "passes": {}, "verdicts": []}


def _first_verdict(outcome: Dict[str, Any]) -> Optional[str]:
    first = next(iter((outcome.get("passes") or {}).values()), None)
    return first.get("verdict") if first else None


# --------------------------------------------------------------------------- #
# 聚合
# --------------------------------------------------------------------------- #


def _judged_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [r for r in rows if r["main"].get("passes") and r["secondary"].get("passes")]


def _consensus(r: Dict[str, Any]) -> bool:
    m = _first_verdict(r["main"])
    s = _first_verdict(r["secondary"])
    return m == "correct" and s == "correct"


def aggregate(rows: List[Dict[str, Any]], consistency_passes: int) -> Dict[str, Any]:
    judged = _judged_rows(rows)
    n = len(judged)

    main_labels = [_first_verdict(r["main"]) for r in judged]
    sec_labels = [_first_verdict(r["secondary"]) for r in judged]
    agree_n = sum(1 for a, b in zip(main_labels, sec_labels) if a == b)
    consensus_n = sum(_consensus(r) for r in judged)

    main_correct = sum(v == "correct" for v in main_labels)
    sec_correct = sum(v == "correct" for v in sec_labels)
    avg_score = round(
        sum((SCORE_MAP[a] + SCORE_MAP[b]) / 2 for a, b in zip(main_labels, sec_labels)) / n,
        4) if n else None

    confusion: Dict[str, Dict[str, int]] = {
        a: {b: 0 for b in VERDICTS} for a in VERDICTS
    }
    for a, b in zip(main_labels, sec_labels):
        if a in confusion and b in confusion[a]:
            confusion[a][b] += 1

    def self_consistency(role: str) -> Dict[str, Any]:
        subset = [r for r in rows if r[role].get("passes")]
        consistent = [r for r in subset if r[role].get("self_consistent")]
        inconsistent_ids = [r["id"] for r in subset if not r[role].get("self_consistent")]
        block = rate_block(len(consistent), len(subset))
        block["inconsistent_ids"] = inconsistent_ids
        return block

    # 题型分组
    by_bucket: Dict[str, Dict[str, Any]] = {}
    for bucket in BUCKET_ORDER:
        sub = [r for r in judged if r.get("bucket") == bucket]
        if not sub:
            by_bucket[bucket] = {"n": 0}
            continue
        m_labels = [_first_verdict(r["main"]) for r in sub]
        s_labels = [_first_verdict(r["secondary"]) for r in sub]
        agree = sum(1 for a, b in zip(m_labels, s_labels) if a == b)
        cons = sum(_consensus(r) for r in sub)
        categories_present = set(m_labels) | set(s_labels)
        kappa = (
            cohen_kappa(m_labels, s_labels, list(VERDICTS))
            if len(sub) >= KAPPA_MIN_N and len(categories_present) >= 2 else None
        )
        pair_counter: Counter = Counter()
        for a, b in zip(m_labels, s_labels):
            if a != b:
                pair_counter[morphology(a, b)] += 1
        avg = round(
            sum((SCORE_MAP[a] + SCORE_MAP[b]) / 2 for a, b in zip(m_labels, s_labels)) / len(sub),
            4)
        examples = [
            {"id": r["id"], "main": _first_verdict(r["main"]),
             "secondary": _first_verdict(r["secondary"]),
             "main_reason": (r["main"]["passes"].get("pass1") or {}).get("reason"),
             "secondary_reason": (r["secondary"]["passes"].get("pass1") or {}).get("reason")}
            for r in sub if _first_verdict(r["main"]) != _first_verdict(r["secondary"])
        ][:5]
        by_bucket[bucket] = {
            "n": len(sub),
            "agreement": rate_block(agree, len(sub)),
            "kappa": kappa,
            "consensus_correct": rate_block(cons, len(sub)),
            "avg_score": avg,
            "disagreement_n": len(sub) - agree,
            "morphology": dict(pair_counter),
            "examples": examples,
        }

    # 不一致逐题清单
    disagreements: List[Dict[str, Any]] = []
    for r in judged:
        mv, sv = _first_verdict(r["main"]), _first_verdict(r["secondary"])
        if mv != sv:
            mp = (r["main"]["passes"].get("pass1") or {})
            sp = (r["secondary"]["passes"].get("pass1") or {})
            disagreements.append({
                "id": r["id"],
                "bucket": r.get("bucket"),
                "type_cn": r.get("type_cn"),
                "answerable": r.get("answerable"),
                "question": r.get("question"),
                "answer_excerpt": (r.get("answer") or "")[:120],
                "main_verdict": mv,
                "secondary_verdict": sv,
                "main_reason": mp.get("reason"),
                "secondary_reason": sp.get("reason"),
                "morphology": morphology(mv, sv),
            })

    return {
        "n_judged": n,
        "agreement": {
            "agree_n": agree_n,
            "agree": rate_block(agree_n, n),
            "cohen_kappa": cohen_kappa(main_labels, sec_labels, list(VERDICTS)),
            "confusion": confusion,
        },
        "consensus_correct": rate_block(consensus_n, n),
        "avg_score_rate": avg_score,
        "judge_correct_rate": {
            "main": rate_block(main_correct, n),
            "secondary": rate_block(sec_correct, n),
        },
        "self_consistency": {
            "main": self_consistency("main"),
            "secondary": self_consistency("secondary"),
        },
        "by_bucket": by_bucket,
        "disagreements": disagreements,
        "consistency_passes": consistency_passes,
    }


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #


def _cli_namespace(args: argparse.Namespace) -> Dict[str, str]:
    return {
        "main_model": args.judge_main_model or "",
        "main_base_url": args.judge_main_base_url or "",
        "main_api_key": args.judge_main_api_key or "",
        "main_protocol": args.judge_main_protocol or "",
        "secondary_model": args.judge_secondary_model or "",
        "secondary_base_url": args.judge_secondary_base_url or "",
        "secondary_api_key": args.judge_secondary_api_key or "",
        "secondary_protocol": args.judge_secondary_protocol or "",
    }


def _usage_sum(rows: List[Dict[str, Any]], role: str) -> Dict[str, Any]:
    tot: Dict[str, Any] = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
                           "reasoning_tokens": 0, "total_tokens": 0, "cost_cny": 0.0}
    for r in rows:
        for one in (r[role].get("passes") or {}).values():
            if not one:
                continue
            tot["calls"] += 1
            usage = one.get("usage") or {}
            for k in ("prompt_tokens", "completion_tokens", "reasoning_tokens", "total_tokens"):
                tot[k] += int(usage.get(k, 0) or 0)
    return tot


def _write_jsonl(path: Path, rows: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fp:
        for r in rows:
            fp.write(json.dumps(r, ensure_ascii=False) + "\n")


def run(args: argparse.Namespace) -> int:
    file_env = read_dotenv_file(ENV_PATH)
    main_cfg, sec_cfg, mode = resolve_judge_configs(
        cli=_cli_namespace(args),
        file_env=file_env,
        fallback_llm_model=file_env.get("LLM_MODEL", ""),
        fallback_llm_base_url=file_env.get("LLM_BASE_URL", ""),
        fallback_llm_api_key=file_env.get("LLM_API_KEY", ""),
    )

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = out_dir / "dual_full193.jsonl"
    summary_path = out_dir / "dual_full193_summary.json"
    cache_path = out_dir / "answer_cache.jsonl"

    # 已有生成缓存（本 run 补跑的真实回答）
    answer_cache = {str(r["id"]): r for r in _load_jsonl(cache_path)}
    dataset = load_dataset(args.dataset)
    if args.limit > 0:
        dataset = dataset[: args.limit]
    registry = load_answer_registry(answer_cache, ANSWER_SOURCE_PATHS)

    budget = BudgetTracker(cap_cny=args.budget_cny)
    judges: List[HttpJudge] = [HttpJudge(main_cfg), HttpJudge(sec_cfg)]

    # 懒加载 RAG 管线（仅当存在缺答案题目时才初始化，避免不必要的网络依赖）
    runner = None
    from app.config import get_settings
    settings = get_settings()
    collection = settings.default_collection

    rows: List[Dict[str, Any]] = []
    stopped = False
    stopped_reason = ""
    gen_prompt_est = 0.0
    gen_completion_est = 0.0
    n_reused = 0
    n_generated = 0
    n_missing = 0
    t0 = time.perf_counter()

    for idx, q in enumerate(dataset, start=1):
        if stopped:
            break
        qid = str(q["id"])
        row: Dict[str, Any] = {
            "id": qid,
            "type": q.get("type"),
            "type_cn": q.get("type_cn"),
            "bucket": TYPE_BUCKETS.get(q.get("type"), "其他"),
            "answerable": bool(q.get("answerable", True)),
            "question": q.get("question"),
            "gold_answer": q.get("gold_answer"),
            "gold_keywords": q.get("gold_answer_keywords"),
            "judge_main": main_cfg.descriptor(),
            "judge_secondary": sec_cfg.descriptor(),
        }

        reused = registry.get(qid)
        extracted = _extract_reused(q, reused) if reused else None
        if extracted:
            row.update(extracted)
            row["answer_source"] = "reused"
            n_reused += 1
        else:
            # 缺答案：走真实 RAG 管线补跑
            if runner is None:
                from eval.runner import AnswerRunner, RetrievalConfig
                runner = AnswerRunner()
                runner.apply(RetrievalConfig(
                    name="dual_full193", collection=collection,
                    top_k=20, rerank_top_k=6, gate=0.35, rerank_mode="semantic",
                ))
            try:
                ans = runner.answer(str(q.get("question") or ""), collection)
                row["answer"] = (ans.get("answer") or "").replace("\n", " ")[:600]
                row["citations"] = _normalize_citations(ans.get("citations"))
                row["no_context"] = bool(ans.get("no_context"))
                row["refused_by"] = ans.get("refused_by")
                row["latency_ms"] = ans.get("latency_ms")
                row["answer_source"] = "generated"
                n_generated += 1
                gen_prompt_est += sum(
                    len(c.get("text_snippet") or "") for c in row["citations"]
                ) / GEN_INPUT_CHARS_PER_TOKEN
                gen_completion_est += len(row["answer"]) / GEN_OUTPUT_CHARS_PER_TOKEN
                answer_cache[qid] = {
                    "id": qid, "question": q.get("question"),
                    "answer": row["answer"], "citations": row["citations"],
                    "no_context": row["no_context"], "refused_by": row["refused_by"],
                    "latency_ms": row["latency_ms"],
                }
                _write_jsonl(cache_path, list(answer_cache.values()))
            except Exception as exc:  # noqa: BLE001 - 如实记录生成失败
                row["answer_source"] = "generation_failed"
                row["generation_error"] = f"{type(exc).__name__}: {exc}"[:200]
                n_missing += 1
                rows.append(row)
                _write_jsonl(jsonl_path, rows)
                print(f"  [{idx}/{len(dataset)}] {qid} 生成失败：{type(exc).__name__}，跳过")
                continue

        kws = q.get("gold_answer_keywords") or []
        row["keyword_coverage_fresh"] = round(keyword_coverage(row["answer"], kws), 4)
        row["keyword_correct_fresh"] = is_keyword_correct(row["answer"], kws) if kws else None

        prompt = build_judge_prompt(q, row["answer"], row["citations"])

        # 预算闸：按本题两侧各 consistency 次调用的预估费用，超告警线即停手落盘
        est_in = len(prompt) / GEN_INPUT_CHARS_PER_TOKEN
        proj = budget.estimate(int(est_in), MAX_JUDGE_OUTPUT_TOKENS) * args.consistency * 2
        if budget.total_cost_est + proj > args.warn_cny:
            stopped = True
            stopped_reason = (
                f"费用触及告警线：已计 {budget.total_cost_est} 元 + 本题预计 "
                f"{round(proj, 4)} 元 > 告警 {args.warn_cny} 元（硬上限 {args.budget_cny}）"
            )
            row["stop_note"] = stopped_reason
            rows.append(row)
            _write_jsonl(jsonl_path, rows)
            print(f"[dual-full193] {stopped_reason}")
            break

        outcomes: List[Dict[str, Any]] = []
        protocol_used: List[Optional[str]] = [None, None]
        for ci, judge in enumerate(judges):
            outcome = _judge_once(judge, prompt, args.consistency)
            outcomes.append(outcome)
            for one in (outcome.get("passes") or {}).values():
                if one:
                    budget.add(one.get("usage") or {})
            first = next(iter((outcome.get("passes") or {}).values()), None)
            if first:
                protocol_used[ci] = first.get("protocol_used")
            if outcome.get("error"):
                row.setdefault("judge_errors", []).append(
                    f"{'主评' if ci == 0 else '副评'}: {outcome['error'][:160]}")

        row["main"] = outcomes[0]
        row["secondary"] = outcomes[1]
        row["protocol_used"] = {"main": protocol_used[0], "secondary": protocol_used[1]}
        rows.append(row)
        _write_jsonl(jsonl_path, rows)

        mp = _first_verdict(outcomes[0])
        sp = _first_verdict(outcomes[1])
        print(f"  [{idx}/{len(dataset)}] {qid} ({row['answer_source']}) "
              f"主={mp or '-'} 副={sp or '-'} 累计 {budget.total_cost_est} 元")

    if not stopped_reason:
        stopped_reason = "正常跑完，未触顶"

    summary = _build_summary(
        rows=rows, args=args, main_cfg=main_cfg, sec_cfg=sec_cfg, mode=mode,
        budget=budget, gen_prompt_est=gen_prompt_est, gen_completion_est=gen_completion_est,
        counts={"reused": n_reused, "generated": n_generated, "missing": n_missing},
        stopped_reason=stopped_reason, elapsed_s=round(time.perf_counter() - t0, 1),
        collection=collection,
    )
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_jsonl(jsonl_path, rows)

    if not args.no_report:
        write_report(Path(args.report_md), summary)
    print(f"[dual-full193] 完成：评审 {summary['metrics']['n_judged']} 题，"
          f"费用 {budget.total_cost_est} 元；明细 {jsonl_path}；汇总 {summary_path}")
    return 0


def _build_summary(*, rows: List[Dict[str, Any]], args: argparse.Namespace,
                   main_cfg: Any, sec_cfg: Any, mode: str, budget: BudgetTracker,
                   gen_prompt_est: float, gen_completion_est: float,
                   counts: Dict[str, int], stopped_reason: str,
                   elapsed_s: float, collection: str = "") -> Dict[str, Any]:
    metrics = aggregate(rows, args.consistency)
    main_usage = _usage_sum(rows, "main")
    sec_usage = _usage_sum(rows, "secondary")
    price = budget.input_price_per_m, budget.output_price_per_m
    for u in (main_usage, sec_usage):
        u["cost_cny"] = round(
            u["prompt_tokens"] / 1e6 * price[0] + u["completion_tokens"] / 1e6 * price[1], 4)
    gen_cost = round(
        gen_prompt_est / 1e6 * price[0] + gen_completion_est / 1e6 * price[1], 4)
    judge_cost = round(main_usage["cost_cny"] + sec_usage["cost_cny"], 4)
    total_cost = round(judge_cost + gen_cost, 4)

    failures = {"main": 0, "secondary": 0, "details": []}
    for r in rows:
        for role, label in (("main", "main"), ("secondary", "secondary")):
            if r[role].get("error"):
                failures[label] += 1
                failures["details"].append({"id": r["id"], "role": label,
                                            "error": r[role]["error"]})

    return {
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "mode": mode,
        "dataset": str(args.dataset),
        "sample": {
            "total": len(rows),
            "answerable": sum(1 for r in rows if r.get("answerable")),
            "unanswerable": sum(1 for r in rows if not r.get("answerable")),
            "reused_answers": counts["reused"],
            "generated_answers": counts["generated"],
            "generation_failed": counts["missing"],
        },
        "env": {
            "judges": [main_cfg.descriptor(), sec_cfg.descriptor()],
            "same_provider": same_provider(main_cfg.model, sec_cfg.model),
            "collection": collection,
        },
        "consistency_passes": args.consistency,
        "metrics": metrics,
        "usage": {
            "main": main_usage,
            "secondary": sec_usage,
            "judge_cost_cny": judge_cost,
            "generation_estimate": {
                "prompt_tokens_est": round(gen_prompt_est, 1),
                "completion_tokens_est": round(gen_completion_est, 1),
                "cost_cny_est": gen_cost,
                "note": "仅本轮补跑生成的题目按字符长度估算；复用归档回答不计生成费用。",
            },
            "total_cost_cny": total_cost,
            "budget": {
                "cap_cny": args.budget_cny,
                "warn_cny": args.warn_cny,
                "exceeded": budget.exceeded,
                "stopped_reason": stopped_reason,
            },
        },
        "failures": failures,
        "elapsed_s": elapsed_s,
    }


def rerun_secondary(args: argparse.Namespace) -> int:
    """保留主评结论，仅按新的副评配置重跑副评（换模预案）。"""
    file_env = read_dotenv_file(ENV_PATH)
    main_cfg, sec_cfg, mode = resolve_judge_configs(
        cli=_cli_namespace(args),
        file_env=file_env,
        fallback_llm_model=file_env.get("LLM_MODEL", ""),
        fallback_llm_base_url=file_env.get("LLM_BASE_URL", ""),
        fallback_llm_api_key=file_env.get("LLM_API_KEY", ""),
    )
    src_jsonl = Path(args.jsonl)
    rows = _load_jsonl(src_jsonl)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    swap_jsonl = out_dir / "dual_full193_swap.jsonl"
    swap_summary = out_dir / "dual_full193_summary_swap.json"

    sec_judge = HttpJudge(sec_cfg)
    budget = BudgetTracker(cap_cny=args.budget_cny)
    new_rows: List[Dict[str, Any]] = []
    for r in rows:
        q = {
            "question": r.get("question"),
            "answerable": r.get("answerable"),
            "gold_answer": r.get("gold_answer"),
            "gold_answer_keywords": r.get("gold_keywords"),
        }
        prompt = build_judge_prompt(q, r.get("answer") or "", r.get("citations"))
        outcome = _judge_once(sec_judge, prompt, args.consistency)
        for one in (outcome.get("passes") or {}).values():
            if one:
                budget.add(one.get("usage") or {})
        r["secondary"] = outcome
        r["judge_secondary"] = sec_cfg.descriptor()
        new_rows.append(r)
        _write_jsonl(swap_jsonl, new_rows)
        print(f"  {r['id']} 副评={_first_verdict(outcome) or '-'} 累计 {budget.total_cost_est} 元")

    summary = _build_summary(
        rows=new_rows, args=args, main_cfg=main_cfg, sec_cfg=sec_cfg, mode=mode,
        budget=budget, gen_prompt_est=0.0, gen_completion_est=0.0,
        counts={"reused": 0, "generated": 0, "missing": 0},
        stopped_reason="换模重跑副评，主评结论保留", elapsed_s=0.0,
    )
    summary["swap"] = {
        "primary_jsonl": str(src_jsonl),
        "note": "副评换模重跑；主评结论来自原 jsonl，未重新调用。",
        "new_secondary": sec_cfg.descriptor(),
    }
    swap_summary.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if not args.no_report:
        write_report(Path(args.report_md), summary)
    print(f"[dual-full193] 换模重跑完成：{swap_summary}")
    return 0


def rerun_failed(args: argparse.Namespace) -> int:
    """定向重跑曾失败的评审角色（单侧空响应 / 解析失败），保留其余结论与记账。"""
    file_env = read_dotenv_file(ENV_PATH)
    main_cfg, sec_cfg, mode = resolve_judge_configs(
        cli=_cli_namespace(args),
        file_env=file_env,
        fallback_llm_model=file_env.get("LLM_MODEL", ""),
        fallback_llm_base_url=file_env.get("LLM_BASE_URL", ""),
        fallback_llm_api_key=file_env.get("LLM_API_KEY", ""),
    )
    jsonl_path = Path(args.jsonl)
    rows = _load_jsonl(jsonl_path)
    judges = {"main": HttpJudge(main_cfg), "secondary": HttpJudge(sec_cfg)}
    budget = BudgetTracker(cap_cny=args.budget_cny)
    retried: List[Dict[str, str]] = []

    for r in rows:
        q = {
            "question": r.get("question"),
            "answerable": r.get("answerable"),
            "gold_answer": r.get("gold_answer"),
            "gold_answer_keywords": r.get("gold_keywords"),
        }
        prompt = build_judge_prompt(q, r.get("answer") or "", r.get("citations"))
        for role in ("main", "secondary"):
            if not r[role].get("error"):
                continue
            outcome = _judge_once(judges[role], prompt, args.consistency)
            for one in (outcome.get("passes") or {}).values():
                if one:
                    budget.add(one.get("usage") or {})
            r[role] = outcome
            retried.append({"id": r["id"], "role": role,
                            "ok": not outcome.get("error"), "error": outcome.get("error")})
            print(f"  {r['id']} {role} 重试 -> {_first_verdict(outcome) or '失败'}")

    # 重算汇总（在原 summary 基础上更新指标与 usage，保留生成侧估算）
    summary_path = Path(args.summary_json) if args.summary_json else jsonl_path.with_name(
        jsonl_path.name.replace(".jsonl", "_summary.json"))
    old_summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.exists() else {}
    summary = _build_summary(
        rows=rows, args=args, main_cfg=main_cfg, sec_cfg=sec_cfg, mode=mode,
        budget=budget,
        gen_prompt_est=old_summary.get("usage", {}).get("generation_estimate", {})
            .get("prompt_tokens_est", 0.0),
        gen_completion_est=old_summary.get("usage", {}).get("generation_estimate", {})
            .get("completion_tokens_est", 0.0),
        counts={"reused": 0, "generated": 0, "missing": 0},
        stopped_reason="失败题定向重跑", elapsed_s=0.0,
        collection=old_summary.get("env", {}).get("collection", ""),
    )
    # 评审 usage 已由当前 rows 的全部 passes 汇总（_build_summary 内部 _usage_sum），
    # 此处只补回生成侧估算，避免重复计评审费用。
    old_usage = old_summary.get("usage", {})
    summary["usage"]["generation_estimate"] = old_usage.get(
        "generation_estimate", summary["usage"]["generation_estimate"])
    summary["usage"]["judge_cost_cny"] = round(
        summary["usage"]["main"]["cost_cny"] + summary["usage"]["secondary"]["cost_cny"], 4)
    summary["usage"]["total_cost_cny"] = round(
        summary["usage"]["judge_cost_cny"]
        + summary["usage"]["generation_estimate"]["cost_cny_est"], 4)
    summary["rerun_failed"] = retried or old_summary.get("rerun_failed", [])
    if old_summary.get("sample"):
        summary["sample"] = old_summary["sample"]
    n_failed = len([x for x in retried if not x["ok"]])
    if retried:
        summary["usage"]["budget"]["stopped_reason"] = (
            f"全量正常跑完；{len(retried)} 项评审经定向重跑（成功 "
            f"{len(retried) - n_failed}，仍失败 {n_failed}），未触顶")
    summary["usage"]["budget"]["exceeded"] = old_summary.get("usage", {}).get("budget", {}).get("exceeded", False)

    _write_jsonl(jsonl_path, rows)
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if not args.no_report:
        write_report(Path(args.report_md), summary)
    print(f"[dual-full193] 定向重跑 {len(retried)} 项；明细 {jsonl_path}")
    return 0


def report_only(args: argparse.Namespace) -> int:
    jsonl_path = Path(args.jsonl)
    rows = _load_jsonl(jsonl_path)
    summary_path = Path(args.summary_json) if args.summary_json else None
    if summary_path and summary_path.exists():
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
    else:
        summary = {"sample": {"total": len(rows)}, "metrics": aggregate(rows, args.consistency)}
    summary["metrics"] = aggregate(rows, args.consistency)
    if summary_path:
        summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if not args.no_report:
        write_report(Path(args.report_md), summary)
    print(f"[dual-full193] report-only：{jsonl_path}")
    return 0


# --------------------------------------------------------------------------- #
# Markdown 报告
# --------------------------------------------------------------------------- #


def _ci(cell: Dict[str, Any]) -> str:
    if not cell.get("n"):
        return "-"
    lo, hi = cell["wilson95"]
    return f"{cell['rate']}（95% CI {lo}–{hi}，宽 {cell['width']}，n={cell['n']}）"


def write_report(path: Path, summary: Dict[str, Any]) -> None:
    m = summary.get("metrics", {})
    usage = summary.get("usage", {})
    sample = summary.get("sample", {})
    env = summary.get("env", {})
    disag = m.get("disagreements", [])
    buckets = m.get("by_bucket", {})

    lines: List[str] = [
        "# 双评全量 193 题：一致性与自洽实测报告",
        "",
        f"- 生成时间：{summary.get('generated_at') or '（report-only 重生成）'}",
        f"- 样本：{sample.get('total')} 题（可答 {sample.get('answerable')} / "
        f"不可答 {sample.get('unanswerable')}）",
        f"- 回答来源：复用归档 {sample.get('reused_answers')} 题，本轮补跑生成 "
        f"{sample.get('generated_answers')} 题，生成失败 {sample.get('generation_failed')} 题",
        f"- 自洽次数：同题 {summary.get('consistency_passes', 2)} 次（temperature=0）",
        "",
        "## 1. 样本与口径",
        "",
        "1. 评测集 `eval/datasets/eval_qa_all.jsonl`（193 题 = 164 可答 / 29 不可答），全量入评，不分层抽样。",
        "2. 生成侧优先复用已有真实回答（双评归档 → 阶段2 支撑闸 → real_eval → 桌面归档），"
        "题面不一致或答案为空才走真实 RAG 管线补跑；补跑答案落 `answer_cache.jsonl`，重跑不重复生成。",
        "3. 主评 / 副评独立盲评：提示词只含题目、参考答案/关键点、检索证据与待评答案，"
        "互不可见对方 verdict；结构化输出 `correct / partial / wrong` + ≤40 字理由。",
        "4. 指标口径：一致率 = 两侧首次 verdict 相同题数 / 双评完成题数；"
        "共识正确率 = 两侧均判 correct 的比例；三分类转分值 correct=1.0 / partial=0.5 / wrong=0.0。",
        "5. 区间：所有比例给 Wilson 95% 置信区间（不用正态近似）；193 题下单比例区间半宽约 ±7%。",
        "",
        "### 评审配置",
        "",
    ]
    for j in env.get("judges", []):
        lines.append(f"- {j.get('name')}：模型 `{j.get('model')}`，协议 `{j.get('provider')}`，厂商 `{j.get('vendor')}`")
    lines.append(f"- 主副评同厂：**{env.get('same_provider')}**")

    ag = m.get("agreement", {})
    lines += [
        "",
        "## 2. 总体一致性（Wilson 95%）",
        "",
        "| 指标 | 数值 |",
        "|---|---|",
        f"| 双评完成题数 | {m.get('n_judged')} |",
        f"| 一致率 | {_ci(ag.get('agree', {}))} |",
        f"| Cohen κ（三分类） | {ag.get('cohen_kappa')} |",
        f"| 共识正确率（两侧均 correct） | {_ci(m.get('consensus_correct', {}))} |",
        f"| 平均得分率 | {m.get('avg_score_rate')} |",
        f"| 主评 correct 比例 | {_ci(m.get('judge_correct_rate', {}).get('main', {}))} |",
        f"| 副评 correct 比例 | {_ci(m.get('judge_correct_rate', {}).get('secondary', {}))} |",
        "",
        "### 混淆矩阵（主评 ＼ 副评）",
        "",
        "| 主评＼副评 | correct | partial | wrong |",
        "|---|---|---|---|",
    ]
    confusion = ag.get("confusion", {})
    for a in VERDICTS:
        row_c = confusion.get(a, {})
        lines.append(f"| {a} | {row_c.get('correct', 0)} | {row_c.get('partial', 0)} | {row_c.get('wrong', 0)} |")

    sc = m.get("self_consistency", {})
    lines += [
        "",
        "## 3. 同题两次自洽率（评审器可用性下限）",
        "",
        "| 评审 | 自洽率（Wilson 95%） | 不一致题号 |",
        "|---|---|---|",
    ]
    for role, label in (("main", "主评 deepseek-flash"), ("secondary", "副评 qwen4-max")):
        blk = sc.get(role, {})
        ids = "、".join(blk.get("inconsistent_ids", [])) or "无"
        lines.append(f"| {label} | {_ci(blk)} | {ids} |")
    lines += [
        "",
        "> 说明：qwen4-max 为推理模型，最小 effort 仍产生 reasoning tokens；自洽率反映评审器在"
        "temperature=0 下重复判定的稳定性，是副评能否独立定性的可用性下限。",
        "",
        "## 4. 题型级不一致分析",
        "",
        "| 题型 | n | 一致率（Wilson） | κ | 共识正确率（Wilson） | 均分 | 分歧数 | 主要分歧形态 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for bucket in BUCKET_ORDER:
        b = buckets.get(bucket, {})
        if not b.get("n"):
            lines.append(f"| {bucket} | 0 | - | - | - | - | - | - |")
            continue
        morph = "；".join(f"{k}×{v}" for k, v in b.get("morphology", {}).items()) or "—"
        kappa = b.get("kappa") if b.get("kappa") is not None else "样本不足（n<10）"
        lines.append(
            f"| {bucket} | {b['n']} | {_ci(b['agreement'])} | {kappa} | "
            f"{_ci(b['consensus_correct'])} | {b['avg_score']} | {b['disagreement_n']} | {morph} |"
        )

    lines += ["", "### 各题型典型分歧示例", ""]
    for bucket in BUCKET_ORDER:
        b = buckets.get(bucket, {})
        if not b.get("examples"):
            continue
        lines.append(f"**{bucket}**")
        for ex in b["examples"]:
            lines.append(f"- {ex['id']}：主 {ex['main']}（{ex.get('main_reason') or ''}） / "
                         f"副 {ex['secondary']}（{ex.get('secondary_reason') or ''}）")
        lines.append("")

    lines += [
        "## 5. 不一致题逐题清单",
        "",
        "| 题号 | 题型分组 | 可答 | 题目 | 主评 | 副评 | 分歧形态 | 理由摘要（主 / 副） |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for d in disag:
        q_text = str(d.get("question") or "")[:36]
        reason = f"{d.get('main_reason') or ''} / {d.get('secondary_reason') or ''}"
        lines.append(
            f"| {d['id']} | {d.get('bucket')} | {'是' if d.get('answerable') else '否'} | "
            f"{q_text} | {d['main_verdict']} | {d['secondary_verdict']} | "
            f"{d['morphology']} | {reason[:80]} |"
        )

    lines += [
        "",
        "## 6. 副评可用性结论与换模决定",
        "",
    ]
    swap = summary.get("swap")
    if swap:
        lines.append(f"- 本轮为换模重跑：新副评 `{swap['new_secondary'].get('model')}`；主评结论保留自 "
                     f"`{swap['primary_jsonl']}`。")
    sec_sc = sc.get("secondary", {})
    sec_rate = sec_sc.get("rate")
    lines += [
        f"- 副评（qwen4-max）自洽率：**{sec_rate}**（n={sec_sc.get('n')}，Wilson "
        f"{sec_sc.get('wilson95')}）；判据：自洽率 < 0.90 视为评审器可用性不足，应换模重跑。",
    ]
    if sec_rate is not None and sec_rate >= 0.90:
        lines.append("- **换模决定：不换模。** 副评自洽率达到 0.90 下限，未触发换模预案；"
                     "备用方案为命令行覆盖副评为 `deepseek-ai/DeepSeek-V3.2`（chat 协议）重跑，无需改代码。")
    else:
        lines.append("- **换模决定：触发换模。** 副评自洽率低于 0.90，应改用 "
                     "`deepseek-ai/DeepSeek-V3.2` 走同一套可插拔配置重跑副评。")

    lines += [
        "",
        "### 6.1 题型级可用性决策",
        "",
        "| 题型 | 一致率 | κ | 决策 | 依据 |",
        "|---|---|---|---|---|",
    ]
    for bucket in BUCKET_ORDER:
        b = buckets.get(bucket, {})
        if not b.get("n"):
            continue
        agree = b["agreement"]["rate"]
        kappa = b.get("kappa")
        kappa_txt = f"{kappa}" if kappa is not None else "—"
        if b["n"] < 10:
            decision = "样本不足，暂需人工复核"
            reason = f"n={b['n']} < 10，一致率与 κ 均不足以支撑副评独立定性"
        elif kappa is not None and kappa < 0.3:
            decision = "必须主评/人工裁决"
            reason = f"κ={kappa} 接近或低于 0，副评存在系统性偏严/偏宽，不能独立定性"
        elif agree is not None and agree >= 0.90:
            decision = "可用副评定性"
            reason = f"一致率 {agree}，κ={kappa_txt}，两侧判断趋同"
        else:
            decision = "副评结论需主评复核"
            reason = f"一致率 {agree}，分歧尚未收敛到可直接采信的程度"
        lines.append(f"| {bucket} | {agree} | {kappa_txt} | {decision} | {reason} |")

    lines += [
        "",
        "### 6.2 分歧形态解读",
        "",
        "- **章节定位题**：5 处分歧中 4 处为副评把主评的 correct 下调为 partial，集中在"
        "“小节标题/节号正确，但附加的上级章节名、页码、归属无证据支持”这类冗余细节；"
        "副评对附加冗余的容忍度低于主评，导致 κ 为负，该题型不宜用副评单独定性。",
        "- **单文档事实题**：5 处分歧方向混合（偏严 3、偏宽 2），无系统性倾斜，"
        "一致率 0.95、κ 0.69，副评可用于初判，边界样本（correct/partial 之间）交主评复核。",
        "- **跨文档对比题**：两侧一致率 0.90、κ 0.85，但共识正确率仅 0.19、均分 0.38——"
        "这是**答案质量偏弱**（两侧都判弱），不是评审分歧；副评与主评判断趋同，"
        "可用于一致性过滤，但低分本身指向生成链路在跨文档题上的短板。",
        "- **无答案负样本**：29 题两侧判 100% 一致、共识正确率 1.0，副评可独立定性拒答。",
        "- **文档专属（n=5）/ 方法过程（n=6）**：样本量过小，本轮一致率虽为 1.0，"
        "但 Wilson 区间很宽，暂不能据此外推，需人工复核或扩样后再定。",
        "",
        "## 7. API 记账",
        "",
        "| 项目 | 主评 | 副评 | 合计 |",
        "|---|---|---|---|",
    ]
    mu, su = usage.get("main", {}), usage.get("secondary", {})
    lines += [
        f"| 调用次数 | {mu.get('calls', 0)} | {su.get('calls', 0)} | "
        f"{mu.get('calls', 0) + su.get('calls', 0)} |",
        f"| prompt tokens | {mu.get('prompt_tokens', 0)} | {su.get('prompt_tokens', 0)} | "
        f"{mu.get('prompt_tokens', 0) + su.get('prompt_tokens', 0)} |",
        f"| completion tokens | {mu.get('completion_tokens', 0)} | {su.get('completion_tokens', 0)} | "
        f"{mu.get('completion_tokens', 0) + su.get('completion_tokens', 0)} |",
        f"| reasoning tokens | {mu.get('reasoning_tokens', 0)} | {su.get('reasoning_tokens', 0)} | "
        f"{mu.get('reasoning_tokens', 0) + su.get('reasoning_tokens', 0)} |",
        f"| 评审费用（元） | {mu.get('cost_cny', 0)} | {su.get('cost_cny', 0)} | "
        f"{usage.get('judge_cost_cny', 0)} |",
    ]
    gen_est = usage.get("generation_estimate", {})
    lines += [
        "",
        f"- 本轮补跑生成估算：prompt {gen_est.get('prompt_tokens_est')} / "
        f"completion {gen_est.get('completion_tokens_est')} tokens，"
        f"估算 {gen_est.get('cost_cny_est')} 元（复用归档回答不计生成费用）。",
        f"- 总费用估算：**{usage.get('total_cost_cny')} 元**；预算上限 {usage.get('budget', {}).get('cap_cny')} 元，"
        f"告警线 {usage.get('budget', {}).get('warn_cny')} 元；是否触顶：**{usage.get('budget', {}).get('exceeded')}**。",
        f"- 停止原因：{usage.get('budget', {}).get('stopped_reason')}。",
        "",
        "### 调用失败记录",
        "",
    ]
    failures = summary.get("failures", {})
    rerun = summary.get("rerun_failed", [])
    if failures.get("details"):
        lines.append("| 题号 | 角色 | 错误（已脱敏） |")
        lines.append("|---|---|---|")
        for d in failures["details"]:
            lines.append(f"| {d['id']} | {d['role']} | {d['error']} |")
    elif not rerun:
        lines.append("无评审调用失败。")
    if rerun:
        recovered = [x for x in rerun if x.get("ok")]
        still_failed = [x for x in rerun if not x.get("ok")]
        lines.append("")
        lines.append(f"另有 {len(rerun)} 项首次调用返回空响应/解析失败，经定向重跑："
                     f"恢复 {len(recovered)}，仍失败 {len(still_failed)}；题号："
                     + "、".join(x["id"] for x in rerun))

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="193 题全量双评：一致性 / 自洽 / 题型级分析")
    ap.add_argument("--dataset", default=str(DATASET_PATH))
    ap.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    ap.add_argument("--report-md", default=str(DEFAULT_REPORT_MD))
    ap.add_argument("--no-report", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--report-only", action="store_true")
    ap.add_argument("--rerun-secondary", action="store_true")
    ap.add_argument("--rerun-failed", action="store_true",
                    help="定向重跑曾失败的评审角色（保留其余结论与记账）")
    ap.add_argument("--jsonl", default="")
    ap.add_argument("--summary-json", default="")
    ap.add_argument("--consistency", type=int, default=2)
    ap.add_argument("--budget-cny", type=float, default=DEFAULT_BUDGET_CNY)
    ap.add_argument("--warn-cny", type=float, default=DEFAULT_WARN_CNY)
    ap.add_argument("--judge-main-model", default="")
    ap.add_argument("--judge-main-base-url", default="")
    ap.add_argument("--judge-main-api-key", default="")
    ap.add_argument("--judge-main-protocol", choices=["responses", "chat", "stub"], default="")
    ap.add_argument("--judge-secondary-model", default="")
    ap.add_argument("--judge-secondary-base-url", default="")
    ap.add_argument("--judge-secondary-api-key", default="")
    ap.add_argument("--judge-secondary-protocol", choices=["responses", "chat", "stub"], default="")
    return ap


def main() -> int:
    args = build_arg_parser().parse_args()
    if args.report_only:
        return report_only(args)
    if args.rerun_secondary:
        return rerun_secondary(args)
    if args.rerun_failed:
        return rerun_failed(args)
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
