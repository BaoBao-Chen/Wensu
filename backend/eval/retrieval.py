"""可配置检索打分器：向量召回 → 重排 → （可选）硬门槛

刻意与线上 ``ThesisRetriever`` 保持同一套顺序与同一批组件：
向量召回 top_k → 重排（语义 / 关键词基线）→ 按门槛过滤 → 截断 rerank_top_k。

与线上的唯一差别：评估需要**看全排序**（算 Recall@k / MRR / nDCG@k），
因此 ``rank()`` 同时返回：
- ``ranked``：完整排序（不截断、不过门槛），用于检索指标；
- ``kept``：过门槛 + 截断后的证据（线上真正送进 prompt 的那批），用于答案侧指标。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.core.reranker import KeywordOverlapReranker, RerankError
from app.core.section_index import SectionIndex, title_overlap_ratio
from app.utils.logger import logger


@dataclass
class RetrievalConfig:
    """一组检索超参（一次 run 的检索侧配置）"""

    name: str
    collection: str
    top_k: int = 20
    rerank_top_k: int = 6
    gate: float = 0.35
    rerank_mode: str = "semantic"  # semantic | keyword
    include_section_path: bool = True
    # "off"：原单文档路径（与阶段4 归档 run 可比）；"auto"：跨文档问法走分组通道
    cross_doc: str = "off"
    cross_doc_per_doc_k: int = 3
    cross_doc_candidates_per_doc: int = 10
    compare_min_score: float = 0.35

    def summary(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "collection": self.collection,
            "top_k": self.top_k,
            "rerank_top_k": self.rerank_top_k,
            "gate": self.gate,
            "rerank_mode": self.rerank_mode,
            "cross_doc": self.cross_doc,
        }


@dataclass
class RankedChunk:
    chunk_id: str
    doc_id: str
    section_id: str
    section_title: str
    section_path: str
    score: float
    vector_score: float
    text: str
    page_start: Optional[int] = None

    @property
    def section_key(self) -> str:
        return f"{self.doc_id}::{self.section_id}"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "chunk_id": self.chunk_id,
            "doc_id": self.doc_id,
            "section_id": self.section_id,
            "section_title": self.section_title,
            "page_start": self.page_start,
            "score": round(self.score, 4),
            "vector_score": round(self.vector_score, 4),
        }


@dataclass
class RankOutcome:
    ranked: List[RankedChunk] = field(default_factory=list)
    kept: List[RankedChunk] = field(default_factory=list)
    retrieve_ms: float = 0.0
    rerank_ms: float = 0.0
    candidates: int = 0
    rerank_model: str = ""
    degraded: bool = False
    reason: str = ""
    max_score: float = 0.0

    @property
    def ranked_chunk_ids(self) -> List[str]:
        return [c.chunk_id for c in self.ranked]

    @property
    def ranked_section_keys(self) -> List[str]:
        seen: set = set()
        out: List[str] = []
        for c in self.ranked:
            if c.section_key not in seen and c.section_id:
                seen.add(c.section_key)
                out.append(c.section_key)
        return out


class RetrievalScorer:
    """把 embedder / vector_store / reranker 组合成可复用的打分器"""

    def __init__(
        self,
        embedder: Any,
        vector_store: Any,
        reranker: Optional[Any] = None,
        section_index: Optional[Any] = None,
    ) -> None:
        self.embedder = embedder
        self.vector_store = vector_store
        self.reranker = reranker
        self.section_index = section_index

    # ---- 工具 ----
    @staticmethod
    def _rerank_text(meta: Dict[str, Any], text: str, include_path: bool) -> str:
        if not include_path:
            return text
        path = meta.get("section_path") or meta.get("section_title")
        return f"章节：{path}\n{text}" if path else text

    def _to_chunk(self, cand: Any, score: float) -> RankedChunk:
        meta = dict(getattr(cand, "metadata", None) or {})
        return RankedChunk(
            chunk_id=str(getattr(cand, "chunk_id", "")),
            doc_id=str(meta.get("doc_id") or meta.get("doc_code") or ""),
            section_id=str(meta.get("section_id") or ""),
            section_title=str(meta.get("section_title") or ""),
            section_path=str(meta.get("section_path") or ""),
            score=float(score),
            vector_score=float(getattr(cand, "score", 0.0)),
            text=str(getattr(cand, "text", "") or ""),
            page_start=(int(meta["page_start"]) if str(meta.get("page_start", "")).isdigit() else None),
        )

    # ---- 主入口 ----
    def rank(self, query: str, cfg: RetrievalConfig) -> RankOutcome:
        outcome = RankOutcome()
        if not query or not query.strip():
            return outcome

        # 跨文档对比问法：走分组通道（与线上 RAGEngine._retrieve 同一条代码路径）
        if cfg.cross_doc == "auto":
            from app.core.cross_doc import detect_cross_doc, grouped_search

            intent = detect_cross_doc(query)
            if intent.is_cross_doc and intent.doc_ids:
                t0 = time.perf_counter()
                grouped = grouped_search(
                    vector_store=self.vector_store,
                    embedder=self.embedder,
                    reranker=None if cfg.rerank_mode == "keyword" else self.reranker,
                    query=query,
                    collection=cfg.collection,
                    doc_ids=intent.doc_ids,
                    per_doc_candidates=cfg.cross_doc_candidates_per_doc,
                    per_doc_k=cfg.cross_doc_per_doc_k,
                    entry_min_score=cfg.compare_min_score,
                    include_section_path=cfg.include_section_path,
                )
                outcome.retrieve_ms = (time.perf_counter() - t0) * 1000
                outcome.candidates = grouped.candidates
                outcome.rerank_model = grouped.rerank_model
                outcome.degraded = grouped.rerank_degraded
                outcome.reason = grouped.rerank_reason
                if grouped.hits:
                    outcome.ranked = [
                        RankedChunk(
                            chunk_id=h.chunk_id,
                            doc_id=h.doc_id,
                            section_id=str(h.metadata.get("section_id") or ""),
                            section_title=h.section_title,
                            section_path=h.section_path,
                            score=float(h.score),
                            vector_score=float(h.vector_score),
                            text=h.text,
                            page_start=h.page_start,
                        )
                        for h in grouped.hits
                    ]
                    outcome.max_score = max(c.score for c in outcome.ranked)
                    outcome.kept = outcome.ranked[: cfg.rerank_top_k]
                    return outcome
                # 分组通道没捞到证据 → 回退原路径

        t0 = time.perf_counter()
        embedding = self.embedder.embed_query(query)
        candidates = self.vector_store.search(
            collection_name=cfg.collection, query_embedding=embedding, top_k=cfg.top_k
        )
        outcome.retrieve_ms = (time.perf_counter() - t0) * 1000
        outcome.candidates = len(candidates)
        if not candidates:
            return outcome

        # P7：章节聚合候选并入排序池（与线上 ThesisRetriever 同口径）
        if self.section_index is not None:
            from app.config import get_settings

            _s = get_settings()
            if _s.p7_section_recall_enabled:
                existing = {c.chunk_id for c in candidates}
                try:
                    candidates.extend(
                        self.section_index.section_candidates(
                            embedding, cfg.collection,
                            _s.p7_section_recall_top_n, existing,
                        )
                    )
                except Exception as exc:  # pragma: no cover
                    logger.warning(f"[eval] 章节聚合候选并入失败: {exc}")

        texts = [
            self._rerank_text(dict(getattr(c, "metadata", None) or {}), c.text, cfg.include_section_path)
            for c in candidates
        ]
        vector_scores = [float(c.score) for c in candidates]

        t1 = time.perf_counter()
        if cfg.rerank_mode == "keyword" or self.reranker is None:
            order = KeywordOverlapReranker(vector_scores).rerank(query, texts).order
            outcome.rerank_model = "keyword_overlap"
            outcome.degraded = True
            outcome.reason = "keyword_baseline"
        else:
            try:
                result = self.reranker.rerank(query, texts, top_n=len(texts))
                order = result.order
                outcome.rerank_model = result.model
                outcome.degraded = bool(result.degraded)
                outcome.reason = result.reason
            except RerankError as exc:  # pragma: no cover - 真实降级路径
                logger.warning(f"评估重排失败，降级关键词: {exc}")
                order = KeywordOverlapReranker(vector_scores).rerank(query, texts).order
                outcome.rerank_model = "keyword_overlap"
                outcome.degraded = True
                outcome.reason = f"rerank_error: {exc}"
        outcome.rerank_ms = (time.perf_counter() - t1) * 1000

        from app.config import get_settings as _get_settings

        _boost = _get_settings().p7_section_title_boost

        def _boosted(cand: Any, score: float) -> float:
            if _boost <= 0:
                return score
            meta = dict(getattr(cand, "metadata", None) or {})
            overlap = title_overlap_ratio(
                query,
                str(meta.get("section_title") or ""),
                str(meta.get("section_path") or ""),
            )
            return score + _boost * overlap

        outcome.ranked = [
            self._to_chunk(candidates[i], _boosted(candidates[i], score))
            for i, score in order
        ]
        outcome.max_score = max((c.score for c in outcome.ranked), default=0.0)

        kept: List[RankedChunk] = []
        for chunk in outcome.ranked:
            if chunk.score < cfg.gate:
                continue
            kept.append(chunk)
            if len(kept) >= cfg.rerank_top_k:
                break
        outcome.kept = kept
        return outcome


def build_scorer(rerank_mode: str = "semantic") -> RetrievalScorer:
    """按需构造打分器（语义重排需真实 rerank 服务；关键词基线纯本地）"""
    from app.config import get_settings
    from app.core.embedder import build_embedder
    from app.core.reranker import build_reranker
    from app.core.section_index import SectionIndex
    from app.core.vector_store import ChromaVectorStore

    settings = get_settings()
    reranker = build_reranker() if rerank_mode == "semantic" else None
    store = ChromaVectorStore()
    section_index = SectionIndex(
        vector_store=store, include_summary=settings.p7_section_include_summary
    )
    return RetrievalScorer(
        embedder=build_embedder(),
        vector_store=store,
        reranker=reranker,
        section_index=section_index,
    )