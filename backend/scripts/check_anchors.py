"""校验 collection 内的 chunk 锚点能否定位回原文（Gate 1-4 证据脚本）

用法:
    python scripts/check_anchors.py --collection thesis_bge_m3
    python scripts/check_anchors.py --collection thesis_bge_m3 --per-doc 3 --query "系统测试用了哪些指标"
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from app.core.document_loader import DocumentLoader  # noqa: E402
from app.core.embedder import build_embedder  # noqa: E402
from app.core.vector_store import ChromaVectorStore  # noqa: E402

REQUIRED_KEYS = [
    "doc_id",
    "section_id",
    "section_title",
    "section_path",
    "section_level",
    "chunk_index_in_section",
    "paragraph_start",
    "paragraph_end",
    "char_start",
    "char_end",
    "chunk_strategy",
    "chunker_version",
]


def main() -> int:
    parser = argparse.ArgumentParser(description="chunk 锚点回查校验")
    parser.add_argument("--collection", default="thesis_bge_m3")
    parser.add_argument("--per-doc", type=int, default=2, help="每篇抽查的 chunk 数")
    parser.add_argument("--query", default=None, help="额外跑一次检索验证查询链路")
    args = parser.parse_args()

    store = ChromaVectorStore()
    if args.collection not in store.list_collections():
        print(f"collection 不存在: {args.collection}")
        return 1

    info = store.collection_info(args.collection)
    print(json.dumps({"collection_info": info}, ensure_ascii=False, indent=2))

    col = store.get_or_create_collection(args.collection)
    data = col.get(include=["documents", "metadatas"])
    by_doc = {}
    for cid, doc, meta in zip(data["ids"], data["documents"], data["metadatas"]):
        by_doc.setdefault(meta.get("doc_code") or meta.get("doc_id"), []).append(
            (cid, doc, meta)
        )

    loader = DocumentLoader()
    failures = []
    for code in sorted(by_doc):
        items = by_doc[code]
        source = items[0][2].get("source") or ""
        missing = sorted({k for _, _, m in items for k in REQUIRED_KEYS if k not in m})
        src_path = Path(source)
        if not src_path.is_absolute():
            src_path = ROOT / source
        verify_content = None
        if src_path.exists():
            verify_content = loader.load(src_path).content

        picked = items[: max(1, args.per_doc)]
        for cid, text, meta in picked:
            record = {
                "chunk_id": cid,
                "doc_code": code,
                "section_title": meta.get("section_title"),
                "section_path": meta.get("section_path"),
                "page": f"{meta.get('page_start')}-{meta.get('page_end')}",
                "paragraph": f"{meta.get('paragraph_start')}-{meta.get('paragraph_end')}",
                "char": f"{meta.get('char_start')}-{meta.get('char_end')}",
                "length": meta.get("char_length"),
                "text_head": (text or "")[:60],
            }
            if verify_content is not None:
                start, end = int(meta["char_start"]), int(meta["char_end"])
                record["anchor_exact_match"] = verify_content[start:end] == text
                if not record["anchor_exact_match"]:
                    failures.append(f"{code}/{cid} 锚点切片与 chunk 文本不一致")
            print(json.dumps(record, ensure_ascii=False))
        if missing:
            failures.append(f"{code} 缺少元数据字段: {missing}")

    if args.query:
        embedder = build_embedder()
        qvec = embedder.embed_query(args.query)
        results = store.search(args.collection, qvec, top_k=3)
        print("\n=== 检索验证 ===")
        for r in results:
            print(
                json.dumps(
                    {
                        "score": round(r.score, 4),
                        "doc_code": r.metadata.get("doc_code"),
                        "section_title": r.metadata.get("section_title"),
                        "page": f"{r.metadata.get('page_start')}-{r.metadata.get('page_end')}",
                        "text_head": r.text[:60],
                    },
                    ensure_ascii=False,
                )
            )

    print(f"\n检查结论: {'全部通过' if not failures else '存在 ' + str(len(failures)) + ' 个问题'}")
    for f in failures:
        print(f" - {f}")
    return 0 if not failures else 2


if __name__ == "__main__":
    raise SystemExit(main())