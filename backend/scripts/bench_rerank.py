"""重排前后对比基准（论文实验数据用）

对评测集里的可回答问题：
- 重排前：纯向量 Top-K（按 Chroma 相似度）
- 重排后：Qwen/Qwen3-Reranker-8B 重排后的 Top-K
比较 gold 文档/章节是否命中、首位是否变化、各阶段耗时。

用法:
    python scripts/bench_rerank.py --collection thesis_bge_m3 --top-k 6 --limit 8
    python scripts/bench_rerank.py --ids q001 q002 q005 --json-out logs/rerank_bench.json
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from app.core.embedder import build_embedder  # noqa: E402
from app.core.reranker import build_reranker  # noqa: E402
from app.core.vector_store import ChromaVectorStore  # noqa: E402

DEFAULT_DATASET = ROOT / "eval" / "datasets" / "eval_qa.jsonl"


def _load(path: Path) -> List[Dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _section_keys(item: Dict[str, Any]) -> List[str]:
    """把评测集的 gold_sections（如 "第2章 2.2 向量嵌入与相似度检索"）归一成章节标题关键词"""
    keys = []
    for raw in item.get("gold_sections") or []:
        text = str(raw).strip()
        parts = text.split()
        if parts and parts[0].startswith("第") and "章" in parts[0]:
            text = " ".join(parts[1:]) or text
        keys.append(text.lower())
    return keys


def _hit_doc(items: List[Dict[str, Any]], item: Dict[str, Any]) -> bool:
    gold_docs = set(item.get("gold_doc_ids") or [])
    return any((row.get("doc_id") or "") in gold_docs for row in items)


def _hit_section(items: List[Dict[str, Any]], item: Dict[str, Any]) -> bool:
    keys = _section_keys(item)
    if not keys:
        return _hit_doc(items, item)
    for row in items:
        haystack = " ".join(
            str(row.get(k) or "") for k in ("section_path", "section_title")
        ).lower()
        if any(k in haystack for k in keys):
            return True
    return False


def _gold_rank(items: List[Dict[str, Any]], item: Dict[str, Any]) -> int:
    """gold 章节在排序结果中的位次（1 起；未命中记 0）"""
    keys = _section_keys(item)
    for rank, row in enumerate(items, start=1):
        haystack = " ".join(
            str(row.get(k) or "") for k in ("section_path", "section_title")
        ).lower()
        if any(k in haystack for k in keys):
            return rank
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="重排前后 Top-K 对比")
    parser.add_argument("--dataset", default=str(DEFAULT_DATASET))
    parser.add_argument("--collection", default="thesis_bge_m3")
    parser.add_argument("--top-k", type=int, default=6)
    parser.add_argument("--candidates", type=int, default=20)
    parser.add_argument("--limit", type=int, default=8)
    parser.add_argument("--ids", nargs="*", default=None)
    parser.add_argument(
        "--no-section-path",
        action="store_true",
        help="送重排时不拼接章节路径前缀（默认拼接，与线上链路一致）",
    )
    parser.add_argument("--json-out", default=None)
    args = parser.parse_args()
    args.include_section_path = not args.no_section_path

    dataset = [i for i in _load(Path(args.dataset)) if i.get("answerable") is not False]
    if args.ids:
        wanted = set(args.ids)
        dataset = [i for i in dataset if i["id"] in wanted]
    dataset = dataset[: args.limit]

    store = ChromaVectorStore()
    embedder = build_embedder()
    reranker = build_reranker()
    if reranker is None:
        print("重排未启用/无密钥，无法对比")
        return 2

    rows: List[Dict[str, Any]] = []
    for item in dataset:
        question = item["question"]
        t0 = time.perf_counter()
        vec = embedder.embed_query(question)
        embed_ms = (time.perf_counter() - t0) * 1000

        t0 = time.perf_counter()
        candidates = store.search(args.collection, vec, top_k=args.candidates)
        search_ms = (time.perf_counter() - t0) * 1000

        before_all = [
            {
                "doc_id": c.metadata.get("doc_id"),
                "section_title": c.metadata.get("section_title"),
                "section_path": c.metadata.get("section_path"),
                "vector_score": round(c.score, 4),
            }
            for c in candidates
        ]
        before = before_all[: args.top_k]

        t0 = time.perf_counter()
        try:
            rerank_docs = [
                (
                    f"章节：{c.metadata.get('section_path')}\n{c.text}"
                    if args.include_section_path and c.metadata.get("section_path")
                    else c.text
                )
                for c in candidates
            ]
            outcome = reranker.rerank(question, rerank_docs, top_n=len(rerank_docs))
            rerank_ms = (time.perf_counter() - t0) * 1000
            after_all = [
                {
                    "doc_id": candidates[idx].metadata.get("doc_id"),
                    "section_title": candidates[idx].metadata.get("section_title"),
                    "section_path": candidates[idx].metadata.get("section_path"),
                    "rerank_score": round(score, 4),
                    "vector_score": round(candidates[idx].score, 4),
                    "from_rank": idx + 1,
                }
                for idx, score in outcome.order
            ]
            after = after_all[: args.top_k]
            degraded = False
        except Exception as exc:  # 降级也要留痕
            rerank_ms = (time.perf_counter() - t0) * 1000
            after = before
            after_all = before_all
            degraded = True
            print(f"[{item['id']}] 重排失败，已降级: {exc}")

        row = {
            "id": item["id"],
            "type": item.get("type"),
            "question": question,
            "gold_doc_ids": item.get("gold_doc_ids"),
            "vector_doc_hit": _hit_doc(before, item),
            "vector_sec_hit": _hit_section(before, item),
            "rerank_doc_hit": _hit_doc(after, item),
            "rerank_sec_hit": _hit_section(after, item),
            "top1_changed": bool(before and after and before[0].get("section_title") != after[0].get("section_title")),
            "vector_gold_rank": _gold_rank(before_all, item),
            "rerank_gold_rank": _gold_rank(after_all, item),
            "before": before,
            "after": after,
            "degraded": degraded,
            "timing_ms": {
                "embed": round(embed_ms, 1),
                "vector_search": round(search_ms, 1),
                "rerank": round(rerank_ms, 1),
            },
        }
        rows.append(row)
        print(
            f"{row['id']} vec(doc/sec)={row['vector_doc_hit']}/{row['vector_sec_hit']} rerank(doc/sec)={row['rerank_doc_hit']}/{row['rerank_sec_hit']} "
            f"top1_changed={row['top1_changed']} "
            f"t(embed/vec/rerank)={row['timing_ms']['embed']}/"
            f"{row['timing_ms']['vector_search']}/{row['timing_ms']['rerank']}ms"
        )
        print(f"  gold_rank vec={row['vector_gold_rank']} rerank={row['rerank_gold_rank']}")
        print(f"  before top1: {before[0].get('doc_id')} | {before[0].get('section_title')}")
        print(f"  after  top1: {after[0].get('doc_id')} | {after[0].get('section_title')}")

    n = len(rows) or 1
    summary = {
        "questions": len(rows),
        "top_k": args.top_k,
        "candidates": args.candidates,
        "vector_doc_hit_rate": round(sum(r["vector_doc_hit"] for r in rows) / n, 3),
        "vector_sec_hit_rate": round(sum(r["vector_sec_hit"] for r in rows) / n, 3),
        "rerank_doc_hit_rate": round(sum(r["rerank_doc_hit"] for r in rows) / n, 3),
        "rerank_sec_hit_rate": round(sum(r["rerank_sec_hit"] for r in rows) / n, 3),
        "top1_changed": sum(r["top1_changed"] for r in rows),
        "avg_embed_ms": round(sum(r["timing_ms"]["embed"] for r in rows) / n, 1),
        "avg_vector_ms": round(sum(r["timing_ms"]["vector_search"] for r in rows) / n, 1),
        "avg_rerank_ms": round(sum(r["timing_ms"]["rerank"] for r in rows) / n, 1),
        "degraded": sum(1 for r in rows if r["degraded"]),
        "gold_rank_improved": sum(
            1
            for r in rows
            if r["vector_gold_rank"] and r["rerank_gold_rank"]
            and r["rerank_gold_rank"] < r["vector_gold_rank"]
        ),
        "gold_rank_worsened": sum(
            1
            for r in rows
            if r["vector_gold_rank"] and r["rerank_gold_rank"]
            and r["rerank_gold_rank"] > r["vector_gold_rank"]
        ),
        "vector_miss_rerank_hit": sum(
            1
            for r in rows
            if (r["vector_gold_rank"] == 0 or r["vector_gold_rank"] > args.top_k)
            and 0 < r["rerank_gold_rank"] <= args.top_k
        ),
        "avg_vector_gold_rank": round(
            sum(r["vector_gold_rank"] or args.candidates + 1 for r in rows) / n, 2
        ),
        "avg_rerank_gold_rank": round(
            sum(r["rerank_gold_rank"] or args.candidates + 1 for r in rows) / n, 2
        ),
    }
    print("\n=== 汇总 ===")
    print(json.dumps(summary, ensure_ascii=False, indent=2))

    if args.json_out:
        Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json_out).write_text(
            json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"已写入 {args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())