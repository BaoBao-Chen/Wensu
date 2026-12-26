"""多文档证据合并救援（P7 线上能力）

离线消融（``eval/three_stage_rescue.py``）已证明：对误拒题目按文档分组二次召回、
把多篇证据合并进上下文后重试一次，可救回部分单/多文档误拒题。本模块把这套
逻辑重写为生产可维护的版本，供 ``RAGEngine`` 在主路径证据不足时调用。

克制原则：
- **触发条件有依据**：跨文档意图显式命中文档标识；或宽池探针按文档分组后，
  至少 ``p7_rescue_min_docs`` 篇文档有候选；
- **只重试一次**：合并后仍无可用证据就保持原拒答，不把该拒的问题答成话；
- **门槛口径**：救援证据在 ``grouped_search`` 内按救援探针向量下限
  ``p7_rescue_entry_min_score`` 准入，不套用问答侧重排门槛 ``evidence_min_score``
  （冻结 0.30）；主路径证据仍只保留原本就过冻结门槛的那些。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from app.core.cross_doc import grouped_search
from app.core.langchain_retriever import EvidenceChunk
from app.utils.logger import logger


@dataclass
class RescueOutcome:
    """救援结果：是否触发、合并后的证据、分组明细与诊断说明"""

    triggered: bool = False
    chunks: List[EvidenceChunk] = field(default_factory=list)
    groups: Dict[str, int] = field(default_factory=dict)
    docs_matched: List[str] = field(default_factory=list)
    docs_requested: List[str] = field(default_factory=list)
    reason: str = ""
    note: str = ""


def _discover_docs(
    question: str,
    collection: str,
    vector_store: Any,
    embedder: Any,
    entry_min_score: float,
    current_doc_ids: Sequence[str],
    scope_doc_ids: Optional[Sequence[str]] = None,
) -> List[str]:
    """宽池探针：全局向量召回后按文档归并，取向量分达到探针下限的文档

    返回按最佳向量分降序的 doc_id 列表；当前证据已覆盖的文档一并并入候选。
    ``scope_doc_ids`` 给定时只在该范围内归并（限定检索范围的救援层）。
    """
    scope = {str(d) for d in scope_doc_ids} if scope_doc_ids else None
    embedding = embedder.embed_query(question)
    candidates = vector_store.search(
        collection_name=collection, query_embedding=embedding, top_k=20
    )
    best: Dict[str, float] = {}
    for cand in candidates:
        doc_id = str((cand.metadata or {}).get("doc_id") or "")
        if not doc_id:
            continue
        if scope is not None and doc_id not in scope:
            continue
        best[doc_id] = max(best.get(doc_id, 0.0), float(cand.score))
    docs = [did for did, score in best.items() if score >= entry_min_score]
    docs.sort(key=lambda did: best[did], reverse=True)
    for did in current_doc_ids:
        if did and did not in docs and (scope is None or did in scope):
            docs.append(did)
    return docs


def attempt_rescue(
    *,
    question: str,
    collection: str,
    vector_store: Any,
    embedder: Any,
    reranker: Any,
    settings: Any,
    current_chunks: Sequence[EvidenceChunk],
    intent_doc_ids: Optional[Sequence[str]] = None,
    include_section_path: bool = True,
    scope_doc_ids: Optional[Sequence[str]] = None,
) -> RescueOutcome:
    """尝试多文档证据合并救援

    Args:
        question: 用户问题
        collection: 知识库名
        vector_store / embedder / reranker: 既有检索组件
        settings: 全局配置（P7 开关与救援参数）
        current_chunks: 主路径已有证据（用于归并已覆盖文档）
        intent_doc_ids: 跨文档意图判定出的显式文档标识
        include_section_path: 送重排时是否拼接章节路径前缀
        scope_doc_ids: 限定检索范围；给定时救援只在这些文档内分组召回
    """
    current_docs = sorted({c.doc_id for c in current_chunks if c.doc_id})
    scope = {str(d) for d in scope_doc_ids} if scope_doc_ids else None
    explicit = [str(d) for d in (intent_doc_ids or []) if str(d)]
    if scope is not None:
        explicit = [d for d in explicit if d in scope]

    if explicit:
        doc_ids = explicit
        reason = "explicit_cross_doc_intent"
    else:
        doc_ids = _discover_docs(
            question, collection, vector_store, embedder,
            settings.p7_rescue_entry_min_score, current_docs,
            scope_doc_ids=scope,
        )
        reason = "broad_pool_multi_doc"
        if len(doc_ids) < settings.p7_rescue_min_docs:
            return RescueOutcome(
                triggered=False, reason=reason,
                note=f"宽池探针候选文档 {len(doc_ids)} < min_docs="
                     f"{settings.p7_rescue_min_docs}，不触发合并",
            )

    grouped = grouped_search(
        vector_store=vector_store,
        embedder=embedder,
        reranker=reranker,
        query=question,
        collection=collection,
        doc_ids=doc_ids,
        per_doc_candidates=settings.p7_rescue_per_doc_candidates,
        per_doc_k=settings.p7_rescue_per_doc_k,
        entry_min_score=settings.p7_rescue_entry_min_score,
        include_section_path=include_section_path,
    )

    min_docs = 1 if explicit else settings.p7_rescue_min_docs
    if not grouped.hits:
        return RescueOutcome(
            triggered=False, reason=reason, note="分组通道未召回任何证据",
            groups=dict(grouped.groups), docs_matched=list(grouped.docs_matched),
            docs_requested=list(grouped.docs_requested),
        )
    if len(grouped.docs_matched) < min_docs:
        return RescueOutcome(
            triggered=False, reason=reason,
            note=f"命中文档 {len(grouped.docs_matched)} < {min_docs}，不触发合并",
            groups=dict(grouped.groups), docs_matched=list(grouped.docs_matched),
            docs_requested=list(grouped.docs_requested),
        )

    chunks: List[EvidenceChunk] = []
    for i, hit in enumerate(grouped.hits, start=1):
        chunks.append(
            EvidenceChunk(
                index=i,
                chunk_id=hit.chunk_id,
                text=hit.text,
                score=hit.score,
                vector_score=hit.vector_score,
                metadata=dict(hit.metadata),
            )
        )
    logger.info(
        f"[P7 救援] 触发（{reason}）：请求 {grouped.docs_requested} → "
        f"命中 {grouped.docs_matched}，合并 {len(chunks)} 条证据"
    )
    return RescueOutcome(
        triggered=True,
        chunks=chunks,
        groups=dict(grouped.groups),
        docs_matched=list(grouped.docs_matched),
        docs_requested=list(grouped.docs_requested),
        reason=reason,
    )
