# -*- coding: utf-8 -*-
"""把 19 篇未覆盖文档的 chunk 落成可读文本，供人工 grounded 出题。

输出：eval/_work_chunks/<doc_id>__<短名>.txt
每条 chunk：序号 / chunk_id / 页码 / 章节路径 / 正文（截断 420 字）。
"""
from __future__ import annotations
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.core.vector_store import ChromaVectorStore  # noqa: E402

COLLECTION = "thesis_v2_bge_m3"
WORK = Path(__file__).resolve().parent / "_work_chunks"
WORK.mkdir(exist_ok=True)

# 19 篇未覆盖文档（来自 _work_docs_dump.json）
def main() -> int:
    dump = json.loads(
        (Path(__file__).resolve().parent / "_work_docs_dump.json").read_text(encoding="utf-8")
    )
    missing = {did: v for did, v in dump.items() if not v["covered"]}
    store = ChromaVectorStore()
    col = store.get_or_create_collection(COLLECTION)
    got = col.get(include=["documents", "metadatas"])
    by_doc: dict[str, list] = defaultdict(list)
    for cid, text, meta in zip(got["ids"], got["documents"], got["metadatas"]):
        m = dict(meta or {})
        did = str(m.get("doc_id") or "")
        if did in missing:
            by_doc[did].append({
                "chunk_id": cid,
                "text": (text or "").strip(),
                "page": m.get("page") or m.get("page_start"),
                "section_id": m.get("section_id"),
                "section_title": str(m.get("section_title") or ""),
                "section_path": str(m.get("section_path") or ""),
            })

    for did, chunks in by_doc.items():
        info = missing[did]
        safe = re.sub(r"[\\/:*?\"<>|]", "_", info["filename"])[:30]
        out = WORK / f"{did}__{safe}.txt"
        lines = [f"# {info['filename']}  doc_id={did}  chunks={len(chunks)}", ""]
        for i, c in enumerate(chunks):
            t = re.sub(r"\s+", " ", c["text"])[:420]
            lines.append(f"[{i}] {c['chunk_id']} p={c['page']} | {c['section_path']}")
            lines.append(f"    {t}")
            lines.append("")
        out.write_text("\n".join(lines), encoding="utf-8")
        print(f"写出 {out.name}  chunks={len(chunks)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
