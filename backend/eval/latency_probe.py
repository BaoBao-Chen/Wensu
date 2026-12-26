"""端到端时延实测（对本地运行中的服务发真实请求，不打桩）。

测量项：
1. 检索耗时 / 重排耗时 / 首字时延 / 整答时延 —— 走 POST /api/chat/stream 的真实 SSE
2. 章节树接口耗时 —— GET /api/documents/{doc_id}/chapters
3. 对比详情耗时 —— POST /api/compare/detail
4. 导出耗时 —— POST /api/export
5. 首页统计耗时 —— GET /api/stats/overview

用法：
    python eval/latency_probe.py --base http://127.0.0.1:8000 --rounds 3 \
        --out results/latency/latency.json

说明：耗时含网络往返（本机 loopback），因此是"用户视角"的真实时延；
检索/重排分项直接取服务端 `retrieval` 事件回传的值，不做估算。
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
from pathlib import Path
from typing import Any

import httpx

# 三题覆盖：单文档事实（文本层）、单文档事实（期刊）、跨文档对比
CHAT_QUESTIONS = [
    "高校学生体质健康现状分析的样本量是多少？",
    "西部地区大学生思想状况调查采用了哪些研究方法？",
    "对比两篇论文的研究样本与调查方式。",
]


def _pct(xs: list[float], p: float) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def _summary(xs: list[float]) -> dict[str, Any]:
    if not xs:
        return {"n": 0}
    return {
        "n": len(xs),
        "mean_ms": round(statistics.fmean(xs), 1),
        "min_ms": round(min(xs), 1),
        "p50_ms": round(_pct(xs, 0.5) or 0, 1),
        "p95_ms": round(_pct(xs, 0.95) or 0, 1),
        "max_ms": round(max(xs), 1),
    }


def probe_chat_stream(base: str, question: str) -> dict[str, Any]:
    """跑一次真实 SSE：记录检索/重排/首字/整答时刻。"""
    payload = {"question": question, "stream": True}
    t0 = time.perf_counter()
    first_token_ms: float | None = None
    ready_ms: float | None = None  # retrieval 事件到达时刻（检索 + 重排已完成）
    server: dict[str, Any] = {}
    events: list[str] = []
    n_chars = 0

    with httpx.Client(timeout=180.0) as client:
        with client.stream("POST", f"{base}/api/chat/stream", json=payload) as resp:
            resp.raise_for_status()
            cur_event = None
            for line in resp.iter_lines():
                if line is None:
                    continue
                line = line.strip("\r")
                if not line:
                    cur_event = None
                    continue
                if line.startswith("event:"):
                    cur_event = line[6:].strip()
                    events.append(cur_event)
                    continue
                if not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if not raw:
                    continue
                now_ms = (time.perf_counter() - t0) * 1000
                # delta 事件的 data 是纯文本片段，其余事件是 JSON
                if cur_event == "delta":
                    n_chars += len(raw)
                    if first_token_ms is None:
                        first_token_ms = now_ms
                    continue
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if cur_event == "retrieval" and isinstance(data, dict):
                    ready_ms = now_ms
                    for key in (
                        "recall_latency_ms",
                        "rerank_latency_ms",
                        "candidates",
                        "kept",
                        "gate_threshold",
                    ):
                        if key in data and data[key] is not None:
                            server[key] = data[key]
    total_ms = (time.perf_counter() - t0) * 1000
    return {
        "question": question,
        "ready_ms": round(ready_ms, 1) if ready_ms else None,
        "first_token_ms": round(first_token_ms, 1) if first_token_ms else None,
        "total_ms": round(total_ms, 1),
        "chars": n_chars,
        "events": sorted(set(events)),
        "server": server,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--out", default="results/latency/latency.json")
    args = ap.parse_args()

    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = Path(__file__).resolve().parent / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)

    result: dict[str, Any] = {"base": args.base, "rounds": args.rounds, "chat": [], "other": {}}

    # 1) 问答流式
    for _ in range(args.rounds):
        for q in CHAT_QUESTIONS:
            row = probe_chat_stream(args.base, q)
            result["chat"].append(row)
            print(
                f"[chat] ready={row['ready_ms']}ms first={row['first_token_ms']}ms "
                f"total={row['total_ms']}ms chars={row['chars']} {q[:18]}"
            )

    with httpx.Client(timeout=180.0) as client:
        # 2) 章节树
        docs = client.get(f"{args.base}/api/documents").json()
        items = docs.get("items") or docs.get("documents") or docs
        doc_ids = [d["doc_id"] for d in items if d.get("doc_id")]
        chap_ms: list[float] = []
        for doc_id in doc_ids[:8]:
            t0 = time.perf_counter()
            client.get(f"{args.base}/api/documents/{doc_id}/chapters")
            chap_ms.append((time.perf_counter() - t0) * 1000)
        result["other"]["chapters"] = {**_summary(chap_ms), "sample_docs": len(chap_ms)}

        # 3) 对比详情（取前两篇真实文档）
        pair = doc_ids[:2]
        det_ms: list[float] = []
        det_status: list[int] = []
        if len(pair) == 2:
            for _ in range(args.rounds):
                t0 = time.perf_counter()
                r = client.post(
                    f"{args.base}/api/compare/detail",
                    json={"doc_ids": pair, "question": "两篇论文的研究对象与方法有什么异同？"},
                )
                det_ms.append((time.perf_counter() - t0) * 1000)
                det_status.append(r.status_code)
        result["other"]["compare_detail"] = {**_summary(det_ms), "status": det_status}

        # 4) 导出
        exp_ms: list[float] = []
        exp_status: list[int] = []
        for _ in range(args.rounds):
            t0 = time.perf_counter()
            r = client.post(
                f"{args.base}/api/export",
                json={
                    "kind": "qa",
                    "format": "md",
                    "title": "时延探针",
                    "question": "探针问题",
                    "answer": "探针答案。[来源 1]",
                    "citations": [],
                },
            )
            exp_ms.append((time.perf_counter() - t0) * 1000)
            exp_status.append(r.status_code)
        result["other"]["export"] = {**_summary(exp_ms), "status": exp_status}

        # 5) 首页统计
        t0 = time.perf_counter()
        r = client.get(f"{args.base}/api/stats/overview")
        result["other"]["stats_overview"] = {
            "status": r.status_code,
            "ms": round((time.perf_counter() - t0) * 1000, 1),
        }

    chat_rows = result["chat"]
    result["summary"] = {
        "ready_ms": _summary([r["ready_ms"] for r in chat_rows if r["ready_ms"]]),
        "first_token_ms": _summary([r["first_token_ms"] for r in chat_rows if r["first_token_ms"]]),
        "answer_total_ms": _summary([r["total_ms"] for r in chat_rows]),
        "recall_server_ms": _summary(
            [r["server"]["recall_latency_ms"] for r in chat_rows if "recall_latency_ms" in r["server"]]
        ),
        "rerank_server_ms": _summary(
            [r["server"]["rerank_latency_ms"] for r in chat_rows if "rerank_latency_ms" in r["server"]]
        ),
    }

    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwritten: {out_path}")
    for k, v in result["summary"].items():
        print(f"{k}: {v}")
    for k, v in result["other"].items():
        print(f"{k}: {v}")


if __name__ == "__main__":
    main()