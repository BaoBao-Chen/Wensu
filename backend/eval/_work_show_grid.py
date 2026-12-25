# -*- coding: utf-8 -*-
import json, pathlib
p = pathlib.Path(r"F:\project\Wensu\backend\eval\results\recalibration_12\eval_results.json")
j = json.loads(p.read_text(encoding="utf-8"))
print("dataset:", j["dataset"]["total"], "answerable:", j["dataset"]["answerable"], "unanswerable:", j["dataset"]["unanswerable"])
print("by_type:", j["dataset"]["by_type"])
print()
hdr = f"{'gate':>5} {'k':>2} {'gold_in':>8} {'误拒':>8} {'拒答':>8} {'kept':>6} {'secMRR':>7} {'chMRR':>7} {'secR1':>7} {'secR3':>7} {'secR6':>7} {'chR1':>7} {'chR3':>7} {'chR6':>7}"
print(hdr)
for r in j["grid"]["rows"]:
    s, c = r["section"], r["chunk"]
    print(f"{r['gate']:>5} {r['rerank_top_k']:>2} {r['gold_in_kept_rate']:>8.4f} {r['answerable_gate_false_refusal_rate']:>8.4f} "
          f"{r['unanswerable_gate_refusal_rate']:>8.4f} {r['avg_kept']:>6.2f} {s['mrr']:>7.4f} {c['mrr']:>7.4f} "
          f"{s['recall@1']:>7.4f} {s['recall@3']:>7.4f} {s['recall@6']:>7.4f} "
          f"{c['recall@1']:>7.4f} {c['recall@3']:>7.4f} {c['recall@6']:>7.4f}")
