# -*- coding: utf-8 -*-
"""一次性盘点：现有两个题集的题型分布、doc_id 覆盖、id 段、字段差异。"""
from __future__ import annotations
import json
from collections import Counter, defaultdict
from pathlib import Path

DATA = Path(__file__).resolve().parent / "datasets"


def load(name: str):
    rows = []
    with open(DATA / name, encoding="utf-8") as fp:
        for line in fp:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


for fname in ["eval_qa.jsonl", "eval_qa_scanned.jsonl"]:
    rows = load(fname)
    print("=" * 70)
    print(fname, "题数=", len(rows))
    print("题型分布:", dict(Counter(r["type"] for r in rows)))
    print("answerable:", dict(Counter(str(r["answerable"]) for r in rows)))
    doc_counter = Counter()
    doc_names = {}
    for r in rows:
        for d in r.get("gold_doc_ids") or []:
            doc_counter[d] += 1
        for ev in r.get("gold_evidence") or []:
            doc_names[ev.get("doc_id")] = ev.get("section_title") or ""
    print("覆盖文档数:", len(doc_counter))
    for d, n in sorted(doc_counter.items()):
        print(f"  {d}  {n}")
    ids = [r["id"] for r in rows]
    print("id 首/尾:", ids[0], ids[-1])
    # 字段集合
    keys = Counter()
    for r in rows:
        for k in r:
            keys[k] += 1
    print("字段:", dict(keys))
    # 各类型样例
    by_type = defaultdict(list)
    for r in rows:
        by_type[r["type"]].append(r)
    for t, lst in by_type.items():
        print("-" * 50)
        print(f"[{t}] {len(lst)} 条，样例:")
        for r in lst[:3]:
            print(f"  {r['id']} | docs={r.get('gold_doc_ids')} | ans={r.get('gold_answer')!r}")
            print(f"    Q: {r['question']}")
