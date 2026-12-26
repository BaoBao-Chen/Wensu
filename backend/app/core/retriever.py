"""检索器 - 包含基础检索 + 关键词过滤 + Rerank"""
from __future__ import annotations

from typing import List, Optional

from app.core.embedder import BaseEmbedder
from app.core.vector_store import ChromaVectorStore, SearchResult
from app.utils.logger import logger


class Retriever:
    """RAG 检索器

    流程:
    1. query embedding
    2. 向量检索 (ChromaDB)
    3. 相似度阈值过滤
    4. 可选 Rerank (这里用启发式: 关键词重合度加权)
    """

    def __init__(
        self,
        vector_store: ChromaVectorStore,
        embedder: BaseEmbedder,
        similarity_threshold: float = 0.3,
    ):
        self.vector_store = vector_store
        self.embedder = embedder
        self.similarity_threshold = similarity_threshold

    def retrieve(
        self,
        query: str,
        collection_name: str,
        top_k: int = 5,
        rerank_top_k: Optional[int] = None,
        doc_ids: Optional[list[str]] = None,
    ) -> List[SearchResult]:
        """检索相关文档片段

        Args:
            query: 用户问题
            collection_name: 知识库名
            top_k: 初步检索数量
            rerank_top_k: 重排后保留的数量 (None 表示不限制)
            doc_ids: 限定检索范围；给定时只返回这些文档的片段

        Returns:
            按得分降序的检索结果列表
        """
        if not query or not query.strip():
            return []

        # 1. 生成 query 向量
        query_embedding = self.embedder.embed_query(query)

        # 2. 向量检索
        candidates = self.vector_store.search(
            collection_name=collection_name,
            query_embedding=query_embedding,
            top_k=top_k,
        )
        if doc_ids:
            scope = set(doc_ids)
            candidates = [
                c for c in candidates
                if str((c.metadata or {}).get("doc_id") or "") in scope
            ]
        logger.debug(f"向量检索得到 {len(candidates)} 个候选")

        # 3. 阈值过滤
        filtered = [c for c in candidates if c.score >= self.similarity_threshold]
        if not filtered:
            logger.info(
                f"所有候选均低于相似度阈值 {self.similarity_threshold},降级返回 top-{min(3, len(candidates))}"
            )
            filtered = candidates[: min(3, len(candidates))]

        # 4. Rerank: 关键词重合度加权 (简易但实用)
        reranked = self._rerank_with_keyword_overlap(query, filtered)

        if rerank_top_k:
            reranked = reranked[:rerank_top_k]

        logger.info(f"检索 + 重排后返回 {len(reranked)} 个结果")
        return reranked

    @staticmethod
    def _rerank_with_keyword_overlap(
        query: str, candidates: List[SearchResult]
    ) -> List[SearchResult]:
        """启发式重排: 综合考虑向量相似度和关键词重合度"""
        if not candidates:
            return []

        # 提取 query 中的中英文词 (粗粒度)
        import re

        # 中文按字 + 英文按词
        cn_chars = set(re.findall(r"[一-鿿]", query))
        en_words = set(re.findall(r"[A-Za-z]+", query.lower()))
        en_words = {w for w in en_words if len(w) > 1}

        for c in candidates:
            text_lower = c.text.lower()
            cn_overlap = sum(1 for ch in cn_chars if ch in c.text)
            en_overlap = sum(1 for w in en_words if w in text_lower)
            total_query_terms = max(len(cn_chars) + len(en_words), 1)
            keyword_score = (cn_overlap + en_overlap) / total_query_terms

            # 加权: 向量得分 70% + 关键词重合 30%
            c.score = 0.7 * c.score + 0.3 * min(keyword_score, 1.0)

        candidates.sort(key=lambda x: x.score, reverse=True)
        return candidates
