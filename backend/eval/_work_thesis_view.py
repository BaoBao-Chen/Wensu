# -*- coding: utf-8 -*-
"""按 doc_id 打印：摘要/开头若干 chunk + 全部章节标题，供学位论文出题挑选。"""
from __future__ import annotations
import json
import re
import sys
from collections import OrderedDict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.core.vector_store import ChromaVectorStore  # noqa: E402

COLLECTION = "thesis_v2_bge_m3"
TARGETS = [
    "ce4fba161a56",  # 王琳 太极拳
    "2faa674a3db9",  # 李妮娜 自我教育
    "3627f17e9432",  # 杨阳 学习倦怠
    "2f968d22167d",  # 荆伟伟 女大学生体育
    "677f42042981",  # 段强 90后思想特点
    "62b976e8f6ae",  # 朱诗可 价值观培育
    "c4f7e47255b5",  # 董鹏 体质健康
]


def main() -> int:
    store = ChromaVectorStore()
    col = store.get_or_create_collection(COLLECTION)
    got = col.get(include=["documents", "metadatas"])
    by_doc = {d: [] for d in TARGETS}
    for cid, text, meta in zip(got["ids"], got["documents"], got["metadatas"]):
        m = dict(meta or {})
        did = str(m.get("doc_id") or "")
        if did in by_doc:
            by_doc[did].append({
                "cid": cid, "text": (text or "").strip(),
                "page": m.get("page") or m.get("page_start"),
                "title": str(m.get("section_title") or ""),
                "path": str(m.get("section_path") or ""),
            })
    for did in TARGETS:
        chunks = by_doc[did]
        print("=" * 100)
        print(f"{did}  chunks={len(chunks)}")
        # 章节标题清单（去重保序）
        titles = OrderedDict()
        for c in chunks:
            titles.setdefault(c["path"], c["title"])
        print("--- 章节路径 ---")
        for p, t in titles.items():
            print(f"  {p}")
        print("--- 前 6 条 chunk（摘要/绪论） ---")
        for c in chunks[:6]:
            t = re.sub(r"\s+", " ", c["text"])[:300]
            print(f"[{c['cid']}] p={c['page']} | {c['path']}")
            print(f"    {t}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
