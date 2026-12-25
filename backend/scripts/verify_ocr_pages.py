"""离线 OCR 抽样核对:随机抽页渲染 PDF 位图,读取对应落盘 markdown,输出 CSV/JSON 待核清单。

用途(离线数据准备,不接入在线链路):
- 按固定种子随机抽样,保证 4 篇都覆盖;渲染该页位图 PNG,提取 OCR markdown 首行/前几行;
- 人工(或后续多模态)对照位图与 markdown 填写 ``match`` / ``image_first_line``,
  结果落到 CSV + JSON,供 ``云端OCR实测报告.md`` 引用。

用法:
    python scripts/verify_ocr_pages.py                 # 默认抽 10 页
    python scripts/verify_ocr_pages.py --sample 10 --seed 20261225
    python scripts/verify_ocr_pages.py --doc b9f6984397e5

说明:
- 扫描件 PDF 无文本层,无法做程序文本比对;``match`` 初始为 ``pending``,核对后回填。
- 位图与 CSV/JSON 落在 ``backend/data/ocr/_verify/``,不改动 ``backend/app/**``。
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import sys
from pathlib import Path
from typing import Any

import fitz

ROOT = Path(__file__).resolve().parent.parent
CORPUS_DIR = ROOT / "data" / "corpus" / "theses"
OCR_DIR = ROOT / "data" / "ocr"

DOCS: list[dict[str, str]] = [
    {"doc_id": "b9f6984397e5", "filename": "基于LabVIEW的电机实验系统研究与设计_林爽.pdf"},
    {"doc_id": "4556c3ac35cb", "filename": "形貌可控纳米TiO_2的制备及光催化性能_赵静贤.pdf"},
    {"doc_id": "dcc566739fc2", "filename": "面向对象的电动助力转向系统仿真分析_董亮.pdf"},
    {"doc_id": "fa6512869e40", "filename": "高等教育大众化背景下大学生的择业观研究_宋林艳.pdf"},
]


def markdown_path(doc_id: str, page: int) -> Path:
    return OCR_DIR / doc_id / f"page_{page:04d}.md"


def first_lines(md_text: str, k: int = 3) -> list[str]:
    lines = [ln.strip() for ln in md_text.splitlines() if ln.strip()]
    return lines[:k]


def pick_pages(page_count: int, rng: random.Random, n: int) -> list[int]:
    """避开封面/封底:页码范围 [3, page_count-2],1-based。"""
    lo, hi = 3, page_count - 2
    if hi < lo:
        lo, hi = 1, page_count
    pool = list(range(lo, hi + 1))
    rng.shuffle(pool)
    return sorted(pool[:n])


def main() -> int:
    parser = argparse.ArgumentParser(description="OCR 抽样核对清单生成")
    parser.add_argument("--doc", help="只核对指定 doc_id")
    parser.add_argument("--sample", type=int, default=10, help="抽样总页数,默认 10")
    parser.add_argument("--seed", type=int, default=20261225)
    parser.add_argument("--out", default=str(OCR_DIR / "_verify"))
    parser.add_argument("--dpi", type=int, default=110)
    args = parser.parse_args()

    rng = random.Random(args.seed)
    docs = DOCS
    if args.doc:
        docs = [d for d in DOCS if d["doc_id"] == args.doc]
        if not docs:
            raise SystemExit(f"注册表中找不到 doc_id={args.doc}")

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 每篇至少 1 页,其余名额随机分配
    per_doc: dict[str, int] = {d["doc_id"]: 1 for d in docs}
    remaining = max(0, args.sample - len(docs))
    for doc_id in rng.sample(list(per_doc.keys()), k=min(remaining, len(per_doc))):
        per_doc[doc_id] += 1
    if remaining > len(docs):  # 篇数少于名额时,继续随机追加
        extra = remaining - len(docs)
        for doc_id in rng.choices(list(per_doc.keys()), k=extra):
            per_doc[doc_id] += 1

    records: list[dict[str, Any]] = []
    for doc in docs:
        doc_id = doc["doc_id"]
        pdf = CORPUS_DIR / doc["filename"]
        fitz_doc = fitz.open(pdf)
        page_count = fitz_doc.page_count
        pages = pick_pages(page_count, rng, per_doc[doc_id])
        for page in pages:
            md_path = markdown_path(doc_id, page)
            md_text = md_path.read_text(encoding="utf-8") if md_path.is_file() else ""
            lines = first_lines(md_text)
            fitz_page = fitz_doc[page - 1]
            png_dir = out_dir / doc_id
            png_dir.mkdir(parents=True, exist_ok=True)
            png_path = png_dir / f"page_{page:04d}.png"
            fitz_page.get_pixmap(dpi=args.dpi).save(png_path)
            records.append({
                "doc_id": doc_id,
                "filename": doc["filename"],
                "page": page,
                "pdf_page_count": page_count,
                "markdown_exists": md_path.is_file(),
                "markdown_chars": len(md_text),
                "ocr_first_line": lines[0] if lines else "",
                "ocr_line_2": lines[1] if len(lines) > 1 else "",
                "ocr_line_3": lines[2] if len(lines) > 2 else "",
                "bitmap": str(png_path),
                "image_first_line": "",
                "match": "pending",
                "note": "",
            })
        fitz_doc.close()

    records.sort(key=lambda r: (r["doc_id"], r["page"]))
    json_path = out_dir / "verify_pages.json"
    csv_path = out_dir / "verify_pages.csv"
    json_path.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")

    fieldnames = list(records[0].keys())
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(records)

    print(f"抽样 {len(records)} 页 -> {csv_path}")
    for r in records:
        print(f"  {r['doc_id']} p{r['page']:04d} chars={r['markdown_chars']} first={r['ocr_first_line'][:30]!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
