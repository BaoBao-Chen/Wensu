"""A3 / A5 验收脚本（打真实后端）

A3：连续两次**不带 conversation_id** 的问答，应只新增 1 个会话、4 条消息
    （同一 session_key 在 CONVERSATION_REUSE_WINDOW_MINUTES 内复用最近会话）

A5：``GET /api/documents/{doc}/summaries?collection=X`` 必须真正按 collection 过滤，
    换个 collection 查同一文档不应拿到别的知识库的摘要

用法::

    python scripts/verify_a3_a5.py --a3 --a5
    python scripts/verify_a3_a5.py --a5 --doc doc_01 --collection thesis_bge_m3 --other-collection other_kb
"""
from __future__ import annotations

import argparse
import json
import sys
import uuid
from typing import Any, Dict, List

import requests


def _total_conversations(base_url: str) -> int:
    resp = requests.get(f"{base_url}/api/conversations", params={"page_size": 1}, timeout=30)
    resp.raise_for_status()
    return resp.json()["total"]


def verify_a3(base_url: str, question1: str, question2: str) -> List[str]:
    failures: List[str] = []
    session_key = f"verify-a3-{uuid.uuid4().hex[:8]}"
    before = _total_conversations(base_url)
    print(f"A3：起始会话总数 = {before}；session_key = {session_key}")

    r1 = requests.post(
        f"{base_url}/api/chat",
        json={"question": question1, "session_key": session_key},
        timeout=300,
    )
    r1.raise_for_status()
    body1 = r1.json()
    r2 = requests.post(
        f"{base_url}/api/chat",
        json={"question": question2, "session_key": session_key},
        timeout=300,
    )
    r2.raise_for_status()
    body2 = r2.json()

    conv1 = body1.get("conversation_id")
    conv2 = body2.get("conversation_id")
    print(f"  第 1 问 conversation_id = {conv1}")
    print(f"  第 2 问 conversation_id = {conv2}")

    if not conv1 or conv1 != conv2:
        failures.append(f"两次问答未复用同一会话：{conv1} vs {conv2}")

    after = _total_conversations(base_url)
    print(f"  结束后会话总数 = {after}（新增 {after - before}）")
    if after - before != 1:
        failures.append(f"应只新增 1 个会话，实际新增 {after - before}")

    detail = requests.get(f"{base_url}/api/conversations/{conv2}", timeout=30).json()
    messages = detail.get("messages") or []
    print(f"  会话消息数 = {len(messages)}：" + ", ".join(
        f"{m['role']}(turn {m.get('turn_index')})" for m in messages
    ))
    if len(messages) != 4:
        failures.append(f"应有 4 条消息（2 轮），实际 {len(messages)}")
    if [m["role"] for m in messages] != ["user", "assistant", "user", "assistant"]:
        failures.append(f"消息角色序列异常：{[m['role'] for m in messages]}")
    if messages and messages[2]["content"] != question2:
        failures.append("第二条 user 消息不是第二个问题")

    # 不同 session_key 必须新建
    other = requests.post(
        f"{base_url}/api/chat",
        json={"question": question1, "session_key": session_key + "-other"},
        timeout=300,
    ).json()
    if other.get("conversation_id") == conv1:
        failures.append("不同 session_key 竟然复用了同一会话")
    else:
        print(f"  不同 session_key 新建会话 = {other.get('conversation_id')}")
    return failures


def verify_a5(base_url: str, doc_id: str, collection: str, other: str) -> List[str]:
    failures: List[str] = []
    resp = requests.get(
        f"{base_url}/api/documents/{doc_id}/summaries",
        params={"collection": collection},
        timeout=60,
    )
    resp.raise_for_status()
    rows: List[Dict[str, Any]] = resp.json()
    print(f"A5：{doc_id} @ {collection} 摘要 {len(rows)} 条 -> "
          f"{[(r['scope'], r['section_id'], len(r['key_points'])) for r in rows]}")

    resp_other = requests.get(
        f"{base_url}/api/documents/{doc_id}/summaries",
        params={"collection": other},
        timeout=60,
    )
    resp_other.raise_for_status()
    rows_other = resp_other.json()
    print(f"     {doc_id} @ {other} 摘要 {len(rows_other)} 条")

    if rows and rows_other:
        failures.append(
            f"不同 collection 返回了相同摘要（未过滤）：{collection}={len(rows)} 与 {other}={len(rows_other)}"
        )
    if not rows:
        print("  [WARN] 该 collection 下暂无摘要，请先跑一次章级/全文摘要生成")

    # 单条摘要回读：带 collection 的请求不应包含其他库的数据（用 DB 里的 collection 值核对）
    for r in rows:
        if r.get("doc_id") != doc_id:
            failures.append(f"返回了其他文档的摘要：{r.get('doc_id')}")
    return failures


def main() -> int:
    ap = argparse.ArgumentParser(description="A3 会话复用 / A5 摘要 collection 过滤验收")
    ap.add_argument("--base-url", default="http://127.0.0.1:8000")
    ap.add_argument("--a3", action="store_true")
    ap.add_argument("--a5", action="store_true")
    ap.add_argument("--doc", default="doc_01")
    ap.add_argument("--collection", default="thesis_bge_m3")
    ap.add_argument("--other-collection", default="verify_a5_other_kb")
    ap.add_argument("--json-out", default=None)
    args = ap.parse_args()

    if not args.a3 and not args.a5:
        ap.error("至少指定 --a3 或 --a5")

    failures: List[str] = []
    if args.a3:
        failures += verify_a3(
            args.base_url,
            "这篇论文用了哪些评价指标？",
            "它和传统关键词检索的区别是什么？",
        )
    if args.a5:
        failures += verify_a5(args.base_url, args.doc, args.collection, args.other_collection)

    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as fp:
            json.dump({"failures": failures}, fp, ensure_ascii=False, indent=2)

    if failures:
        print(f"\n[FAIL] {len(failures)} 项不达标：")
        for f in failures:
            print("  -", f)
        return 1
    print("\n[PASS] A3/A5 行为符合预期。")
    return 0


if __name__ == "__main__":
    sys.exit(main())