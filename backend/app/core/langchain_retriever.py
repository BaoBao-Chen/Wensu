"""LangChain Retriever 适配层

把现有 ``ChromaVectorStore.search`` 包成 LangChain 的 ``BaseRetriever``，
并在这里完成"召回 → 语义重排 → 硬证据门槛"三步，供 LCEL 链直接使用。

刻意不使用 ``langchain-chroma``：向量库仍是项目自己的 ``ChromaVectorStore``，
本类只做协议适配，``_get_relevant_documents`` 内部走现有 ``search()``。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence

from langchain_core.callbacks import CallbackManagerForRetrieverRun
from langchain_core.documents import Document
from langchain_core.retrievers import BaseRetriever
from pydantic import ConfigDict, Field

from app.core.embedder import BaseEmbedder
from app.core.reranker import (
    BaseReranker,
    KeywordOverlapReranker,
    RerankError,
)
from app.core.section_index import title_overlap_ratio
from app.core.vector_store import ChromaVectorStore, SearchResult
from app.utils.logger import logger

# 兜底脱敏：reason 里若混入 host/port/URL/IP（旧异常串），对外替换为占位符
_HOST_URL_RE = re.compile(
    r"https?://\S+|host=['\"][^'\"]+['\"]|port=\d+|"
    r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b"
)


def _sanitize_reason(text: Any) -> str:
    return _HOST_URL_RE.sub("[已脱敏]", str(text or ""))


@dataclass
class EvidenceChunk:
    """送进 prompt 的证据片段（index 即引用编号 [来源 X]）"""

    index: int
    chunk_id: str
    text: str
    score: float  # 最终排序分（语义重排分；降级时为组合分）
    vector_score: float
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def doc_id(self) -> str:
        return str(self.metadata.get("doc_id") or self.metadata.get("doc_code") or "")

    @property
    def section_title(self) -> str:
        return str(self.metadata.get("section_title") or "")

    @property
    def section_path(self) -> str:
        return str(self.metadata.get("section_path") or self.section_title)

    @property
    def page_start(self) -> Optional[int]:
        value = self.metadata.get("page_start")
        return int(value) if value not in (None, "", "None") else None

    @property
    def page_end(self) -> Optional[int]:
        value = self.metadata.get("page_end")
        return int(value) if value not in (None, "", "None") else None

    def to_citation(self) -> Dict[str, Any]:
        snippet = self.text[:200] + ("..." if len(self.text) > 200 else "")
        return {
            "index": self.index,
            "source": self.metadata.get("source") or self.chunk_id,
            "text_snippet": snippet,
            "score": round(self.score, 4),
            "doc_id": self.doc_id,
            "section_title": self.section_title,
            "section_path": self.section_path,
            "page_start": self.page_start,
            "page_end": self.page_end,
            "chunk_id": self.chunk_id,
            "vector_score": round(self.vector_score, 4),
        }


# 候选向量分四桶分布（与前端命中统计面板一一对应；分数为余弦相似度 0~1）
SCORE_BUCKET_LABELS = ("0.00–0.25", "0.25–0.50", "0.50–0.75", "0.75–1.00")


def bucket_scores(scores: Sequence[float]) -> List[Dict[str, Any]]:
    """把候选向量分按四分位区间计数；无候选时返回四个空桶（前端显空态）"""
    buckets = [0, 0, 0, 0]
    for score in scores:
        s = max(0.0, min(1.0, float(score or 0.0)))
        idx = min(3, int(s * 4))
        buckets[idx] += 1
    return [
        {"label": SCORE_BUCKET_LABELS[i], "count": buckets[i]}
        for i in range(4)
    ]


@dataclass
class RetrievalOutcome:
    """一次检索的完整结果与过程指标（用于 SSE 元数据与论文实验记录）"""

    chunks: List[EvidenceChunk] = field(default_factory=list)
    candidates: int = 0
    rerank_model: str = ""
    rerank_degraded: bool = False
    rerank_reason: str = ""
    rerank_latency_ms: float = 0.0
    recall_latency_ms: float = 0.0
    intent_latency_ms: Optional[float] = None
    gate_threshold: float = 0.35
    evidence_max_score: float = 0.0
    evidence_passed: bool = False
    score_buckets: List[Dict[str, Any]] = field(default_factory=list)
    # 阶段4.1：跨文档独立通道（分组召回）的标记与分组明细
    cross_doc: bool = False
    cross_doc_groups: Dict[str, int] = field(default_factory=dict)
    cross_doc_docs_requested: List[str] = field(default_factory=list)
    cross_doc_docs_matched: List[str] = field(default_factory=list)
    # P7：多文档合并救援的诊断信息（未触发时为空）
    rescue_reason: str = ""
    rescue_note: str = ""

    @property
    def has_evidence(self) -> bool:
        return bool(self.chunks)

    def metric(self) -> Dict[str, Any]:
        payload = {
            "candidates": self.candidates,
            "kept": len(self.chunks),
            "rerank_model": self.rerank_model,
            "rerank_degraded": self.rerank_degraded,
            "rerank_reason": self.rerank_reason,
            "rerank_latency_ms": round(self.rerank_latency_ms, 1),
            "recall_latency_ms": round(self.recall_latency_ms, 1),
            "intent_latency_ms": (
                round(self.intent_latency_ms, 1)
                if self.intent_latency_ms is not None
                else None
            ),
            "gate_threshold": self.gate_threshold,
            "evidence_max_score": round(self.evidence_max_score, 4),
            "evidence_passed": self.evidence_passed,
            "score_buckets": self.score_buckets,
        }
        if self.cross_doc:
            payload["cross_doc"] = True
            payload["cross_doc_groups"] = dict(self.cross_doc_groups)
            payload["cross_doc_docs_requested"] = list(self.cross_doc_docs_requested)
            payload["cross_doc_docs_matched"] = list(self.cross_doc_docs_matched)
        if self.rescue_reason or self.rescue_note:
            payload["p7_rescue"] = {
                "reason": self.rescue_reason,
                "note": self.rescue_note,
                "docs_matched": list(self.cross_doc_docs_matched),
            }
        return payload


class ThesisRetriever(BaseRetriever):
    """向量召回 + 语义重排 + 证据门槛"""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    vector_store: Any = Field(..., description="ChromaVectorStore 实例")
    embedder: Any = Field(..., description="嵌入器")
    reranker: Optional[Any] = Field(default=None, description="语义重排器，None 则纯关键词")
    top_k: int = Field(default=20, description="向量召回条数")
    rerank_top_k: int = Field(default=6, description="重排后保留条数")
    evidence_min_score: float = Field(default=0.35, description="硬证据门槛（统一阈值）")
    rerank_include_section_path: bool = Field(
        default=True, description="送重排时是否拼接章节路径前缀（提升同文档内区分度）"
    )
    # 分分支门槛：doc_id → branch 映射；branch → 覆盖门槛。两张表都为空时退化为统一阈值
    branch_by_doc_id: Mapping[str, str] = Field(default_factory=dict)
    evidence_min_score_by_branch: Mapping[str, float] = Field(default_factory=dict)
    # P7：章节聚合索引（None 表示不并入章节候选）；标题命中加分与并入条数
    section_index: Optional[Any] = Field(default=None, description="P7 章节聚合索引")
    section_recall_enabled: bool = Field(default=True, description="P7 是否并入章节聚合候选")
    section_recall_top_n: int = Field(default=6, description="P7 并入排序池的章节条数")
    section_title_boost: float = Field(default=0.05, description="P7 标题/路径命中加分上限")

    def _gate_for(self, metadata: Dict[str, Any]) -> float:
        """按候选片段所属分支取门槛：分支命中覆盖表则用分支值，否则用统一阈值"""
        doc_id = str(metadata.get("doc_id") or metadata.get("doc_code") or "")
        branch = self.branch_by_doc_id.get(doc_id)
        if branch and branch in self.evidence_min_score_by_branch:
            return float(self.evidence_min_score_by_branch[branch])
        return self.evidence_min_score

    @staticmethod
    def _rerank_text(candidate: SearchResult, include_path: bool) -> str:
        if not include_path:
            return candidate.text
        path = (candidate.metadata or {}).get("section_path") or (
            candidate.metadata or {}
        ).get("section_title")
        if not path:
            return candidate.text
        return f"章节：{path}\n{candidate.text}"

    # ---- 核心：召回 → 重排 → 门槛 ----
    def retrieve_with_meta(
        self,
        query: str,
        collection: str,
        doc_ids: Optional[Sequence[str]] = None,
        top_k: Optional[int] = None,
        rerank_top_k: Optional[int] = None,
    ) -> RetrievalOutcome:
        if not query or not query.strip():
            return RetrievalOutcome(gate_threshold=self.evidence_min_score)

        scope = {str(d) for d in doc_ids} if doc_ids else None
        effective_top_k = top_k or self.top_k
        effective_rerank_top_k = rerank_top_k or self.rerank_top_k

        t0 = time.perf_counter()
        embedding = self.embedder.embed_query(query)
        search_where: Optional[Dict[str, Any]] = None
        if scope is not None:
            search_where = {"doc_id": {"$in": list(scope)}}
        candidates: List[SearchResult] = self.vector_store.search(
            collection_name=collection,
            query_embedding=embedding,
            top_k=effective_top_k,
            where=search_where,
        )
        # Python 侧兜底：向量库过滤不被支持时按元数据 doc_id 再筛一遍
        if scope is not None:
            candidates = [
                c for c in candidates
                if str((c.metadata or {}).get("doc_id") or "") in scope
            ]
        recall_ms = (time.perf_counter() - t0) * 1000

        # P7：章节聚合候选并入排序池（按 chunk_id 去重；索引缺失/开关关闭则跳过）
        if self.section_index is not None and self.section_recall_enabled:
            existing = {c.chunk_id for c in candidates}
            try:
                candidates.extend(
                    self.section_index.section_candidates(
                        embedding, collection, self.section_recall_top_n, existing,
                        doc_ids=doc_ids,
                    )
                )
            except Exception as exc:  # pragma: no cover - 聚合索引失败不阻断 chunk 路径
                logger.warning(f"[P7] 章节聚合候选并入失败: {exc}")

        if not candidates:
            return RetrievalOutcome(
                gate_threshold=self.evidence_min_score,
                recall_latency_ms=recall_ms,
                score_buckets=bucket_scores([]),
            )

        texts = [
            self._rerank_text(c, self.rerank_include_section_path) for c in candidates
        ]
        vector_scores = [c.score for c in candidates]
        outcome = RetrievalOutcome(
            candidates=len(candidates),
            gate_threshold=self.evidence_min_score,
            recall_latency_ms=recall_ms,
            score_buckets=bucket_scores(vector_scores),
        )

        # 1) 语义重排；失败 / 未配置 → 关键词重排降级（不抛给上层）
        if self.reranker is not None:
            try:
                result = self.reranker.rerank(query, texts, top_n=len(texts))
                order = result.order
                outcome.rerank_model = result.model
                outcome.rerank_latency_ms = result.latency_ms
                outcome.rerank_degraded = result.degraded
                outcome.rerank_reason = result.reason
            except RerankError as exc:
                logger.warning(f"语义重排失败，降级为关键词重排: {exc}")
                outcome.rerank_degraded = True
                outcome.rerank_reason = f"rerank_error: {_sanitize_reason(exc)}"
                order = KeywordOverlapReranker(vector_scores).rerank(
                    query, texts
                ).order
                outcome.rerank_model = "keyword_overlap"
        else:
            outcome.rerank_degraded = True
            outcome.rerank_reason = "rerank_disabled"
            outcome.rerank_model = "keyword_overlap"
            order = KeywordOverlapReranker(vector_scores).rerank(query, texts).order

        # 1.5) Q-04 健壮性：语义重排"全部返回 0"视为接口异常（不是"真的都不相关"）。
        #      改用 0.7*向量 + 0.3*关键词 的基线打分重排，避免整批证据被后面的
        #      硬门槛一刀切清零 → 正常问题被判成"无依据"而拒答。
        semantic_all_zero = (
            self.reranker is not None
            and not outcome.rerank_degraded
            and bool(order)
            and max(score for _, score in order) <= 0.0
        )
        if semantic_all_zero:
            logger.warning(
                "语义重排全部返回 0 分（疑似接口异常），降级为 向量+关键词 基线重排"
            )
            outcome.rerank_degraded = True
            outcome.rerank_reason = "rerank_all_zero"
            outcome.rerank_model = "keyword_overlap(fallback)"
            order = KeywordOverlapReranker(vector_scores).rerank(query, texts).order

        # 2) 标题命中加分（P7）：问题关键词命中章节标题/路径时按命中率折算加分，
        #    叠加在重排分上；不改动冻结的证据门槛。
        def _boosted(cand: SearchResult, score: float) -> float:
            if self.section_title_boost <= 0:
                return score
            meta = cand.metadata or {}
            overlap = title_overlap_ratio(
                query,
                str(meta.get("section_title") or ""),
                str(meta.get("section_path") or ""),
            )
            return score + self.section_title_boost * overlap

        # 3) 硬证据门槛：低于门槛一律丢弃，不再"凑数送 top-3"；门槛可按分支覆盖
        def _append_chunk(idx: int, score: float) -> None:
            cand = candidates[idx]
            kept.append(
                EvidenceChunk(
                    index=0,
                    chunk_id=cand.chunk_id,
                    text=cand.text,
                    score=_boosted(cand, score),
                    vector_score=vector_scores[idx],
                    metadata=dict(cand.metadata or {}, source=cand.source),
                )
            )

        kept: List[EvidenceChunk] = []
        for idx, score in order:
            cand = candidates[idx]
            final_score = _boosted(cand, score)
            if final_score < self._gate_for(dict(cand.metadata or {})):
                continue
            _append_chunk(idx, score)
            if len(kept) >= effective_rerank_top_k:
                break

        # 全 0 分降级回退关键词序后，若硬门槛仍把候选整体滤空，保留靠前候选，
        # 避免整批证据被清零导致正常问题被判"无依据"。
        if semantic_all_zero and not kept:
            for idx, score in order[:effective_rerank_top_k]:
                _append_chunk(idx, score)

        outcome.evidence_max_score = max((c.score for c in kept), default=0.0)
        outcome.evidence_passed = bool(kept)
        for i, chunk in enumerate(kept, start=1):
            chunk.index = i
        outcome.chunks = kept
        logger.info(
            f"召回 {outcome.candidates} → 重排 {len(order)} → 过门槛 {len(kept)}"
            f"（{outcome.rerank_model}"
            f"{', degraded' if outcome.rerank_degraded else ''}, "
            f"max={outcome.evidence_max_score:.3f}）"
        )
        return outcome

    # ---- 阶段4.1：跨文档对比通道（按文档分组召回 → 组内重排 → 组间合并）----
    def retrieve_cross_doc(
        self,
        query: str,
        collection: str,
        doc_ids: Sequence[str],
        per_doc_k: int = 3,
        per_doc_candidates: int = 10,
        entry_min_score: float = 0.35,
    ) -> RetrievalOutcome:
        """按文档分组的独立检索通道

        门槛用 ``entry_min_score``（对应 ``compare_vector_min_score``）作用在**向量相似度**上，
        不用 ``evidence_min_score``：后者是为"单文档问答是否有可答证据"标定的。
        """
        from app.core.cross_doc import grouped_search

        grouped = grouped_search(
            vector_store=self.vector_store,
            embedder=self.embedder,
            reranker=self.reranker,
            query=query,
            collection=collection,
            doc_ids=doc_ids,
            per_doc_candidates=per_doc_candidates,
            per_doc_k=per_doc_k,
            entry_min_score=entry_min_score,
            include_section_path=self.rerank_include_section_path,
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
        return RetrievalOutcome(
            chunks=chunks,
            candidates=grouped.candidates,
            rerank_model=grouped.rerank_model,
            rerank_degraded=grouped.rerank_degraded,
            rerank_reason=grouped.rerank_reason,
            rerank_latency_ms=grouped.rerank_latency_ms,
            recall_latency_ms=grouped.recall_latency_ms,
            gate_threshold=entry_min_score,
            evidence_max_score=max((c.score for c in chunks), default=0.0),
            evidence_passed=bool(chunks),
            cross_doc=True,
            cross_doc_groups=dict(grouped.groups),
            cross_doc_docs_requested=list(grouped.docs_requested),
            cross_doc_docs_matched=list(grouped.docs_matched),
        )
    def _get_relevant_documents(
        self, query: str, *, run_manager: Optional[CallbackManagerForRetrieverRun] = None
    ) -> List[Document]:
        if isinstance(query, dict):  # 兼容 invoke({"query": ...})
            query = str(query.get("query") or query.get("input") or "")
        collection = getattr(self, "_collection", None)
        if not collection:
            from app.config import get_settings

            collection = get_settings().default_collection
        outcome = self.retrieve_with_meta(str(query), collection)
        docs: List[Document] = []
        for chunk in outcome.chunks:
            meta = dict(chunk.metadata)
            meta.update(
                {
                    "index": chunk.index,
                    "chunk_id": chunk.chunk_id,
                    "doc_id": chunk.doc_id,
                    "section_title": chunk.section_title,
                    "page_start": chunk.page_start,
                    "page_end": chunk.page_end,
                    "score": chunk.score,
                }
            )
            docs.append(Document(page_content=chunk.text, metadata=meta))
        return docs

    def with_collection(self, collection: str) -> "ThesisRetriever":
        """返回绑定到指定 collection 的副本（BaseRetriever 的 invoke 无 collection 参数）"""
        clone = self.model_copy(deep=False)
        clone._collection = collection  # type: ignore[attr-defined]
        return clone


def build_langchain_retriever(
    vector_store: ChromaVectorStore,
    embedder: BaseEmbedder,
    reranker: Optional[BaseReranker] = None,
    top_k: int = 20,
    rerank_top_k: int = 6,
    evidence_min_score: float = 0.35,
    rerank_include_section_path: bool = True,
    branch_by_doc_id: Optional[Mapping[str, str]] = None,
    evidence_min_score_by_branch: Optional[Mapping[str, float]] = None,
    section_index: Optional[Any] = None,
    section_recall_enabled: bool = True,
    section_recall_top_n: int = 6,
    section_title_boost: float = 0.05,
) -> ThesisRetriever:
    return ThesisRetriever(
        vector_store=vector_store,
        embedder=embedder,
        reranker=reranker,
        top_k=top_k,
        rerank_top_k=rerank_top_k,
        evidence_min_score=evidence_min_score,
        rerank_include_section_path=rerank_include_section_path,
        branch_by_doc_id=dict(branch_by_doc_id or {}),
        evidence_min_score_by_branch=dict(evidence_min_score_by_branch or {}),
        section_index=section_index,
        section_recall_enabled=section_recall_enabled,
        section_recall_top_n=section_recall_top_n,
        section_title_boost=section_title_boost,
    )