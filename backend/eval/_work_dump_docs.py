# -*- coding: utf-8 -*-
"""一次性盘点 collection：列出全部文档 doc_id / filename / chunk 数 / 章节数 / 首段摘要。"""
from __future__ import annotations
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.vector_store import ChromaVectorStore  # noqa: E402

COLLECTION = "thesis_v2_bge_m3"
DATA = Path(__file__).resolve().parent / "datasets"


def load_existing_coverage():
    covered = {}
    for fname in ["eval_qa.jsonl", "eval_qa_scanned.jsonl"]:
        with open(DATA / fname, encoding="utf-8") as fp:
            for line in fp:
                line = line.strip()
                if not line:
                    continue
                r = json.loads(line)
                for d in r.get("gold_doc_ids") or []:
                    covered.setdefault(d, set()).add(r["id"])
    return covered


def main() -> int:
    store = ChromaVectorStore()
    col = store.get_or_create_collection(COLLECTION)
    got = col.get(include=["documents", "metadatas"])
    docs = defaultdict(lambda: {"filename": "", "chunks": 0, "sections": set(),
                               "section_titles": [], "abstract_snippet": ""})
    for cid, text, meta in zip(got["ids"], got["documents"], got["metadatas"]):
        m = dict(meta or {})
        did = str(m.get("doc_id") or "")
        d = docs[did]
        d["filename"] = str(m.get("filename") or "")
        d["chunks"] += 1
        sid = str(m.get("section_id") or "")
        if sid:
            d["sections"].add(sid)
        title = str(m.get("section_title") or "")
        if title and title not in d["section_titles"]:
            d["section_titles"].append(title)
        if not d["abstract_snippet"] and ("摘" in title or "abstract" in title.lower()):
            d["abstract_snippet"] = (text or "").strip().replace("\n", " ")[:120]

    covered = load_existing_coverage()
    print(f"collection 文档总数={len(docs)}  chunk 总数={len(got['ids'])}")
    print("=" * 100)
    rows = []
    for did, d in sorted(docs.items(), key=lambda kv: kv[1]["filename"]):
        flag = "已覆盖" if did in covered else "未覆盖"
        rows.append((did, d["filename"], d["chunks"], len(d["sections"]), flag))
        print(f"{flag}  {did}  chunks={d['chunks']:>4} sections={len(d['sections']):>3}  {d['filename']}")
    print("=" * 100)
    missing = [r for r in rows if r[4] == "未覆盖"]
    print(f"未覆盖文档数={len(missing)}")

    # 导出明细到 json 供后续出题使用
    out = {
        did: {
            "filename": d["filename"],
            "chunks": d["chunks"],
            "sections": len(d["sections"]),
            "section_titles": d["section_titles"],
            "abstract_snippet": d["abstract_snippet"],
            "covered": did in covered,
            "covered_by": sorted(covered.get(did, set())),
        }
        for did, d in docs.items()
    }
    with open(Path(__file__).resolve().parent / "_work_docs_dump.json", "w", encoding="utf-8") as fp:
        json.dump(out, fp, ensure_ascii=False, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
