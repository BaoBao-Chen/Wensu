# -*- coding: utf-8 -*-
"""真实语料评测主脚本（一条命令复跑）。

用法（在 backend/ 目录下）::

    python -m eval.run_real_eval                 # 检索 + 真实 LLM 答案
    python -m eval.run_real_eval --answer-mode retrieval   # 只跑检索指标（不调 LLM）

产物（默认 ``eval/results/real_eval/``）：
- ``eval_results.json``：数据集分布 / 检索指标（整体 + 按题型）/ 基线答案侧指标 / 阈值扫描表
- ``per_question.jsonl``：逐题检索排序、命中位次、答案与拒答判定（供复核）
- ``report.md``：该次评测的 Markdown 摘要

口径说明：
- 检索指标（Recall@k / Hit@k / MRR / nDCG@k）在**完整排序**上计算，不经过门槛、不截断；
- 门槛 ``evidence_min_score`` 与 ``rerank_top_k`` 只影响 ``kept``（送进 prompt 的证据）、
  拒答与引用数，因此扫描表中的 Recall 列与门槛/截断无关，另给 ``gold_in_kept`` 衡量
  "gold 证据真正过门槛并进入 prompt" 的比例。
- 答案侧模型文本拒答（answer 闸）只在基线配置（gate=0.35, top_k=6）下真实调用 LLM 测定；
  扫描表里的拒答率为**证据门槛闸（gate）**口径：无证据进入 kept 即判门槛拒答。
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
from eval.metrics import (
    answer_side_metrics,
    citation_accuracy,
    dedup_keep_order,
    evaluate_ranking,
    is_keyword_correct,
    keyword_coverage,
    looks_refusal,
)
from eval.retrieval import RetrievalConfig, build_scorer

ROOT = Path(__file__).resolve().parents[1]
DATASET_DIR = ROOT / "eval" / "datasets"
DEFAULT_DATASET = DATASET_DIR / "eval_qa.jsonl"
DEFAULT_GOLD = DATASET_DIR / "gold_chunks.jsonl"

KS = (1, 3, 5, 6)
SWEEP_GATES = (0.25, 0.30, 0.35, 0.40, 0.45)
SWEEP_TOP_KS = (4, 6, 8)
BASELINE_GATE = 0.35
BASELINE_TOP_K = 6
TOP_CANDIDATES = 20

TYPE_CN = {
    "single_doc_factual": "单文档事实题",
    "chapter_locate": "章节定位题",
    "cross_doc_compare": "跨文档对比题",
    "unanswerable": "无答案拒答题",
}


def _load_gold(path: Path) -> Dict[str, Dict[str, Any]]:
    rows: Dict[str, Dict[str, Any]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            row = json.loads(line)
            rows[str(row["id"])] = row
    return rows


def _mean(values: Sequence[float]) -> float:
    vals = [float(v) for v in values]
    return round(sum(vals) / len(vals), 4) if vals else 0.0


def _aggregate(per_q: List[Dict[str, Any]], key: str) -> Dict[str, float]:
    """按 per-question 指标字典聚合某一层（section/chunk）"""
    if not per_q:
        return {}
    keys = [k for k in per_q[0][key].keys()]
    out: Dict[str, float] = {}
    for k in keys:
        out[k] = _mean([q[key].get(k, 0.0) for q in per_q])
    return out


def _env_info() -> Dict[str, Any]:
    try:
        from app.config import get_settings

        s = get_settings()
        return {
            "collection": s.default_collection,
            "embedding_model": s.embedding_model,
            "embedding_dimension": s.embedding_dimension,
            "llm_model": s.llm_model,
            "rerank_model": s.rerank_model if s.rerank_enabled else "disabled",
            "chunk_strategy": s.chunk_strategy,
            "retrieval_top_k": s.retrieval_top_k,
            "rerank_top_k": s.rerank_top_k,
            "evidence_min_score": s.evidence_min_score,
            "compare_vector_min_score": s.compare_vector_min_score,
        }
    except Exception as exc:  # pragma: no cover
        return {"env_error": str(exc)}


def main() -> int:
    ap = argparse.ArgumentParser(description="真实语料评测（检索 + 答案侧 + 阈值扫描）")
    ap.add_argument("--dataset", default=str(DEFAULT_DATASET))
    ap.add_argument("--gold", default=str(DEFAULT_GOLD))
    ap.add_argument("--out", default=str(ROOT / "eval" / "results" / "real_eval"))
    ap.add_argument("--answer-mode", choices=["full", "retrieval"], default="full")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 题（调试）")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    dataset = load_dataset(args.dataset)
    gold = _load_gold(Path(args.gold))
    if args.limit:
        dataset = dataset[: args.limit]

    missing = [q["id"] for q in dataset if q.get("answerable", True) and q["id"] not in gold]
    if missing:
        print(f"[FAIL] 缺 gold 映射：{missing}")
        return 1

    collection = _env_info().get("collection", "thesis_v2_bge_m3")
    print(f"[eval] 数据集 {len(dataset)} 题（可答 {sum(1 for q in dataset if q.get('answerable', True))}），collection={collection}")

    # ---------- 1. 检索打分（真实 embedding + 真实 rerank） ----------
    scorer = build_scorer("semantic")
    base_cfg = RetrievalConfig(
        name="baseline", collection=collection, top_k=TOP_CANDIDATES,
        rerank_top_k=BASELINE_TOP_K, gate=BASELINE_GATE, rerank_mode="semantic",
    )

    from app.core.cross_doc import grouped_search

    def _grouped_rank(question: str, doc_ids: List[str]) -> List[Dict[str, Any]]:
        """跨文档分组通道：按 gold 文档分组召回 + 组内重排（评估专用，entry 门槛置 0）"""
        grouped = grouped_search(
            vector_store=scorer.vector_store,
            embedder=scorer.embedder,
            reranker=scorer.reranker,
            query=question,
            collection=collection,
            doc_ids=doc_ids,
            per_doc_candidates=10,
            per_doc_k=3,
            entry_min_score=0.0,
            include_section_path=True,
        )
        return [
            {
                "chunk_id": h.chunk_id,
                "doc_id": h.doc_id,
                "section_id": h.section_id,
                "section_title": h.section_title,
                "section_path": h.section_path,
                "score": round(h.score, 4),
                "vector_score": round(h.vector_score, 4),
            }
            for h in grouped.hits
        ]

    per_q: List[Dict[str, Any]] = []
    t0 = time.perf_counter()
    for i, q in enumerate(dataset, start=1):
        qid = str(q["id"])
        g = gold.get(qid, {})
        is_xdoc = q.get("type") == "cross_doc_compare"
        outcome = scorer.rank(str(q.get("question") or ""), base_cfg)
        ranked_single = [c.to_dict() for c in outcome.ranked]
        ranked = ranked_single
        channel = "single"
        # 跨文档题同时走分组通道（dedicated channel），主口径用分组排序
        if is_xdoc and g.get("gold_doc_ids"):
            grouped = _grouped_rank(str(q.get("question") or ""), g["gold_doc_ids"])
            if grouped:
                ranked = grouped
                channel = "grouped"

        chunk_ids = [c["chunk_id"] for c in ranked]
        section_keys = dedup_keep_order(
            f"{c['doc_id']}::{c['section_id']}" for c in ranked if c["section_id"]
        )
        chunk_m = evaluate_ranking(chunk_ids, g.get("gold_chunk_ids") or [], KS) if g.get("gold_chunk_ids") else {}
        section_m = evaluate_ranking(section_keys, g.get("gold_section_keys") or [], KS) if g.get("gold_section_keys") else {}
        per_q.append({
            "id": qid,
            "type": q.get("type"),
            "type_cn": TYPE_CN.get(q.get("type"), q.get("type")),
            "answerable": bool(q.get("answerable", True)),
            "question": q.get("question"),
            "gold_chunk_ids": g.get("gold_chunk_ids") or [],
            "gold_section_keys": g.get("gold_section_keys") or [],
            "channel": channel,
            "chunk": chunk_m,
            "section": section_m,
            "ranked": ranked,
            "ranked_single": ranked_single,
            "kept": [c.to_dict() for c in outcome.kept],
            "max_score": round(outcome.max_score, 4),
            "rerank_model": outcome.rerank_model,
            "rerank_degraded": outcome.degraded,
        })
        if not args.quiet:
            print(f"  [{i}/{len(dataset)}] {qid} [{channel}] hit@6={chunk_m.get('hit@6')} kept={len(outcome.kept)}")
    retrieval_s = time.perf_counter() - t0

    answerable_q = [q for q in per_q if q["answerable"]]
    by_type: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for q in per_q:
        by_type[q["type"]].append(q)

    # 跨文档题：补算单文档通道（ranked_single）指标，与分组通道对照
    xdoc_single: List[Dict[str, Any]] = []
    for q in by_type.get("cross_doc_compare", []):
        if not q["answerable"]:
            continue
        ids = [c["chunk_id"] for c in q["ranked_single"]]
        secs = dedup_keep_order(
            f"{c['doc_id']}::{c['section_id']}" for c in q["ranked_single"] if c["section_id"]
        )
        xdoc_single.append({
            "chunk": evaluate_ranking(ids, q["gold_chunk_ids"], KS),
            "section": evaluate_ranking(secs, q["gold_section_keys"], KS),
        })

    retrieval = {
        "overall": {
            "section": _aggregate(answerable_q, "section"),
            "chunk": _aggregate(answerable_q, "chunk"),
            "n_answerable": len(answerable_q),
            "n_unanswerable": len(per_q) - len(answerable_q),
        },
        "by_type": {
            TYPE_CN.get(t, t): {
                "n": len(qs),
                "section": _aggregate([x for x in qs if x["answerable"]], "section"),
                "chunk": _aggregate([x for x in qs if x["answerable"]], "chunk"),
            }
            for t, qs in by_type.items()
        },
        "cross_doc_channel_compare": {
            "note": "跨文档题主口径为分组通道（grouped）；single 为单文档通道对照。",
            "grouped": {
                "section": _aggregate([q for q in by_type.get("cross_doc_compare", []) if q["answerable"]], "section"),
                "chunk": _aggregate([q for q in by_type.get("cross_doc_compare", []) if q["answerable"]], "chunk"),
            },
            "single": {
                "section": _aggregate(xdoc_single, "section"),
                "chunk": _aggregate(xdoc_single, "chunk"),
            },
        },
    }

    # ---------- 2. 基线答案侧（真实 LLM，仅 full 模式） ----------
    baseline_side: Dict[str, Any] = {}
    answer_rows: List[Dict[str, Any]] = []
    if args.answer_mode == "full":
        from eval.runner import AnswerRunner

        runner = AnswerRunner()
        runner.apply(base_cfg)
        print("[eval] 调用真实 LLM 生成基线答案 ...")
        for i, q in enumerate(dataset, start=1):
            qid = str(q["id"])
            g = gold.get(qid, {})
            ans = runner.answer(str(q.get("question") or ""), collection)
            kw = q.get("gold_answer_keywords") or []
            coverage = keyword_coverage(ans.get("answer") or "", kw)
            cite = citation_accuracy(
                ans.get("citations") or [], g.get("gold_doc_ids") or [], g.get("gold_sections") or []
            )
            verdict = str(ans.get("refused_by") or "")
            if verdict not in ("gate", "answer", "none"):
                verdict = "gate" if ans.get("no_context") else (
                    "answer" if looks_refusal(ans.get("answer") or "") else "none"
                )
            row = {
                "id": qid,
                "type": q.get("type"),
                "answerable": bool(q.get("answerable", True)),
                "refused_by": verdict,
                "no_context": bool(ans.get("no_context")),
                "keyword_coverage": round(coverage, 4),
                "keyword_correct": is_keyword_correct(ans.get("answer") or "", kw),
                "cite_doc_ok": cite["doc_ok"],
                "cite_section_ok": cite["section_ok"],
                "citation_count": len(ans.get("citations") or []),
                "latency_ms": ans.get("latency_ms"),
                "answer": (ans.get("answer") or "").replace("\n", " ")[:500],
                "citations": ans.get("citations") or [],
            }
            answer_rows.append(row)
            if not args.quiet:
                print(f"  答案 [{i}/{len(dataset)}] {qid} refused={verdict} cov={coverage:.2f}")
        baseline_side = answer_side_metrics(answer_rows)
        baseline_side["avg_kept_after_gate"] = round(
            sum(r["citation_count"] for r in answer_rows) / len(answer_rows), 2
        )
        # 把答案侧判定回填到 per_q
        ans_by_id = {r["id"]: r for r in answer_rows}
        for q in per_q:
            q["answer"] = ans_by_id.get(q["id"])

    # ---------- 3. 阈值扫描（门槛 × 截断条数，基于缓存排序） ----------
    def _kept_ids(ranked: List[Dict[str, Any]], gate: float, k: int) -> List[str]:
        kept = [c for c in ranked if c["score"] >= gate]
        return [c["chunk_id"] for c in kept[:k]]

    sweep_rows: List[Dict[str, Any]] = []
    for gate in SWEEP_GATES:
        for k in SWEEP_TOP_KS:
            n_a = n_u = 0
            gold_in_kept = 0
            kept_counts: List[float] = []
            gate_refused_u = 0
            gate_false_refused_a = 0
            for q in per_q:
                kept_ids = _kept_ids(q["ranked"], gate, k)
                kept_counts.append(float(len(kept_ids)))
                gold_set = set(q["gold_chunk_ids"])
                hit = bool(gold_set & set(kept_ids))
                if q["answerable"]:
                    n_a += 1
                    if hit:
                        gold_in_kept += 1
                    if not kept_ids:
                        gate_false_refused_a += 1
                else:
                    n_u += 1
                    if not kept_ids:
                        gate_refused_u += 1
            sweep_rows.append({
                "gate": gate,
                "rerank_top_k": k,
                "n_answerable": n_a,
                "n_unanswerable": n_u,
                "gold_in_kept_rate": round(gold_in_kept / n_a, 4) if n_a else 0.0,
                "avg_kept_citations": round(sum(kept_counts) / len(kept_counts), 2) if kept_counts else 0.0,
                "unanswerable_gate_refusal_rate": round(gate_refused_u / n_u, 4) if n_u else 0.0,
                "answerable_gate_false_refusal_rate": round(gate_false_refused_a / n_a, 4) if n_a else 0.0,
            })

    # 推荐值：在"可答题 gold_in_kept 高、误拒低"前提下，取 kept 条数适中、门槛不低于 0.30 的最稳组合
    viable = [r for r in sweep_rows if r["gate"] >= 0.30]
    viable.sort(key=lambda r: (-r["gold_in_kept_rate"], r["answerable_gate_false_refusal_rate"], r["avg_kept_citations"]))
    recommendation = viable[0] if viable else sweep_rows[0]

    result = {
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "env": _env_info(),
        "dataset": {
            "total": len(dataset),
            "answerable": sum(1 for q in dataset if q.get("answerable", True)),
            "by_type": dict(Counter(q.get("type") for q in dataset)),
            "by_type_cn": {TYPE_CN.get(t, t): c for t, c in Counter(q.get("type") for q in dataset).items()},
        },
        "retrieval": retrieval,
        "baseline": {
            "config": {"gate": BASELINE_GATE, "rerank_top_k": BASELINE_TOP_K, "top_k": TOP_CANDIDATES},
            "answer_side": baseline_side,
        },
        "sweep": {
            "gates": list(SWEEP_GATES),
            "rerank_top_ks": list(SWEEP_TOP_KS),
            "rows": sweep_rows,
            "note": "拒答率为证据门槛闸口径；模型文本拒答（answer 闸）见 baseline.answer_side。",
        },
        "recommendation": {
            "evidence_min_score": recommendation["gate"],
            "rerank_top_k": recommendation["rerank_top_k"],
            "rationale": "在 gate≥0.30 的可行组合中优先最大化可答题 gold_in_kept_rate，其次最小化门槛误拒率，并控制平均引用条数。",
            "metrics": recommendation,
        },
        "elapsed_s": round(time.perf_counter() - t0, 1),
    }

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "eval_results.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    with open(out_dir / "per_question.jsonl", "w", encoding="utf-8") as fp:
        for q in per_q:
            fp.write(json.dumps(q, ensure_ascii=False) + "\n")
    if answer_rows:
        with open(out_dir / "answer_rows.jsonl", "w", encoding="utf-8") as fp:
            for r in answer_rows:
                fp.write(json.dumps(r, ensure_ascii=False) + "\n")

    _write_report(result, out_dir / "report.md")
    print(f"\n[eval] 完成，耗时 {result['elapsed_s']}s；产物目录：{out_dir}")
    print(f"[eval] 基线章节 hit@6={retrieval['overall']['section'].get('hit@6')} "
          f"MRR={retrieval['overall']['section'].get('mrr')} "
          f"推荐 gate={recommendation['gate']} top_k={recommendation['rerank_top_k']}")
    return 0


def _write_report(result: Dict[str, Any], path: Path) -> None:
    r = result["retrieval"]["overall"]
    side = result["baseline"].get("answer_side") or {}
    lines = [
        "# 真实语料评测报告",
        "",
        f"- 生成时间：{result['generated_at']}",
        f"- 数据集：{result['dataset']['total']} 题（可答 {result['dataset']['answerable']}）",
        f"- 环境：`{json.dumps(result['env'], ensure_ascii=False)}`",
        "",
        "## 检索指标（整体，可答题）",
        "",
        "| 口径 | Hit@1 | Recall@1 | nDCG@1 | Hit@3 | Recall@3 | nDCG@3 | Hit@6 | Recall@6 | nDCG@6 | MRR |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for level, block in (("章节级", r["section"]), ("chunk 级", r["chunk"])):
        lines.append(
            f"| {level} | {block.get('hit@1')} | {block.get('recall@1')} | {block.get('ndcg@1')} | "
            f"{block.get('hit@3')} | {block.get('recall@3')} | {block.get('ndcg@3')} | "
            f"{block.get('hit@6')} | {block.get('recall@6')} | {block.get('ndcg@6')} | {block.get('mrr')} |"
        )
    lines += ["", "## 基线答案侧指标", ""]
    if side:
        lines += [
            "| 指标 | 值 |", "|---|---|",
            f"| 答案准确率（关键词） | {side.get('answer_accuracy')} |",
            f"| 引用准确率（文档） | {side.get('citation_doc_accuracy')} |",
            f"| 引用准确率（章节） | {side.get('citation_section_accuracy')} |",
            f"| 门槛拒答率（不可答） | {side.get('gate_refusal_rate')} |",
            f"| 模型拒答率（不可答） | {side.get('answer_refusal_rate')} |",
            f"| 不可答拒答准确率 | {side.get('unanswerable_refusal_accuracy')} |",
            f"| 误拒率（可答） | {side.get('false_refusal_rate')} |",
            f"| 平均时延(ms) | {side.get('latency_avg_ms')} |",
        ]
    else:
        lines.append("（retrieval 模式未调用 LLM，答案侧指标缺失）")
    lines += ["", "## 阈值扫描", "",
              "| gate | top_k | gold 进入 prompt 比例 | 平均引用条数 | 不可答门槛拒答率 | 可答门槛误拒率 |",
              "|---|---|---|---|---|---|"]
    for row in result["sweep"]["rows"]:
        lines.append(
            f"| {row['gate']} | {row['rerank_top_k']} | {row['gold_in_kept_rate']} | "
            f"{row['avg_kept_citations']} | {row['unanswerable_gate_refusal_rate']} | "
            f"{row['answerable_gate_false_refusal_rate']} |"
        )
    rec = result["recommendation"]
    lines += ["", f"## 推荐配置", "",
              f"- evidence_min_score = {rec['evidence_min_score']}",
              f"- rerank_top_k = {rec['rerank_top_k']}",
              f"- 理由：{rec['rationale']}"]
    path.write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
