# -*- coding: utf-8 -*-
import json, pathlib
rows = [json.loads(l) for l in pathlib.Path(r"F:\project\Wensu\backend\eval\results\recalibration_12\per_question.jsonl").read_text(encoding="utf-8").splitlines()]
ans = [q for q in rows if q["answerable"]]
una = [q for q in rows if not q["answerable"]]

print("== 不可答 top1 score 分布 ==")
for q in sorted(una, key=lambda x: x["max_score"]):
    print(f"  {q['id']} max={q['max_score']:.4f}")

print("\n== 门槛扫描（不可答拒答 / 可答误拒）==")
for gate in [0.24, 0.27, 0.30, 0.33, 0.36, 0.40, 0.45, 0.50, 0.60, 0.70, 0.80, 0.90, 0.95, 0.98]:
    ref = sum(1 for q in una if q["max_score"] < gate)
    fr = sum(1 for q in ans if not any(c["score"] >= gate for c in q["ranked"]))
    print(f"  gate={gate:.2f} 不可答拒答={ref}/{len(una)}={ref/len(una):.3f} 可答误拒={fr}/{len(ans)}={fr/len(ans):.3f}")

print("\n== 可答：gold chunk 在排序中的位置与得分 ==")
import statistics
gold_rank, gold_score, top1_score = [], [], []
for q in ans:
    ids = set(q["gold_chunk_ids"])
    for i, c in enumerate(q["ranked"]):
        if c["chunk_id"] in ids:
            gold_rank.append(i + 1)
            gold_score.append(c["score"])
            break
    top1_score.append(q["ranked"][0]["score"] if q["ranked"] else 0.0)
print("  gold 命中 top1/3/6:", sum(r<=1 for r in gold_rank), sum(r<=3 for r in gold_rank), sum(r<=6 for r in gold_rank), "/", len(ans))
print("  gold score: median=", round(statistics.median(gold_score),3), "min=", round(min(gold_score),3), "p25=", round(sorted(gold_score)[len(gold_score)//4],3))
print("  top1 score: median=", round(statistics.median(top1_score),3))

# 误拒题目
print("\n== gate=0.30 下误拒的可答题 ==")
for q in ans:
    if not any(c["score"] >= 0.30 for c in q["ranked"]):
        print(f"  {q['id']} {q['type']} max={q['max_score']:.3f} {q['question'][:50]}")

# 分块：旧 104 vs 扫描 32
print("\n== 分来源检索指标 ==")
for label, pred in [("旧文本层", lambda q: q["id"].startswith("Q")), ("扫描件", lambda q: q["id"].startswith("S"))]:
    sub = [q for q in ans if pred(q)]
    mrr = [q["chunk"]["mrr"] for q in sub]
    r6 = [q["chunk"]["recall@6"] for q in sub]
    smrr = [q["section"]["mrr"] for q in sub]
    sr6 = [q["section"]["recall@6"] for q in sub]
    print(f"  {label} n={len(sub)} chunkMRR={statistics.mean(mrr):.4f} chunkR6={statistics.mean(r6):.4f} secMRR={statistics.mean(smrr):.4f} secR6={statistics.mean(sr6):.4f}")
