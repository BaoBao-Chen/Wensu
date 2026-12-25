"""回填/重算 chunk 元数据中的页码锚点（裁定1：DOCX 估算分页）

背景：DOCX/MD/TXT 没有真实分页，阶段1 只给 PDF 写了 page_start/page_end，
导致同一功能（溯源页码）对 PDF 显示页码、对 DOCX 显示"无"。本脚本用
`PAGE_CHARS_PER_PAGE`（约 1200 字/页）的估算口径重新切片，把
`page_start / page_end / page_count / page_start_estimated` 写回已有 chunk，
**不重新嵌入**（正文与 chunk_id 不变，向量可复用）。

用法:
    python scripts/backfill_page_estimates.py --collection thesis_bge_m3 --dry-run
    python scripts/backfill_page_estimates.py --collection thesis_bge_m3 --docs doc_02 doc_04
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.core.document_loader import DocumentLoader  # noqa: E402
from app.core.sectionizer import chunk_document  # noqa: E402
from app.core.vector_store import ChromaVectorStore  # noqa: E402

PAGE_KEYS = ("page_start", "page_end", "page_count", "page_start_estimated", "page_count_estimated")


def _doc_sources(col, doc_id: str) -> List[str]:
    got = col.get(where={"doc_id": doc_id}, include=["metadatas"])
    sources = {(m or {}).get("source") for m in got.get("metadatas") or []}
    return sorted(s for s in sources if s)


def main() -> int:
    parser = argparse.ArgumentParser(description="回填 chunk 页码锚点")
    parser.add_argument("--collection", default="thesis_bge_m3")
    parser.add_argument("--docs", nargs="*", default=None, help="只处理这些 doc_id")
    parser.add_argument("--dry-run", action="store_true", help="只打印差异，不写库")
    parser.add_argument("--json-out", default=None)
    args = parser.parse_args()

    settings = get_settings()
    store = ChromaVectorStore()
    if args.collection not in store.list_collections():
        print(f"collection 不存在: {args.collection}")
        return 2
    col = store.get_or_create_collection(args.collection)

    all_meta = col.get(include=["metadatas"])
    by_doc: Dict[str, Dict[str, Any]] = defaultdict(dict)
    for cid, meta in zip(all_meta["ids"], all_meta["metadatas"]):
        by_doc[(meta or {}).get("doc_id") or "?"][cid] = meta

    doc_ids = args.docs or sorted(by_doc)
    report: List[Dict[str, Any]] = []

    for doc_id in doc_ids:
        existing = by_doc.get(doc_id) or {}
        if not existing:
            report.append({"doc_id": doc_id, "skipped": "collection 中没有该文档"})
            continue
        sources = _doc_sources(col, doc_id)
        if not sources:
            report.append({"doc_id": doc_id, "skipped": "缺少 source 元数据，无法回读原文"})
            continue
        source = sources[0]
        if not Path(source).exists():
            report.append({"doc_id": doc_id, "skipped": f"原文件不存在: {source}"})
            continue

        loaded = DocumentLoader().load(source)
        chunks = chunk_document(
            loaded,
            doc_id=doc_id,
            window=settings.chunk_size,
            overlap=settings.chunk_overlap,
        )
        new_ids = [c.chunk_id for c in chunks]
        missing = [i for i in new_ids if i not in existing]
        if missing:
            report.append(
                {
                    "doc_id": doc_id,
                    "skipped": f"切片结果与库内不一致（{len(missing)} 个新 id 缺失），"
                    "需整篇重新入库而不是回填元数据",
                }
            )
            continue

        ids: List[str] = []
        metas: List[Dict[str, Any]] = []
        changed = 0
        for chunk in chunks:
            old = existing[chunk.chunk_id]
            # 页码相关键一律以本轮重算结果为准，避免残留旧的估算标记
            merged = {k: v for k, v in old.items() if k not in PAGE_KEYS}
            merged.update({k: str(v) for k, v in chunk.metadata.items()})
            changed += int(
                any(str(old.get(k)) != str(merged.get(k)) for k in PAGE_KEYS)
            )
            ids.append(chunk.chunk_id)
            metas.append(merged)

        if not args.dry_run:
            store.update_metadata(args.collection, ids, metas)

        report.append(
            {
                "doc_id": doc_id,
                "source": Path(source).name,
                "has_real_pages": loaded.has_real_pages,
                "page_count": int(metas[0].get("page_count") or 0),
                "page_count_estimated": metas[0].get("page_count_estimated"),
                "chunks": len(ids),
                "page_anchor_changed": changed,
                "written": not args.dry_run,
            }
        )
        print(json.dumps(report[-1], ensure_ascii=False))

    print("\n=== 汇总 ===")
    ok = [r for r in report if "skipped" not in r]
    print(
        f"处理文档 {len(ok)}/{len(doc_ids)}；"
        f"回填 chunk {sum(r['chunks'] for r in ok)} 个；"
        f"页码变化 {sum(r['page_anchor_changed'] for r in ok)} 个"
    )
    for r in report:
        if "skipped" in r:
            print(f"  跳过 {r['doc_id']}: {r['skipped']}")

    if args.json_out:
        Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json_out).write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"已写入 {args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())