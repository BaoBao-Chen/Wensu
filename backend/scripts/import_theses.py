"""批量导入真实学位论文到 v2 知识库（幂等，可重跑）。

用法:
    python scripts/import_theses.py                      # 默认导入 v2 collection
    python scripts/import_theses.py --collection thesis_v2_bge_m3
    python scripts/import_theses.py --limit 2            # 调试用，只跑前 2 篇

说明:
- 重复导入同一文件时，引擎会先按 source 清掉该文档旧片段再重新入库；
  注册表 upsert 保留首次 ``uploaded_at``，可安全反复执行。
- 纯图扫描件标记 ``needs_ocr``：不切块、不向量化，也不伪造 chunk。
- 旧 collection 不在本脚本处理范围，保留作回退，不会被删除。
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.core.rag_engine import RAGEngine  # noqa: E402
from app.db import init_db  # noqa: E402
from app.services import registry_service  # noqa: E402


def _fallback_doc_id(source: str) -> str:
    return hashlib.md5(source.encode("utf-8")).hexdigest()[:12]


def main() -> int:
    parser = argparse.ArgumentParser(description="批量导入真实学位论文（幂等）")
    parser.add_argument(
        "--corpus-dir",
        default=str(ROOT / "data" / "corpus" / "theses"),
        help="PDF 语料目录",
    )
    parser.add_argument("--collection", default=None, help="目标 collection，默认取配置")
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 篇（调试）")
    args = parser.parse_args()

    settings = get_settings()
    collection = args.collection or settings.default_collection
    corpus_dir = Path(args.corpus_dir)
    files = sorted(corpus_dir.glob("*.pdf"))
    if args.limit > 0:
        files = files[: args.limit]

    init_db()
    engine = RAGEngine()

    rows: List[Dict[str, Any]] = []
    for f in files:
        started = time.time()
        result = engine.ingest_file(f, collection=collection)
        doc_id = result.doc_id or _fallback_doc_id(result.source)
        status = result.status or (
            registry_service.STATUS_NEEDS_OCR if result.needs_ocr else "indexed"
        )
        stage = "ocr" if result.needs_ocr else "index"
        progress = 0 if result.needs_ocr else 100

        registry_service.upsert_document(
            doc_id=doc_id,
            filename=result.filename,
            doc_name=result.filename,
            size_bytes=f.stat().st_size,
            pages=result.pages,
            words=result.words,
            chapters=result.num_sections,
            chunks=result.num_chunks,
            status=status,
            stage=stage,
            progress=progress,
            collection=collection,
            summary_one_line=result.summary_one_line,
            error=result.error,
        )
        rows.append(
            {
                "file": result.filename,
                "doc_id": doc_id,
                "pages": result.pages,
                "words": result.words,
                "chapters": result.num_sections,
                "chunks": result.num_chunks,
                "status": status,
                "summary": result.summary_one_line or "",
                "seconds": round(time.time() - started, 1),
                "error": result.error,
            }
        )
        print(
            f"[{status:9s}] {result.filename[:36]:38s} "
            f"pages={result.pages} words={result.words} "
            f"chapters={result.num_sections} chunks={result.num_chunks} "
            f"({rows[-1]['seconds']}s)"
        )
        if result.error:
            print(f"    错误: {result.error}")

    total = len(rows)
    indexed = [r for r in rows if r["status"] == registry_service.STATUS_INDEXED]
    needs_ocr = [r for r in rows if r["status"] == registry_service.STATUS_NEEDS_OCR]
    failed = [r for r in rows if r["status"] == registry_service.STATUS_FAILED]
    agg = {
        "collection": collection,
        "documents": total,
        "indexed": len(indexed),
        "needs_ocr": len(needs_ocr),
        "failed": len(failed),
        "total_chunks": sum(r["chunks"] for r in rows),
        "total_words": sum(r["words"] or 0 for r in rows),
        "total_chapters": sum(r["chapters"] for r in rows),
    }
    print("\n=== 汇总 ===")
    for k, v in agg.items():
        print(f"{k}: {v}")
    return 0 if not failed else 2


if __name__ == "__main__":
    raise SystemExit(main())
