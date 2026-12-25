"""01 语料初筛：12 篇论文逐篇判定文本层 / 扫描件，记录页数、字符量、首尾页文本。

输出：lab_dir/_out/probe.json（被 run_all.py 汇总进 parse_lab_stats.json）
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import fitz
import pdfplumber

from lab_common import DELIVER_DIR, list_pdfs, normalize

SAMPLE_HEAD = 4
SAMPLE_TAIL = 2


def sample_indices(n: int) -> list[int]:
    idx = set(range(min(SAMPLE_HEAD, n)))
    if n > 12:
        mid = n // 2
        idx.update({mid - 1, mid})
    idx.update(range(max(0, n - SAMPLE_TAIL), n))
    return sorted(i for i in idx if 0 <= i < n)


def probe(path: Path) -> dict:
    rec: dict = {
        "file": path.name,
        "size_mb": round(path.stat().st_size / 1024 / 1024, 2),
        "pages": None,
        "scanned": None,
        "chars_fitz": 0,
        "chars_per_page": 0.0,
        "chars_plumber_sample": 0,
        "text_page_ratio": 0.0,
        "first_page_text": "",
        "last_page_text": "",
        "error": None,
    }
    try:
        with fitz.open(str(path)) as doc:
            n = doc.page_count
            rec["pages"] = n
            total = 0
            for i in range(n):
                total += len(doc[i].get_text("text").strip())
            rec["chars_fitz"] = total
            rec["chars_per_page"] = round(total / max(1, n), 1)
            rec["first_page_text"] = normalize(doc[0].get_text("text"))[:200]
            rec["last_page_text"] = normalize(doc[-1].get_text("text"))[:200]
            rec["scanned"] = total <= 5
        # pdfplumber 采样复核（与编排方初筛口径一致）
        with pdfplumber.open(str(path)) as pdf:
            n = len(pdf.pages)
            idxs = sample_indices(n)
            text_pages = 0
            chars = 0
            for i in idxs:
                t = pdf.pages[i].extract_text() or ""
                chars += len(t)
                if len(t.strip()) >= 80:
                    text_pages += 1
            rec["chars_plumber_sample"] = chars
            rec["text_page_ratio"] = round(text_pages / max(1, len(idxs)), 2)
        if rec["scanned"] is None:
            rec["scanned"] = rec["chars_plumber_sample"] < 120
    except Exception as exc:  # noqa: BLE001
        rec["error"] = f"{type(exc).__name__}: {exc}"
    return rec


def main() -> dict:
    records = []
    for f in list_pdfs():
        t0 = time.perf_counter()
        rec = probe(f)
        rec["probe_sec"] = round(time.perf_counter() - t0, 2)
        records.append(rec)
        flag = "SCAN" if rec["scanned"] else "TEXT"
        print(f"[{flag}] pages={rec['pages']} chars={rec['chars_fitz']} {f.name[:42]}")
    out = DELIVER_DIR / "_out"
    out.mkdir(parents=True, exist_ok=True)
    (out / "probe.json").write_text(
        json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return {"probe": records}


if __name__ == "__main__":
    main()
