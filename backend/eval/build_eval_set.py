# -*- coding: utf-8 -*-
"""基于真实 collection 反推重建评测集（复用旧 build_eval_set.py 的题型/字段/评分口径）。

流程：
1. 从 ``thesis_v2_bge_m3`` 读取真实 chunk（doc_id / page / section / 正文）；
2. 逐条校验 ``authored_real_qa.py`` 中的题目：
   - gold chunk 必须真实存在；
   - 每条 evidence 的 keywords 必须是该 chunk 归一化正文中的逐字子串；
   - 页码取 chunk 元数据，保证可回查原文；
3. 落盘：
   - ``eval/datasets/eval_qa.jsonl``：题目 + 内嵌 gold 证据；
   - ``eval/datasets/gold_chunks.jsonl``：gold 映射（chunk_id / section_key / doc_id / page / 片段）；
   - ``eval/datasets/dataset_meta.json``：语料清单、题型分布、生成时间。

用法（在 backend 目录下）：
    python -m eval.build_eval_set
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.vector_store import ChromaVectorStore  # noqa: E402
from eval.authored_real_qa import QA  # noqa: E402

DATASET_DIR = Path(__file__).resolve().parent / "datasets"
COLLECTION = "thesis_v2_bge_m3"
SNIPPET_LEN = 160

# 题型中文名（报告用）
TYPE_CN = {
    "single_doc_factual": "单文档事实题",
    "chapter_locate": "章节定位题",
    "cross_doc_compare": "跨文档对比题",
    "unanswerable": "无答案拒答题",
}


def _norm(text: str) -> str:
    """归一化：去空白，便于逐字子串校验。"""
    return re.sub(r"\s+", "", text or "")


def _load_chunks(collection: str) -> Dict[str, Dict[str, Any]]:
    store = ChromaVectorStore()
    col = store.get_or_create_collection(collection)
    got = col.get(include=["documents", "metadatas"])
    chunks: Dict[str, Dict[str, Any]] = {}
    for cid, text, meta in zip(got["ids"], got["documents"], got["metadatas"]):
        m = dict(meta or {})
        chunks[cid] = {"text": text or "", "meta": m}
    return chunks


def _build_evidence(chunk: Dict[str, Any], keywords: List[str]) -> Dict[str, Any]:
    m = chunk["meta"]
    page = m.get("page") or m.get("page_start")
    snippet = re.sub(r"\s+", " ", chunk["text"].strip())[:SNIPPET_LEN]
    return {
        "doc_id": m.get("doc_id"),
        "chunk_id": None,  # 由外层回填
        "page": int(page) if page is not None else None,
        "section_id": m.get("section_id"),
        "section_title": m.get("section_title"),
        "section_path": m.get("section_path"),
        "snippet": snippet,
        "keywords": keywords,
    }


def main() -> int:
    DATASET_DIR.mkdir(parents=True, exist_ok=True)
    chunks = _load_chunks(COLLECTION)
    print(f"[build] collection={COLLECTION} 加载 chunk 数={len(chunks)}")

    errors: List[str] = []
    eval_rows: List[Dict[str, Any]] = []
    gold_rows: List[Dict[str, Any]] = []
    type_counter: Counter = Counter()
    doc_counter: Counter = Counter()
    doc_names: Dict[str, str] = {}

    for idx, item in enumerate(QA, start=1):
        qid = f"Q{idx:03d}"
        qtype = item["type"]
        answerable = qtype != "unanswerable"
        evidence_in: List[Dict[str, Any]] = item.get("evidence", [])
        type_counter[qtype] += 1

        evidence_out: List[Dict[str, Any]] = []
        gold_chunk_ids: List[str] = []
        gold_doc_ids: List[str] = []
        gold_sections: List[str] = []
        gold_section_keys: List[str] = []

        for ev in evidence_in:
            doc_id, cid, kws = ev["doc"], ev["chunk_id"], ev["keywords"]
            if cid not in chunks:
                errors.append(f"{qid}: chunk_id={cid} 不在 collection 中")
                continue
            chunk = chunks[cid]
            meta = chunk["meta"]
            if meta.get("doc_id") != doc_id:
                errors.append(f"{qid}: chunk={cid} doc_id={meta.get('doc_id')} 与声明 {doc_id} 不符")
            # 章节定位题的关键词是章节标题词，校验元数据 section_title/section_path；
            # 事实题/对比题的关键词必须逐字出现在 chunk 正文中。
            if qtype == "chapter_locate":
                loc_text = _norm(str(meta.get("section_title", "")) + str(meta.get("section_path", "")))
                for kw in kws:
                    if _norm(kw) not in loc_text:
                        errors.append(f"{qid}: 章节关键词「{kw}」未出现在 chunk={cid} 章节标题中")
            else:
                norm_text = _norm(chunk["text"])
                for kw in kws:
                    if _norm(kw) not in norm_text:
                        errors.append(f"{qid}: 关键词「{kw}」未逐字出现在 chunk={cid} 正文")
            ev_out = _build_evidence(chunk, kws)
            ev_out["chunk_id"] = cid
            evidence_out.append(ev_out)

            gold_chunk_ids.append(cid)
            gold_doc_ids.append(meta.get("doc_id"))
            sec_title = meta.get("section_title") or ""
            gold_sections.append(sec_title)
            sec_id = meta.get("section_id")
            if sec_id:
                gold_section_keys.append(f"{meta.get('doc_id')}::{sec_id}")
            doc_counter[meta.get("doc_id")] += 1
            doc_names[meta.get("doc_id")] = meta.get("filename") or ""

        if answerable and not evidence_out:
            errors.append(f"{qid}: 可答题缺少有效 gold 证据")

        eval_row = {
            "id": qid,
            "type": qtype,
            "type_cn": TYPE_CN[qtype],
            "answerable": answerable,
            "question": item["question"],
            "gold_answer": item.get("gold_answer", ""),
            "gold_answer_keywords": item.get("gold_answer_keywords", []),
            "gold_doc_ids": gold_doc_ids,
            "gold_sections": gold_sections,
            "gold_evidence": evidence_out,
        }
        eval_rows.append(eval_row)

        gold_row = {
            "id": qid,
            "type": qtype,
            "answerable": answerable,
            "question": item["question"],
            "gold_doc_ids": gold_doc_ids,
            "gold_sections": gold_sections,
            "gold_section_ids": [e["section_id"] for e in evidence_out],
            "gold_section_keys": gold_section_keys,
            "gold_chunk_ids": gold_chunk_ids,
            "gold_evidence": evidence_out,
            "gold_answer": item.get("gold_answer", ""),
            "gold_answer_keywords": item.get("gold_answer_keywords", []),
            "method": "direct_chunk_id_from_real_collection",
        }
        gold_rows.append(gold_row)

    if errors:
        print("\n[build] 校验未通过，错误如下：")
        for e in errors:
            print("  -", e)
        return 1

    # 落盘
    qa_path = DATASET_DIR / "eval_qa.jsonl"
    gold_path = DATASET_DIR / "gold_chunks.jsonl"
    meta_path = DATASET_DIR / "dataset_meta.json"

    with open(qa_path, "w", encoding="utf-8") as fp:
        for row in eval_rows:
            fp.write(json.dumps(row, ensure_ascii=False) + "\n")
    with open(gold_path, "w", encoding="utf-8") as fp:
        for row in gold_rows:
            fp.write(json.dumps(row, ensure_ascii=False) + "\n")

    docs = [
        {"doc_id": did, "filename": doc_names[did], "evidence_count": doc_counter[did]}
        for did in sorted(doc_names)
    ]
    meta = {
        "collection": COLLECTION,
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "total_questions": len(eval_rows),
        "type_distribution": {TYPE_CN[k]: v for k, v in type_counter.items()},
        "type_distribution_raw": dict(type_counter),
        "docs": docs,
        "note": "题目由人工依据真实 chunk 正文反推生成；gold 证据的 chunk_id/page/section 均取自 collection 元数据，可回查原文。",
    }
    with open(meta_path, "w", encoding="utf-8") as fp:
        json.dump(meta, fp, ensure_ascii=False, indent=2)

    print(f"[build] 题目总数={len(eval_rows)}")
    for k, v in type_counter.items():
        print(f"  {TYPE_CN[k]:<8} {v}")
    print(f"[build] 已写出：\n  {qa_path}\n  {gold_path}\n  {meta_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
