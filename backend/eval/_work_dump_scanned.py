# -*- coding: utf-8 -*-
"""临时辅助：把 4 篇扫描件在 collection 里的 chunk 全部导出（含元数据），供人工反推出题。

用法（在 backend/ 目录）::

    python -m eval._work_dump_scanned
"""
from __future__ import annotations

import json
from pathlib import Path

from eval.gold import load_chunks  # noqa: E402

DOCS = {
    "b9f6984397e5": "林爽_基于LabVIEW的电机实验系统",
    "4556c3ac35cb": "赵静贤",
    "dcc566739fc2": "董亮",
    "fa6512869e40": "宋林艳",
}

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "eval" / "results" / "scanned_chunks_dump.jsonl"


def main() -> int:
    from app.core.vector_store import ChromaVectorStore

    store = ChromaVectorStore()
    chunks = load_chunks(store, "thesis_v2_bge_m3")
    by_doc: dict[str, list] = {d: [] for d in DOCS}
    for c in chunks:
        did = str(c["metadata"].get("doc_id") or "")
        if did in by_doc:
            by_doc[did].append(c)
    with OUT.open("w", encoding="utf-8") as fp:
        for did, rows in by_doc.items():
            rows.sort(key=lambda c: (int(c["metadata"].get("page_start") or 0), c["chunk_id"]))
            for c in rows:
                m = c["metadata"]
                rec = {
                    "doc_id": did,
                    "chunk_id": c["chunk_id"],
                    "page_start": m.get("page_start"),
                    "section_id": m.get("section_id"),
                    "section_title": m.get("section_title"),
                    "section_path": m.get("section_path"),
                    "ocr_source": m.get("ocr_source"),
                    "text": c["text"][:600],
                }
                fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
    for did, rows in by_doc.items():
        print(did, DOCS[did], "chunks=", len(rows))
    print("written:", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
