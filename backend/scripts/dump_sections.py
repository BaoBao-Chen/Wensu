"""列出 collection 里每篇文档的章节清单（写评测题 / 核对 gold 用）

用法::

    python scripts/dump_sections.py --collection thesis_bge_m3
    python scripts/dump_sections.py --collection thesis_bge_m3 --doc doc_01
    python scripts/dump_sections.py --collection thesis_bge_m3 --chunks   # 连 chunk 正文一起看
"""
from __future__ import annotations

import argparse
import sys
from collections import OrderedDict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> int:
    ap = argparse.ArgumentParser(description="列出章节清单")
    ap.add_argument("--collection", default="thesis_bge_m3")
    ap.add_argument("--doc", default=None)
    ap.add_argument("--chunks", action="store_true", help="同时打印每个 chunk 前 120 字")
    args = ap.parse_args()

    from app.core.vector_store import ChromaVectorStore

    col = ChromaVectorStore().get_or_create_collection(args.collection)
    got = col.get(include=["documents", "metadatas"])
    rows = []
    for cid, text, meta in zip(
        got.get("ids") or [], got.get("documents") or [], got.get("metadatas") or []
    ):
        meta = dict(meta or {})
        if args.doc and meta.get("doc_id") != args.doc:
            continue
        rows.append((meta, cid, text or ""))

    rows.sort(key=lambda r: (
        str(r[0].get("doc_id")),
        str(r[0].get("section_path")),
        int(r[0].get("chunk_index_in_section") or 0),
    ))

    current_doc = None
    current_section = None
    for meta, cid, text in rows:
        doc = str(meta.get("doc_id"))
        if doc != current_doc:
            current_doc = doc
            current_section = None
            print(f"\n===== {doc} / {meta.get('filename')} =====")
        sec = str(meta.get("section_id"))
        if sec != current_section:
            current_section = sec
            print(
                f"  [{doc}] {meta.get('section_title')}  "
                f"(id={sec}, level={meta.get('section_level')}, "
                f"p{meta.get('page_start')}-{meta.get('page_end')})"
            )
            print(f"        path: {meta.get('section_path')}")
        if args.chunks:
            print(f"    - {cid} ({len(text)} 字): {' '.join(text.split())[:120]}")
    print(f"\n共 {len(rows)} 个 chunk")
    return 0


if __name__ == "__main__":
    sys.exit(main())