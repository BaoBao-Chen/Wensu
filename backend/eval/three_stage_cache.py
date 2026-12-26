# -*- coding: utf-8 -*-
"""三段式标定：检索证据缓存（不调 LLM）

从 retrieval-only 探针产物（``eval/results/allset_probe/per_question.jsonl``）取
每题 top-k chunk_id，再到向量库读出正文与元数据，落盘到
``eval/results/three_stage/evidence_cache.jsonl``。

不重建索引、不调嵌入/重排接口；探针排序即线上检索排序。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "eval/datasets/eval_qa_all.jsonl"
PROBE = ROOT / "eval/results/allset_probe/per_question.jsonl"
OUT_DIR = ROOT / "eval/results/three_stage"
OUT = OUT_DIR / "evidence_cache.jsonl"

# 扫描件口径：题目 id 属于旧扫描件题集 eval_qa_scanned.jsonl
SCANNED_DS = ROOT / "eval/datasets/eval_qa_scanned.jsonl"


def load_jsonl(path: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if not path.exists():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def main() -> int:
    from app.core.vector_store import ChromaVectorStore

    dataset = load_jsonl(DATASET)
    probe = {r["id"]: r for r in load_jsonl(PROBE)}
    scanned_ids = {r["id"] for r in load_jsonl(SCANNED_DS)}

    store = ChromaVectorStore()
    col = store.get_or_create_collection("thesis_v2_bge_m3")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    n_missing = 0
    with OUT.open("w", encoding="utf-8") as fp:
        for q in dataset:
            qid = str(q["id"])
            p = probe.get(qid, {})
            ranked = p.get("ranked") or []
            ids = [c["chunk_id"] for c in ranked[:6]]
            chunks: List[Dict[str, Any]] = []
            if ids:
                got = col.get(ids=ids, include=["documents", "metadatas"])
                by_id = {
                    cid: (doc, meta or {})
                    for cid, doc, meta in zip(got["ids"], got["documents"], got["metadatas"])
                }
                score_by_id = {c["chunk_id"]: c["score"] for c in ranked}
                for cid in ids:
                    doc, meta = by_id.get(cid, ("", {}))
                    chunks.append(
                        {
                            "chunk_id": cid,
                            "doc_id": str(meta.get("doc_id") or meta.get("doc_code") or ""),
                            "doc_name": str(meta.get("filename") or ""),
                            "section_title": str(meta.get("section_title") or ""),
                            "section_path": str(meta.get("section_path") or ""),
                            "score": score_by_id.get(cid, 0.0),
                            "text": doc or "",
                        }
                    )
            if not chunks:
                n_missing += 1
            row = {
                "id": qid,
                "type": q.get("type"),
                "answerable": bool(q.get("answerable", True)),
                "scanned": qid in scanned_ids,
                "question": q.get("question"),
                "gold_doc_ids": q.get("gold_doc_ids") or [],
                "chunks": chunks,
            }
            fp.write(json.dumps(row, ensure_ascii=False) + "\n")

    print(f"[cache] {len(dataset)} 题，无证据 {n_missing} 题；产物：{OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
