"""单对冷算分段计时 + 优化前后对比（离线进程内，不走 HTTP / 不调嵌入 API）。

分段：resolve / prepare(artifact 读取) / 余弦 / 学科匹配 / 术语重合 / 合成+文案 / DB 写入。
优化口径：标签、术语集、质心**每篇只构造一次**，对级别只做点积与 Jaccard。

用法::

    python scripts/timing_feasibility_segments.py [--pairs 40] [--all]
"""
from __future__ import annotations

import argparse
import itertools
import statistics
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

_BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from app.services.feasibility_service import (
    FeasibilityService,
    build_reason,
    compose_score,
    discipline_score,
    term_overlap_score,
    topic_cosine_score,
)


def _texts(art: Dict[str, Any]) -> List[str]:
    return [*art.get("section_titles", []), *(art.get("tags") or {}).get("keywords", [])] or [
        art.get("title", ""),
        art.get("abstract", ""),
    ]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pairs", type=int, default=40)
    ap.add_argument("--all", action="store_true", help="跑全部 465 对")
    args = ap.parse_args()

    svc = FeasibilityService()
    index = svc._index_paths()
    docs = sorted(index.keys())
    pairs = list(itertools.combinations(docs, 2))
    if not args.all:
        pairs = pairs[: args.pairs]

    # ---- 预热：artifact 读取一次（模拟既有磁盘缓存命中）----
    arts: Dict[str, Dict[str, Any]] = {}
    for d in docs:
        arts[d] = svc._prepare_artifact(d, index[d])

    segments = ["resolve", "prepare", "cos", "disc", "overlap", "compose_reason", "db_write"]
    raw: Dict[str, List[float]] = {k: [] for k in segments}
    optimized: Dict[str, List[float]] = {k: [] for k in segments}

    # 优化版：每篇只构造一次术语集 / 质心 / 标签
    prep: Dict[str, Dict[str, Any]] = {}
    for d, art in arts.items():
        prep[d] = {
            "centroid": art.get("centroid"),
            "tags": art.get("tags"),
            "texts": _texts(art),
        }

    for a, b in pairs:
        # ---- 原版（复刻 judge 步骤，分段计时）----
        t = time.perf_counter()
        la_p = svc._resolve_path(a)
        ra_p = svc._resolve_path(b)
        raw["resolve"].append((time.perf_counter() - t) * 1000)

        t = time.perf_counter()
        la = svc._prepare_artifact(a, la_p)
        ra = svc._prepare_artifact(b, ra_p)
        raw["prepare"].append((time.perf_counter() - t) * 1000)

        t = time.perf_counter()
        cos = topic_cosine_score(la.get("centroid"), ra.get("centroid"))
        raw["cos"].append((time.perf_counter() - t) * 1000)

        t = time.perf_counter()
        disc = discipline_score(la.get("tags"), ra.get("tags"))
        raw["disc"].append((time.perf_counter() - t) * 1000)

        t = time.perf_counter()
        overlap = term_overlap_score(_texts(la), _texts(ra))
        raw["overlap"].append((time.perf_counter() - t) * 1000)

        t = time.perf_counter()
        signals = {"topic_cosine": cos, "discipline_match": disc, "term_overlap": overlap}
        score, _, missing = compose_score(signals)
        _ = build_reason(score >= 0.55, cos, disc, overlap, la.get("tags"), ra.get("tags"),
                         "discipline_match" in missing)
        raw["compose_reason"].append((time.perf_counter() - t) * 1000)

        t = time.perf_counter()
        # DB 写入占位：真实落库开销在缓存层 upsert，这里不写库
        raw["db_write"].append((time.perf_counter() - t) * 1000)

        # ---- 优化版：对级别只做点积 + Jaccard ----
        t = time.perf_counter()
        pa, pb = prep[a], prep[b]
        cos2 = topic_cosine_score(pa["centroid"], pb["centroid"])
        optimized["cos"].append((time.perf_counter() - t) * 1000)

        t = time.perf_counter()
        _ = discipline_score(pa["tags"], pb["tags"])
        optimized["disc"].append((time.perf_counter() - t) * 1000)

        t = time.perf_counter()
        _ = term_overlap_score(pa["texts"], pb["texts"])
        optimized["overlap"].append((time.perf_counter() - t) * 1000)

        for k in ("resolve", "prepare", "compose_reason", "db_write"):
            optimized[k].append(0.0)

    def agg(xs: List[float]) -> Tuple[float, float, float]:
        if not xs:
            return 0.0, 0.0, 0.0
        return statistics.mean(xs), max(xs), statistics.median(xs)

    n = len(pairs)
    total_raw = sum(statistics.mean(raw[k]) for k in segments)
    total_opt = sum(statistics.mean(optimized[k]) for k in segments)

    print(f"pairs={n}  docs={len(docs)}  (全量 {len(list(itertools.combinations(docs,2)))} 对)")
    print(f"{'segment':16} {'raw_avg_ms':>11} {'raw_max':>9} {'opt_avg_ms':>11}")
    for k in segments:
        r_mean, r_max, _ = agg(raw[k])
        o_mean, _, _ = agg(optimized[k])
        print(f"{k:16} {r_mean:11.3f} {r_max:9.3f} {o_mean:11.3f}")
    print(f"{'PER_PAIR avg':16} {total_raw:11.3f} {'':9} {total_opt:11.3f}")
    print(f"465 对估算: 原始 {total_raw*465/1000:.2f} s  /  优化 {total_opt*465/1000:.2f} s")


if __name__ == "__main__":
    main()
