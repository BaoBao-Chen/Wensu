# -*- coding: utf-8 -*-
"""三段式消融：单层 / 组合 × 两套口径 × claim 阈值扫描

输入：
- ``evidence_cache.jsonl``：题目口径与证据；
- ``baseline_rows.jsonl``：基线答案与 gate/answer 拒答；
- ``claim_rows.jsonl``：原子 claim 核验结果；
- ``layer1_sweep.json``：第 1 层参数扫描明细。

输出 ``ablation.json``：
- claim 阈值扫表（支持率 0.5/0.6/0.66/0.75/0.8 × 是否零 unsupported）；
- 七组消融（L1 / L2 / L3 / L1+L3 / L1+L2 / L1+L2+3 / 基线参照）× 两套口径；
- 每组 FN（漏拒不可答）与 FP（误伤可答）明细。

不调 LLM。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "eval/results/three_stage"

CLAIM_THRESHOLDS = [0.5, 0.6, 0.66, 0.75, 0.8]
UNSUPPORTED_FLAGS = [True, False]


def load_jsonl(path: Path) -> List[Dict[str, Any]]:
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def claim_refuse(
    claim: Optional[Dict[str, Any]], thr: float, reject_unsupported: bool
) -> bool:
    if not claim or not claim.get("parsed"):
        return False  # fail-open
    if claim["supported_ratio"] < thr:
        return True
    if reject_unsupported and claim["unsupported_count"] > 0:
        return True
    return False


def main() -> int:
    cache = {r["id"]: r for r in load_jsonl(OUT_DIR / "evidence_cache.jsonl")}
    baseline = {r["id"]: r for r in load_jsonl(OUT_DIR / "baseline_rows.jsonl")}
    claim_rows = {r["id"]: r for r in load_jsonl(OUT_DIR / "claim_rows.jsonl")}
    sweep = json.loads((OUT_DIR / "layer1_sweep.json").read_text(encoding="utf-8"))

    # 第 1 层默认参数（window=40, value=False）逐题结果，直接在缓存证据上复算
    from app.core.entity_attr_gate import EvidenceView, check_cooccurrence

    l1_by_id: Dict[str, Dict[str, Any]] = {}
    for qid, c in cache.items():
        views = [
            EvidenceView(
                text=ch["text"], doc_id=ch["doc_id"], doc_name=ch["doc_name"],
                section_title=ch["section_title"], section_path=ch["section_path"],
                score=ch["score"],
            )
            for ch in c["chunks"]
        ]
        res = check_cooccurrence(
            c["question"], views, window_chars=40, require_value_token=False,
            chunk_ids=[ch["chunk_id"] for ch in c["chunks"]],
        )
        l1_by_id[qid] = {"id": qid, "refused": res.refused, "detail": res.metric()}

    ids = list(cache.keys())
    rows: List[Dict[str, Any]] = []
    for qid in ids:
        c = cache[qid]
        b = baseline.get(qid, {})
        cl = claim_rows.get(qid, {})
        claim_metric = cl.get("claim") if not cl.get("claim_skipped") else None
        rows.append(
            {
                "id": qid,
                "answerable": c["answerable"],
                "scanned": c["scanned"],
                "question": c["question"],
                "gate3": b.get("refused_by") == "gate",
                "answer_refusal": b.get("refused_by") == "answer",
                "l1": bool(l1_by_id.get(qid, {}).get("refused")),
                "l1_detail": l1_by_id.get(qid, {}).get("detail"),
                "claim": claim_metric,
                "baseline_refused_by": b.get("refused_by"),
                "answer": b.get("answer", ""),
            }
        )

    def metrics(subset: List[Dict[str, Any]], refused: List[str]) -> Dict[str, Any]:
        refused_ids = set(refused)
        a = [r for r in subset if r["answerable"]]
        u = [r for r in subset if not r["answerable"]]
        fa = [r["id"] for r in a if r["id"] in refused_ids]
        fu = [r["id"] for r in u if r["id"] in refused_ids]
        return {
            "n_a": len(a), "n_u": len(u),
            "fp": len(fa), "fn": len(fu),
            "false_refusal_rate": round(len(fa) / len(a), 4) if a else 0.0,
            "refusal_rate": round(len(fu) / len(u), 4) if u else 0.0,
            "fp_ids": fa, "fn_ids": fu,
        }

    calibers = {
        "含扫描件": rows,
        "不含扫描件": [r for r in rows if not r["scanned"]],
    }

    # ---- claim 阈值扫表（L2 单层，production 视角含 answer 拒答）----
    claim_sweep: List[Dict[str, Any]] = []
    for thr in CLAIM_THRESHOLDS:
        for reject in UNSUPPORTED_FLAGS:
            entry: Dict[str, Any] = {"threshold": thr, "reject_unsupported": reject}
            for cname, subset in calibers.items():
                refused = [
                    r["id"] for r in subset
                    if r["answer_refusal"] or claim_refuse(r["claim"], thr, reject)
                ]
                entry[cname] = metrics(subset, refused)
            claim_sweep.append(entry)

    # ---- 七组消融；L2 取默认阈值 0.66 + 拒 unsupported ----
    def combo_refused(r: Dict[str, Any], l1: bool, l2: bool, l3: bool,
                       include_answer: bool, thr: float, reject: bool) -> bool:
        if include_answer and r["answer_refusal"]:
            return True
        if l3 and r["gate3"]:
            return True
        if l1 and r["l1"]:
            return True
        if l2 and claim_refuse(r["claim"], thr, reject):
            return True
        return False

    combos = {
        "L1 单层": dict(l1=True, l2=False, l3=False),
        "L2 单层": dict(l1=False, l2=True, l3=False),
        "L3 单层(分数闸)": dict(l1=False, l2=False, l3=True),
        "L1+L3": dict(l1=True, l2=False, l3=True),
        "L1+L2": dict(l1=True, l2=True, l3=False),
        "L1+L2+L3": dict(l1=True, l2=True, l3=True),
        "基线参照(gate+answer)": dict(l1=False, l2=False, l3=True),
    }

    ablation: Dict[str, Any] = {}
    for cname, flags in combos.items():
        ablation[cname] = {}
        for view in ("规则闸", "生产视角(含模型拒答)"):
            include_answer = view == "生产视角(含模型拒答)"
            ablation[cname][view] = {}
            for cal_name, subset in calibers.items():
                refused = [
                    r["id"] for r in subset
                    if combo_refused(r, include_answer=include_answer,
                                     thr=0.66, reject=True, **flags)
                ]
                ablation[cname][view][cal_name] = metrics(subset, refused)

    # ---- 基线误拒明细（可答但被 gate/answer 拒）----
    fp_baseline = [
        {"id": r["id"], "by": r["baseline_refused_by"], "question": r["question"],
         "answer": r["answer"][:160]}
        for r in rows if r["answerable"] and (r["gate3"] or r["answer_refusal"])
    ]

    # ---- 多文档合并救援后的口径：被救回的误拒不再计 FP ----
    rescue_path = OUT_DIR / "rescue.json"
    rescued_ids: set[str] = set()
    if rescue_path.exists():
        rescue = json.loads(rescue_path.read_text(encoding="utf-8"))
        rescued_ids = set(rescue.get("rescued_ids", []))

    def metrics_post_rescue(subset: List[Dict[str, Any]], refused: List[str]) -> Dict[str, Any]:
        m = metrics(subset, refused)
        fp_after = [x for x in m["fp_ids"] if x not in rescued_ids]
        m["fp_after_rescue"] = len(fp_after)
        m["fp_ids_after_rescue"] = fp_after
        m["false_refusal_rate_after_rescue"] = round(len(fp_after) / m["n_a"], 4) if m["n_a"] else 0.0
        return m

    post_rescue: Dict[str, Any] = {}
    for cname, flags in combos.items():
        post_rescue[cname] = {}
        for cal_name, subset in calibers.items():
            refused = [
                r["id"] for r in subset
                if combo_refused(r, include_answer=True, thr=0.66, reject=True, **flags)
            ]
            post_rescue[cname][cal_name] = metrics_post_rescue(subset, refused)

    out = {
        "claim_sweep": claim_sweep,
        "ablation": ablation,
        "post_rescue": post_rescue,
        "rescued_ids": sorted(rescued_ids),
        "baseline_fp": fp_baseline,
        "settings": {
            "claim_threshold": 0.66,
            "claim_reject_unsupported": True,
            "l1_window": 40,
            "l1_require_value_token": False,
            "evidence_min_score": 0.30,
            "rerank_top_k": 6,
        },
    }
    (OUT_DIR / "ablation.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # 控制台摘要
    for cname, views in ablation.items():
        prod = views["生产视角(含模型拒答)"]["含扫描件"]
        print(f"{cname}: 含扫描件 拒答 {prod['refusal_rate']} ({prod['fn']}/{prod['n_u']}) "
              f"误拒 {prod['false_refusal_rate']} ({prod['fp']}/{prod['n_a']})")
    print("\n基线误拒可答题：", [r["id"] for r in fp_baseline])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
