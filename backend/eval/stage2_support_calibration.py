# -*- coding: utf-8 -*-
"""阶段2（答案级支撑闸）标定：真实 RAG 管线生成 + 支撑率阈值扫描 + 多信号消融。

产物（``eval/results/stage2/``）：
- ``answer_rows.jsonl``：逐题真实生成结果（答案 / 校验指标 / 拒答判定 / 检索信号）
- ``sweep.json``：支撑率阈值扫描表（含/不含扫描件两套口径）
- ``ablation.json``：S1 / S1+S2 / S1+S3 / S1+S4 / 全组合 消融表（两套口径）
- ``report.md``：Markdown 摘要

口径说明：
- 可答 / 不可答标签直接取自评测集 ``answerable``，不改标签；
- S1 = rerank top1 最高分；S2 = top1-top2 间隔；S3 = top1 向量分；S4 = 逐句支撑率；
- 拒答判定为"任一信号触发即拒答"（OR），与既有消融口径一致；
- 检索侧信号（S1/S2/S3）复用已跑完的 retrieval-only 探针产物，不重复调用检索探针。

用法（backend/ 目录）::

    python -m eval.stage2_support_calibration            # 跑真实 LLM 生成并标定
    python -m eval.stage2_support_calibration --use-cache   # 复用已落盘答案，只重算扫描
"""
from __future__ import annotations

import argparse
import json
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from eval.gold import load_dataset
from eval.metrics import looks_refusal

ROOT = Path(__file__).resolve().parents[1]
DATASET_DIR = ROOT / "eval" / "datasets"
RESULTS_DIR = ROOT / "eval" / "results" / "stage2"

# 分支映射（主控实测维护的 31 篇 branch 统计）
BRANCH_STATS = Path(
    r"C:\Users\21372\Desktop\珲\二次选型\实测\branch_stats_31docs.json"
)

# 两套题集：(数据集, gold, retrieval-only 探针产物, 口径标签)
SOURCES = [
    {
        "key": "base",
        "dataset": DATASET_DIR / "eval_qa.jsonl",
        "gold": DATASET_DIR / "gold_chunks_remapped.jsonl",
        "retrieval": RESULTS_DIR.parent / "calib_base" / "per_question.jsonl",
        "scanned": False,
    },
    {
        "key": "scanned",
        "dataset": DATASET_DIR / "eval_qa_scanned.jsonl",
        "gold": DATASET_DIR / "gold_chunks_scanned.jsonl",
        "retrieval": RESULTS_DIR.parent / "calib_scanned" / "per_question.jsonl",
        "scanned": True,
    },
]

# 支撑率扫描网格（S4 阈值）
S4_GRID = (0.0, 0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.5, 0.6, 0.7, 0.8)
# 既有检索信号参考阈值（取自 refusal_branch_calibration.json，保持口径可比）
S1_GATE = 0.15
S2_GAP_REF = 0.4579
S3_VECTOR_REF = 0.5291


