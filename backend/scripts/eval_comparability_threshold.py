"""31 对标定集阈值复核（新全量 chunk 质心）+ 阈值网格。

- 学科匹配 / 术语重合分量沿用标定集既有信号（与质心无关，不重算）；
- 主题余弦用 Chroma 全量 chunk 均值质心重算；
- 0.55 冻结口径下报 TP/FP/TN/FN 与 P/R/F1；网格 0.30–0.85 步长 0.01 报最优点与 F1=1.0 高原。

用法::

    python scripts/eval_comparability_threshold.py
"""
from __future__ import annotations

import argparse
import itertools
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

_BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from app.services.comparability_orchestrator import chroma_centroid  # noqa: E402
from app.services.feasibility_service import (  # noqa: E402
    DEFAULT_CACHE_DIR,
    compose_score,
    topic_cosine_score,
)


def _load_pairs() -> List[Dict[str, Any]]:
    p = DEFAULT_CACHE_DIR.parent / "pairs.jsonl"
    out: List[Dict[str, Any]] = []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def _score(cos: float, disc: Any, overlap: float) -> float:
    signals = {"topic_cosine": cos, "discipline_match": disc, "term_overlap": overlap}
    score, _, _ = compose_score(signals)
    return score


def _confusion(truth: List[bool], pred: List[bool]) -> Dict[str, Any]:
    tp = sum(t and p for t, p in zip(truth, pred))
    fp = sum((not t) and p for t, p in zip(truth, pred))
    tn = sum((not t) and (not p) for t, p in zip(truth, pred))
    fn = sum(t and (not p) for t, p in zip(truth, pred))
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    return {"TP": tp, "FP": fp, "TN": tn, "FN": fn, "P": round(precision, 4),
            "R": round(recall, 4), "F1": round(f1, 4)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--threshold", type=float, default=0.55)
    args = ap.parse_args()

    pairs = _load_pairs()
    truth: List[bool] = []
    scores: List[float] = []
    rows: List[Dict[str, Any]] = []
    missing: List[str] = []

    for o in pairs:
        a, b = o["left_doc_id"], o["right_doc_id"]
        ca, cb = chroma_centroid(a), chroma_centroid(b)
        if not ca or not cb:
            missing.append(o["id"])
            continue
        cos_new = round(topic_cosine_score(ca, cb), 4)
        sig = o["signals"]
        score = _score(cos_new, sig["discipline_match"], sig["term_overlap"])
        truth.append(o["label"] == "positive")
        scores.append(score)
        rows.append({"id": o["id"], "label": o["label"], "cos_new": cos_new,
                     "score": round(score, 4)})

    def pred_at(t: float) -> List[bool]:
        return [s >= t for s in scores]

    base = _confusion(truth, pred_at(args.threshold))
    print(f"pairs={len(scores)} missing_centroid={len(missing)}")
    print(f"@ threshold={args.threshold}: {base}")

    # 网格
    grid: List[Tuple[float, float]] = []
    t = 0.30
    while t <= 0.85 + 1e-9:
        c = _confusion(truth, pred_at(round(t, 2)))
        grid.append((round(t, 2), c["F1"]))
        t += 0.01
    best_t, best_f1 = max(grid, key=lambda x: x[1])
    plateau = [t for t, f in grid if f >= 1.0 - 1e-9]
    plateau_range = (min(plateau), max(plateau)) if plateau else None
    print(f"grid best: threshold={best_t} F1={best_f1}")
    print(f"F1=1.0 plateau: {plateau_range}")
    print("grid:", [(t, f) for t, f in grid])

    # 保存明细
    out = {
        "threshold": args.threshold,
        "confusion_at_055": base,
        "best": {"threshold": best_t, "F1": best_f1},
        "plateau_f1_eq_1": plateau_range,
        "rows": rows,
        "missing_centroid": missing,
    }
    target = DEFAULT_CACHE_DIR.parent / "threshold_recheck.json"
    target.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"saved: {target}")


if __name__ == "__main__":
    main()
