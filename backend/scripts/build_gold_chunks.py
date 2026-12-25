"""G4-1：把评测集 gold_sections 映射成 gold section / chunk id

用法::

    python scripts/build_gold_chunks.py \
        --dataset "eval/datasets/eval_qa.jsonl" \
        --collection thesis_bge_m3 \
        --output eval/datasets/gold_chunks.jsonl

输出：JSONL，每题一行，含 ``gold_section_ids`` / ``gold_chunk_ids`` / ``method``；
同时打印覆盖率统计（32/32 命中、0 条空 gold 才算通过）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval.gold import build_gold, coverage_report, load_chunks, load_dataset


def main() -> int:
    ap = argparse.ArgumentParser(description="构建 gold chunk/section 映射")
    ap.add_argument("--dataset", required=True)
    ap.add_argument("--collection", default="thesis_bge_m3")
    ap.add_argument(
        "--output", default="eval/datasets/gold_chunks.jsonl"
    )
    ap.add_argument(
        "--include-unanswerable", action="store_true",
        help="不可答题也写进 gold（默认只写可答题）",
    )
    ap.add_argument("--json-stats", default=None, help="把覆盖统计写到 JSON")
    args = ap.parse_args()

    from app.core.vector_store import ChromaVectorStore

    dataset = load_dataset(args.dataset)
    store = ChromaVectorStore()
    chunks = load_chunks(store, args.collection)
    print(f"数据集 {len(dataset)} 条；collection {args.collection} 共 {len(chunks)} 个 chunk")

    gold = build_gold(dataset, chunks, only_answerable=not args.include_unanswerable)
    stats = coverage_report(gold)
    print(json.dumps(stats, ensure_ascii=False, indent=2))

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as fp:
        for row in gold:
            fp.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"已写入 {out}（{len(gold)} 行）")

    if args.json_stats:
        Path(args.json_stats).write_text(
            json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"统计已写入 {args.json_stats}")

    if stats["miss"]:
        print(f"[FAIL] {stats['miss']} 条 gold 为空：{stats['miss_ids']}")
        return 1
    print(f"[PASS] gold 覆盖率 {stats['mapped']}/{stats['total']}，0 条空 gold")
    return 0


if __name__ == "__main__":
    sys.exit(main())