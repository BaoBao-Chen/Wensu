# -*- coding: utf-8 -*-
"""汇总三段式标定产物，生成报告用 report_data.json（不调 LLM）"""
import json
from pathlib import Path

ROOT = Path("eval/results/three_stage")
OUT = ROOT / "report_data.json"

baseline = [json.loads(l) for l in (ROOT / "baseline_rows.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
cache = [json.loads(l) for l in (ROOT / "evidence_cache.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
ablation = json.loads((ROOT / "ablation.json").read_text(encoding="utf-8"))
rescue = json.loads((ROOT / "rescue.json").read_text(encoding="utf-8"))
layer1_sweep = json.loads((ROOT / "layer1_sweep.json").read_text(encoding="utf-8"))

b_by = {r["id"]: r for r in baseline}
c_by = {r["id"]: r for r in cache}

# 实际漏拒（不可答未被拒）明细
def missed(combo_key, cal="含扫描件"):
    m = ablation["ablation"][combo_key]["生产视角(含模型拒答)"][cal]
    return m["fn_ids"]  # 注：ablation 中 fn_ids 字段存的是被拒不可答 id

# 真实 FN = 不可答 - 被拒
def real_missed(combo_key, cal="含扫描件"):
    m = ablation["ablation"][combo_key]["生产视角(含模型拒答)"][cal]
    u = [r["id"] for r in cache if not r["answerable"] and (cal == "含扫描件" or not r["scanned"])]
    return [x for x in u if x not in m["fn_ids"]]

report = {
    "counts": {
        "total": len(cache),
        "answerable": sum(1 for r in cache if r["answerable"]),
        "unanswerable": sum(1 for r in cache if not r["answerable"]),
        "scanned_answerable": sum(1 for r in cache if r["answerable"] and r["scanned"]),
        "scanned_unanswerable": sum(1 for r in cache if not r["answerable"] and r["scanned"]),
        "nonscanned_answerable": sum(1 for r in cache if r["answerable"] and not r["scanned"]),
        "nonscanned_unanswerable": sum(1 for r in cache if not r["answerable"] and not r["scanned"]),
    },
    "real_missed": {
        combo: {cal: real_missed(combo, cal) for cal in ("含扫描件", "不含扫描件")}
        for combo in ablation["ablation"]
    },
    "baseline_fp_detail": ablation["baseline_fp"],
    "rescue": {
        "rescued_ids": rescue["rescued_ids"],
        "results": [
            {"id": r["id"], "type": r["type"], "before": r["before"]["refused_by"],
             "after_refused": r["after"]["refused"], "n_chunks": r["after"]["n_chunks"],
             "docs_matched": r["after"]["docs_matched"], "rescued": r["rescued"]}
            for r in rescue["results"]
        ],
    },
    "usage": {
        "baseline": json.loads((ROOT / "baseline_usage.json").read_text(encoding="utf-8")),
        "claim": json.loads((ROOT / "claim_usage.json").read_text(encoding="utf-8")),
        "rescue": rescue["usage"],
    },
}
OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(report["counts"], ensure_ascii=False))
print("real missed baseline:", report["real_missed"]["基线参照(gate+answer)"])
print("real missed L1+L3:", report["real_missed"]["L1+L3"])
