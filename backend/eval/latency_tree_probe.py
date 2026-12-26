# -*- coding: utf-8 -*-
"""章节树 / 首页统计时延探针（只跑 chapters + overview，不调 LLM）。

两种口径：
- ``--base http://127.0.0.1:8000``：走真实 HTTP loopback（用户视角，含网络往返）；
- ``--in-process``：TestClient 进程内直调（不含网络往返），用于无重启环境下对比。

用法::

    python eval/latency_tree_probe.py --base http://127.0.0.1:8000 --rounds 5
    python eval/latency_tree_probe.py --in-process --rounds 5
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _pct(xs: list[float], p: float) -> float:
    if not xs:
        return 0.0
    s = sorted(xs)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def _summary(xs: list[float]) -> dict:
    return {
        "n": len(xs),
        "mean_ms": round(statistics.fmean(xs), 1) if xs else None,
        "min_ms": round(min(xs), 1) if xs else None,
        "p50_ms": round(_pct(xs, 0.5), 1) if xs else None,
        "p95_ms": round(_pct(xs, 0.95), 1) if xs else None,
        "max_ms": round(max(xs), 1) if xs else None,
    }


def probe_http(base: str, rounds: int) -> dict:
    import httpx

    with httpx.Client(timeout=60.0) as client:
        docs = client.get(f"{base}/api/documents", params={"page": 1, "page_size": 100}).json()
        items = docs.get("items") or []
        doc_ids = [d["doc_id"] for d in items if d.get("doc_id")]
        chap: list[float] = []
        for _ in range(rounds):
            for doc_id in doc_ids:
                t0 = time.perf_counter()
                client.get(f"{base}/api/documents/{doc_id}/chapters")
                chap.append((time.perf_counter() - t0) * 1000)
        ov: list[float] = []
        for _ in range(rounds * 3):
            t0 = time.perf_counter()
            client.get(f"{base}/api/stats/overview")
            ov.append((time.perf_counter() - t0) * 1000)
    return {"chapters": _summary(chap), "overview": _summary(ov), "docs": len(doc_ids)}


def probe_in_process(rounds: int) -> dict:
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as client:
        docs = client.get("/api/documents", params={"page": 1, "page_size": 100}).json()
        items = docs.get("items") or []
        doc_ids = [d["doc_id"] for d in items if d.get("doc_id")]
        chap: list[float] = []
        for _ in range(rounds):
            for doc_id in doc_ids:
                t0 = time.perf_counter()
                client.get(f"/api/documents/{doc_id}/chapters")
                chap.append((time.perf_counter() - t0) * 1000)
        ov: list[float] = []
        for _ in range(rounds * 3):
            t0 = time.perf_counter()
            client.get("/api/stats/overview")
            ov.append((time.perf_counter() - t0) * 1000)
    return {"chapters": _summary(chap), "overview": _summary(ov), "docs": len(doc_ids)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--in-process", action="store_true")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    result = probe_in_process(args.rounds) if args.in_process else probe_http(args.base, args.rounds)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.out:
        Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"written: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
