"""测试: 向量存储 (使用本地临时 ChromaDB)"""
from __future__ import annotations

import pytest

from app.core.chunker import TextChunk
from app.core.embedder import EmbeddingDimensionMismatchError
from app.core.vector_store import ChromaVectorStore


class TestChromaVectorStore:
    def test_create_and_list_collections(self, temp_chroma_path):
        store = ChromaVectorStore(persist_path=temp_chroma_path)
        store.get_or_create_collection("test_kb")
        names = store.list_collections()
        assert "test_kb" in names

    def test_upsert_and_search(self, temp_chroma_path, fake_embedder):
        store = ChromaVectorStore(persist_path=temp_chroma_path)
        chunks = [
            TextChunk(text="苹果公司发布了新款手机", chunk_id="c1", source="s.md"),
            TextChunk(text="香蕉是黄色的水果", chunk_id="c2", source="s.md"),
            TextChunk(text="今天天气晴朗", chunk_id="c3", source="s.md"),
        ]
        embeddings = fake_embedder.embed([c.text for c in chunks])
        n = store.upsert("kb1", chunks, embeddings)
        assert n == 3
        assert store.collection_count("kb1") == 3

        # 检索
        query_emb = fake_embedder.embed_query("苹果手机")
        results = store.search("kb1", query_emb, top_k=2)
        assert len(results) == 2
        # 每条都有非负相似度
        for r in results:
            assert 0.0 <= r.score <= 1.0

    def test_search_empty_collection(self, temp_chroma_path, fake_embedder):
        store = ChromaVectorStore(persist_path=temp_chroma_path)
        # 创建一个空 collection
        store.get_or_create_collection("empty_kb")
        query_emb = fake_embedder.embed_query("anything")
        results = store.search("empty_kb", query_emb, top_k=5)
        assert results == []

    def test_delete_collection(self, temp_chroma_path, fake_embedder):
        store = ChromaVectorStore(persist_path=temp_chroma_path)
        chunks = [TextChunk(text="x", chunk_id="x1", source="s.md")]
        store.upsert("to_del", chunks, fake_embedder.embed(["x"]))
        assert "to_del" in store.list_collections()
        store.delete_collection("to_del")
        assert "to_del" not in store.list_collections()

    def test_delete_by_source(self, temp_chroma_path, fake_embedder):
        store = ChromaVectorStore(persist_path=temp_chroma_path)
        chunks = [
            TextChunk(text="A", chunk_id="a1", source="file_a.md"),
            TextChunk(text="B", chunk_id="b1", source="file_b.md"),
            TextChunk(text="A2", chunk_id="a2", source="file_a.md"),
        ]
        embs = fake_embedder.embed([c.text for c in chunks])
        store.upsert("multi", chunks, embs)
        assert store.collection_count("multi") == 3

        deleted = store.delete_by_source("multi", "file_a.md")
        assert deleted == 2
        assert store.collection_count("multi") == 1

    # ---- 维度与元数据校验 ----

    def test_collection_metadata_records_embedding_info(
        self, temp_chroma_path, fake_embedder
    ):
        store = ChromaVectorStore(persist_path=temp_chroma_path)
        chunks = [TextChunk(text="元数据测试", chunk_id="m1", source="s.md")]
        store.upsert("meta_kb", chunks, fake_embedder.embed([c.text for c in chunks]))

        col = store.get_or_create_collection("meta_kb")
        meta = col.metadata or {}
        assert meta["embedding_provider"] == "siliconflow"
        assert meta["embedding_model"] == "test-embedding-model"
        assert meta["embedding_dimension"] == 8

    def test_upsert_dimension_mismatch_raises(
        self, temp_chroma_path, fake_embedder
    ):
        store = ChromaVectorStore(persist_path=temp_chroma_path)
        chunks = [TextChunk(text="苹果", chunk_id="d1", source="s.md")]
        store.upsert("dim_kb", chunks, fake_embedder.embed(["苹果"]))

        # 另一批 7 维向量写入同一 collection,应拒绝
        bad_embeddings = [[0.1] * 7]
        with pytest.raises(EmbeddingDimensionMismatchError) as exc:
            store.upsert("dim_kb", chunks, bad_embeddings)
        assert exc.value.expected == 8
        assert exc.value.actual == 7
        # 已有向量不受影响
        assert store.collection_count("dim_kb") == 1

    def test_search_dimension_mismatch_raises(
        self, temp_chroma_path, fake_embedder
    ):
        store = ChromaVectorStore(persist_path=temp_chroma_path)
        chunks = [TextChunk(text="香蕉", chunk_id="q1", source="s.md")]
        store.upsert("search_dim_kb", chunks, fake_embedder.embed(["香蕉"]))

        with pytest.raises(EmbeddingDimensionMismatchError) as exc:
            store.search("search_dim_kb", [0.1] * 7, top_k=5)
        assert exc.value.expected == 8
        assert exc.value.actual == 7

    def test_upsert_inconsistent_vectors_raises(self, temp_chroma_path):
        store = ChromaVectorStore(persist_path=temp_chroma_path)
        chunks = [
            TextChunk(text="A", chunk_id="i1", source="s.md"),
            TextChunk(text="B", chunk_id="i2", source="s.md"),
        ]
        bad_embeddings = [[0.1] * 8, [0.2] * 7]
        with pytest.raises(EmbeddingDimensionMismatchError):
            store.upsert("inconsistent", chunks, bad_embeddings)
