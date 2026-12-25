"""06 章节层级识别：第X章 / Chapter I / 1.1 / 1.1.1 三级章节树。

输出每篇：章节数、首/末标题、层级分布、识别失败原因；目录页与摘要等前置页不计入章节树。

输出：_out/section_tree.json
"""
from __future__ import annotations

import json
import pathlib
from typing import List, Optional

import fitz

from lab_common import list_pdfs, normalize
from lab_pipeline import clean_lines, extract_lines, heading_level, mark_regions, toc_page_numbers

OUT = pathlib.Path(__file__).parent / "_out"
OUT.mkdir(parents=True, exist_ok=True)


def build_tree(headings: list[dict]) -> list[dict]:
    """按层级挂父子，返回带 path 的节点列表。"""
    stack: list[dict] = []
    nodes: list[dict] = []
    for h in headings:
        while stack and stack[-1]["level"] >= h["level"]:
            stack.pop()
        parent = stack[-1] if stack else None
        h["parent"] = parent["title"] if parent else None
        h["path"] = " > ".join(p["title"] for p in stack) + (" > " if stack else "") + h["title"]
        nodes.append(h)
        stack.append(h)
    return nodes


def analyze(path: pathlib.Path) -> dict:
    lines, pages = extract_lines(path)
    regions = mark_regions(pages)
    toc_pages = set(toc_page_numbers(regions, pages))
    kept, _ = clean_lines(lines, len(pages))

    # 正文字号中位数（取长度 >15 的行字号众数/中位）
    sizes = sorted(ln.size for ln in kept if len(ln.text) > 15 and ln.size > 0)
    body_size = sizes[len(sizes) // 2] if sizes else 0.0

    # 前置页（封面/声明/摘要/Abstract）不计入章节树
    front = {"cover", "declaration", "abstract_cn", "abstract_en"}
    headings: list[dict] = []
    for ln in kept:
        if ln.page in toc_pages or regions[ln.page] in front:
            continue
        lvl = heading_level(ln.text, ln.size, body_size)
        if lvl:
            headings.append({"level": lvl, "title": normalize(ln.text), "page": ln.page,
                             "size": ln.size})

    # 去重（同页同标题重复行）
    seen = set()
    uniq: list[dict] = []
    for h in headings:
        key = (h["page"], h["title"])
        if key in seen:
            continue
        seen.add(key)
        uniq.append(h)
    headings = uniq
    nodes = build_tree(headings)

    level1 = [h for h in headings if h["level"] == 1]
    level2 = [h for h in headings if h["level"] == 2]
    level3 = [h for h in headings if h["level"] == 3]

    failure: Optional[str] = None
    if not level1:
        failure = "未识别到任何一级标题（第X章/Chapter/顶级编号）"
    elif not level2 and not level3:
        failure = "只识别到一级标题，缺少 1.1 / 1.1.1 子节"

    return {
        "file": path.name,
        "pages": len(pages),
        "section_count": len(nodes),
        "level1_count": len(level1),
        "level2_count": len(level2),
        "level3_count": len(level3),
        "first_heading": headings[0]["title"] if headings else None,
        "last_heading": headings[-1]["title"] if headings else None,
        "first_page": headings[0]["page"] if headings else None,
        "last_page": headings[-1]["page"] if headings else None,
        "failure": failure,
        "headings": nodes,
    }


def main() -> dict:
    records = []
    for f in list_pdfs():
        with fitz.open(str(f)) as doc:
            total = sum(len(doc[i].get_text("text").strip()) for i in range(doc.page_count))
        if total <= 5:
            records.append({"file": f.name, "scanned": True, "failure": "扫描件，章节识别待 OCR 后进行"})
            continue
        rec = analyze(f)
        records.append(rec)
        print(f"{f.name[:34]} 节数={rec['section_count']} L1={rec['level1_count']} "
              f"L2={rec['level2_count']} L3={rec['level3_count']} 首={rec['first_heading']}")
    result = {"docs": records}
    (OUT / "section_tree.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"section_tree": result}


if __name__ == "__main__":
    main()