def _load_jsonl(path: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if not path.exists():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def load_branch_map() -> Dict[str, str]:
    if not BRANCH_STATS.exists():
        return {}
    data = json.loads(BRANCH_STATS.read_text(encoding="utf-8"))
    return {str(d["doc_id"]): str(d["branch"]) for d in data.get("documents", [])}


def _branch_of(doc_id: str, branch_map: Dict[str, str]) -> str:
    return branch_map.get(doc_id, "unknown")


def collect_retrieval_features() -> Dict[str, Dict[str, Any]]:
    """从 retrieval-only 探针产物取 S1/S2/S3 与 top1 文档分支"""
    feats: Dict[str, Dict[str, Any]] = {}
    for src in SOURCES:
        for row in _load_jsonl(src["retrieval"]):
            ranked = row.get("ranked") or []
            top1 = ranked[0] if ranked else {}
            top2 = ranked[1] if len(ranked) > 1 else {}
            feats[str(row["id"])] = {
                "s1": float(top1.get("score") or 0.0),
                "s2": float(top1.get("score") or 0.0) - float(top2.get("score") or 0.0),
                "s3": float(top1.get("vector_score") or 0.0),
                "top1_doc": str(top1.get("doc_id") or ""),
            }
    return feats


def generate_answers(use_cache: bool, limit: int) -> List[Dict[str, Any]]:
    """走真实 RAG 管线生成答案；优先复用缓存答案行"""
    cached: Dict[str, Dict[str, Any]] = {}
    cache_path = RESULTS_DIR / "answer_rows.jsonl"
    if use_cache and cache_path.exists():
        for row in _load_jsonl(cache_path):
            cached[str(row["id"])] = row
        print(f"[cache] 复用 {len(cached)} 条已生成答案")

    branch_map = load_branch_map()
    retrieval_feats = collect_retrieval_features()

    from eval.runner import AnswerRunner

    runner = AnswerRunner()
    # 基线配置：统一门槛 0.30（与线上一致）
    from eval.retrieval import RetrievalConfig

    runner.apply(
        RetrievalConfig(
            name="stage2-base", collection="thesis_v2_bge_m3", top_k=20,
            rerank_top_k=6, gate=0.30, rerank_mode="semantic",
        )
    )

    rows: List[Dict[str, Any]] = []
    planned: List[Dict[str, Any]] = []
    for src in SOURCES:
        for q in load_dataset(src["dataset"]):
            planned.append({**q, "source": src["key"], "scanned": src["scanned"]})
    if limit:
        planned = planned[:limit]

    for i, q in enumerate(planned, start=1):
        qid = str(q["id"])
        if qid in cached:
            rows.append(cached[qid])
            continue
        ans = runner.answer(str(q.get("question") or ""), "thesis_v2_bge_m3")
        verification = ans.get("verification") or {}
        feat = retrieval_feats.get(qid, {})
        top1_doc = feat.get("top1_doc") or (q.get("gold_doc_ids") or [""])[0]
        verdict = str(ans.get("refused_by") or "")
        if verdict not in ("gate", "answer", "support", "none"):
            verdict = "gate" if ans.get("no_context") else (
                "answer" if looks_refusal(ans.get("answer") or "") else "none"
            )
        row = {
            "id": qid,
            "source": q["source"],
            "scanned": q["scanned"],
            "type": q.get("type"),
            "answerable": bool(q.get("answerable", True)),
            "question": q.get("question"),
            "refused_by": verdict,
            "no_context": bool(ans.get("no_context")),
            "citation_count": len(ans.get("citations") or []),
            "latency_ms": ans.get("latency_ms"),
            "answer": (ans.get("answer") or "").replace("\n", " ")[:600],
            "branch": _branch_of(top1_doc, branch_map),
            # 检索侧信号
            "s1": feat.get("s1"),
            "s2": feat.get("s2"),
            "s3": feat.get("s3"),
            # 生成后校验指标（S4 来自这里）
            "support_score": verification.get("support_score"),
            "s4": verification.get("supported_claim_ratio"),
            "unsupported_claims": verification.get("unsupported_claims") or [],
            "unsupported_sentences": verification.get("unsupported_sentences") or [],
            "verification_notes": verification.get("notes") or [],
            "citations": ans.get("citations") or [],
        }
        rows.append(row)
        print(f"  [{i}/{len(planned)}] {qid} {verdict} s4={row['s4']} "
              f"unsupported={len(row['unsupported_claims'])}")

    # LLM 记账（真实 usage 分片；缺失时为 0，费用在报告里按字符估算兜底）
    usage = getattr(getattr(runner, "engine", None), "_chain", None)
    usage = getattr(usage, "usage", None) if usage else None
    return rows, usage  # type: ignore[return-value]


def _metrics(refused: List[bool], answerable: List[bool]) -> Dict[str, Any]:
    """拒答二分类指标：拒答为正例"""
    tp = fp = fn = tn = 0
    for r, a in zip(refused, answerable):
        if r and a:
            fp += 1
        elif r and not a:
            tp += 1
        elif not r and a:
            tn += 1
        else:
            fn += 1
    n_u = tp + fn
    n_a = fp + tn
    refusal_rate = tp / n_u if n_u else 0.0
    false_refusal = fp / n_a if n_a else 0.0
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / n_u if n_u else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    return {
        "n_answerable": n_a,
        "n_unanswerable": n_u,
        "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "refusal_rate": round(refusal_rate, 4),
        "false_refusal_rate": round(false_refusal, 4),
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
    }


def _rule_refused(row: Dict[str, Any], rule: str, s4_gate: float) -> bool:
    """各消融信号规则（OR 组合的单信号判定）"""
    s1 = row.get("s1")
    s2 = row.get("s2")
    s3 = row.get("s3")
    s4 = row.get("s4")
    if rule == "S1":
        return s1 is not None and s1 < S1_GATE
    if rule == "S2":
        return s2 is not None and s2 < S2_GAP_REF
    if rule == "S3":
        return s3 is not None and s3 < S3_VECTOR_REF
    if rule == "S4":
        return s4 is not None and s4 < s4_gate
    raise ValueError(rule)


def evaluate(rows: List[Dict[str, Any]], s4_gate: float) -> Dict[str, Any]:
    """两套口径 × 各规则组合的指标"""
    calibers = {
        "含扫描件": rows,
        "不含扫描件": [r for r in rows if not r["scanned"]],
    }
    rules = ["S1", "S1+S2", "S1+S3", "S1+S4", "全组合"]
    out: Dict[str, Any] = {}
    for caliber_name, subset in calibers.items():
        out[caliber_name] = {}
        for rule in rules:
            refused: List[bool] = []
            answerable: List[bool] = []
            for row in subset:
                signals = rule.replace("全组合", "S1+S2+S3+S4").split("+")
                hit = any(_rule_refused(row, sig, s4_gate) for sig in signals)
                # 线上基线：模型文本拒答（answer 闸）始终计入拒答
                hit = hit or row["refused_by"] in ("gate", "answer", "support")
                refused.append(hit)
                answerable.append(row["answerable"])
            out[caliber_name][rule] = _metrics(refused, answerable)
    return out


def sweep_s4(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """扫 S4 阈值：基线拒答 OR S4 触发；两套口径"""
    calibers = {
        "含扫描件": rows,
        "不含扫描件": [r for r in rows if not r["scanned"]],
    }
    table: Dict[str, Any] = {}
    for caliber_name, subset in calibers.items():
        points: List[Dict[str, Any]] = []
        for gate in S4_GRID:
            refused = [
                (r["refused_by"] in ("gate", "answer", "support"))
                or (r.get("s4") is not None and r["s4"] < gate)
                for r in subset
            ]
            answerable = [r["answerable"] for r in subset]
            points.append({"s4_gate": gate, **_metrics(refused, answerable)})
        table[caliber_name] = points
    return table


def pick_best(sweep: Dict[str, Any], max_false: float = 0.03) -> Dict[str, Any]:
    """在可答误拒 ≤ max_false 前提下，取不可答拒绝率最高的点"""
    best: Dict[str, Any] = {}
    for caliber, points in sweep.items():
        viable = [p for p in points if p["false_refusal_rate"] <= max_false]
        pool = viable or points
        pool.sort(key=lambda p: (-p["refusal_rate"], p["false_refusal_rate"], -p["f1"]))
        best[caliber] = pool[0]
    return best


def main() -> int:
    ap = argparse.ArgumentParser(description="阶段2 支撑闸标定")
    ap.add_argument("--use-cache", action="store_true", help="复用已落盘答案，不重调 LLM")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    rows, usage = generate_answers(args.use_cache, args.limit)

    # 落盘逐题明细
    with (RESULTS_DIR / "answer_rows.jsonl").open("w", encoding="utf-8") as fp:
        for row in rows:
            fp.write(json.dumps(row, ensure_ascii=False) + "\n")

    sweep = sweep_s4(rows)
    best = pick_best(sweep)
    best_gate = next(iter(best.values()))["s4_gate"] if best else 0.35
    ablation = evaluate(rows, best_gate)

    # 不可答未拒答样本（失败样本）
    failures = [
        {
            "id": r["id"], "source": r["source"], "branch": r["branch"],
            "question": r["question"], "s1": r["s1"], "s4": r["s4"],
            "refused_by": r["refused_by"],
            "unsupported_claims": r["unsupported_claims"],
            "answer": r["answer"][:200],
        }
        for r in rows
        if not r["answerable"] and r["refused_by"] == "none"
    ]

    result = {
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "n_rows": len(rows),
        "n_answerable": sum(r["answerable"] for r in rows),
        "n_unanswerable": sum(not r["answerable"] for r in rows),
        "by_source": dict(Counter(r["source"] for r in rows)),
        "llm_usage": usage or {"calls": 0, "input_tokens": 0, "output_tokens": 0},
        "sweep": sweep,
        "best": best,
        "ablation": ablation,
        "failures": failures,
    }
    (RESULTS_DIR / "sweep.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    _write_report(result, RESULTS_DIR / "report.md")
    print(f"[OK] 产物目录：{RESULTS_DIR}")
    print(f"[best] {json.dumps(best, ensure_ascii=False)}")
    print(f"[failures] {len(failures)} 道不可答未拒答")
    return 0


def _write_report(result: Dict[str, Any], path: Path) -> None:
    lines: List[str] = [
        "# 阶段2 支撑闸标定（真实生成）",
        "",
        f"- 生成时间：{result['generated_at']}",
        f"- 题数：{result['n_rows']}（可答 {result['n_answerable']} / 不可答 {result['n_unanswerable']}）",
        f"- LLM usage：{json.dumps(result['llm_usage'], ensure_ascii=False)}",
        "",
        "## S4 阈值扫描（基线拒答 OR 支撑闸触发）",
        "",
    ]
    for caliber, points in result["sweep"].items():
        lines += [f"### {caliber}", "",
                  "| S4 阈值 | 不可答拒绝率 | 可答误拒率 | 精确率 | 召回 | F1 | TP/FP/FN/TN |",
                  "|---|---|---|---|---|---|---|"]
        for p in points:
            lines.append(
                f"| {p['s4_gate']} | {p['refusal_rate']} | {p['false_refusal_rate']} | "
                f"{p['precision']} | {p['recall']} | {p['f1']} | "
                f"{p['tp']}/{p['fp']}/{p['fn']}/{p['tn']} |"
            )
        lines.append("")
    lines += ["## 多信号消融", ""]
    for caliber, rules in result["ablation"].items():
        lines += [f"### {caliber}", "",
                  "| 规则 | 不可答拒绝率 | 可答误拒率 | 精确率 | 召回 | F1 |",
                  "|---|---|---|---|---|---|"]
        for rule, m in rules.items():
            lines.append(
                f"| {rule} | {m['refusal_rate']} | {m['false_refusal_rate']} | "
                f"{m['precision']} | {m['recall']} | {m['f1']} |"
            )
        lines.append("")
    lines += ["## 未拒答不可答样本", ""]
    for f in result["failures"]:
        lines.append(
            f"- {f['id']} [{f['source']}/{f['branch']}] s1={f['s1']} s4={f['s4']} "
            f"unsupported={f['unsupported_claims']}｜{f['question']}"
        )
    path.write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
