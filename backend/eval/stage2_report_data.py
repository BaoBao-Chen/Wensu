# -*- coding: utf-8 -*-
"""汇总报告所需的统计数据：分布、分分支阈值扫表、FP/FN 明细、费用。

读取：
- retrieval-only 探针：eval/results/calib_base|calib_scanned/per_question.jsonl（S1/S2/S3）
- 真实生成结果：eval/results/stage2/answer_rows.jsonl（标签 + S4 + 拒答判定）
- 分支映射：branch_stats_31docs.json

输出：eval/results/stage2/report_data.json
"""
from __future__ import annotations

import json
import statistics
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "eval" / "results" / "stage2"
BRANCH_STATS = Path(r"C:\Users\21372\Desktop\珲\二次选型\实测\branch_stats_31docs.json")

# 人工复核确认的标签漂移题：语料扩到 31 篇后实际可答（旧 12 篇时期的陷阱题），
# 计算真口径指标时从不可答分子/分母中剔除；评测集标签按约束不回写。
DRIFT_IDS = {"Q089", "Q090", "Q091", "Q092"}


def load_jsonl(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def percentile(values: List[float], p: float) -> float:
    if not values:
        return 0.0
    values = sorted(values)
    k = (len(values) - 1) * p / 100
    lo = int(k)
    hi = min(lo + 1, len(values) - 1)
    if lo == hi:
        return round(values[lo], 4)
    return round(values[lo] + (values[hi] - values[lo]) * (k - lo), 4)


def metrics(refused: List[bool], answerable: List[bool]) -> Dict[str, Any]:
    tp = fp = fn = tn = 0
    for r, a in zip(refused, answerable):
        if r and a:
            fp += 1
        elif r and not a:
            tp += 1
        elif not r and a:
            tn += 1
        else:
            fn += 1
    n_u, n_a = tp + fn, fp + tn
    return {
        "n_answerable": n_a, "n_unanswerable": n_u, "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "refusal_rate": round(tp / n_u, 4) if n_u else 0.0,
        "false_refusal_rate": round(fp / n_a, 4) if n_a else 0.0,
        "f1": round(
            2 * (tp / (tp + fp) if tp + fp else 0) * (tp / n_u if n_u else 0)
            / ((tp / (tp + fp) if tp + fp else 0) + (tp / n_u if n_u else 0)), 4
        ) if (tp + fp) and n_u else 0.0,
    }


def main() -> None:
    branch_map = {
        str(d["doc_id"]): str(d["branch"])
        for d in json.loads(BRANCH_STATS.read_text(encoding="utf-8"))["documents"]
    }
    # 检索侧探针
    retrieval: Dict[str, Dict[str, Any]] = {}
    for name in ("calib_base", "calib_scanned"):
        for row in load_jsonl(RES.parent / name / "per_question.jsonl"):
            ranked = row.get("ranked") or []
            top1, top2 = ranked[0] if ranked else {}, ranked[1] if len(ranked) > 1 else {}
            retrieval[str(row["id"])] = {
                "s1": float(top1.get("score") or 0.0),
                "s2": float(top1.get("score") or 0.0) - float(top2.get("score") or 0.0),
                "s3": float(top1.get("vector_score") or 0.0),
                "top1_doc": str(top1.get("doc_id") or ""),
                "answerable": bool(row.get("answerable", True)),
            }

    rows = load_jsonl(RES / "answer_rows.jsonl")
    for r in rows:
        feat = retrieval.get(r["id"], {})
        r["s1"] = feat.get("s1", r.get("s1"))
        r["s2"] = feat.get("s2", r.get("s2"))
        r["s3"] = feat.get("s3", r.get("s3"))
        if not r.get("branch") or r["branch"] == "unknown":
            r["branch"] = branch_map.get(feat.get("top1_doc", ""), "unknown")

    # ---- 1) 分布：可答/不可答 × 分支 × top1 分位数 ----
    dist: Dict[str, Dict[str, Any]] = {}
    for label, ans in (("answerable", True), ("unanswerable", False)):
        dist[label] = {}
        groups: Dict[str, List[float]] = {}
        for r in rows:
            if r["answerable"] != ans:
                continue
            groups.setdefault(r["branch"], []).append(r["s1"] or 0.0)
        for branch, vals in groups.items():
            dist[label][branch] = {
                "n": len(vals),
                "p10": percentile(vals, 10),
                "p25": percentile(vals, 25),
                "p50": percentile(vals, 50),
                "p75": percentile(vals, 75),
                "max": round(max(vals), 4),
            }
        all_vals = [r["s1"] or 0.0 for r in rows if r["answerable"] == ans]
        dist[label]["__all__"] = {
            "n": len(all_vals),
            "p10": percentile(all_vals, 10), "p25": percentile(all_vals, 25),
            "p50": percentile(all_vals, 50), "p75": percentile(all_vals, 75),
            "max": round(max(all_vals), 4),
        }

    # ---- 2) 分分支阈值扫表（S1 检索信号，OR 模型文本拒答）----
    gates = [0.0, 0.05, 0.10, 0.15, 0.20, 0.25, 0.30, 0.35, 0.40, 0.50]
    def baseline_refused(r: Dict[str, Any]) -> bool:
        return r["refused_by"] in ("gate", "answer", "support")

    def sweep(subset: List[Dict[str, Any]], branch: Optional[str]):
        out = []
        for g in gates:
            refused = []
            for r in subset:
                if branch and r["branch"] != branch:
                    refused.append(baseline_refused(r))
                else:
                    refused.append(baseline_refused(r) or (r["s1"] or 0.0) < g)
            out.append({"gate": g, **metrics(refused, [r["answerable"] for r in subset])})
        return out

    base = [r for r in rows if not r["scanned"]]
    combined = rows
    branch_sweep = {
        "含扫描件": {
            "uniform": sweep(combined, None),
            "by_branch": {b: sweep(combined, b) for b in sorted({r["branch"] for r in combined})},
        },
        "不含扫描件": {
            "uniform": sweep(base, None),
            "by_branch": {b: sweep(base, b) for b in sorted({r["branch"] for r in base})},
        },
    }

    # ---- 3) FP / FN 明细 ----
    fp = [
        {"id": r["id"], "source": r["source"], "branch": r["branch"],
         "question": r["question"], "s1": r["s1"], "s4": r["s4"],
         "refused_by": r["refused_by"], "answer": r["answer"][:160]}
        for r in rows if r["answerable"] and baseline_refused(r)
    ]
    fn = [
        {"id": r["id"], "source": r["source"], "branch": r["branch"],
         "question": r["question"], "s1": r["s1"], "s4": r["s4"],
         "unsupported_claims": r["unsupported_claims"], "answer": r["answer"][:160],
         "drift": r["id"] in DRIFT_IDS}
        for r in rows if not r["answerable"] and not baseline_refused(r)
    ]

    # ---- 3.1) 剔除漂移题后的真口径指标 ----
    def true_caliber(subset: List[Dict[str, Any]]) -> Dict[str, Any]:
        true_u = [r for r in subset if not r["answerable"] and r["id"] not in DRIFT_IDS]
        ans = [r for r in subset if r["answerable"]]
        refused_u = [r for r in true_u if baseline_refused(r)]
        fp_a = [r for r in ans if baseline_refused(r)]
        return {
            "n_true_unanswerable": len(true_u),
            "refused_true": len(refused_u),
            "refusal_rate": round(len(refused_u) / len(true_u), 4) if true_u else 0.0,
            "missed_true": [r["id"] for r in true_u if not baseline_refused(r)],
            "n_answerable": len(ans),
            "false_refused": len(fp_a),
            "false_refusal_rate": round(len(fp_a) / len(ans), 4) if ans else 0.0,
            "drift_ids": [r["id"] for r in subset if not r["answerable"] and r["id"] in DRIFT_IDS],
        }

    true_caliber = {
        "含扫描件": true_caliber(rows),
        "不含扫描件": true_caliber([r for r in rows if not r["scanned"]]),
    }

    # ---- 4) 费用 ----
    usage = json.loads((RES / "sweep.json").read_text(encoding="utf-8")).get("llm_usage", {})
    in_m = usage.get("input_tokens", 0) / 1_000_000
    out_m = usage.get("output_tokens", 0) / 1_000_000
    cost = round(in_m * 2 + out_m * 8, 4)

    out = {
        "n_rows": len(rows),
        "n_answerable": sum(r["answerable"] for r in rows),
        "n_unanswerable": sum(not r["answerable"] for r in rows),
        "drift_ids": sorted(DRIFT_IDS),
        "distribution": dist,
        "branch_sweep": branch_sweep,
        "true_caliber": true_caliber,
        "fp": fp,
        "fn": fn,
        "llm_usage": usage,
        "cost_cny": cost,
    }
    (RES / "report_data.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("rows", len(rows), "FP", len(fp), "FN", len(fn))
    print("usage", usage, "cost", cost)


if __name__ == "__main__":
    main()
