# -*- coding: utf-8 -*-
"""把 chunk dump 按文档拆成可读 txt，便于人工反推出题。"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "eval" / "results" / "scanned_chunks_dump.jsonl"
OUT = ROOT / "eval" / "results" / "dump_by_doc"
OUT.mkdir(parents=True, exist_ok=True)

DOCS = ["b9f6984397e5", "4556c3ac35cb", "dcc566739fc2", "fa6512869e40"]

def main() -> None:
    rows = {d: [] for d in DOCS}
    for line in SRC.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        j = json.loads(line)
        rows[j["doc_id"]].append(j)
    for d, items in rows.items():
        items.sort(key=lambda c: (int(c["page_start"] or 0), c["chunk_id"]))
        lines = []
        for i, c in enumerate(items, 1):
            lines.append(f"### [{i}] chunk_id={c['chunk_id']} page={c['page_start']}")
            lines.append(f"section_id={c['section_id']}")
            lines.append(f"section_title={c['section_title']}")
            lines.append(f"section_path={c['section_path']}")
            lines.append(c["text"])
            lines.append("")
        (OUT / f"{d}.txt").write_text("\n".join(lines), encoding="utf-8")
        print(d, len(items), "->", OUT / f"{d}.txt")

if __name__ == "__main__":
    main()
