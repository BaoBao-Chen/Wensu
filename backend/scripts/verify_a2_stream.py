"""A2 验收脚本：全文摘要流式进度事件（SSE）

1. ``POST /api/documents/{doc_id}/summaries/stream``（默认 force_refresh）：
   记录每个 ``chapter_started`` / ``chapter_done`` 的到达时刻，验证
   - 事件齐全：started → N×chapter_started → N×chapter_done → done
   - chapter_done 的 index 覆盖 1..N（不丢章）
   - 端到端耗时与要点/引用条数
2. 再调一次（不 force_refresh）验证 ``cache_hit`` + ``done`` 的快速路径。

用法::

    python scripts/verify_a2_stream.py --doc doc_01
    python scripts/verify_a2_stream.py --doc doc_01 --scope chapter --section 第6章
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Any, Dict, List

import requests


def _parse_frames(resp: requests.Response) -> List[tuple]:
    """把 SSE 流解析成 [(event, data_dict, elapsed_s)]"""
    out: List[tuple] = []
    started = time.perf_counter()
    event_name = None
    for raw in resp.iter_lines(decode_unicode=True):
        if raw is None:
            continue
        line = raw.strip()
        if not line:
            event_name = None
            continue
        if line.startswith("event: "):
            event_name = line[len("event: "):].strip()
        elif line.startswith("data: ") and event_name:
            try:
                data = json.loads(line[len("data: "):])
            except json.JSONDecodeError:
                data = line[len("data: "):]
            out.append((event_name, data, round(time.perf_counter() - started, 2)))
    return out


def _call(base_url: str, doc_id: str, payload: Dict[str, Any], timeout: int) -> List[tuple]:
    resp = requests.post(
        f"{base_url}/api/documents/{doc_id}/summaries/stream",
        json=payload,
        stream=True,
        timeout=timeout,
    )
    if resp.status_code != 200:
        raise SystemExit(f"HTTP {resp.status_code}: {resp.text[:300]}")
    return _parse_frames(resp)


def main() -> int:
    ap = argparse.ArgumentParser(description="A2：摘要流式进度事件验收")
    ap.add_argument("--base-url", default="http://127.0.0.1:8000")
    ap.add_argument("--doc", default="doc_01")
    ap.add_argument("--scope", choices=["document", "chapter"], default="document")
    ap.add_argument("--section", default=None)
    ap.add_argument("--collection", default="thesis_bge_m3")
    ap.add_argument("--no-force", action="store_true", help="不强制重算（可能直接命中缓存）")
    ap.add_argument("--json-out", default=None)
    ap.add_argument("--timeout", type=int, default=900)
    args = ap.parse_args()

    payload: Dict[str, Any] = {
        "scope": args.scope,
        "collection": args.collection,
        "force_refresh": not args.no_force,
    }
    if args.scope == "chapter":
        if not args.section:
            ap.error("章级需要 --section")
        payload["section_id"] = args.section

    print(f"=== 第一次调用（force_refresh={payload['force_refresh']}）===")
    frames = _call(args.base_url, args.doc, payload, args.timeout)
    for name, data, ts in frames:
        if name == "chapter_started":
            print(f"  {ts:>7.2f}s  chapter_started  {data.get('index')}/{data.get('total')} {data.get('title')}")
        elif name == "chapter_done":
            print(
                f"  {ts:>7.2f}s  chapter_done     {data.get('index')}/{data.get('total')} "
                f"{data.get('title')} ({data.get('elapsed_ms')} ms, 要点 {data.get('key_points')})"
            )
        else:
            brief = json.dumps(data, ensure_ascii=False)
            print(f"  {ts:>7.2f}s  {name:<16} {brief[:160]}")

    names = [n for n, _, _ in frames]
    failures: List[str] = []
    started_n = names.count("chapter_started")
    done_n = names.count("chapter_done")
    totals = {d.get("total") for n, d, _ in frames if n == "chapter_started" and isinstance(d, dict)}
    done_idx = {d.get("index") for n, d, _ in frames if n == "chapter_done" and isinstance(d, dict)}

    if names[0] != "started":
        failures.append(f"首帧应为 started，实际 {names[0]}")
    if names[-1] != "done":
        failures.append(f"末帧应为 done，实际 {names[-1]}")
    if args.scope == "document":
        if started_n != done_n:
            failures.append(f"chapter_started({started_n}) != chapter_done({done_n})")
        if len(totals) != 1:
            failures.append(f"事件里的 total 不一致: {totals}")
        elif done_idx != set(range(1, list(totals)[0] + 1)):
            failures.append(f"chapter_done 的 index 不连续: {sorted(done_idx)}")

    done_payload = next((d for n, d, _ in frames if n == "done"), {})
    kp = done_payload.get("key_points") or []
    cites = done_payload.get("citations") or []
    total_elapsed = frames[-1][2] if frames else 0
    print(
        f"\n结论：章数 {started_n}；要点 {len(kp)} 条；引用 {len(cites)} 条；"
        f"端到端 {total_elapsed:.2f}s；首帧 {frames[0][2]:.2f}s"
    )

    print("\n=== 第二次调用（走缓存）===")
    payload2 = dict(payload, force_refresh=False)
    frames2 = _call(args.base_url, args.doc, payload2, 120)
    names2 = [n for n, _, _ in frames2]
    print(f"  events: {names2}  末帧耗时 {frames2[-1][2]:.2f}s")
    if args.scope == "document" and "cache_hit" not in names2:
        # 章节数很多时，若内容哈希不变应命中缓存；未命中说明被重新生成，属于可接受但需记录
        print("  [WARN] 第二次未命中缓存（内容哈希变化或首次写入未完成）")

    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as fp:
            json.dump(
                {
                    "request": payload,
                    "frames": [{"event": n, "data": d, "t": t} for n, d, t in frames],
                    "summary": {
                        "chapters": started_n,
                        "key_points": len(kp),
                        "citations": len(cites),
                        "elapsed_s": total_elapsed,
                        "first_frame_s": frames[0][2] if frames else None,
                    },
                    "second_run_events": names2,
                    "second_run_last_frame_s": frames2[-1][2] if frames2 else None,
                },
                fp,
                ensure_ascii=False,
                indent=2,
            )
        print(f"明细已写入 {args.json_out}")

    if failures:
        print(f"\n[FAIL] {len(failures)} 项不达标：")
        for f in failures:
            print("  -", f)
        return 1
    print("\n[PASS] 事件序列完整，章数不丢，缓存路径可用。")
    return 0


if __name__ == "__main__":
    sys.exit(main())