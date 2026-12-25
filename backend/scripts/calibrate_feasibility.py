# -*- coding: utf-8 -*-
"""文档可比性判断：样本集三信号计算 + 阈值网格扫描 + 消融标定

样本集（用户拍板）：同一簇内两两为 positive，跨学科组合为 negative。
对每篇语料算一次质心 embedding 与 LLM 学科标签（走 FeasibilityService 磁盘缓存），
随后：

- 扫阈值网格 0.30–0.85（步长 0.01），统计 TP/FP/TN/FN、precision、recall、F1；
- 逐信号消融：只用 cos / cos+discipline / 三信号，各子集扫到最优 F1；
- 产物落到 ``eval/results/feasibility/``：
  - ``pairs.jsonl``：逐对样本（标题 / 簇 / 标签 / 三信号 / 合成分）
  - ``sweep.json``：阈值扫描表、最优点、消融结果

用法（backend/ 目录）::

    python scripts/calibrate_feasibility.py
    python scripts/calibrate_feasibility.py --quiet
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.services.feasibility_service import (  # noqa: E402
    DEFAULT_WEIGHTS,
    FeasibilityService,
    compose_score,
    discipline_score,
    term_overlap_score,
    topic_cosine_score,
)

OUT_DIR = ROOT / "eval" / "results" / "feasibility"
PAIRS_FILE = OUT_DIR / "pairs.jsonl"
SWEEP_FILE = OUT_DIR / "sweep.json"

# 阈值网格：0.30–0.85，步长 0.01
GRID_START, GRID_END, GRID_STEP = 0.30, 0.85, 0.01

# ============================================================
# 样本集：作者 → 文件名（按 ``_作者.pdf`` 后缀在语料目录内匹配）
# ============================================================

# 正样本：同一簇内两两可比
POSITIVE_PAIRS: List[Tuple[str, str, str]] = [
    # 思政/教育簇（4 篇两两）
    ("段强", "李妮娜", "思政/教育簇"),
    ("段强", "朱诗可", "思政/教育簇"),
    ("段强", "杨阳", "思政/教育簇"),
    ("李妮娜", "朱诗可", "思政/教育簇"),
    ("李妮娜", "杨阳", "思政/教育簇"),
    ("朱诗可", "杨阳", "思政/教育簇"),
    # 体育簇（3 篇两两）
    ("王琳", "董鹏", "体育簇"),
    ("王琳", "荆伟伟", "体育簇"),
    ("董鹏", "荆伟伟", "体育簇"),
    # 期刊「心理学研究方法组」
    ("周明洁", "郑昊敏", "心理学研究方法组"),
    # 期刊「心理学思考组」
    ("章恩友", "傅佐东", "心理学思考组"),
    # 期刊「综述体裁组」（4 篇两两）
    ("李海燕", "杨芷英", "综述体裁组"),
    ("李海燕", "唐日新", "综述体裁组"),
    ("李海燕", "刘孟超", "综述体裁组"),
    ("杨芷英", "唐日新", "综述体裁组"),
    ("杨芷英", "刘孟超", "综述体裁组"),
    ("唐日新", "刘孟超", "综述体裁组"),
]

# 负样本：跨学科不可比（题面给定 8 对 + 补充 6 对机械/材料/控制 vs 心理/教育）
NEGATIVE_PAIRS: List[Tuple[str, str, str]] = [
    ("叶浩生", "赵永娟", "心理 × 机械"),
    ("荆伟伟", "郭艳军", "体育 × 化工"),
    ("张雅珺", "朴现磊", "外语体裁 × 厚膜"),
    ("彭晓红", "董亮", "外语倦怠 × 车辆控制"),
    ("唐日新", "张樨", "心理综述 × 控制定位"),
    ("李海燕", "赵静贤", "教育心理 × 材料化学"),
    ("刘力", "郭艳军", "金融 × 化工"),
    ("郑昊敏", "赵永娟", "心理方法 × 机械"),
    # 补充：机械/材料/控制 vs 心理/教育
    ("朴现磊", "杨阳", "厚膜 × 教育倦怠"),
    ("赵永娟", "周明洁", "机械 × 心理方法"),
    ("张樨", "李妮娜", "控制定位 × 思政教育"),
    ("赵静贤", "章恩友", "材料化学 × 心理"),
    ("董亮", "朱诗可", "车辆控制 × 思政"),
    ("刘力", "朴现磊", "金融 × 厚膜"),
]


def _resolve_author_files() -> Dict[str, Path]:
    """扫描语料目录，按 ``文件名_作者.pdf`` 后缀把作者映射到文件路径。"""
    settings = get_settings()
    corpus = Path(settings.corpus_path)
    out: Dict[str, Path] = {}
    for path in corpus.rglob("*.pdf"):
        stem = path.stem
        if "_" in stem:
            author = stem.rsplit("_", 1)[-1].strip()
            out.setdefault(author, path)
    return out


def _doc_id(path: Path) -> str:
    return hashlib.md5(str(path.absolute()).encode("utf-8")).hexdigest()[:12]


def _threshold_grid() -> List[float]:
    n = int(round((GRID_END - GRID_START) / GRID_STEP)) + 1
    return [round(GRID_START + i * GRID_STEP, 2) for i in range(n)]


def _metrics(pairs: List[Dict[str, Any]], threshold: float, score_key: str) -> Dict[str, Any]:
    TP = FP = TN = FN = 0
    for pair in pairs:
        positive = pair["label"] == "positive"
        feasible = pair[score_key] >= threshold
        if positive and feasible:
            TP += 1
        elif positive and not feasible:
            FN += 1
        elif not positive and feasible:
            FP += 1
        else:
            TN += 1
    precision = TP / (TP + FP) if (TP + FP) else 0.0
    recall = TP / (TP + FN) if (TP + FN) else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    return {
        "threshold": threshold,
        "TP": TP, "FP": FP, "TN": TN, "FN": FN,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
    }


def _best(grid: List[Dict[str, Any]]) -> Dict[str, Any]:
    """F1 最优点；并列时优先 precision 更高、再取阈值更靠网格中部。"""
    return sorted(
        grid,
        key=lambda r: (-r["f1"], -r["precision"], abs(r["threshold"] - 0.575)),
    )[0]


def main() -> int:
    ap = argparse.ArgumentParser(description="可比性判断阈值标定")
    ap.add_argument("--quiet", action="store_true", help="减少逐对打印")
    args = ap.parse_args()

    pairs_spec = [(l, r, c, "positive") for l, r, c in POSITIVE_PAIRS] + [
        (l, r, c, "negative") for l, r, c in NEGATIVE_PAIRS
    ]
    author_files = _resolve_author_files()
    needed = {p[0] for p in pairs_spec} | {p[1] for p in pairs_spec}
    missing = sorted(a for a in needed if a not in author_files)
    if missing:
        print(f"[FAIL] 语料中找不到作者: {missing}")
        return 1

    service = FeasibilityService()
    settings = get_settings()
    print(f"[calib] 语料目录: {settings.corpus_path}")
    print(f"[calib] 正样本 {len(POSITIVE_PAIRS)} 对 / 负样本 {len(NEGATIVE_PAIRS)} 对")

    # 1) 逐篇准备产物（质心 + 学科标签，命中磁盘缓存直接复用）
    needed_authors = sorted({a for p in pairs_spec for a in (p[0], p[1])})
    artifacts: Dict[str, Dict[str, Any]] = {}
    t0 = time.perf_counter()
    for i, author in enumerate(needed_authors, start=1):
        path = author_files[author]
        doc_id = _doc_id(path)
        print(f"  [{i}/{len(needed_authors)}] {author} ↔ {path.name}")
        artifacts[author] = service._prepare_artifact(doc_id, path)
    print(f"[calib] 产物准备完成，耗时 {time.perf_counter() - t0:.1f}s")

    # 2) 逐对算三信号与合成分
    pairs: List[Dict[str, Any]] = []
    for idx, (left, right, cluster, label) in enumerate(pairs_spec, start=1):
        a, b = artifacts[left], artifacts[right]
        cos = topic_cosine_score(a.get("centroid"), b.get("centroid"))
        disc = discipline_score(a.get("tags"), b.get("tags"))
        overlap = term_overlap_score(
            [*a.get("section_titles", []), *(a.get("tags") or {}).get("keywords", [])]
            or [a.get("title", ""), a.get("abstract", "")],
            [*b.get("section_titles", []), *(b.get("tags") or {}).get("keywords", [])]
            or [b.get("title", ""), b.get("abstract", "")],
        )
        signals = {"topic_cosine": cos, "discipline_match": disc, "term_overlap": overlap}
        score, effective_weights, missing_signals = compose_score(signals)
        degraded = "discipline_match" in missing_signals
        pairs.append({
            "id": f"p{idx:03d}",
            "cluster": cluster,
            "label": label,
            "left_author": left,
            "right_author": right,
            "left_doc_id": a["doc_id"],
            "right_doc_id": b["doc_id"],
            "left_title": a["title"],
            "right_title": b["title"],
            "signals": {
                "topic_cosine": round(cos, 4),
                "discipline_match": None if disc is None else round(disc, 4),
                "term_overlap": round(overlap, 4),
            },
            "tags": {"left": a.get("tags"), "right": b.get("tags")},
            "score": score,
            "effective_weights": effective_weights,
            "degraded": degraded,
        })
        if not args.quiet:
            print(f"  [{idx}/{len(pairs)}] {label:8s} {left}×{right} "
                  f"cos={cos:.3f} disc={disc} over={overlap:.3f} score={score:.3f}")

    # 3) 全信号阈值网格扫描
    grid = [_metrics(pairs, th, "score") for th in _threshold_grid()]
    best = _best(grid)

    # 4) 消融：不同信号子集，各自重归一化权重后扫最优 F1
    ablation: Dict[str, Dict[str, Any]] = {}
    subsets: Dict[str, List[str]] = {
        "cos_only": ["topic_cosine"],
        "cos_discipline": ["topic_cosine", "discipline_match"],
        "all": ["topic_cosine", "discipline_match", "term_overlap"],
    }
    for subset_name, kept in subsets.items():
        sub_pairs: List[Dict[str, Any]] = []
        for pair in pairs:
            sub_signals = {k: pair["signals"][k] for k in kept}
            sub_score, _, _ = compose_score(sub_signals, weights=DEFAULT_WEIGHTS)
            sub_pairs.append({**pair, "subset_score": sub_score})
        sub_grid = [_metrics(sub_pairs, th, "subset_score") for th in _threshold_grid()]
        sub_best = _best(sub_grid)
        ablation[subset_name] = {
            "signals": kept,
            "best_threshold": sub_best["threshold"],
            "precision": sub_best["precision"],
            "recall": sub_best["recall"],
            "f1": sub_best["f1"],
            "TP": sub_best["TP"], "FP": sub_best["FP"],
            "TN": sub_best["TN"], "FN": sub_best["FN"],
        }

    # 5) 落盘
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with PAIRS_FILE.open("w", encoding="utf-8") as fp:
        for pair in pairs:
            fp.write(json.dumps(pair, ensure_ascii=False) + "\n")

    sweep = {
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "weights": DEFAULT_WEIGHTS,
        "threshold_grid": _threshold_grid(),
        "n_positive": sum(p["label"] == "positive" for p in pairs),
        "n_negative": sum(p["label"] == "negative" for p in pairs),
        "sweep": grid,
        "best": best,
        "ablation": ablation,
        "pairs_file": str(PAIRS_FILE.relative_to(ROOT)),
    }
    SWEEP_FILE.write_text(
        json.dumps(sweep, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(f"[OK] 产物: {PAIRS_FILE}")
    print(f"[OK] 产物: {SWEEP_FILE}")
    print(f"[best] threshold={best['threshold']} F1={best['f1']} "
          f"P={best['precision']} R={best['recall']} "
          f"TP={best['TP']} FP={best['FP']} TN={best['TN']} FN={best['FN']}")
    for name, item in ablation.items():
        print(f"[ablation] {name:16s} th={item['best_threshold']} F1={item['f1']} "
              f"P={item['precision']} R={item['recall']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
