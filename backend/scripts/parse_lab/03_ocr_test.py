"""03 扫描件 OCR 可行性实测：RapidOCR(onnxruntime, 中文模型) 在 2 篇扫描件上各抽 2 页。

链路：fitz 渲染位图(Matrix 2x) → numpy BGR → RapidOCR → 行文本/置信度；
页码回溯：渲染自 PDF 第 page 页（1-based），结果元数据带 page 字段，可回溯原 PDF。

输出：_out/ocr/<doc>_p<page>.txt / .png 与 ocr_result.json
"""
from __future__ import annotations

import json
import pathlib
import time

import fitz
import numpy as np
from PIL import Image
from rapidocr_onnxruntime import RapidOCR

CORPUS = pathlib.Path(r"F:\project\Wensu\backend\data\corpus\theses")
OUT = pathlib.Path(__file__).parent / "_out" / "ocr"
OUT.mkdir(parents=True, exist_ok=True)

# 人工从联系表选定：正文密集页 + 含框图/公式/曲线图页
PICKS = {
    "基于LabVIEW的电机实验系统研究与设计_林爽.pdf": [26, 39],
    "形貌可控纳米TiO_2的制备及光催化性能_赵静贤.pdf": [24, 36],
}

ZOOM = 2.0


def render_page(doc, i: int) -> tuple[np.ndarray, Image.Image, float]:
    t0 = time.perf_counter()
    pix = doc[i].get_pixmap(matrix=fitz.Matrix(ZOOM, ZOOM))
    img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
    arr = np.array(img)[:, :, ::-1]  # RGB -> BGR
    return arr, img, time.perf_counter() - t0


def main() -> dict:
    ocr = RapidOCR()
    results: list[dict] = []
    for name, pages in PICKS.items():
        doc = fitz.open(str(CORPUS / name))
        for pno in pages:
            i = pno - 1
            arr, img, render_sec = render_page(doc, i)
            png = OUT / f"{name[:10]}_p{pno}.png"
            img.save(png)
            t0 = time.perf_counter()
            result, elapse = ocr(arr)
            ocr_sec = time.perf_counter() - t0
            lines = []
            scores = []
            if result:
                for box, text, score in result:
                    lines.append(text)
                    scores.append(float(score))
            text = "\n".join(lines)
            (OUT / f"{name[:10]}_p{pno}.txt").write_text(text, encoding="utf-8")
            rec = {
                "file": name,
                "page": pno,  # 1-based，回溯原 PDF 页
                "render_sec": round(render_sec, 3),
                "ocr_sec_wall": round(ocr_sec, 3),
                "ocr_elapse_lib": [round(x, 3) for x in (elapse or [])],
                "line_count": len(lines),
                "char_count": len(text),
                "avg_score": round(sum(scores) / len(scores), 3) if scores else None,
                "min_score": round(min(scores), 3) if scores else None,
                "text_preview": text[:300],
                "png": str(png),
                "txt": str(OUT / f"{name[:10]}_p{pno}.txt"),
            }
            results.append(rec)
            print(f"{name[:24]} p{pno} lines={len(lines)} chars={len(text)} "
                  f"ocr={rec['ocr_sec_wall']}s score={rec['avg_score']}")
        doc.close()
    out = {"picks": PICKS, "pages": results}
    (OUT / "ocr_result.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ocr": out}


if __name__ == "__main__":
    main()
