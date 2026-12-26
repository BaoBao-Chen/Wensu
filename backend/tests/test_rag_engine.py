"""测试: RAG 引擎主流程 (LLM 部分用 mock)"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app.core.chunker import RecursiveTextChunker
from app.core.document_loader import DocumentLoader
from app.core.llm_client import ChatMessage
from app.core.prompt_manager import PromptManager
from app.core.rag_engine import LLMGenerationError, RAGEngine
from app.core.retriever import Retriever
from app.core.vector_store import ChromaVectorStore


def _make_engine(chroma_path, fake_embedder, mock_llm):
    store = ChromaVectorStore(persist_path=chroma_path)
    retriever = Retriever(
        vector_store=store, embedder=fake_embedder, similarity_threshold=0.0
    )
    return RAGEngine(
        loader=DocumentLoader(),
        chunker=RecursiveTextChunker(chunk_size=200, chunk_overlap=20),
        embedder=fake_embedder,
        vector_store=store,
        retriever=retriever,
        llm_client=mock_llm,
        prompt_manager=PromptManager(),
    )


class TestRAGEngineIngest:
    def test_ingest_text(self, temp_chroma_path, fake_embedder, sample_text):
        mock_llm = MagicMock()
        engine = _make_engine(temp_chroma_path, fake_embedder, mock_llm)
        result = engine.ingest_text(
            text=sample_text, source="hr_doc", collection="hr_kb"
        )
        assert result.success is True
        assert result.num_chunks > 0
        assert result.collection == "hr_kb"

    def test_ingest_file_txt(self, temp_chroma_path, fake_embedder, tmp_path):
        f = tmp_path / "policy.txt"
        f.write_text("公司差旅报销规则:经济舱 / 高铁二等座 / 普通酒店", encoding="utf-8")
        mock_llm = MagicMock()
        engine = _make_engine(temp_chroma_path, fake_embedder, mock_llm)
        result = engine.ingest_file(f, collection="travel_kb")
        assert result.success is True
        assert result.num_chunks >= 1

    def test_ingest_directory(self, temp_chroma_path, fake_embedder, tmp_path, sample_text):
        for i in range(3):
            (tmp_path / f"doc_{i}.txt").write_text(
                f"{sample_text}\n第 {i} 个文件", encoding="utf-8"
            )
        (tmp_path / "ignore.zip").write_bytes(b"x")
        mock_llm = MagicMock()
        engine = _make_engine(temp_chroma_path, fake_embedder, mock_llm)
        results = engine.ingest_directory(tmp_path, collection="batch_kb")
        assert len(results) == 3
        assert all(r.success for r in results)


class TestRAGEngineQuery:
    def test_query_with_context(self, temp_chroma_path, fake_embedder, sample_text):
        mock_llm = MagicMock()
        mock_llm.chat.return_value = "员工入职满一年享有 5 天年假 [来源 1]"
        engine = _make_engine(temp_chroma_path, fake_embedder, mock_llm)
        engine.ingest_text(sample_text, source="hr_doc", collection="hr_kb")
        result = engine.query("年假天数是多少?", collection="hr_kb")
        assert result.answer
        assert isinstance(result.citations, list)
        assert mock_llm.chat.called

    def test_query_no_context_returns_no_context(self, temp_chroma_path, fake_embedder):
        mock_llm = MagicMock()
        mock_llm.chat.return_value = "无法回答"
        engine = _make_engine(temp_chroma_path, fake_embedder, mock_llm)
        result = engine.query("任何问题", collection="empty_kb")
        assert result.no_context is True
        assert result.citations == []

    def test_query_stream_yields_events(self, temp_chroma_path, fake_embedder, sample_text):
        mock_llm = MagicMock()
        mock_llm.chat_stream.return_value = iter(["年假", "5天", "[来源 1]"])
        engine = _make_engine(temp_chroma_path, fake_embedder, mock_llm)
        engine.ingest_text(sample_text, source="hr_doc", collection="hr_kb")
        events = list(engine.query_stream("年假?", collection="hr_kb"))
        types = [e["type"] for e in events]
        assert "citations" in types
        assert "delta" in types
        assert types[-1] == "done"

    def test_query_handles_llm_exception(self, temp_chroma_path, fake_embedder, sample_text):
        # M-015 修复后契约：LLM 异常抛出 LLMGenerationError，绝不把报错文案当答案返回/落库
        mock_llm = MagicMock()
        mock_llm.chat.side_effect = RuntimeError("API down")
        engine = _make_engine(temp_chroma_path, fake_embedder, mock_llm)
        engine.ingest_text(sample_text, source="x", collection="test_kb")
        with pytest.raises(LLMGenerationError):
            engine.query("测试", collection="test_kb")

    def test_query_with_history(self, temp_chroma_path, fake_embedder, sample_text):
        mock_llm = MagicMock()
        mock_llm.chat.return_value = "回答"
        engine = _make_engine(temp_chroma_path, fake_embedder, mock_llm)
        engine.ingest_text(sample_text, source="x", collection="test_kb")
        history = [
            ChatMessage("user", "你好"),
            ChatMessage("assistant", "你好,有什么可以帮助你?"),
        ]
        engine.query("年假?", collection="test_kb", history=history)
        called_args = mock_llm.chat.call_args[0][0]
        assert any(m.content == "你好" for m in called_args)
