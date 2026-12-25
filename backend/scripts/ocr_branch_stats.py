"""OCR Markdown 分支 vs 文本层分支：块数分布 / 硬切率 / 锚点完整性对照

只读脚本：不写向量库、不改语料，输出 JSON + 控制台表，供论文"解析分支对照"一节引用。

硬切率口径（两分支完全一致）：
    硬切块 = 长度达到窗口上限（chunk_size）且末尾不是句末标点 的 chunk 占比。
    章节内贪心打包会把段落整块并入窗口；只有"单段本身就超过窗口"时才会被
    硬切成非语义边界，这个口径直接反映该风险。

用法：
    python scripts/ocr_branch_stats.py                       # 12 篇全跑
    python scripts/ocr_branch_stats.py --only-ocr            # 只看 4 篇扫描件
    python scripts/ocr_branch_stats.py --json out.json
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.core.chunker import TextChunk  # noqa: E402
from app.core.document_loader import DocumentLoader  # noqa: E402
from app.core.sectionizer import chunk_document  # noqa: E402

SENT_END = "。！？；…!?;."
OCR_DOC_IDS = {"b9f6984397e5", "4556c3ac35cb", "dcc566739fc2", "fa6512869e40"}


def _hard_cut(chunks: List[TextChunk], window: int) -> int:
    n = 0
    for c in chunks:
        t = c.text.rstrip()
        if len(t) >= window and (not t or t[-1] not in SENT_END):
            n += 1
    return n


def _doc_stats(doc, doc_id: str, window: int, overlap: int) -> Dict[str, Any]:
    started = time.time()
    chunks = chunk_document(doc, doc_id=doc_id, window=window, overlap=overlap)
    elapsed = time.time() - started
    lengths = sorted(len(c.text) for c in chunks)
    sections = {c.metadata["section_id"] for c in chunks}
    paths = {c.metadata["section_path"] for c in chunks}
    missing = [
        k
        for k in ("page", "section_id", "section_path", "para_index")
        if any(c.metadata.get(k) in (None, "") for c in chunks)
    ]
    hc = _hard_cut(chunks, window)
    return {
        "doc_id": doc_id,
        "file": doc.filename,
        "branch": (
            "journal"
            if doc.metadata.get("journal_branch")
            else ("ocr_markdown" if doc.metadata.get("ocr_source") else "text_layer")
        ),
        "pages": int(doc.metadata.get("page_count") or doc.page_count or 0),
        "blocks": len(doc.blocks),
        "headings": sum(1 for b in doc.blocks if b.is_heading),
        "chars": len(doc.content),
        "words": int(doc.metadata.get("word_count") or 0),
        "chunks": len(chunks),
        "sections": len(sections),
        "section_paths": len(paths),
        "chunk_len_p50": lengths[len(lengths) // 2] if lengths else 0,
        "chunk_len_mean": round(statistics.fmean(lengths), 1) if lengths else 0,
        "chunk_len_min": lengths[0] if lengths else 0,
        "chunk_len_max": lengths[-1] if lengths else 0,
        "hard_cut_chunks": hc,
        "hard_cut_ratio": round(hc / len(chunks), 4) if chunks else 0.0,
        "missing_anchor_fields": missing,
        "page_min": min((c.metadata.get("page_start") or 0) for c in chunks) if chunks else None,
        "page_max": max((c.metadata.get("page_end") or 0) for c in chunks) if chunks else None,
        "chunk_seconds": round(elapsed, 2),
        "ocr_meta": {
            k: v for k, v in doc.metadata.items() if k.startswith("ocr_")
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="OCR / 文本层两个解析分支的切块统计")
    ap.add_argument("--corpus-dir", default=str(ROOT / "data" / "corpus" / "theses"))
    ap.add_argument("--only-ocr", action="store_true")
    ap.add_argument("--only-text", action="store_true")
    ap.add_argument("--json", default="")
    args = ap.parse_args()

    settings = get_settings()
    window, overlap = settings.chunk_size, settings.chunk_overlap
    loader = DocumentLoader()
    rows: List[Dict[str, Any]] = []

    for pdf in sorted(Path(args.corpus_dir).glob("*.pdf")):
        import hashlib

        doc_id = hashlib.md5(str(pdf.absolute()).encode()).hexdigest()[:12]
        is_ocr_doc = doc_id in OCR_DOC_IDS or (ROOT / "data" / "ocr" / doc_id).is_dir()
        if args.only_ocr and not is_ocr_doc:
            continue
        if args.only_text and is_ocr_doc:
            continue
        doc = loader.load(pdf)
        row = _doc_stats(doc, doc_id, window, overlap)
        rows.append(row)
        print(
            f"[{row['branch']:12s}] {row['file'][:34]:36s} "
            f"pages={row['pages']:3d} blocks={row['blocks']:4d} "
            f"chunks={row['chunks']:4d} sections={row['sections']:3d} "
            f"p50={row['chunk_len_p50']:3d} hard={row['hard_cut_ratio']:.2%} "
            f"missing={row['missing_anchor_fields'] or '-'}"
        )

    def agg(branch: str) -> Dict[str, Any]:
        rs = [r for r in rows if r["branch"] == branch]
        if not rs:
            return {}
        chunks = sum(r["chunks"] for r in rs)
        hc = sum(r["hard_cut_chunks"] for r in rs)
        return {
            "documents": len(rs),
            "pages": sum(r["pages"] for r in rs),
            "blocks": sum(r["blocks"] for r in rs),
            "chunks": chunks,
            "sections": sum(r["sections"] for r in rs),
            "chars": sum(r["chars"] for r in rs),
            "hard_cut_chunks": hc,
            "hard_cut_ratio": round(hc / chunks, 4) if chunks else 0.0,
            "chunk_seconds": round(sum(r["chunk_seconds"] for r in rs), 2),
        }

    summary = {
        "window": window,
        "overlap": overlap,
        "hard_cut_definition": "长度达到窗口上限且末尾非句末标点的 chunk 占比",
        "ocr_markdown": agg("ocr_markdown"),
        "journal": agg("journal"),
        "text_layer": agg("text_layer"),
        "documents": rows,
    }
    print("\n=== 分支对照 ===")
    for branch in ("text_layer", "journal", "ocr_markdown"):
        a = summary[branch]
        if a:
            print(
                f"{branch:14s} 文档 {a['documents']:2d} 页 {a['pages']:4d} "
                f"块 {a['blocks']:5d} chunk {a['chunks']:5d} 章节 {a['sections']:4d} "
                f"硬切 {a['hard_cut_chunks']:4d}（{a['hard_cut_ratio']:.2%}） "
                f"切块耗时 {a['chunk_seconds']}s"
            )

    if args.json:
        Path(args.json).write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\n已写入 {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())