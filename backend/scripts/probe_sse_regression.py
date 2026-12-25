"""SSE 回归探针（12 篇语料，含扫描件）：event 名 + data 解析，校验 steps 两段式与 citation 页码。

用法：python scripts/probe_sse_regression.py "问题" [--collection thesis_v2_bge_m3]
依赖本地 8000 端口已起服务。输出：帧序列、steps 首末帧、citations、答案长度。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Any, Dict, List

import requests


def stream_frames(url: str, question: str, collection: str) -> List[Dict[str, Any]]:
    resp = requests.post(
        url,
        json={"question": question, "collection": collection},
        stream=True,
        timeout=300,
        headers={"Accept": "text/event-stream"},
    )
    buf = ""
    frames: List[Dict[str, Any]] = []
    current_event = None
    for chunk in resp.iter_content(chunk_size=None):
        if not chunk:
            continue
        buf += chunk.decode("utf-8", "replace")
        # 关键：先归一化 CRLF 再切帧，否则 "\r\n\r\n" 匹配不到 "\n\n"
        buf = buf.replace("\r\n", "\n")
        while True:
            i = buf.find("\n\n")
            if i < 0:
                break
            block, buf = buf[:i], buf[i + 2 :]
            payload = None
            for line in block.splitlines():
                if line.startswith("event:"):
                    # 本后端的帧形如 "event: x\n\ndata: ..."，event 行与 data 行不在同一块
                    current_event = line[6:].strip()
                elif line.startswith("data:"):
                    payload = line[5:].strip()
            if payload is None:
                continue
            try:
                data = json.loads(payload)
            except json.JSONDecodeError:
                data = payload
            frames.append({"event": current_event, "data": data})
            current_event = None
    return frames


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("question")
    ap.add_argument("--collection", default="thesis_v2_bge_m3")
    ap.add_argument("--url", default="http://127.0.0.1:8000/api/chat/stream")
    args = ap.parse_args()

    started = time.time()
    frames = stream_frames(args.url, args.question, args.collection)
    elapsed = round(time.time() - started, 1)

    counts: Dict[str, int] = {}
    for f in frames:
        counts[f["event"] or "?"] = counts.get(f["event"] or "?", 0) + 1
    print(f"frames={len(frames)} elapsed={elapsed}s  {counts}")

    steps = [f["data"] for f in frames if f["event"] == "steps"]
    if steps:
        first = steps[0] if isinstance(steps[0], list) else []
        last = steps[-1] if isinstance(steps[-1], list) else []
        print("steps 帧数:", len(steps))
        print("  第一段:", [(s.get("id"), s.get("elapsed_ms")) for s in first])
        print("  最后段:", [(s.get("id"), s.get("elapsed_ms")) for s in last])

    cites = [f["data"] for f in frames if f["event"] == "citations"]
    if cites and isinstance(cites[0], list):
        print(f"citations={len(cites[0])}")
        for c in cites[0][:6]:
            print(
                "  ",
                c.get("doc_id"),
                "p",
                c.get("page_start"),
                (c.get("section_path") or "")[:40],
                c.get("score"),
            )

    ver = [f["data"] for f in frames if f["event"] == "verification"]
    if ver:
        v = ver[0]
        print("verification keys:", sorted(v.keys()))

    answer = "".join(
        (f["data"].get("delta") or "") if isinstance(f["data"], dict) else (f["data"] if isinstance(f["data"], str) else "")
        for f in frames
        if f["event"] == "delta"
    )
    print(f"answer_len={len(answer)}")
    print("answer_head:", answer[:180].replace("\n", " "))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())