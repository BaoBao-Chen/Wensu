"""A1 验收脚本：对比结论的引用必须"去哈希、可读、可回溯"

做两件事：
1. ``POST /api/compare``（默认 doc_03 vs doc_04）生成一次对比；
2. ``GET /api/compare/{id}`` 回读，对**每个 citation** 断言：
   - ``doc_id`` / ``doc_name`` / ``section_title`` / ``page_start`` 非空；
   - ``chunk_id`` 允许保留（回溯用），但不得出现在任何展示文案里；
   - 所有展示文案（单元格 text、结论、差异、note）里 ``[0-9a-f]{8,}`` 命中 0 次。

用法::

    python scripts/verify_a1_citations.py
    python scripts/verify_a1_citations.py --docs doc_01 doc_02 --json-out out.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from typing import Any, Dict, List

import requests

HASH_RE = re.compile(r"[0-9a-f]{8,}")


def _display_texts(payload: Dict[str, Any]) -> List[tuple]:
    """收集所有会展示给用户的文本：{(位置描述, 文本)}"""
    out: List[tuple] = []
    for row in payload.get("matrix") or []:
        dim = row.get("dimension", "")
        for cell in row.get("cells") or []:
            out.append((f"{dim}/{cell.get('doc_id')}/text", cell.get("text") or ""))
            if cell.get("note"):
                out.append((f"{dim}/{cell.get('doc_id')}/note", cell["note"]))
    out.append(("conclusion", payload.get("conclusion") or ""))
    for i, diff in enumerate(payload.get("differences") or [], start=1):
        out.append((f"differences[{i}]", diff))
    return out


def _citations(payload: Dict[str, Any]) -> List[tuple]:
    rows: List[tuple] = []
    for row in payload.get("matrix") or []:
        dim = row.get("dimension", "")
        for cell in row.get("cells") or []:
            for c in cell.get("citations") or []:
                rows.append((f"{dim}/{cell.get('doc_id')}", c))
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description="A1：对比引用去哈希验收")
    ap.add_argument("--base-url", default="http://127.0.0.1:8000")
    ap.add_argument("--docs", nargs="+", default=["doc_03", "doc_04"])
    ap.add_argument("--dims", nargs="*", default=[])
    ap.add_argument("--collection", default="thesis_bge_m3")
    ap.add_argument("--question", default=None)
    ap.add_argument("--json-out", default=None)
    ap.add_argument("--timeout", type=int, default=600)
    args = ap.parse_args()

    resp = requests.post(
        f"{args.base_url}/api/compare",
        json={
            "doc_ids": args.docs,
            "dimensions": args.dims or None,
            "collection": args.collection,
            "question": args.question,
        },
        timeout=args.timeout,
    )
    if resp.status_code != 200:
        print(f"[FAIL] POST /api/compare HTTP {resp.status_code}: {resp.text[:400]}")
        return 1
    created = resp.json()
    cid = created.get("comparison_id")
    print(f"comparison_id = {cid}")

    # 回读接口（前端展示走这条）
    resp = requests.get(f"{args.base_url}/api/compare/{cid}", timeout=60)
    if resp.status_code != 200:
        print(f"[FAIL] GET /api/compare/{cid} HTTP {resp.status_code}: {resp.text[:400]}")
        return 1
    payload = resp.json()
    # GET /api/compare/{id} 把矩阵放在 result 里；POST 直接返回矩阵，两种都兼容
    if isinstance(payload.get("result"), dict):
        payload = {**payload, **payload["result"]}

    failures: List[str] = []
    cites = _citations(payload)
    print(f"引用总数 = {len(cites)}")

    for where, c in cites:
        for field in ("doc_id", "doc_name", "section_title", "page_start"):
            if c.get(field) in (None, "", 0):
                failures.append(f"{where}: citation 缺字段 {field} -> {json.dumps(c, ensure_ascii=False)[:160]}")
        if not c.get("ref"):
            failures.append(f"{where}: citation 缺少 ref 序号")
        if not c.get("text_snippet"):
            failures.append(f"{where}: citation 缺少 text_snippet")

    hash_hits: List[str] = []
    for where, text in _display_texts(payload):
        if not text:
            continue
        for m in HASH_RE.finditer(text):
            hash_hits.append(f"{where}: 命中哈希片段 `{m.group(0)}`")

    if hash_hits:
        failures.extend(hash_hits)

    # 跨文档错配检查：citation.doc_id 必须等于所在列的 doc_id
    for row in payload.get("matrix") or []:
        dim = row.get("dimension", "")
        for cell in row.get("cells") or []:
            for c in cell.get("citations") or []:
                if c.get("doc_id") != cell.get("doc_id"):
                    failures.append(
                        f"{dim}/{cell.get('doc_id')}: 引用落在 {c.get('doc_id')}"
                    )

    # 展示样例（人工核对可读性）
    print("\n=== 引用样例（前 5 条） ===")
    for where, c in cites[:5]:
        print(
            f"[{where}] ref={c.get('ref')} doc={c.get('doc_id')}({c.get('doc_name')}) "
            f"章节={c.get('section_title')} 页={c.get('page_start')} "
            f"chunk_id={c.get('chunk_id')}"
        )

    found = sum(
        1
        for row in payload.get("matrix") or []
        for cell in row.get("cells") or []
        if cell.get("found")
    )
    total_cells = sum(len(row.get("cells") or []) for row in payload.get("matrix") or [])
    print(f"\n对比格 found: {found}/{total_cells}")

    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as fp:
            json.dump(payload, fp, ensure_ascii=False, indent=2)
        print(f"明细已写入 {args.json_out}")

    if failures:
        print(f"\n[FAIL] {len(failures)} 项不达标：")
        for f in failures[:30]:
            print("  -", f)
        return 1

    print("\n[PASS] 所有 citation 均有 doc_id/doc_name/section_title/page_start；展示文案无哈希片段；无跨文档错配。")
    return 0


if __name__ == "__main__":
    sys.exit(main())