# -*- coding: utf-8 -*-
import json, pathlib
j = json.loads(pathlib.Path(r"F:\project\Wensu\backend\eval\results\recalibration_12\eval_results.json").read_text(encoding="utf-8"))

print("== dataset ==")
print(json.dumps(j["dataset"], ensure_ascii=False, indent=1))

print("\n== grid markdown ==")
print("| gate | k | gold_in | 误拒 | 拒答 | avg_kept | secMRR | chMRR | secR@6 | chR@6 |")
print("|---|---|---|---|---|---|---|---|---|---|")
for r in j["grid"]["rows"]:
    print(f"| {r['gate']} | {r['rerank_top_k']} | {r['gold_in_kept_rate']:.4f} | {r['answerable_gate_false_refusal_rate']:.4f} | {r['unanswerable_gate_refusal_rate']:.4f} | {r['avg_kept']} | {r['section']['mrr']:.4f} | {r['chunk']['mrr']:.4f} | {r['section']['recall@6']:.4f} | {r['chunk']['recall@6']:.4f} |")

print("\n== by_type @0.30/6 ==")
def g(d, k):
    return d.get(k) if isinstance(d, dict) else None

for t, gates in j["by_type"].items():
    d = gates["0.3"]["6"]
    print(f"{t}: n={d['n']} ans={d['n_answerable']} una={d['n_unanswerable']} gold_in={d['gold_in_kept_rate']:.4f} 误拒={d['answerable_gate_false_refusal_rate']:.4f} secR6={g(d['section'],'recall@6')} chR6={g(d['chunk'],'recall@6')}")

print("\n== by_doc @0.30/6 ==")
for d, gates in sorted(j["by_doc"].items()):
    dd = gates["0.3"]["6"]
    print(f"{d}: n={dd['n']} ans={dd['n_answerable']} gold_in={dd['gold_in_kept_rate']:.4f} secR6={g(dd['section'],'recall@6')} chR6={g(dd['chunk'],'recall@6')}")
