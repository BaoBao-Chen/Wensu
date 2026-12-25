"""端到端摘要冒烟脚本（章节总结线）

打到正在运行的后端（默认 http://127.0.0.1:8000），调用章级 / 全文摘要接口，
打印 JSON 摘要（cached、要点数、引用数、耗时）。

用法:
    python scripts/smoke_summary.py --doc doc_01 --section "第6章" --collection thesis_bge_m3
    python scripts/smoke_summary.py --doc doc_01 --scope document --collection thesis_bge_m3 --force-refresh
    python scripts/smoke_summary.py --doc doc_01 --list
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

import requests

DEFAULT_BASE_URL = "http://127.0.0.1:8000"
DEFAULT_COLLECTION = "thesis_bge_m3"


def _post_summary(
    base_url: str,
    doc_id: str,
    scope: str,
    section_id: Optional[str],
    collection: str,
    force_refresh: bool,
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "scope": scope,
        "collection": collection,
        "force_refresh": force_refresh,
    }
    if scope == "chapter":
        payload["section_id"] = section_id
    resp = requests.post(
        f"{base_url}/api/documents/{doc_id}/summaries",
        json=payload,
        timeout=300,
    )
    resp.raise_for_status()
    return resp.json()


def _get_list(
    base_url: str, doc_id: str, scope: Optional[str], collection: Optional[str]
) -> Any:
    params: Dict[str, str] = {}
    if scope:
        params["scope"] = scope
    if collection:
        params["collection"] = collection
    resp = requests.get(
        f"{base_url}/api/documents/{doc_id}/summaries",
        params=params,
        timeout=60,
    )
    resp.raise_for_status()
    return resp.json()


def main() -> int:
    parser = argparse.ArgumentParser(description="章节 / 全文摘要冒烟")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--doc", required=True, help="文档 doc_id，如 doc_01")
    parser.add_argument(
        "--section",
        default=None,
        help="章级：section_id 或章节标题前缀（如“第6章”）",
    )
    parser.add_argument("--collection", default=DEFAULT_COLLECTION)
    parser.add_argument(
        "--scope", choices=["chapter", "document"], default="chapter"
    )
    parser.add_argument(
        "--force-refresh", action="store_true", help="强制重算并 upsert 缓存"
    )
    parser.add_argument(
        "--list", action="store_true", help="只读取已缓存摘要列表，不触发生成"
    )
    parser.add_argument("--json-out", default=None, help="把结果写到 JSON 文件")
    args = parser.parse_args()

    started = time.perf_counter()
    try:
        if args.list:
            data = _get_list(args.base_url, args.doc, args.scope, args.collection)
        else:
            if args.scope == "chapter" and not args.section:
                parser.error("章级总结需要 --section（章节 id 或标题前缀）")
            data = _post_summary(
                args.base_url,
                args.doc,
                args.scope,
                args.section,
                args.collection,
                args.force_refresh,
            )
    except requests.RequestException as exc:
        print(f"请求失败: {exc}", file=sys.stderr)
        resp = getattr(exc, "response", None)
        if resp is not None:
            print(resp.text, file=sys.stderr)
        return 2

    elapsed_ms = round((time.perf_counter() - started) * 1000, 1)

    if isinstance(data, list):
        summary: Dict[str, Any] = {
            "items": len(data),
            "elapsed_ms": elapsed_ms,
            "summaries": data,
        }
        print(f"已缓存摘要 {len(data)} 条；耗时 {elapsed_ms} ms")
    else:
        key_points = data.get("key_points") or []
        citations = data.get("citations") or []
        summary = {
            "doc_id": data.get("doc_id"),
            "scope": data.get("scope"),
            "section_id": data.get("section_id"),
            "title": data.get("title"),
            "cached": data.get("cached"),
            "key_points_count": len(key_points),
            "citations_count": len(citations),
            "elapsed_ms": elapsed_ms,
            "summary": data.get("summary"),
            "key_points": key_points,
            "citations": citations,
            "model": data.get("model"),
            "prompt_version": data.get("prompt_version"),
            "created_at": data.get("created_at"),
        }
        print(
            f"cached={summary['cached']}；要点 {len(key_points)} 条；"
            f"引用 {len(citations)} 条；耗时 {elapsed_ms} ms"
        )

    print(json.dumps(summary, ensure_ascii=False, indent=2))

    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"明细已写入 {args.json_out}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
