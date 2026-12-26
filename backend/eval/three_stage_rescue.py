# -*- coding: utf-8 -*-
"""4 条基线误拒的多文档证据合并救援实验（不改门槛、不放宽容忍）

诊断结论（baseline_rows）：Q071/Q074/Q078 为 cross_doc_compare，Q039 为单文档题。
救援方式：对每题 gold_doc_ids 走既有 ``grouped_search`` 分组通道，按文档各自
召回 → 组内重排 → 合并进上下文，再用同一 LangChain 链生成答案；对比改前改后
是否仍被拒答。entry_min_score 只作为救援探针的召回下限，不改动生产门槛。

产物：``eval/results/three_stage/rescue.json``
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from app.config import get_settings
from app.core.cross_doc import grouped_search
from app.core.embedder import build_embedder
from app.core.langchain_chain import RagChain, build_evidence_block
from app.core.langchain_retriever import EvidenceChunk
from app.core.refusal import looks_refusal
from app.core.reranker import build_reranker
from app.core.vector_store import ChromaVectorStore

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "eval/results/three_stage"
TARGETS = ["Q039", "Q071", "Q074", "Q078"]


def main() -> int:
    settings = get_settings()
    baseline = {
        r["id"]: r
        for r in (json.loads(l) for l in (OUT_DIR / "baseline_rows.jsonl").read_text(encoding="utf-8").splitlines() if l.strip())
    }
    cache = {
        r["id"]: r
        for r in (json.loads(l) for l in (OUT_DIR / "evidence_cache.jsonl").read_text(encoding="utf-8").splitlines() if l.strip())
    }

    embedder = build_embedder()
    reranker = build_reranker()
    store = ChromaVectorStore()
    chain = RagChain()

    results: List[Dict[str, Any]] = []
    for qid in TARGETS:
        b = baseline[qid]
        c = cache[qid]
        grouped = grouped_search(
            vector_store=store,
            embedder=embedder,
            reranker=reranker,
            query=c["question"],
            collection=settings.default_collection,
            doc_ids=c["gold_doc_ids"],
            per_doc_candidates=10,
            per_doc_k=3,
            entry_min_score=0.15,  # 救援探针召回下限，非生产门槛
            include_section_path=settings.rerank_include_section_path,
        )
        chunks: List[EvidenceChunk] = []
        for i, hit in enumerate(grouped.hits, start=1):
            chunks.append(
                EvidenceChunk(
                    index=i, chunk_id=hit.chunk_id, text=hit.text,
                    score=hit.score, vector_score=hit.vector_score, metadata=hit.metadata,
                )
            )
        after_answer = ""
        after_refused = True
        rescue_note = ""
        if chunks:
            evidence = build_evidence_block(chunks)
            after_answer = chain.invoke(evidence, c["question"])
            after_refused = looks_refusal(after_answer)
        else:
            rescue_note = "分组通道未召回任何证据"

        results.append(
            {
                "id": qid,
                "type": c["type"],
                "gold_doc_ids": c["gold_doc_ids"],
                "question": c["question"],
                "before": {"refused_by": b["refused_by"], "answer": b["answer"]},
                "after": {
                    "refused": after_refused,
                    "answer": after_answer,
                    "n_chunks": len(chunks),
                    "docs_matched": grouped.docs_matched,
                    "groups": grouped.groups,
                    "max_score": round(max((h.score for h in grouped.hits), default=0.0), 3),
                    "note": rescue_note,
                },
                "rescued": (not after_refused) and bool(chunks),
            }
        )
        print(f"{qid} {c['type']} | 改前={b['refused_by']} | 改后拒答={after_refused} "
              f"| chunks={len(chunks)} docs={grouped.docs_matched}")

    summary = {
        "results": results,
        "usage": chain.usage,
        "rescued_ids": [r["id"] for r in results if r["rescued"]],
    }
    (OUT_DIR / "rescue.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("rescued:", summary["rescued_ids"], "usage:", chain.usage)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
