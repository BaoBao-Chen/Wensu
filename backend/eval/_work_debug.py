# -*- coding: utf-8 -*-
import json, pathlib
p = pathlib.Path(r"F:\project\Wensu\backend\eval\results\recalibration_12\per_question.jsonl")
rows = [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
print("n=", len(rows))
for q in rows[:6]:
    print("="*80)
    print(q["id"], q["type"], "ans=", q["answerable"], "channel=", q["channel"])
    print("question:", q["question"][:80])
    print("gold_chunk:", q["gold_chunk_ids"][:3], "gold_sec:", q["gold_section_keys"][:2])
    print("chunk hit@6:", q["chunk"].get("hit@6"), "section hit@6:", q["section"].get("hit@6"))
    for c in q["ranked"][:6]:
        print(f"  {c['score']:.3f} {c['doc_id'][:8]} {c['section_title'][:20]} {c['chunk_id'][:10]}")
