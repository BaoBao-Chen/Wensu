# -*- coding: utf-8 -*-
"""新增题检索自校验：每题 query 走检索，gold chunk 必须进入 top-20，否则记录丢弃原因。"""
from __future__ import annotations
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from eval.retrieval import build_scorer, RetrievalConfig  # noqa: E402

COLLECTION = "thesis_v2_bge_m3"
HERE = Path(__file__).resolve().parent


def main() -> int:
    resolved = json.loads((HERE / "_work_newqa_resolved.json").read_text(encoding="utf-8"))
    scorer = build_scorer()
    cfg = RetrievalConfig(name="probe", collection=COLLECTION, top_k=20, rerank_top_k=20)
    report = []
    for q in resolved:
        entry = {"id": q["id"], "type": q["type"], "question": q["question"],
                 "answerable": q["answerable"], "pass": None, "detail": ""}
        if not q["answerable"]:
            entry["pass"] = True
            entry["detail"] = "无答案负样本，无 gold 校验"
            report.append(entry)
            continue
        gold_ids = [r["chunk_id"] for r in q.get("resolved", [])]
        outcome = scorer.rank(q["question"], cfg)
        got_ids = [h.chunk_id for h in outcome.ranked]
        ranks = {g: (got_ids.index(g) + 1 if g in got_ids else None) for g in gold_ids}
        missing = [g for g, r in ranks.items() if r is None]
        if missing:
            entry["pass"] = False
            entry["detail"] = f"未命中 top20: {missing}; 命中位次={ranks}"
        else:
            entry["pass"] = True
            entry["detail"] = f"命中位次={ranks}"
        report.append(entry)
        print(f"[{q['id']}] {'PASS' if entry['pass'] else 'FAIL'} {entry['detail']}")

    (HERE / "_work_retrieval_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    n_pass = sum(1 for r in report if r["pass"])
    n_drop = len(report) - n_pass
    print("=" * 70)
    print(f"answerable+负样本 总数={len(report)} 通过={n_pass} 丢弃={n_drop}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
