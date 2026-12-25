"""SSE 并发冒烟脚本（Gate 2-5）：验证流式链路在并发下不阻塞、事件顺序正确

用法:
    python scripts/smoke_concurrency.py --concurrency 5 --collection thesis_bge_m3
    python scripts/smoke_concurrency.py --concurrency 5 --endpoint /api/chat/stream
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from typing import Any, Dict, List

import httpx

QUESTIONS = [
    "该论文的系统测试采用了哪些评估指标？",
    "系统如何避免把一句话切分到两个片段里？",
    "系统选用的中文文本嵌入模型是什么？输出向量维度是多少？",
    "文档解析模块支持哪些文件格式？",
    "系统如何评估检索召回质量？",
    "推荐系统使用了哪些评估指标？",
]


def _parse_sse(raw: str) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    current = None
    for line in raw.splitlines():
        line = line.strip()
        if line.startswith("event:"):
            current = line[len("event:") :].strip()
        elif line.startswith("data:"):
            payload = line[len("data:") :].lstrip()
            events.append({"event": current, "data": payload})
    return events


async def _one(client: httpx.AsyncClient, base_url: str, endpoint: str, payload: dict, idx: int):
    started = time.perf_counter()
    first_token_ms = None
    raw_parts: List[str] = []
    async with client.stream("POST", f"{base_url}{endpoint}", json=payload) as resp:
        resp.raise_for_status()
        async for chunk in resp.aiter_text():
            if first_token_ms is None and chunk.strip():
                first_token_ms = (time.perf_counter() - started) * 1000
            raw_parts.append(chunk)
    elapsed_ms = (time.perf_counter() - started) * 1000
    events = _parse_sse("".join(raw_parts))
    types = [e["event"] for e in events]
    return {
        "idx": idx,
        "elapsed_ms": round(elapsed_ms, 1),
        "first_chunk_ms": round(first_token_ms, 1) if first_token_ms else None,
        "event_types": types,
        "deltas": types.count("delta"),
        "ok": types[:2] == ["citations", "retrieval"]
        and types[-2:] == ["verification", "done"]
        and "error" not in types,
    }


async def main_async(args) -> int:
    payloads = [
        {"question": QUESTIONS[i % len(QUESTIONS)], "collection": args.collection}
        for i in range(args.concurrency)
    ]
    timeout = httpx.Timeout(300.0, connect=20.0)
    started = time.perf_counter()
    async with httpx.AsyncClient(timeout=timeout) as client:
        results = await asyncio.gather(
            *[
                _one(client, args.base_url, args.endpoint, payload, i)
                for i, payload in enumerate(payloads)
            ]
        )
    wall_ms = (time.perf_counter() - started) * 1000

    for r in results:
        print(json.dumps(r, ensure_ascii=False))
    ok = sum(1 for r in results if r["ok"])
    print(
        f"\n并发 {args.concurrency}：成功 {ok}/{len(results)}，"
        f"总耗时 {wall_ms:.0f}ms，"
        f"事件顺序全部正确={ok == len(results)}"
    )
    return 0 if ok == len(results) else 2


def main() -> int:
    parser = argparse.ArgumentParser(description="SSE 并发冒烟")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--collection", default="thesis_bge_m3")
    parser.add_argument("--endpoint", default="/api/chat/stream")
    parser.add_argument("--concurrency", type=int, default=5)
    args = parser.parse_args()
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())