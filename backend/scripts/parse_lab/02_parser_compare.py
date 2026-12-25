"""02 解析器对比：在同一批 8 篇文本层 PDF 上实测 pdfplumber / PyMuPDF(fitz) / pypdf。

指标：字符总数、中文字符数、乱码(U+FFFD)数、识别表格数、单篇耗时、缺字/乱码样例。
表格能力：pdfplumber 基于线框 find_tables；fitz 基于 find_tables；pypdf 无表格抽取 API。

输出：lab_dir/_out/parser_compare.json
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import fitz
import pdfplumber
from pypdf import PdfReader

from lab_common import cjk_count, list_pdfs, normalize

# 各解析器许可证（实测基准用；是否进 requirements 由编排方最终决定）
LICENSE = {
    "pdfplumber": {"license": "MIT", "note": "pdfminer.six 为 MIT；商用/毕设交付无 copyleft 约束"},
    "pymupdf": {"license": "AGPL-3.0", "note": "PyMuPDF 强制 AGPL-3.0；闭源/毕设未开源交付需商业授权，不能直接进 requirements"},
    "pypdf": {"license": "BSD-3-Clause", "note": "宽松许可，无 copyleft"},
}


def _plumber(path: Path) -> dict:
    t0 = time.perf_counter()
    chars = cjk = fffd = tables = 0
    sample = ""
    with pdfplumber.open(str(path)) as pdf:
        for pi, page in enumerate(pdf.pages):
            txt = page.extract_text() or ""
            chars += len(txt)
            cjk += cjk_count(txt)
            fffd += txt.count("\ufffd")
            try:
                finder = page.find_tables()
                tables += len(getattr(finder, "tables", finder) or [])
            except Exception:  # noqa: BLE001
                pass
            if not sample and len(txt.strip()) > 200:
                sample = normalize(txt)[:160]
    return {
        "chars": chars, "cjk": cjk, "fffd": fffd, "tables": tables,
        "seconds": round(time.perf_counter() - t0, 3), "sample": sample,
    }


def _fitz(path: Path) -> dict:
    t0 = time.perf_counter()
    chars = cjk = fffd = tables = 0
    sample = ""
    with fitz.open(str(path)) as doc:
        for page in doc:
            txt = page.get_text("text")
            chars += len(txt)
            cjk += cjk_count(txt)
            fffd += txt.count("\ufffd")
            try:
                finder = page.find_tables()
                tables += len(getattr(finder, "tables", finder) or [])
            except Exception:  # noqa: BLE001
                pass
            if not sample and len(txt.strip()) > 200:
                sample = normalize(txt)[:160]
    return {
        "chars": chars, "cjk": cjk, "fffd": fffd, "tables": tables,
        "seconds": round(time.perf_counter() - t0, 3), "sample": sample,
    }


def _pypdf(path: Path) -> dict:
    t0 = time.perf_counter()
    chars = cjk = fffd = 0
    sample = ""
    reader = PdfReader(str(path))
    for page in reader.pages:
        try:
            txt = page.extract_text() or ""
        except Exception:  # noqa: BLE001
            txt = ""
        chars += len(txt)
        cjk += cjk_count(txt)
        fffd += txt.count("\ufffd")
        if not sample and len(txt.strip()) > 200:
            sample = normalize(txt)[:160]
    return {
        "chars": chars, "cjk": cjk, "fffd": fffd, "tables": None,
        "seconds": round(time.perf_counter() - t0, 3), "sample": sample,
    }


def main() -> dict:
    docs: list[dict] = []
    text_pdfs = []
    for f in list_pdfs():
        with fitz.open(str(f)) as doc:
            total = sum(len(doc[i].get_text("text").strip()) for i in range(doc.page_count))
        if total > 5:
            text_pdfs.append(f)

    for f in text_pdfs:
        rec: dict = {"file": f.name, "parsers": {}}
        for name, fn in (("pdfplumber", _plumber), ("pymupdf", _fitz), ("pypdf", _pypdf)):
            try:
                rec["parsers"][name] = fn(f)
            except Exception as exc:  # noqa: BLE001
                rec["parsers"][name] = {"error": f"{type(exc).__name__}: {exc}"}
        # 缺字对比：以 fitz 的 CJK 为基准，其余解析器相对差值
        base = rec["parsers"].get("pymupdf", {}).get("cjk")
        if base:
            for name, m in rec["parsers"].items():
                if "cjk" in m:
                    m["cjk_gap_vs_fitz_pct"] = round(abs(m["cjk"] - base) / base * 100, 2)
        docs.append(rec)
        print(f"对比完成 {f.name[:38]}")

    # 汇总：字符量/耗时/表格数合计
    agg: dict = {}
    for name in ("pdfplumber", "pymupdf", "pypdf"):
        rows = [d["parsers"][name] for d in docs if "chars" in d["parsers"][name]]
        agg[name] = {
            "docs": len(rows),
            "chars_total": sum(r["chars"] for r in rows),
            "cjk_total": sum(r["cjk"] for r in rows),
            "fffd_total": sum(r["fffd"] for r in rows),
            "tables_total": sum(r["tables"] or 0 for r in rows),
            "seconds_total": round(sum(r["seconds"] for r in rows), 3),
            "license": LICENSE[name],
        }
    result = {"docs": docs, "aggregate": agg, "license": LICENSE}
    out = Path(__file__).parent / "_out"
    out.mkdir(parents=True, exist_ok=True)
    (out / "parser_compare.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return {"parser_compare": result}


if __name__ == "__main__":
    main()
