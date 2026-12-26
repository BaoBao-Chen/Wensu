"""章节级聚合索引（P7 召回修复）

在线路**不重建持久化索引**的前提下，从现有 chunk 向量库按
``(doc_id, section_id)`` 分组，在进程内构造章节级代表：

- 章节代表文本 = 章节标题 + 章节路径 + 该章首块正文（可选拼接摘要一句话）；
- 章节代表向量 = 章内成员块向量的质心（复用已有嵌入，不重新调嵌入接口）；
- 检索时把 top-N 章节代表并入 chunk 候选池，再一起送既有重排器。

这样"某篇的某章整体"能作为候选进入排序，缓解章节正文被局部残句 / 参考文献
条目挤出 top-k 的问题。所有聚合只存在于内存，文档重导入后随进程重建。
"""
from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from app.core.vector_store import SearchResult
from app.utils.logger import logger

_CN_RE = re.compile(r"[一-鿿]")
_EN_RE = re.compile(r"[A-Za-z]+")


def query_terms(text: str) -> Set[str]:
    """粗粒度抽取查询词：中文字符 + 长度 >1 的英文词（与关键词重排口径一致）"""
    cn = set(_CN_RE.findall(str(text or "")))
    en = {w.lower() for w in _EN_RE.findall(str(text or "")) if len(w) > 1}
    return cn | en


def title_overlap_ratio(query: str, title: str, path: str) -> float:
    """查询词在 section_title/section_path 上的命中率（0~1）"""
    terms = query_terms(query)
    if not terms:
        return 0.0
    hay = f"{title or ''} {path or ''}".lower()
    hit = sum(1 for t in terms if t in hay)
    return hit / len(terms)


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 0 or nb <= 0:
        return 0.0
    return dot / (na * nb)


@dataclass
class SectionRecord:
    """一篇文档下的一个章节聚合代表"""

    key: str
    doc_id: str
    section_id: str
    title: str
    path: str
    representative_chunk_id: str
    representative_text: str
    metadata: Dict[str, Any] = field(default_factory=dict)
    member_chunk_ids: List[str] = field(default_factory=list)
    centroid: List[float] = field(default_factory=list)


class SectionIndex:
    """按章节聚合的内存索引（按 collection 懒加载、缓存）"""

    def __init__(self, vector_store: Any, include_summary: bool = True) -> None:
        self.vector_store = vector_store
        self.include_summary = include_summary
        self._by_collection: Dict[str, List[SectionRecord]] = {}

    def _load(self, collection: str) -> List[SectionRecord]:
        if collection in self._by_collection:
            return self._by_collection[collection]

        t0 = time.perf_counter()
        col = self.vector_store.get_or_create_collection(collection)
        got = col.get(include=["embeddings", "documents", "metadatas"])
        ids: List[str] = got.get("ids") or []
        embs: List[List[float]] = got.get("embeddings") or []
        docs: List[str] = got.get("documents") or []
        metas: List[Dict[str, Any]] = got.get("metadatas") or []

        groups: Dict[Tuple[str, str], List[Tuple[str, List[float], str, Dict[str, Any]]]] = {}
        for cid, emb, doc, meta in zip(ids, embs, docs, metas):
            meta = dict(meta or {})
            doc_id = str(meta.get("doc_id") or meta.get("doc_code") or "")
            sec_id = str(meta.get("section_id") or "")
            if not doc_id or not sec_id:
                continue
            groups.setdefault((doc_id, sec_id), []).append((cid, list(emb or []), doc or "", meta))

        records: List[SectionRecord] = []
        for (doc_id, sec_id), members in groups.items():
            dim = len(members[0][1])
            centroid = [0.0] * dim
            for _, emb, _, _ in members:
                for j in range(dim):
                    centroid[j] += emb[j] / len(members)

            # 代表块：章节内顺序最靠前的一块
            def _in_sec_index(item: Tuple[str, List[float], str, Dict[str, Any]]) -> int:
                raw = item[3].get("chunk_index_in_section")
                try:
                    return int(raw)
                except (TypeError, ValueError):
                    return 10**9

            members.sort(key=_in_sec_index)
            rep_id, _, rep_text, rep_meta = members[0]
            title = str(rep_meta.get("section_title") or "")
            path = str(rep_meta.get("section_path") or title)
            summary = str(rep_meta.get("summary_one_line") or "")
            if self.include_summary and summary:
                rep_text = f"{rep_text}\n章节摘要：{summary}"

            records.append(
                SectionRecord(
                    key=f"{doc_id}::{sec_id}",
                    doc_id=doc_id,
                    section_id=sec_id,
                    title=title,
                    path=path,
                    representative_chunk_id=rep_id,
                    representative_text=rep_text,
                    metadata=dict(rep_meta),
                    member_chunk_ids=[m[0] for m in members],
                    centroid=centroid,
                )
            )

        self._by_collection[collection] = records
        logger.info(
            f"[章节聚合索引] collection={collection} 聚合 {len(records)} 章 / "
            f"{len(ids)} chunks，加载 {time.perf_counter() - t0:.2f}s"
        )
        return records

    def search(
        self, query_embedding: Sequence[float], collection: str, top_n: int
    ) -> List[Tuple[SectionRecord, float]]:
        """按质心余弦相似度返回 top-N 章节代表（含相似度分）"""
        if top_n <= 0:
            return []
        records = self._load(collection)
        scored = [
            (record, _cosine(query_embedding, record.centroid)) for record in records
        ]
        scored.sort(key=lambda item: item[1], reverse=True)
        return scored[:top_n]

    def section_candidates(
        self,
        query_embedding: Sequence[float],
        collection: str,
        top_n: int,
        exclude_chunk_ids: Optional[Set[str]] = None,
        doc_ids: Optional[Sequence[str]] = None,
    ) -> List[SearchResult]:
        """把章节代表转成与 chunk 候选同构的 SearchResult，供并入重排池

        代表块若已在 chunk 候选池中（按 chunk_id 去重），不重复加入。
        ``doc_ids`` 给定时，只保留属于这些文档的章节（限定检索范围的章节通道层）。
        """
        exclude = exclude_chunk_ids or set()
        scope = {str(d) for d in doc_ids} if doc_ids else None
        candidates: List[SearchResult] = []
        for record, score in self.search(query_embedding, collection, top_n):
            if record.representative_chunk_id in exclude:
                continue
            if scope is not None and record.doc_id not in scope:
                continue
            meta = dict(record.metadata)
            meta.setdefault("section_id", record.section_id)
            meta.setdefault("section_title", record.title)
            meta.setdefault("section_path", record.path)
            meta["source"] = "section_index"
            candidates.append(
                SearchResult(
                    chunk_id=record.representative_chunk_id,
                    text=record.representative_text,
                    score=score,
                    metadata=meta,
                    source="section_index",
                )
            )
        return candidates
