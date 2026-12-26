"""测试: 三段式闸门开关默认关闭时行为不变（不打网络）"""
from __future__ import annotations

from unittest.mock import MagicMock

from app.config import get_settings
from app.core.chunker import RecursiveTextChunker
from app.core.document_loader import DocumentLoader
from app.core.langchain_retriever import EvidenceChunk
from app.core.rag_engine import RAGEngine
from app.core.refusal import ENTITY_ATTR, classify_refusal
from app.core.retriever import Retriever
from app.core.vector_store import ChromaVectorStore


def _make_engine(temp_chroma_path, fake_embedder):
    store = ChromaVectorStore(persist_path=temp_chroma_path)
    retriever = Retriever(vector_store=store, embedder=fake_embedder, similarity_threshold=0.0)
    return RAGEngine(
        loader=DocumentLoader(),
        chunker=RecursiveTextChunker(chunk_size=200, chunk_overlap=20),
        embedder=fake_embedder,
        vector_store=store,
        retriever=retriever,
        llm_client=MagicMock(),
    )


def _chunk(text: str) -> EvidenceChunk:
    return EvidenceChunk(
        index=1, chunk_id="c1", text=text, score=0.9, vector_score=0.9,
        metadata={"doc_id": "d1", "section_title": "章节"},
    )


class TestDefaults:
    def test_gates_default_off(self):
        settings = get_settings()
        assert settings.entity_attr_gate_enabled is False
        assert settings.claim_verify_enabled is False
        assert settings.answer_support_gate_enabled is False
        # 第 3 层分数闸 / 重排条数保持既有标定值不动
        assert settings.evidence_min_score == 0.30
        assert settings.rerank_top_k == 6

    def test_classify_refusal_entity_attr_priority(self):
        # entity_attr 闸优先于 answer 文本拒答
        assert classify_refusal(False, "根据资料无法回答", entity_attr_refused=True) == ENTITY_ATTR
        # 关闭时回落原口径
        assert classify_refusal(False, "根据资料无法回答") == "answer"


class TestEngineWiring:
    def test_entity_attr_check_off_returns_none(self, temp_chroma_path, fake_embedder):
        engine = _make_engine(temp_chroma_path, fake_embedder)
        result = engine._entity_attr_check("水热反应釜型号是哪一款？", [_chunk("反应釜")])
        assert result is None

    def test_claim_verify_off_returns_none(self, temp_chroma_path, fake_embedder):
        engine = _make_engine(temp_chroma_path, fake_embedder)
        result = engine._run_claim_verify("问题", "答案", [_chunk("证据")])
        assert result is None

    def test_entity_attr_check_when_enabled(self, temp_chroma_path, fake_embedder, monkeypatch):
        engine = _make_engine(temp_chroma_path, fake_embedder)
        monkeypatch.setattr(engine.settings, "entity_attr_gate_enabled", True)
        chunks = [_chunk("实验在封闭反应釜中搅拌数小时后离心收集产物。")]
        result = engine._entity_attr_check("水热反应釜型号是哪一款？", chunks)
        assert result is not None and result.refused is True

    def test_support_refused_off(self, temp_chroma_path, fake_embedder):
        engine = _make_engine(temp_chroma_path, fake_embedder)
        verification = MagicMock()
        verification.supported_claim_ratio = 0.1
        verification.unsupported_claims = ["x"]
        # 支撑闸开关关闭 → 一律不触发
        assert engine._support_refused(verification, None) is False
