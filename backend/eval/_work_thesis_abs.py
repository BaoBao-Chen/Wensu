# -*- coding: utf-8 -*-
"""导出 7 篇学位论文的摘要 / 结论 / 研究对象 chunk，供事实题取材。"""
from __future__ import annotations
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.core.vector_store import ChromaVectorStore  # noqa: E402

COLLECTION = "thesis_v2_bge_m3"
TARGETS = {
    "ce4fba161a56": "王琳_太极拳",
    "2faa674a3db9": "李妮娜_自我教育",
    "3627f17e9432": "杨阳_学习倦怠",
    "2f968d22167d": "荆伟伟_女大学生体育",
    "677f42042981": "段强_90后思想",
    "62b976e8f6ae": "朱诗可_价值观",
    "c4f7e47255b5": "董鹏_体质健康",
}
KEEP_TITLES = {"摘要", "摘 要", "Abstract", "ABSTRACT", "1 前言", "1.绪 论", "1 绪论", "1.绪论",
               "1 引言", "3研究对象与方法", "2 研究对象与研究方法", "3 研究对象与研究方法", "3.1 研究对象",
               "3.1.1调查对象", "3.1.1 调查对象", "4.1 结论", "5.1.1", "5 结论", "7.结 论", "5.1 结论",
               "5 结论与建议", "5.1.1 近几年中北大学学生体质测试成绩逐年上升的趋势"}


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
    out = Path(__file__).resolve().parent / "_work_thesis_abs.txt"
    lines = []
    for did, name in TARGETS.items():
        chunks = by_doc[did]
        lines.append("=" * 100)
        lines.append(f"{did}  {name}  chunks={len(chunks)}")
        for c in chunks:
            title = c["title"]
            if title in KEEP_TITLES or "结论" in title or "研究对象" in title or "摘要" in title:
                t = re.sub(r"\s+", " ", c["text"])[:380]
                lines.append(f"[{c['cid']}] p={c['page']} | {c['path']}")
                lines.append(f"    {t}")
    out.write_text("\n".join(lines), encoding="utf-8")
    print("写出", out, "行", len(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
