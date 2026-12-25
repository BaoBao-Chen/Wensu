"""测试: 检索器"""
from __future__ import annotations

from app.core.chunker import TextChunk
from app.core.retriever import Retriever
from app.core.vector_store import ChromaVectorStore


class TestRetriever:
    def test_retrieve_with_threshold(self, temp_chroma_path, fake_embedder):
        store = ChromaVectorStore(persist_path=temp_chroma_path)
        chunks = [
            TextChunk(text="员工年假满一年享有 5 天", chunk_id="r1", source="hr.md"),
            TextChunk(text="病假需医院证明", chunk_id="r2", source="hr.md"),
            TextChunk(text="无关内容 xyz", chunk_id="r3", source="other.md"),
        ]
        store.upsert("hr_kb", chunks, fake_embedder.embed([c.text for c in chunks]))

        retriever = Retriever(
            vector_store=store, embedder=fake_embedder, similarity_threshold=0.0
        )
        results = retriever.retrieve(
            query="年假天数", collection_name="hr_kb", top_k=3
        )
        assert len(results) > 0
        # 检索结果按 score 降序
        for i in range(1, len(results)):
            assert results[i - 1].score >= results[i].score

    def test_empty_query_returns_empty(self, temp_chroma_path, fake_embedder):
        store = ChromaVectorStore(persist_path=temp_chroma_path)
        retriever = Retriever(vector_store=store, embedder=fake_embedder)
        assert retriever.retrieve("", "any_kb") == []
        assert retriever.retrieve("   ", "any_kb") == []

    def test_keyword_rerank_boosts_overlap(self, temp_chroma_path, fake_embedder):
        store = ChromaVectorStore(persist_path=temp_chroma_path)
        chunks = [
            TextChunk(text="无关内容随机词汇集合", chunk_id="x1", source="x.md"),
            TextChunk(text="员工年假政策详细说明", chunk_id="x2", source="hr.md"),
        ]
        store.upsert("kw_kb", chunks, fake_embedder.embed([c.text for c in chunks]))

        retriever = Retriever(
            vector_store=store, embedder=fake_embedder, similarity_threshold=0.0
        )
        results = retriever.retrieve("员工年假", "kw_kb", top_k=2)
        # 含关键词的应该排前
        assert results[0].chunk_id == "x2"

    def test_rerank_top_k_limits_results(self, temp_chroma_path, fake_embedder):
        store = ChromaVectorStore(persist_path=temp_chroma_path)
        chunks = [
            TextChunk(text=f"内容 {i} 业务流程", chunk_id=f"k{i}", source="s.md")
            for i in range(10)
        ]
        store.upsert("big_kb", chunks, fake_embedder.embed([c.text for c in chunks]))

        retriever = Retriever(
            vector_store=store, embedder=fake_embedder, similarity_threshold=0.0
        )
        results = retriever.retrieve("业务", "big_kb", top_k=10, rerank_top_k=3)
        assert len(results) == 3
