"""章节数三接口同源一致性校验（真实语料 + 真实 Chroma 库）

口径（已写进契约）：``chapters`` = 落库 chunk 元数据里 distinct ``section_id`` 的数量，
三个接口必须同源聚合，不允许各算各的：
- ``GET /api/documents``            → 每篇的 ``chapters``
- ``GET /api/documents/{id}``       → 单篇 ``chapters``
- ``GET /api/documents/{id}/chapters`` → 该篇章节列表长度

用法（在 backend 目录）::

    python scripts/verify_chapters_consistency.py
    python scripts/verify_chapters_consistency.py --json out.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


def _count_nodes(nodes) -> int:
    """章节接口返回的是树（items[].children[]）；口径是 distinct section 数，按节点总数算。"""
    if not nodes:
        return 0
    return sum(1 + _count_nodes(n.get("children") or []) for n in nodes)


def main() -> int:
    ap = argparse.ArgumentParser(description="章节数三接口同源校验")
    ap.add_argument("--json", default="")
    args = ap.parse_args()

    client = TestClient(app)
    payload = client.get("/api/documents", params={"page": 1, "page_size": 100}).json()
    docs = list(payload.get("items") or [])
    total = int(payload.get("total") or len(docs))
    page = 2
    while len(docs) < total and page <= 20:  # page_size 上限 100，按 total 翻页
        more = client.get(
            "/api/documents", params={"page": page, "page_size": 100}
        ).json()
        batch = more.get("items") or []
        if not batch:
            break
        docs.extend(batch)
        page += 1

    mismatches = []
    checked = 0
    total_chapters = 0
    for d in docs:
        doc_id = d.get("doc_id") or d.get("id")
        if not doc_id:
            continue
        n_list = int(d.get("chapters") or 0)
        detail = client.get(f"/api/documents/{doc_id}")
        if detail.status_code != 200:
            mismatches.append({"doc_id": doc_id, "error": f"detail {detail.status_code}"})
            continue
        n_detail = int(detail.json().get("chapters") or 0)
        chap = client.get(f"/api/documents/{doc_id}/chapters")
        if chap.status_code != 200:
            mismatches.append({"doc_id": doc_id, "error": f"chapters {chap.status_code}"})
            continue
        payload = chap.json()
        items = payload.get("items", payload.get("chapters", payload))
        if isinstance(items, dict):
            items = items.get("items") or []
        n_chap = _count_nodes(items)
        checked += 1
        total_chapters += n_chap
        if not (n_list == n_detail == n_chap):
            mismatches.append(
                {
                    "doc_id": doc_id,
                    "title": d.get("title") or d.get("filename"),
                    "list": n_list,
                    "detail": n_detail,
                    "chapters_endpoint": n_chap,
                }
            )

    summary = {
        "documents": len(docs),
        "checked": checked,
        "total_chapters": total_chapters,
        "mismatch_count": len(mismatches),
        "mismatches": mismatches,
    }
    print(
        f"[chapters] 文档 {summary['documents']} 篇，逐个核对 {checked} 篇，"
        f"章节合计 {total_chapters}，不一致 {len(mismatches)} 处"
    )
    for m in mismatches[:10]:
        print("  !", m)
    if args.json:
        Path(args.json).write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"已写入 {args.json}")
    return 0 if not mismatches else 1


if __name__ == "__main__":
    raise SystemExit(main())