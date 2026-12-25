"""导入本地真实学位论文语料，按文件名顺序建立可追溯的 doc_id 元数据

语料目录默认 ``backend/data/corpus/theses``（中北大学学位论文，著作权归原作者与
培养单位，仅用于本毕业设计本地解析 / 检索 / 评测，不随仓库分发，已被 .gitignore 忽略）。
doc_id 按文件名排序依次记为 ``doc_01``、``doc_02`` …。

用法:
    python scripts/import_samples.py --collection thesis_bge_m3 --dry-run
    python scripts/import_samples.py --collection thesis_bge_m3 --rebuild
    python scripts/import_samples.py --dir <语料目录> --dry-run
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# 让脚本能从项目根目录运行
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from app.core.document_loader import DocumentLoader  # noqa: E402
from app.core.rag_engine import RAGEngine  # noqa: E402
from app.core.sectionizer import build_section_tree  # noqa: E402
from app.utils.logger import logger  # noqa: E402

DEFAULT_SAMPLE_DIR = ROOT / "data" / "corpus" / "theses"
SUPPORTED_SUFFIXES = (".pdf", ".docx")


def _collect_samples(sample_dir: Path) -> Dict[str, Dict[str, Path]]:
    """按文件名排序归集可用格式：{doc_id: {"pdf": path, "docx": path}}"""
    grouped: Dict[str, Dict[str, Path]] = {}
    files = sorted(
        fp for fp in sample_dir.iterdir()
        if fp.is_file() and fp.suffix.lower() in SUPPORTED_SUFFIXES
    )
    for i, fp in enumerate(files, start=1):
        code = f"doc_{i:02d}"
        grouped.setdefault(code, {})[fp.suffix.lstrip(".").lower()] = fp
    return grouped


def _pick(grouped: Dict[str, Dict[str, Path]], fmt: str) -> List[Tuple[str, Path]]:
    picked: List[Tuple[str, Path]] = []
    for code in sorted(grouped):
        formats = grouped[code]
        if fmt == "pdf":
            path = formats.get("pdf")
        elif fmt == "docx":
            path = formats.get("docx")
        else:
            # mixed：优先 PDF，缺失再回落到 DOCX
            path = formats.get("pdf") or formats.get("docx")
        if path is None:
            logger.warning(f"{code} 缺少 {fmt} 文件，跳过")
            continue
        picked.append((code, path))
    return picked


def _describe(path: Path, doc_id: str) -> Optional[dict]:
    """解析一次只为拿到结构统计（与入库共用同一套解析器）"""
    try:
        doc = DocumentLoader().load(path)
        tree = build_section_tree(doc.blocks, doc_id=doc_id)
        return {
            "blocks": len(doc.blocks),
            "headings": sum(1 for b in doc.blocks if b.is_heading),
            "sections": len(tree.order),
            "page_count": doc.estimated_page_count,
            "page_count_real": doc.has_real_pages,
        }
    except Exception as exc:  # pragma: no cover
        logger.error(f"结构探测失败 {path.name}: {exc}")
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description="导入本地真实学位论文语料")
    parser.add_argument("--dir", default=str(DEFAULT_SAMPLE_DIR), help="语料目录")
    parser.add_argument("--collection", default="thesis_bge_m3", help="目标知识库")
    parser.add_argument(
        "--format",
        default="mixed",
        choices=["mixed", "pdf", "docx"],
        help="mixed=优先 PDF，缺失回落到 DOCX；pdf/docx=只取指定格式",
    )
    parser.add_argument("--dry-run", action="store_true", help="只解析不写入向量库")
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="导入前先删除目标 collection（重建）",
    )
    args = parser.parse_args()

    sample_dir = Path(args.dir)
    if not sample_dir.is_dir():
        logger.error(f"语料目录不存在: {sample_dir}")
        return 1

    grouped = _collect_samples(sample_dir)
    picked = _pick(grouped, args.format)
    if not picked:
        logger.error("没有匹配到待导入文件")
        return 1

    engine = RAGEngine()
    if args.rebuild and not args.dry_run:
        engine.vector_store.delete_collection(args.collection)
        logger.info(f"已删除旧 collection: {args.collection}")

    rows = []
    failed = 0
    for code, path in picked:
        meta = {
            "doc_id": code,
            "doc_code": code,
            "title": path.stem,
            "source_format": path.suffix.lstrip("."),
            "sample_set": "real_thesis",
        }
        stats = _describe(path, code) or {}
        meta["page_count"] = str(stats.get("page_count", 0))
        meta["page_count_estimated"] = "true" if stats else "false"
        if args.dry_run:
            rows.append(
                {
                    "doc_code": code,
                    "file": path.name,
                    "format": meta["source_format"],
                    "chunks": "-",
                    "sections": stats.get("sections", 0),
                    "pages": stats.get("page_count", 0),
                    "pages_real": stats.get("page_count_real", False),
                    "status": "dry-run",
                }
            )
            continue

        result = engine.ingest_file(path, collection=args.collection, metadata=meta)
        if not result.success:
            failed += 1
        rows.append(
            {
                "doc_code": code,
                "file": path.name,
                "format": meta["source_format"],
                "chunks": result.num_chunks,
                "sections": result.num_sections,
                "pages": stats.get("page_count", 0),
                "pages_real": stats.get("page_count_real", False),
                "status": "indexed" if result.success else f"failed: {result.error}",
            }
        )

    print(json.dumps(rows, ensure_ascii=False, indent=2))
    if not args.dry_run:
        info = engine.vector_store.collection_info(args.collection)
        print(json.dumps({"collection_info": info}, ensure_ascii=False, indent=2))
    ok = sum(1 for r in rows if r["status"] in ("indexed", "dry-run"))
    print(f"\n汇总: 成功 {ok} / 总计 {len(rows)}，失败 {failed}")
    return 0 if failed == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
