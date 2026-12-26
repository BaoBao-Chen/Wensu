"""930 请求基准：整矩阵稳态命中延迟 + 缓存增量复核。

口径（与《P7 可比性预热缓存与五态交互设计稿》一致）：
- 先 ``GET /matrix`` 拉整矩阵快照，记录 ``matrix_version`` 与覆盖统计；
- 31 篇首篇各打一次 ``POST /candidates``，内部覆盖 30 个候选 = 930 个有序判定，
  去重后为 465 个无序对；
- 每判定命中持久化缓存时 ``cached=true``、``cache_age_s`` 为命中读取耗时；
- 基准在“启动不重算”修复生效后跑：稳态应全命中、``computed`` / ``invalidated`` 增量为 0。

输出：``eval/results/feasibility/benchmark_matrix.json``，含每请求延迟、判定级延迟分位、
cache_stats 前后增量。

用法::

    python scripts/benchmark_feasibility_matrix.py [--base http://127.0.0.1:8000] [--repeat 2]
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List

_BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from app.config import get_settings  # noqa: E402

_SETTINGS = get_settings()
_STATS_PATH = _BACKEND_ROOT / _SETTINGS.comparability_dir / "cache_stats.json"
_OUT_PATH = _BACKEND_ROOT / "eval" / "results" / "feasibility" / "benchmark_matrix.json"


def _http(base: str, path: str, body: Dict[str, Any]) -> Dict[str, Any]:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        f"{base}{path}",
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_get(base: str, path: str) -> Dict[str, Any]:
    with urllib.request.urlopen(f"{base}{path}", timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _read_stats() -> Dict[str, Any]:
    try:
        return json.loads(_STATS_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"hit": 0, "miss": 0, "computed": 0, "invalidated": 0}


def _pct(xs: List[float], q: float) -> float:
    if not xs:
        return 0.0
    xs = sorted(xs)
    k = (len(xs) - 1) * q
    f = int(k)
    c = min(f + 1, len(xs) - 1)
    return xs[f] + (xs[c] - xs[f]) * (k - f)


def _agg(xs: List[float]) -> Dict[str, float]:
    return {
        "n": len(xs),
        "mean_ms": round(statistics.mean(xs), 4) if xs else 0.0,
        "p50_ms": round(_pct(xs, 0.50), 4),
        "p95_ms": round(_pct(xs, 0.95), 4),
        "max_ms": round(max(xs), 4) if xs else 0.0,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--repeat", type=int, default=2, help="candidates 轮数（稳态命中复核）")
    args = ap.parse_args()

    before = _read_stats()

    matrix = _http_get(args.base, "/api/compare/feasibility/matrix")
    coverage = matrix["coverage"]
    doc_ids = sorted({p["doc_a"] for p in matrix["items"]} | {p["doc_b"] for p in matrix["items"]})

    # 去重无序对校验：465 唯一对
    unordered = {tuple(sorted((p["doc_a"], p["doc_b"]))) for p in matrix["items"]}

    http_lat_ms: List[float] = []
    verdict_lat_ms: List[float] = []
    cached_flags: List[bool] = []
    verdict_total = 0
    per_round: List[Dict[str, Any]] = []

    for r in range(args.repeat):
        round_http: List[float] = []
        round_verdict: List[float] = []
        round_cached: List[bool] = []
        for doc_id in doc_ids:
            t = time.perf_counter()
            res = _http(args.base, "/api/compare/feasibility/candidates", {"doc_id": doc_id})
            http_ms = (time.perf_counter() - t) * 1000.0
            round_http.append(http_ms)
            for item in res["items"]:
                round_verdict.append(float(item.get("cache_age_s", 0.0)) * 1000.0)
                round_cached.append(bool(item.get("cached", False)))
        http_lat_ms.extend(round_http)
        verdict_lat_ms.extend(round_verdict)
        cached_flags.extend(round_cached)
        verdict_total += len(round_verdict)
        per_round.append({
            "http": _agg(round_http),
            "verdict": _agg(round_verdict),
            "cached_all": all(round_cached),
            "verdicts": len(round_verdict),
        })

    after = _read_stats()
    delta = {k: int(after.get(k, 0)) - int(before.get(k, 0)) for k in ("hit", "miss", "computed", "invalidated")}

    report = {
        "matrix_version": matrix["matrix_version"],
        "threshold": matrix["threshold"],
        "coverage": coverage,
        "docs": len(doc_ids),
        "unique_pairs": len(unordered),
        "ordered_verdicts_per_round": len(doc_ids) * (len(doc_ids) - 1),
        "rounds": args.repeat,
        "verdicts_total": verdict_total,
        "all_cached": all(cached_flags),
        "http_latency": _agg(http_lat_ms),
        "verdict_latency": _agg(verdict_lat_ms),
        "per_round": per_round,
        "stats_delta": delta,
        "stats_after": after,
    }

    _OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    _OUT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"matrix_version={matrix['matrix_version']}  docs={len(doc_ids)}  unique_pairs={len(unordered)}")
    print(f"coverage: total={coverage['total']} computed={coverage['computed']} "
          f"complete={coverage['complete']} degraded={coverage['degraded']} rule_pairs={coverage['rule_pairs']}")
    print(f"verdicts={verdict_total}  all_cached={report['all_cached']}")
    print(f"verdict p50={report['verdict_latency']['p50_ms']}ms "
          f"p95={report['verdict_latency']['p95_ms']}ms mean={report['verdict_latency']['mean_ms']}ms")
    print(f"http    p50={report['http_latency']['p50_ms']}ms "
          f"p95={report['http_latency']['p95_ms']}ms mean={report['http_latency']['mean_ms']}ms")
    print(f"stats_delta: {delta}")
    print(f"report -> {_OUT_PATH}")


if __name__ == "__main__":
    main()
