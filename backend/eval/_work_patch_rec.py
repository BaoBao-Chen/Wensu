# -*- coding: utf-8 -*-
"""把 eval_results.json 的最终推荐固定为 0.30/6，并记录被否决的纯 gold_in 最优点 0.24/6。"""
import json, pathlib

p = pathlib.Path(r"F:\project\Wensu\backend\eval\results\recalibration_12\eval_results.json")
j = json.loads(p.read_text(encoding="utf-8"))
rows = j["grid"]["rows"]
row306 = next(r for r in rows if r["gate"] == 0.30 and r["rerank_top_k"] == 6)
row246 = next(r for r in rows if r["gate"] == 0.24 and r["rerank_top_k"] == 6)

j["recommendation"] = {
    "evidence_min_score": 0.30,
    "rerank_top_k": 6,
    "constraint": "不可答门槛拒答率 ≥0.95；可行组合中先最小化可答门槛误拒，再最大化 gold 进 prompt；截断条数偏好 6",
    "constraint_satisfied": False,
    "constraint_note": "网格内所有组合门槛拒答率均为 0.7778（21/27），≥0.95 的门槛约束在本批语料上无法由 evidence_min_score 单独满足；6 道不可答题重排得分 ≥0.978，需模型侧拒答兜底。",
    "rationale": (
        "0.30/6 下 gold 进 prompt 0.8349、可答门槛误拒 0.0183（2/109），章节 MRR 0.8072 / Recall@6 0.8780、"
        "chunk MRR 0.7416 / Recall@6 0.8275。纯 gold_in 最优的 0.24/6 仅多救回 1 条边界跨文档 gold（Q077，得分 0.244），"
        "却把 53 条 0.24–0.30 的低分块（参考文献/Abstract/正文根节点/相邻章节）纳入 45 个 prompt；0.33/0.36 会丢 2 条 gold 且无拒答/误拒收益；"
        "k=4/6/8 的 gold_in 相同，k=6 在召回与上下文长度间折中。故沿用 0.30/6。"
    ),
    "alternatives": {
        "pure_gold_in_optimum": {"gate": 0.24, "rerank_top_k": 6, "metrics": {
            "gold_in_kept_rate": row246["gold_in_kept_rate"],
            "answerable_gate_false_refusal_rate": row246["answerable_gate_false_refusal_rate"],
            "avg_kept": row246["avg_kept"],
        }, "rejected_reason": "多纳入 53 条低分噪声块，仅多 1 条边界 gold，不采纳"},
        "high_gate": {"gate": 0.36, "rerank_top_k": 6, "metrics": {
            "gold_in_kept_rate": next(r for r in rows if r["gate"] == 0.36 and r["rerank_top_k"] == 6)["gold_in_kept_rate"],
            "rejected_reason": "gold_in 降至 0.8257，拒答/误拒无改善"}},
    },
    "metrics": row306,
    "refractory_unanswerable": j["recommendation"]["refractory_unanswerable"],
}
p.write_text(json.dumps(j, ensure_ascii=False, indent=2), encoding="utf-8")
print("[OK] recommendation patched: 0.30/6")
