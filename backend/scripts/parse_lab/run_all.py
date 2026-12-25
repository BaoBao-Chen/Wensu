"""一键复跑全部实测脚本，汇总统计 JSON 到交付目录。

用法：
    F:\\project\\smartkb-rag\\.venv\\Scripts\\python.exe run_all.py

输出：
    C:\\Users\\21372\\Desktop\\珲\\二次选型\\实测\\parse_lab_stats.json
"""
from __future__ import annotations

import json
import pathlib
import sys
import time

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE))

import importlib

OUT = pathlib.Path(r"C:\Users\21372\Desktop\珲\二次选型\实测")
OUT.mkdir(parents=True, exist_ok=True)

STEPS = [
    "01_corpus_probe",
    "02_parser_compare",
    "03_ocr_test",
    "03b_ocr_accuracy",
    "04_layout_routing",
    "05_cleaning",
    "06_section_tree",
    "07_chunking",
]


def main() -> None:
    merged: dict = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "steps": {}}
    for mod_name in STEPS:
        t0 = time.perf_counter()
        mod = importlib.import_module(mod_name)
        payload = mod.main()
        merged["steps"].update(payload)
        print(f"[run_all] {mod_name} 完成 ({time.perf_counter() - t0:.1f}s)")

    # 汇总逐篇一页纸表格数据
    merged["summary_table"] = build_summary(merged)
    (OUT / "parse_lab_stats.json").write_text(
        json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\n汇总写入 {OUT / 'parse_lab_stats.json'}")


def build_summary(merged: dict) -> list[dict]:
    probe = {r["file"]: r for r in merged["steps"]["probe"]}
    layout = {r["file"]: r for r in merged["steps"]["layout"]["docs"]}
    tree = {r["file"]: r for r in merged["steps"]["section_tree"]["docs"]}
    chunk = {r["file"]: r for r in merged["steps"]["chunking"]["docs"]}
    rows = []
    for fname, pr in probe.items():
        lo = layout.get(fname, {})
        tr = tree.get(fname, {})
        ck = chunk.get(fname, {})
        rows.append({
            "file": fname,
            "pages": pr["pages"],
            "scanned": pr["scanned"],
            "chars_fitz": pr["chars_fitz"],
            "toc_pages": lo.get("toc_pages", []),
            "toc_range": lo.get("toc_range", []),
            "section_count": tr.get("section_count"),
            "first_heading": tr.get("first_heading"),
            "last_heading": tr.get("last_heading"),
            "tree_failure": tr.get("failure"),
            "chunk_count": ck.get("chunk_count", 0),
            "chunk_len": ck.get("length"),
        })
    return rows


if __name__ == "__main__":
    main()
