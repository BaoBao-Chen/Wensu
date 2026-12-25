# -*- coding: utf-8 -*-
import json, pathlib
rows = [json.loads(l) for l in pathlib.Path(r"F:\project\Wensu\backend\eval\results\recalibration_12\per_question.jsonl").read_text(encoding="utf-8").splitlines()]
ans = [q for q in rows if q["answerable"]]

# gold chunk score per question
print("== gold chunk 得分在 [0.24, 0.30) 的可答题 ==")
for q in ans:
    g = set(q["gold_chunk_ids"])
    for c in q["ranked"]:
        if c["chunk_id"] in g:
            if 0.24 <= c["score"] < 0.30:
                print(f"  {q['id']} gold_score={c['score']:.3f} rank={q['ranked'].index(c)+1} {q['question'][:46]}")
            break

print("\n== 0.24 准入但 0.30 挡掉的低分证据块（可答题）==")
noise = 0
for q in ans:
    low = [c for c in q["ranked"] if 0.24 <= c["score"] < 0.30]
    if low:
        noise += len(low)
        print(f"  {q['id']} 低分块 {len(low)} 条: " + ", ".join(f"{c['score']:.3f}/{c['section_title'][:12]}" for c in low))
print("  合计低分块:", noise)

print("\n== 0.24 vs 0.30 各题 kept 条数差 ==")
for q in ans:
    k24 = [c for c in q["ranked"] if c["score"] >= 0.24][:6]
    k30 = [c for c in q["ranked"] if c["score"] >= 0.30][:6]
    if len(k24) != len(k30):
        g = set(q["gold_chunk_ids"])
        in24 = bool(g & {c["chunk_id"] for c in k24})
        in30 = bool(g & {c["chunk_id"] for c in k30})
        print(f"  {q['id']} kept24={len(k24)} kept30={len(k30)} gold_in24={in24} gold_in30={in30}")
