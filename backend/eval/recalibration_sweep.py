# -*- coding: utf-8 -*-
"""12 篇语料阈值重标定：门槛 × top_k 网格真实评测。

题集 = ``eval_qa.jsonl``（104，文本层 8 篇）+ ``eval_qa_scanned.jsonl``（32，扫描件 4 篇）。
检索排序只跑一次（完整排序、不过门槛），门槛/截断只影响 ``kept``（送进 prompt 的证据）。

网格：
- evidence_min_score ∈ {0.24, 0.27, 0.30, 0.33, 0.36}
- rerank_top_k ∈ {4, 6, 8}

产物（``eval/results/recalibration_12/``）：
- ``sweep_grid.jsonl``：每个组合一行（检索指标 + 门槛闸口径拒答/误拒 + gold 进 prompt）
- ``per_question.jsonl``：逐题完整排序、gold、各组合 kept 情况
- ``eval_results.json``：汇总（题集构成、整体/分题型/分文档指标、选点依据）

用法（backend/ 目录）::

    python -m eval.recalibration_sweep                 # 检索侧网格
    python -m eval.recalibration_sweep --llm           # 追加基线/推荐两组合的 LLM 答案侧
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
from eval.metrics import dedup_keep_order, evaluate_ranking
from eval.retrieval import RetrievalConfig, build_scorer

ROOT = Path(__file__).resolve().parents[1]
DATASET_DIR = ROOT / "eval" / "datasets"
OUT_DIR = ROOT / "eval" / "results" / "recalibration_12"

GATES = (0.24, 0.27, 0.30, 0.33, 0.36)
TOP_KS = (4, 6, 8)
KS = (1, 3, 6)
TOP_CANDIDATES = 20
COLLECTION = "thesis_v2_bge_m3"

TYPE_CN = {
    "single_doc_factual": "单文档事实题",
    "single_doc_process": "单文档方法过程题",
    "single_doc_specific": "文档专属题",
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
    if not per_q:
        return {}
    keys = list(per_q[0][key].keys())
    return {k: _mean([q[key].get(k, 0.0) for q in per_q]) for k in keys}


def main() -> int:
    ap = argparse.ArgumentParser(description="12 篇语料阈值网格重标定")
    ap.add_argument("--llm", action="store_true", help="追加基线/推荐组合的 LLM 答案侧评测")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    qa = load_dataset(DATASET_DIR / "eval_qa.jsonl") + load_dataset(DATASET_DIR / "eval_qa_scanned.jsonl")
    # 旧 104 题的 gold 经重建后 chunk/section id 已失效，使用按现库重映射的 gold；
    # 扫描件 32 题 gold 直接取自现库。原始 gold_chunks.jsonl 保持不动。
    gold = {**_load_gold(DATASET_DIR / "gold_chunks_remapped.jsonl"),
            **_load_gold(DATASET_DIR / "gold_chunks_scanned.jsonl")}

    missing = [q["id"] for q in qa if q.get("answerable", True) and q["id"] not in gold]
    if missing:
        print(f"[FAIL] 缺 gold 映射：{missing}")
        return 1

    print(f"[eval] 题集 {len(qa)} 题（可答 {sum(q.get('answerable', True) for q in qa)} / "
          f"不可答 {sum(not q.get('answerable', True) for q in qa)}），collection={COLLECTION}")

    scorer = build_scorer("semantic")
    base_cfg = RetrievalConfig(
        name="baseline", collection=COLLECTION, top_k=TOP_CANDIDATES,
        rerank_top_k=6, gate=0.0, rerank_mode="semantic",
    )

    from app.core.cross_doc import grouped_search

    def grouped_rank(question: str, doc_ids: List[str]) -> List[Dict[str, Any]]:
        grouped = grouped_search(
            vector_store=scorer.vector_store, embedder=scorer.embedder,
            reranker=scorer.reranker, query=question, collection=COLLECTION,
            doc_ids=doc_ids, per_doc_candidates=10, per_doc_k=3,
            entry_min_score=0.0, include_section_path=True,
        )
        return [
            {"chunk_id": h.chunk_id, "doc_id": h.doc_id, "section_id": h.section_id,
             "section_title": h.section_title, "section_path": h.section_path,
             "score": round(h.score, 4), "vector_score": round(h.vector_score, 4)}
            for h in grouped.hits
        ]

    per_q: List[Dict[str, Any]] = []
    t0 = time.perf_counter()
    for i, q in enumerate(qa, start=1):
        qid = str(q["id"])
        g = gold.get(qid, {})
        is_xdoc = q.get("type") == "cross_doc_compare"
        outcome = scorer.rank(str(q.get("question") or ""), base_cfg)
        ranked = [c.to_dict() for c in outcome.ranked]
        channel = "single"
        if is_xdoc and g.get("gold_doc_ids"):
            grp = grouped_rank(str(q.get("question") or ""), g["gold_doc_ids"])
            if grp:
                ranked = grp
                channel = "grouped"

        chunk_ids = [c["chunk_id"] for c in ranked]
        section_keys = dedup_keep_order(
            f"{c['doc_id']}::{c['section_id']}" for c in ranked if c["section_id"]
        )
        chunk_m = evaluate_ranking(chunk_ids, g.get("gold_chunk_ids") or [], KS) if g.get("gold_chunk_ids") else {}
        section_m = evaluate_ranking(section_keys, g.get("gold_section_keys") or [], KS) if g.get("gold_section_keys") else {}
        per_q.append({
            "id": qid, "type": q.get("type"), "type_cn": TYPE_CN.get(q.get("type"), q.get("type")),
            "answerable": bool(q.get("answerable", True)), "question": q.get("question"),
            "gold_doc_ids": g.get("gold_doc_ids") or [],
            "gold_chunk_ids": g.get("gold_chunk_ids") or [],
            "gold_section_keys": g.get("gold_section_keys") or [],
            "channel": channel, "chunk": chunk_m, "section": section_m, "ranked": ranked,
            "max_score": round(outcome.max_score, 4),
        })
        if not args.quiet:
            print(f"  [{i}/{len(qa)}] {qid} [{channel}] hit@6={chunk_m.get('hit@6')} max={outcome.max_score:.3f}")

    retrieval_s = time.perf_counter() - t0
    answerable_q = [q for q in per_q if q["answerable"]]
    by_type: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    by_doc: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for q in per_q:
        by_type[q["type"]].append(q)
        for d in q["gold_doc_ids"]:
            by_doc[d].append(q)

    def kept_ids(ranked: List[Dict[str, Any]], gate: float, k: int) -> List[str]:
        return [c["chunk_id"] for c in ranked if c["score"] >= gate][:k]

    grid_rows: List[Dict[str, Any]] = []
    for gate in GATES:
        for k in TOP_KS:
            n_a = n_u = 0
            gold_in = 0
            kept_counts: List[float] = []
            refused_u = 0
            false_ref_a = 0
            for q in per_q:
                kept = kept_ids(q["ranked"], gate, k)
                kept_counts.append(float(len(kept)))
                gold_set = set(q["gold_chunk_ids"])
                hit = bool(gold_set & set(kept))
                if q["answerable"]:
                    n_a += 1
                    if hit:
                        gold_in += 1
                    if not kept:
                        false_ref_a += 1
                else:
                    n_u += 1
                    if not kept:
                        refused_u += 1
            row = {
                "gate": gate, "rerank_top_k": k,
                "n_answerable": n_a, "n_unanswerable": n_u,
                "gold_in_kept_rate": round(gold_in / n_a, 4) if n_a else 0.0,
                "avg_kept": round(sum(kept_counts) / len(kept_counts), 2) if kept_counts else 0.0,
                "unanswerable_gate_refusal_rate": round(refused_u / n_u, 4) if n_u else 0.0,
                "answerable_gate_false_refusal_rate": round(false_ref_a / n_a, 4) if n_a else 0.0,
                "section": _aggregate(answerable_q, "section"),
                "chunk": _aggregate(answerable_q, "chunk"),
            }
            grid_rows.append(row)

    # 分题型 / 分文档（网格点上复用同一排序；指标随 gate/k 只变 gold_in_kept 与拒答）
    def breakdown(group: List[Dict[str, Any]], gate: float, k: int) -> Dict[str, Any]:
        n_a = sum(1 for q in group if q["answerable"])
        n_u = sum(1 for q in group if not q["answerable"])
        gold_in = sum(1 for q in group if q["answerable"] and
                      set(q["gold_chunk_ids"]) & set(kept_ids(q["ranked"], gate, k)))
        ref_u = sum(1 for q in group if not q["answerable"] and not kept_ids(q["ranked"], gate, k))
        fr_a = sum(1 for q in group if q["answerable"] and not kept_ids(q["ranked"], gate, k))
        return {
            "n": len(group), "n_answerable": n_a, "n_unanswerable": n_u,
            "gold_in_kept_rate": round(gold_in / n_a, 4) if n_a else 0.0,
            "unanswerable_gate_refusal_rate": round(ref_u / n_u, 4) if n_u else 0.0,
            "answerable_gate_false_refusal_rate": round(fr_a / n_a, 4) if n_a else 0.0,
            "section": _aggregate([q for q in group if q["answerable"]], "section"),
            "chunk": _aggregate([q for q in group if q["answerable"]], "chunk"),
        }

    # 选点约束：不可答门槛拒答率 ≥0.95；可行点中先最小化可答误拒，再最大化 gold 进 prompt，
    # 截断条数偏好 6（召回与上下文长度折中），门槛偏好 0.30（高原中心值）。
    REFUSAL_TARGET = 0.95
    viable = [r for r in grid_rows if r["unanswerable_gate_refusal_rate"] >= REFUSAL_TARGET]
    refractory = [
        {"id": q["id"], "max_score": q["max_score"], "question": q["question"][:60]}
        for q in per_q if not q["answerable"] and q["max_score"] >= max(GATES)
    ]

    def _sort_key(r: Dict[str, Any]):
        return (
            r["answerable_gate_false_refusal_rate"],
            -r["gold_in_kept_rate"],
            0 if r["rerank_top_k"] == 6 else 1,
            0 if abs(r["gate"] - 0.30) < 1e-9 else 1,
            r["avg_kept"],
        )

    pool = viable or grid_rows
    pool = sorted(pool, key=_sort_key)
    recommendation = pool[0]
    recommendation["constraint"] = (
        "不可答门槛拒答率 ≥0.95；可行组合中先最小化可答门槛误拒，再最大化 gold 进 prompt 比例，"
        "截断条数偏好 6、门槛偏好 0.30"
    )
    recommendation["constraint_satisfied"] = bool(viable)
    recommendation["refractory_unanswerable"] = refractory

    by_type_out = {t: {str(gate): {str(k): breakdown(qs, gate, k) for k in TOP_KS}
                        for gate in GATES} for t, qs in by_type.items()}
    by_doc_out = {d: {str(gate): {str(k): breakdown(qs, gate, k) for k in TOP_KS}
                       for gate in GATES} for d, qs in by_doc.items()}

    result: Dict[str, Any] = {
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "collection": COLLECTION,
        "elapsed_s_retrieval": round(retrieval_s, 1),
        "dataset": {
            "total": len(qa),
            "answerable": sum(q["answerable"] for q in per_q),
            "unanswerable": sum(not q["answerable"] for q in per_q),
            "by_type": dict(Counter(q["type"] for q in per_q)),
            "by_type_cn": {TYPE_CN.get(t, t): c for t, c in Counter(q["type"] for q in per_q).items()},
            "by_doc": {d: len(qs) for d, qs in by_doc.items()},
        },
        "grid": {"gates": list(GATES), "top_ks": list(TOP_KS), "rows": grid_rows},
        "by_type": by_type_out,
        "by_doc": by_doc_out,
        "recommendation": {
            "evidence_min_score": recommendation["gate"],
            "rerank_top_k": recommendation["rerank_top_k"],
            "constraint": recommendation["constraint"],
            "constraint_satisfied": recommendation["constraint_satisfied"],
            "refractory_unanswerable": recommendation["refractory_unanswerable"],
            "metrics": recommendation,
        },
    }

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "eval_results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    with (OUT_DIR / "sweep_grid.jsonl").open("w", encoding="utf-8") as fp:
        for r in grid_rows:
            fp.write(json.dumps(r, ensure_ascii=False) + "\n")
    with (OUT_DIR / "per_question.jsonl").open("w", encoding="utf-8") as fp:
        for q in per_q:
            fp.write(json.dumps(q, ensure_ascii=False) + "\n")

    print(f"[OK] 检索网格完成，耗时 {retrieval_s:.1f}s；产物：{OUT_DIR}")
    print(f"[rec] gate={recommendation['gate']} k={recommendation['rerank_top_k']} "
          f"gold_in={recommendation['gold_in_kept_rate']} 误拒={recommendation['answerable_gate_false_refusal_rate']} "
          f"不可答拒答={recommendation['unanswerable_gate_refusal_rate']}")

    if args.llm:
        _run_llm_side(per_q, gold, recommendation)
    return 0


def _run_llm_side(per_q: List[Dict[str, Any]], gold: Dict[str, Dict[str, Any]],
                  rec: Dict[str, Any]) -> None:
    """当前生产配置 0.30/6 跑一遍 LLM 答案侧，对比拒答/误拒/关键词命中。"""
    from eval.runner import AnswerRunner
    from eval.metrics import citation_accuracy, is_keyword_correct, keyword_coverage, looks_refusal

    runner = AnswerRunner()
    configs = [("current_0.30_6", 0.30, 6)]
    side_rows: Dict[str, List[Dict[str, Any]]] = {}
    for label, gate, k in configs:
        cfg = RetrievalConfig(name=label, collection=COLLECTION, top_k=TOP_CANDIDATES,
                              rerank_top_k=k, gate=gate, rerank_mode="semantic")
        runner.apply(cfg)
        rows: List[Dict[str, Any]] = []
        for i, q in enumerate(per_q, start=1):
            ans = runner.answer(str(q["question"] or ""), COLLECTION)
            g = gold.get(q["id"], {})
            kw = g.get("gold_answer_keywords") or []
            verdict = str(ans.get("refused_by") or "")
            if verdict not in ("gate", "answer", "none"):
                verdict = "gate" if ans.get("no_context") else (
                    "answer" if looks_refusal(ans.get("answer") or "") else "none")
            cite = citation_accuracy(ans.get("citations") or [], g.get("gold_doc_ids") or [], g.get("gold_sections") or [])
            rows.append({
                "id": q["id"], "type": q["type"], "answerable": q["answerable"],
                "refused_by": verdict, "no_context": bool(ans.get("no_context")),
                "keyword_correct": is_keyword_correct(ans.get("answer") or "", kw),
                "cite_doc_ok": cite["doc_ok"], "cite_section_ok": cite["section_ok"],
                "citation_count": len(ans.get("citations") or []),
                "latency_ms": ans.get("latency_ms"),
                "answer": (ans.get("answer") or "").replace("\n", " ")[:500],
            })
            print(f"  [LLM {label} {i}/{len(per_q)}] {q['id']} {verdict}")
        side_rows[label] = rows

    def side_metrics(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
        a = [r for r in rows if r["answerable"]]
        u = [r for r in rows if not r["answerable"]]
        return {
            "n_answerable": len(a), "n_unanswerable": len(u),
            "answer_accuracy": round(sum(r["keyword_correct"] for r in a) / len(a), 4) if a else 0.0,
            "false_refusal_rate": round(sum(r["refused_by"] != "none" for r in a) / len(a), 4) if a else 0.0,
            "gate_false_refusal_rate": round(sum(r["refused_by"] == "gate" for r in a) / len(a), 4) if a else 0.0,
            "answer_false_refusal_rate": round(sum(r["refused_by"] == "answer" for r in a) / len(a), 4) if a else 0.0,
            "unanswerable_refusal_accuracy": round(sum(r["refused_by"] != "none" for r in u) / len(u), 4) if u else 0.0,
            "gate_refusal_rate": round(sum(r["refused_by"] == "gate" for r in u) / len(u), 4) if u else 0.0,
            "answer_refusal_rate": round(sum(r["refused_by"] == "answer" for r in u) / len(u), 4) if u else 0.0,
            "citation_doc_accuracy": round(sum(r["cite_doc_ok"] for r in a) / len(a), 4) if a else 0.0,
            "citation_section_accuracy": round(sum(r["cite_section_ok"] for r in a) / len(a), 4) if a else 0.0,
        }

    side_summary = {label: side_metrics(rows) for label, rows in side_rows.items()}
    (OUT_DIR / "llm_side.json").write_text(
        json.dumps({"configs": {l: {"gate": g, "k": k} for l, g, k in configs},
                    "metrics": side_summary, "rows": side_rows},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    print("[OK] LLM 答案侧：", json.dumps(side_summary, ensure_ascii=False))


if __name__ == "__main__":
    raise SystemExit(main())
