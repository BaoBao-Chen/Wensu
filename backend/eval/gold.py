"""gold 映射：把评测集的 ``gold_sections`` / ``gold_evidence`` 落到 collection 的
section_id 与 chunk_id 上。

映射优先级（逐条 gold_evidence）：
1. **章节精确**：``section_title == 给定串``（归一化后比较）
2. **章节前缀/包含**：``section_title/section_path`` 包含给定串，或给定串包含标题
3. **章节 + 关键词**：命中章节后，只保留**同时含关键词**的 chunk（chunk 级 gold 更精准）
4. **关键词兜底**：仍无结果则在该文档全量 chunk 里按关键词命中数排序取前 N
5. 全落空 → 记为 ``miss``，由脚本报错（Gate 4-1 不允许空 gold）

section 级 gold 取第 1~3 步命中的 section_id 集合（章节级召回口径）。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from eval.metrics import dedup_keep_order

_CHAPTER_PREFIX_RE = re.compile(r"^第\s*[0-9一二三四五六七八九十]+\s*章\s*")


def norm(text: object) -> str:
    return "".join(str(text or "").lower().split())


def strip_chapter_prefix(text: str) -> str:
    return _CHAPTER_PREFIX_RE.sub("", str(text or "")).strip()


def load_dataset(path: str | Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as fp:
        for line in fp:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def load_chunks(vector_store: Any, collection: str) -> List[Dict[str, Any]]:
    """取整个 collection 的 chunk（含 metadata），供 gold 映射与关键词兜底"""
    col = vector_store.get_or_create_collection(collection)
    got = col.get(include=["documents", "metadatas"])
    rows: List[Dict[str, Any]] = []
    for cid, text, meta in zip(
        got.get("ids") or [], got.get("documents") or [], got.get("metadatas") or []
    ):
        meta = dict(meta or {})
        rows.append({"chunk_id": cid, "text": text or "", "metadata": meta})
    return rows


def _section_hits(chunks: Sequence[Dict[str, Any]], section: str) -> List[Dict[str, Any]]:
    needle = norm(section)
    bare = norm(strip_chapter_prefix(section))
    exact: List[Dict[str, Any]] = []
    loose: List[Dict[str, Any]] = []
    for c in chunks:
        meta = c["metadata"]
        title = norm(meta.get("section_title"))
        path = norm(meta.get("section_path"))
        if not needle:
            continue
        if title == needle or path == needle:
            exact.append(c)
            continue
        for cand in (needle, bare):
            if not cand:
                continue
            if cand in title or cand in path or (title and title in cand):
                loose.append(c)
                break
    return exact or loose


def _keyword_hits(
    chunks: Sequence[Dict[str, Any]], keywords: Sequence[str], min_hits: int = 1
) -> List[Dict[str, Any]]:
    scored: List[Tuple[int, Dict[str, Any]]] = []
    kws = [norm(k) for k in keywords if norm(k)]
    for c in chunks:
        text = norm(c["text"])
        hit = sum(1 for k in kws if k and k in text)
        if hit >= min_hits:
            scored.append((hit, c))
    scored.sort(key=lambda x: -x[0])
    return [c for _, c in scored]


def map_question(
    question: Dict[str, Any], chunks: Sequence[Dict[str, Any]]
) -> Dict[str, Any]:
    """为单题产出 gold_section_ids / gold_chunk_ids 与映射方式"""
    gold_docs = [str(d) for d in question.get("gold_doc_ids") or []]
    doc_chunks = [c for c in chunks if str(c["metadata"].get("doc_id")) in gold_docs]
    if not doc_chunks:
        doc_chunks = list(chunks)

    section_ids: List[str] = []
    chunk_ids: List[str] = []
    methods: List[str] = []
    section_keys: List[str] = []

    evidences = question.get("gold_evidence") or []
    if not evidences:
        for sec in question.get("gold_sections") or []:
            evidences.append({"section": sec, "keywords": [], "doc_id": gold_docs[0] if gold_docs else ""})

    for ev in evidences:
        ev_doc = str(ev.get("doc_id") or "")
        pool = [c for c in doc_chunks if not ev_doc or str(c["metadata"].get("doc_id")) == ev_doc]
        pool = pool or doc_chunks
        section = str(ev.get("section") or "")
        keywords = [str(k) for k in (ev.get("keywords") or [])]

        hit_chunks = _section_hits(pool, section) if section else []
        if hit_chunks:
            sec_ids = dedup_keep_order(
                str(c["metadata"].get("section_id")) for c in hit_chunks
            )
            section_ids.extend(sec_ids)
            narrowed = (
                _keyword_hits(hit_chunks, keywords) if keywords else []
            )
            if narrowed:
                chunk_ids.extend(c["chunk_id"] for c in narrowed)
                methods.append("section+keyword")
            else:
                chunk_ids.extend(c["chunk_id"] for c in hit_chunks)
                methods.append("section")
            continue

        if keywords:
            kw_chunks = _keyword_hits(pool, keywords)
            if kw_chunks:
                chunk_ids.extend(c["chunk_id"] for c in kw_chunks)
                section_ids.extend(
                    dedup_keep_order(
                        str(c["metadata"].get("section_id")) for c in kw_chunks
                    )
                )
                methods.append("keyword")
                continue

        methods.append("miss")

    # chunk 级 gold 去重后按"关键词覆盖优先"排序（首个即为最理想证据）
    chunk_ids = dedup_keep_order(chunk_ids)
    section_ids = dedup_keep_order(section_ids)

    if not chunk_ids and section_ids:
        chunk_ids = dedup_keep_order(
            c["chunk_id"]
            for c in doc_chunks
            if str(c["metadata"].get("section_id")) in set(section_ids)
        )
        methods.append("section_expand")

    # 章节级口径统一成 "doc_id::section_id"（与检索侧的 RankedChunk.section_key 对齐）
    by_section: Dict[str, str] = {}
    for c in doc_chunks:
        sid = str(c["metadata"].get("section_id") or "")
        did = str(c["metadata"].get("doc_id") or "")
        if sid and sid not in by_section:
            by_section[sid] = did
    for sid in section_ids:
        did = by_section.get(sid, "")
        if did:
            section_keys.append(f"{did}::{sid}")

    return {
        "id": question.get("id"),
        "type": question.get("type"),
        "answerable": bool(question.get("answerable", True)),
        "question": question.get("question"),
        "gold_doc_ids": gold_docs,
        "gold_sections": question.get("gold_sections") or [],
        "gold_section_ids": section_ids,
        "gold_section_keys": section_keys,
        "gold_chunk_ids": chunk_ids,
        "gold_answer_keywords": question.get("gold_answer_keywords") or [],
        "gold_answer": question.get("gold_answer"),
        "method": ",".join(sorted(set(methods))) or "miss",
        "mapped": bool(chunk_ids),
    }


def build_gold(
    dataset: Sequence[Dict[str, Any]],
    chunks: Sequence[Dict[str, Any]],
    only_answerable: bool = True,
) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for q in dataset:
        if only_answerable and not q.get("answerable", True):
            continue
        out.append(map_question(q, chunks))
    return out


def coverage_report(gold_rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    total = len(gold_rows)
    mapped = [r for r in gold_rows if r.get("mapped")]
    by_method: Dict[str, int] = {}
    for r in gold_rows:
        by_method[str(r.get("method"))] = by_method.get(str(r.get("method")), 0) + 1
    return {
        "total": total,
        "mapped": len(mapped),
        "miss": total - len(mapped),
        "coverage": round(len(mapped) / total, 4) if total else 0.0,
        "by_method": by_method,
        "miss_ids": [r["id"] for r in gold_rows if not r.get("mapped")],
        "avg_gold_chunks": round(
            sum(len(r.get("gold_chunk_ids") or []) for r in mapped) / len(mapped), 2
        )
        if mapped
        else 0.0,
    }