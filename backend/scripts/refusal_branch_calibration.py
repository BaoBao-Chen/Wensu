"""扫描件拒答加强：按解析分支量分布 + 分分支标定阈值 + 多信号消融（两套统计口径）

背景：加进扫描件后"不可答拒答率"从 22/22=1.0 掉到 24/27≈0.7778。假设是 OCR 文本噪声把
embedding/rerank 分数整体压低，用同一套 `evidence_min_score=0.30` 卡会更容易误判。
**本脚本先量分布再谈改法**，不预设结论。

输入：`eval.run_real_eval --answer-mode retrieval` 产出的 per_question.jsonl（可给多份，
用 `--run 名称=路径` 传，脚本会按名称分组），以及 `branch_stats_31docs.json` 里的
doc_id→branch 映射。

输出：
- 各分支在「可答题 / 不可答题」上的最高分、Top-k 分数间隔（top1 - top6）、rerank 分分布
- 分分支阈值扫描（单一最高分信号）
- 多信号规则消融（最高分 / +间隔 / +rerank / +LLM 自检位）
- 两套口径（含扫描件 / 不含扫描件）的拒答率与误拒率

用法（backend 目录）::

    python -m scripts.refusal_branch_calibration \
        --run base=eval/results/allset/per_question.jsonl \
        --branches "C:/Users/21372/Desktop/珲/二次选型/实测/branch_stats_31docs.json" \
        --json "C:/Users/21372/Desktop/珲/二次选型/实测/refusal_branch.json"
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SCANNED = "ocr_markdown"
BRANCH_CN = {"text_layer": "文本层", "journal": "期刊", "ocr_markdown": "OCR Markdown"}


def _pct(values: Sequence[float], q: float) -> float:
    if not values:
        return 0.0
    vs = sorted(values)
    idx = min(len(vs) - 1, max(0, int(round(q * (len(vs) - 1)))))
    return round(vs[idx], 4)


def _load_questions(path: Path) -> List[Dict[str, Any]]:
    return [json.loads(l) for l in path.open(encoding="utf-8")]


def _row_features(row: Dict[str, Any], branch_of: Dict[str, str]) -> Optional[Dict[str, Any]]:
    ranked = row.get("ranked") or []
    if not ranked:
        return None

    def score(entry: Dict[str, Any]) -> float:
        for key in ("score", "rerank_score", "vector_score"):
            if entry.get(key) is not None:
                return float(entry[key])
        return 0.0

    top1 = score(ranked[0])
    top6 = score(ranked[5]) if len(ranked) >= 6 else score(ranked[-1])
    branch = branch_of.get(ranked[0].get("doc_id", ""), "text_layer")
    return {
        "id": row.get("id"),
        "answerable": bool(row.get("answerable")),
        "type": row.get("type"),
        "top1": round(top1, 4),
        "top6": round(top6, 4),
        "gap": round(top1 - top6, 4),
        "vector_top1": round(float(ranked[0].get("vector_score") or 0.0), 4),
        "branch": branch,
        "n_ranked": len(ranked),
    }


def _dist(values: Sequence[float]) -> Dict[str, float]:
    if not values:
        return {}
    return {
        "n": len(values),
        "min": round(min(values), 4),
        "p10": _pct(values, 0.10),
        "p25": _pct(values, 0.25),
        "p50": _pct(values, 0.50),
        "p75": _pct(values, 0.75),
        "p90": _pct(values, 0.90),
        "max": round(max(values), 4),
        "mean": round(statistics.fmean(values), 4),
    }


def _sweep_single(rows: Sequence[Dict[str, Any]], thresholds: Sequence[float]) -> List[Dict[str, Any]]:
    """单一最高分信号的阈值扫描：可答=保留，不可答=拒答。"""
    out = []
    for t in thresholds:
        tp = sum(1 for r in rows if not r["answerable"] and r["top1"] < t)  # 正确拒答
        fn = sum(1 for r in rows if not r["answerable"] and r["top1"] >= t)  # 漏拒（误答）
        fp = sum(1 for r in rows if r["answerable"] and r["top1"] < t)  # 误拒
        tn = sum(1 for r in rows if r["answerable"] and r["top1"] >= t)  # 正确保留
        prec = tp / (tp + fp) if (tp + fp) else 0.0
        rec = tp / (tp + fn) if (tp + fn) else 0.0
        f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0
        out.append(
            {
                "threshold": round(t, 3),
                "refusal_rate": round(tp / (tp + fn), 4) if (tp + fn) else 0.0,
                "false_reject_rate": round(fp / (fp + tn), 4) if (fp + tn) else 0.0,
                "precision": round(prec, 4),
                "recall": round(rec, 4),
                "f1": round(f1, 4),
                "tp": tp,
                "fp": fp,
                "tn": tn,
                "fn": fn,
            }
        )
    return out


def _rule_metrics(
    rows: Sequence[Dict[str, Any]], predicate
) -> Dict[str, Any]:
    tp = sum(1 for r in rows if not r["answerable"] and predicate(r))
    fn = sum(1 for r in rows if not r["answerable"] and not predicate(r))
    fp = sum(1 for r in rows if r["answerable"] and predicate(r))
    tn = sum(1 for r in rows if r["answerable"] and not predicate(r))
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0
    return {
        "refusal_rate": round(rec, 4),
        "false_reject_rate": round(fp / (fp + tn), 4) if (fp + tn) else 0.0,
        "precision": round(prec, 4),
        "f1": round(f1, 4),
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="分支分布 + 分分支阈值 + 多信号消融")
    ap.add_argument("--run", action="append", required=True, help="名称=per_question.jsonl")
    ap.add_argument("--branches", required=True, help="branch_stats_31docs.json")
    ap.add_argument("--gates", default="0.20:0.60:0.01", help="扫描区间 start:stop:step")
    ap.add_argument("--json", default="")
    args = ap.parse_args()

    branch_meta = json.loads(Path(args.branches).read_text(encoding="utf-8"))
    branch_of = {d["doc_id"]: d["branch"] for d in branch_meta["documents"]}

    runs: Dict[str, List[Dict[str, Any]]] = {}
    for spec in args.run:
        name, _, path = spec.partition("=")
        rows = []
        for row in _load_questions(Path(path)):
            feat = _row_features(row, branch_of)
            if feat:
                rows.append(feat)
        runs[name] = rows
        print(f"[load] {name}: {len(rows)} 题 ← {path}")

    start, stop, step = (float(x) for x in args.gates.split(":"))
    thresholds = [round(start + i * step, 3) for i in range(int((stop - start) / step) + 1)]

    # 1) 分布：分支 × 可答/不可答
    dist: Dict[str, Any] = {}
    for branch in ("text_layer", "journal", "ocr_markdown"):
        for answerable in (True, False):
            vals_top1, vals_gap, vals_vec = [], [], []
            for rows in runs.values():
                for r in rows:
                    if r["branch"] != branch or r["answerable"] != answerable:
                        continue
                    vals_top1.append(r["top1"])
                    vals_gap.append(r["gap"])
                    vals_vec.append(r["vector_top1"])
            if vals_top1:
                dist[f"{branch}|{'answerable' if answerable else 'unanswerable'}"] = {
                    "top1": _dist(vals_top1),
                    "gap": _dist(vals_gap),
                    "vector_top1": _dist(vals_vec),
                }

    # 2) 分分支阈值扫描 + 两套口径
    calib: Dict[str, Any] = {}
    for name, rows in runs.items():
        for scope, subset in (
            ("含扫描件", rows),
            ("不含扫描件", [r for r in rows if r["branch"] != SCANNED]),
        ):
            per_branch = {}
            for branch in ("text_layer", "journal", "ocr_markdown"):
                b_rows = [r for r in subset if r["branch"] == branch]
                if not b_rows:
                    continue
                grid = _sweep_single(b_rows, thresholds)
                best = max(grid, key=lambda g: (g["f1"], -g["threshold"]))
                per_branch[branch] = {"best": best, "grid": grid}
            overall = _sweep_single(subset, thresholds)
            calib[f"{name}|{scope}"] = {
                "questions": len(subset),
                "answerable": sum(1 for r in subset if r["answerable"]),
                "unanswerable": sum(1 for r in subset if not r["answerable"]),
                "per_branch": per_branch,
                "single_threshold_best": max(overall, key=lambda g: (g["f1"], -g["threshold"])),
            }

    # 3) 多信号消融：固定每分支阈值后，逐项加信号
    ablation: Dict[str, Any] = {}
    for name, rows in runs.items():
        for scope, subset in (
            ("含扫描件", rows),
            ("不含扫描件", [r for r in rows if r["branch"] != SCANNED]),
        ):
            gate_by_branch = {}
            for branch in ("text_layer", "journal", "ocr_markdown"):
                b_rows = [r for r in subset if r["branch"] == branch]
                if not b_rows:
                    continue
                grid = _sweep_single(b_rows, thresholds)
                best = max(grid, key=lambda g: (g["f1"], -g["threshold"]))
                gate_by_branch[branch] = best["threshold"]

            def gate(r):
                return gate_by_branch.get(r["branch"], 0.30)

            gap_gate = round(statistics.fmean(r["gap"] for r in subset if r["answerable"]), 4)
            vec_gate = round(
                _pct([r["vector_top1"] for r in subset if r["answerable"]], 0.10), 4
            )
            rules = {
                "S1 最高分": lambda r: r["top1"] < gate(r),
                "S1+S2 最高分&间隔": lambda r: r["top1"] < gate(r) or r["gap"] < gap_gate * 0.5,
                "S1+S3 rerank/向量": lambda r: r["top1"] < gate(r) or r["vector_top1"] < vec_gate,
                "S1+S2+S3 三信号": lambda r: r["top1"] < gate(r)
                or r["gap"] < gap_gate * 0.5
                or r["vector_top1"] < vec_gate,
            }
            ablation[f"{name}|{scope}"] = {
                "branch_gates": gate_by_branch,
                "gap_reference": gap_gate,
                "vector_reference": vec_gate,
                "rules": {k: _rule_metrics(subset, fn) for k, fn in rules.items()},
            }

    summary = {
        "runs": list(runs.keys()),
        "thresholds": thresholds,
        "distribution": dist,
        "calibration": calib,
        "ablation": ablation,
        "note": "S4「LLM 自检」未接入在线链路，本轮不参与消融；理由写在报告里",
    }

    print("\n=== 分布（top1）===")
    for key, payload in dist.items():
        t = payload["top1"]
        print(
            f"{key:34s} n={t['n']:3d} p10={t['p10']:.3f} p25={t['p25']:.3f} "
            f"p50={t['p50']:.3f} p75={t['p75']:.3f} max={t['max']:.3f}"
        )
    print("\n=== 分分支最优点 ===")
    for key, payload in calib.items():
        for branch, info in payload["per_branch"].items():
            b = info["best"]
            print(
                f"{key:26s} {branch:13s} t={b['threshold']:.2f} "
                f"拒答={b['refusal_rate']:.3f} 误拒={b['false_reject_rate']:.3f} F1={b['f1']:.3f}"
            )
        s = payload["single_threshold_best"]
        print(
            f"{key:26s} {'统一阈值':13s} t={s['threshold']:.2f} "
            f"拒答={s['refusal_rate']:.3f} 误拒={s['false_reject_rate']:.3f} F1={s['f1']:.3f}"
        )
    print("\n=== 消融 ===")
    for key, payload in ablation.items():
        for rule, m in payload["rules"].items():
            print(
                f"{key:26s} {rule:18s} 拒答={m['refusal_rate']:.3f} "
                f"误拒={m['false_reject_rate']:.3f} F1={m['f1']:.3f}"
            )

    if args.json:
        Path(args.json).write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\n已写入 {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())