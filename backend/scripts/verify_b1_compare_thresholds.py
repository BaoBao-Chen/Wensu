"""B1（并入 G4-6）：对比服务的向量门槛三档回归

对 ``compare_vector_min_score`` 扫 0.25 / 0.30 / 0.35 三档，跑同一组文档
（默认 doc_03 vs doc_04、默认 5 个维度），输出每档的：
- 10 个对比格的 found 命中数
- 每格候选数与向量分区间
- 被门槛挡掉（note=citation_doc_mismatch / 未提及）的格子清单

用法::

    python scripts/verify_b1_compare_thresholds.py
    python scripts/verify_b1_compare_thresholds.py --docs doc_01 doc_03 --thresholds 0.25,0.30,0.35
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> int:
    ap = argparse.ArgumentParser(description="对比向量门槛三档回归")
    ap.add_argument("--docs", nargs="+", default=["doc_03", "doc_04"])
    ap.add_argument("--dims", nargs="*", default=[])
    ap.add_argument("--collection", default="thesis_bge_m3")
    ap.add_argument("--thresholds", default="0.25,0.30,0.35")
    ap.add_argument("--json-out", default="eval/results/compare_thresholds.json")
    args = ap.parse_args()

    from app.config import get_settings
    from app.services.compare_service import CompareService

    thresholds = [float(x) for x in args.thresholds.split(",") if x.strip()]
    tmpdir = tempfile.mkdtemp(prefix="cmp_b1_")
    rows: List[Dict[str, Any]] = []

    for th in thresholds:
        os.environ["COMPARE_VECTOR_MIN_SCORE"] = str(th)
        get_settings.cache_clear()
        service = CompareService(db_path=os.path.join(tmpdir, f"cmp_{int(th*100)}.db"))
        result = service.compare(
            doc_ids=args.docs,
            dimensions=args.dims or None,
            collection=args.collection,
        )
        matrix = result.get("matrix") or []
        cells = [c for row in matrix for c in row.get("cells") or []]
        found = sum(1 for c in cells if c.get("found"))
        scores = [
            float(c["citations"][0].get("vector_score") or 0.0)
            for c in cells
            if c.get("citations")
        ]
        missing = [
            f"{row.get('dimension')}/{c.get('doc_id')}"
            for row in matrix
            for c in row.get("cells") or []
            if not c.get("found")
        ]
        rows.append(
            {
                "threshold": th,
                "cells": len(cells),
                "found": found,
                "found_rate": round(found / len(cells), 4) if cells else 0.0,
                "citations": sum(len(c.get("citations") or []) for c in cells),
                "vector_score_min": round(min(scores), 4) if scores else None,
                "vector_score_max": round(max(scores), 4) if scores else None,
                "missing_cells": missing,
            }
        )
        print(
            f"阈值 {th:.2f}: found {found}/{len(cells)}，引用 {rows[-1]['citations']} 条，"
            f"向量分区间 {rows[-1]['vector_score_min']}~{rows[-1]['vector_score_max']}"
        )
        if missing:
            print(f"  未命中格：{missing}")

    get_settings.cache_clear()
    os.environ.pop("COMPARE_VECTOR_MIN_SCORE", None)

    out = Path(args.json_out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n明细已写入 {out}")

    md = Path(args.json_out).with_suffix(".md")
    lines = [
        "# 对比向量门槛三档（B1 / G4-6）",
        "",
        f"文档：{', '.join(args.docs)}；collection：{args.collection}",
        "",
        "| compare_vector_min_score | 命中格 | 命中率 | 引用条数 | 向量分区间 | 未命中格 |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r['threshold']:.2f} | {r['found']}/{r['cells']} | {r['found_rate']:.2f} | "
            f"{r['citations']} | {r['vector_score_min']}~{r['vector_score_max']} | "
            f"{', '.join(r['missing_cells']) or '无'} |"
        )
    md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Markdown 表格写入 {md}")
    return 0


if __name__ == "__main__":
    sys.exit(main())