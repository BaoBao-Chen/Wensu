"""临时：渲染扫描件联系表，人工挑选 OCR 实测页（用完可删）。"""
from __future__ import annotations

import pathlib

import fitz
from PIL import Image, ImageDraw

CORPUS = pathlib.Path(r"F:\project\Wensu\backend\data\corpus\theses")
OUT = pathlib.Path(r"F:\project\Wensu\backend\scripts\parse_lab\_out\contact")
OUT.mkdir(parents=True, exist_ok=True)

SCANS = [
    "基于LabVIEW的电机实验系统研究与设计_林爽.pdf",
    "形貌可控纳米TiO_2的制备及光催化性能_赵静贤.pdf",
    "面向对象的电动助力转向系统仿真分析_董亮.pdf",
    "高等教育大众化背景下大学生的择业观研究_宋林艳.pdf",
]

for name in SCANS:
    doc = fitz.open(str(CORPUS / name))
    n = doc.page_count
    idxs = sorted(set([2, 5, 8, n // 4, n // 3, n // 2, 2 * n // 3, n - 3]))
    thumbs = []
    for i in idxs:
        pix = doc[i].get_pixmap(matrix=fitz.Matrix(0.5, 0.5))
        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        img.thumbnail((220, 300))
        canvas = Image.new("RGB", (220, 320), "white")
        canvas.paste(img, ((220 - img.width) // 2, 20))
        d = ImageDraw.Draw(canvas)
        d.text((6, 4), f"p{i+1}", fill="red")
        thumbs.append(canvas)
    cols = 4
    rows = (len(thumbs) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * 220, rows * 320), "white")
    for k, t in enumerate(thumbs):
        sheet.paste(t, ((k % cols) * 220, (k // cols) * 320))
    out = OUT / (name[:12] + ".jpg")
    sheet.save(out, quality=80)
    print(out, f"pages={n}")
    doc.close()
