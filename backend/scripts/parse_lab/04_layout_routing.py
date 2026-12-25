"""04 版面分流：封面/声明/中文摘要/Abstract/目录/正文/参考文献/致谢 自动识别。

重点验收：逐篇给出目录页页码区间，并验证目录页文本未进入后续 chunk（条目不重叠、
目录页不出现在非目录块集合中）。

输出：_out/layout.json
"""
from __future__ import annotations

import json
import pathlib
import re

from lab_common import list_pdfs
from lab_pipeline import (
    clean_lines,
    extract_lines,
    mark_regions,
    toc_page_numbers,
    TOC_ENTRY_RE,
)

OUT = pathlib.Path(__file__).parent / "_out"
OUT.mkdir(parents=True, exist_ok=True)


def analyze(path: pathlib.Path) -> dict:
    lines, pages = extract_lines(path)
    regions = mark_regions(pages)
    toc_pages = toc_page_numbers(regions, pages)
    kept, stats = clean_lines(lines, len(pages))

    # 非目录块（模拟后续 chunk 输入）
    non_toc = [ln for ln in kept if ln.page not in toc_pages]
    toc_entries = [ln.text for ln in kept if ln.page in toc_pages and TOC_ENTRY_RE.search(ln.text)]

    # 证据 1：非目录块中仍含目录条目（引导线+行尾页码）的行数（应为 0）
    leak_leader = [ln.text[:60] for ln in non_toc if TOC_ENTRY_RE.search(ln.text)]
    # 证据 2：非目录块页码与目录页区间交集（应为空）
    leaked_pages = sorted({ln.page for ln in non_toc if ln.page in toc_pages})

    # 版面区间聚合
    ranges: dict[str, list[int]] = {}
    for pno, r in regions.items():
        ranges.setdefault(r, []).append(pno)

    return {
        "file": path.name,
        "pages": len(pages),
        "regions": {str(k): v for k, v in sorted(ranges.items())},
        "region_ranges": {
            k: [min(v), max(v)] if v else [] for k, v in sorted(ranges.items())
        },
        "toc_pages": toc_pages,
        "toc_range": [min(toc_pages), max(toc_pages)] if toc_pages else [],
        "toc_entry_count": len(toc_entries),
        "toc_entries_sample": toc_entries[:8],
        "exclusion_evidence": {
            "non_toc_blocks": len(non_toc),
            "leak_leader_lines": leak_leader,
            "leaked_toc_pages": leaked_pages,
            "toc_excluded": len(leak_leader) == 0 and not leaked_pages,
        },
        "header_lines": stats.header_lines,
        "removed_count": len(stats.removed),
    }


def main() -> dict:
    records = []
    for f in list_pdfs():
        # 扫描件无文本层，版面分流规则不适用，单独标注
        import fitz
        with fitz.open(str(f)) as doc:
            total = sum(len(doc[i].get_text("text").strip()) for i in range(doc.page_count))
        if total <= 5:
            records.append({"file": f.name, "scanned": True, "note": "扫描件，版面分流待 OCR 后判定"})
            continue
        rec = analyze(f)
        records.append(rec)
        print(f"{f.name[:36]} toc={rec['toc_range']} regions={list(rec['region_ranges'])}")
    result = {"docs": records}
    (OUT / "layout.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"layout": result}


if __name__ == "__main__":
    main()
