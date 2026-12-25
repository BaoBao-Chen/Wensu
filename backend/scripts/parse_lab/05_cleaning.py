"""05 文本清洗实测：页眉/页脚/页码/缺字乱码/重复运行标题 的识别与去除。

指标：清洗前后字符数、留存率、按原因分类的移除条数；≥3 篇给出 before/after 原文对照。
水印排查：跨页重复的浅灰文本（低饱和、重复率高），记录是否存在水印。

输出：_out/cleaning.json
"""
from __future__ import annotations

import json
import pathlib
import re
from collections import Counter

import fitz

from lab_common import list_pdfs, normalize
from lab_pipeline import clean_lines, extract_lines, PUA_RE

OUT = pathlib.Path(__file__).parent / "_out"
OUT.mkdir(parents=True, exist_ok=True)

# 选 3 篇做逐页 before/after 对照（工科/文科/英文各一）
SHOWCASE = {
    "64路厚膜混合集成开关模块的研制_朴现磊.pdf": [4, 9],
    "论微信对大学生思想政治教育的影响研究_李海清.pdf": [4, 11],
    "英语专业本科毕业论文文献综述体裁分析_张雅珺.pdf": [9, 14],
}


def watermark_scan(path: pathlib.Path) -> dict:
    """排查浅灰重复文本（水印候选）。"""
    gray_repeats: dict[str, set] = {}
    with fitz.open(str(path)) as doc:
        n = doc.page_count
        for page in doc:
            raw = page.get_text("dict")
            for block in raw.get("blocks", []):
                for ln in block.get("lines", []) or []:
                    for sp in ln.get("spans", []) or []:
                        txt = (sp.get("text") or "").strip()
                        if not txt or len(txt) > 40:
                            continue
                        color = sp.get("color", 0)
                        r, g, b = (color >> 16) & 255, (color >> 8) & 255, color & 255
                        if abs(r - g) < 12 and abs(g - b) < 12 and 140 <= r <= 235:
                            gray_repeats.setdefault(normalize(txt), set()).add(page.number)
    repeated = {t: len(p) for t, p in gray_repeats.items() if len(p) >= max(3, n * 0.4)}
    return {"watermark_candidates": repeated, "watermark_found": bool(repeated)}


def analyze(path: pathlib.Path) -> dict:
    lines, pages = extract_lines(path)
    kept, stats = clean_lines(lines, len(pages))

    reason_counter = Counter(r["reason"] for r in stats.removed)
    before = stats.before_chars
    after = stats.after_chars
    retention = round(after / before, 4) if before else 0.0

    # 正文留存校验：被移除行里不得出现完整正文长句（>40 字且带句读）
    body_drop = [
        r["text"] for r in stats.removed
        if len(r["text"]) > 40 and any(p in r["text"] for p in "。！？；")
    ]

    showcase: dict = {}
    if path.name in SHOWCASE:
        for pno in SHOWCASE[path.name]:
            raw = "\n".join(ln.text for ln in lines if ln.page == pno)
            aft = "\n".join(ln.text for ln in kept if ln.page == pno)
            showcase[f"p{pno}"] = {"before": normalize(raw)[:400], "after": normalize(aft)[:400]}

    wm = watermark_scan(path)
    return {
        "file": path.name,
        "pages": len(pages),
        "before_chars": before,
        "after_chars": after,
        "retention": retention,
        "removed_total": len(stats.removed),
        "removed_by_reason": dict(reason_counter),
        "body_sentence_dropped": body_drop,
        "header_lines": stats.header_lines,
        "watermark": wm,
        "showcase": showcase,
    }


def main() -> dict:
    records = []
    for f in list_pdfs():
        with fitz.open(str(f)) as doc:
            total = sum(len(doc[i].get_text("text").strip()) for i in range(doc.page_count))
        if total <= 5:
            records.append({"file": f.name, "scanned": True, "note": "扫描件，清洗待 OCR 后进行"})
            continue
        rec = analyze(f)
        records.append(rec)
        print(f"{f.name[:34]} 留存={rec['retention']} 移除={rec['removed_total']} "
              f"原因={rec['removed_by_reason']}")
    result = {"docs": records}
    (OUT / "cleaning.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"cleaning": result}


if __name__ == "__main__":
    main()
