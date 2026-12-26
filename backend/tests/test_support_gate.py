"""阶段2：答案级支撑闸（support 拒答）与分分支门槛的单元测试

全部用假 retriever / 假 chain / 假 verifier，不打真实网络：
- support 闸：证据进了 prompt、模型没有文本拒答，但答案断言定位不到原文时改判；
- 分分支门槛：``evidence_min_score_by_branch`` 命中分支时用分支值，否则回落统一阈值。
"""
from __future__ import annotations

from typing import Any, Dict, Iterator, List

from app.config import Settings
from app.core.langchain_retriever import build_langchain_retriever
from app.core.rag_engine import RAGEngine
from app.core.refusal import SUPPORT, classify_refusal


class _FakeRetriever:
    """直接交回预设 outcome 的检索器替身"""

    def __init__(self, outcome):
        self._outcome = outcome

    def retrieve_with_meta(
        self,
        question: str,
        collection: str,
        doc_ids=None,
        top_k=None,
        rerank_top_k=None,
    ):  # noqa: D401
        return self._outcome


class _FakeChain:
    """返回预设文本的生成链替身"""

    usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0}

    def __init__(self, text: str):
        self.text = text
        self.llm = None

    def invoke(self, context: str, question: str, history=None) -> str:
        return self.text

    def invoke_with_meta(self, context: str, question: str, history=None) -> tuple:
        return self.text, {
            "finish_reason": "stop", "reasoning_tokens": 0,
            "body_len": len(self.text), "attempts": 1, "generation_flag": "ok",
        }

    def stream(self, context: str, question: str, history=None) -> Iterator[str]:
        for ch in self.text:
            yield ch


class _FakeVerification:
    """校验结果替身：可配置逐句支撑率与未溯源数值"""

    def __init__(self, answer: str, supported_ratio: float, unsupported: List[str]):
        self.answer = answer
        self.supported_claim_ratio = supported_ratio
        self.unsupported_claims = unsupported
        self.passed = True
        self.citation_indices: List[int] = []
        self.invalid_indices: List[int] = []
        self.stripped_citations = 0
        self.support_score = supported_ratio
        self.notes: List[str] = []
        self.unsupported_sentences: List[str] = []

    def metric(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "citation_indices": self.citation_indices,
            "invalid_indices": self.invalid_indices,
            "stripped_citations": self.stripped_citations,
            "support_score": round(self.support_score, 3),
            "supported_claim_ratio": round(self.supported_claim_ratio, 3),
            "unsupported_claims": self.unsupported_claims,
            "unsupported_sentences": self.unsupported_sentences,
            "notes": self.notes,
        }


class _FakeVerifier:
    def __init__(self, verification: _FakeVerification):
        self._verification = verification

    def verify(self, answer, citations, evidence_texts):
        return self._verification


class _Outcome:
    def __init__(self, chunks):
        self.has_evidence = bool(chunks)
        self.chunks = chunks

    def metric(self) -> Dict[str, Any]:
        return {"kept": len(self.chunks), "no_evidence": not self.has_evidence}


def _chunk() -> Any:
    return type(
        "C",
        (),
        {
            "index": 1,
            "chunk_id": "abc12345",
            "doc_id": "doc_01",
            "text": "本文采用 BGE-M3 嵌入，输出 1024 维向量。",
            "score": 0.61,
            "vector_score": 0.55,
            "section_title": "2.2 向量嵌入",
            "section_path": "第2章 > 2.2 向量嵌入",
            "page_start": 3,
            "page_end": 3,
            "metadata": {"source": "doc_01.docx"},
        },
    )()


def _engine(
    verification: _FakeVerification,
    *,
    gate_enabled: bool,
    min_ratio: float,
) -> RAGEngine:
    engine = object.__new__(RAGEngine)
    engine.settings = Settings(
        answer_support_gate_enabled=gate_enabled,
        supported_claim_min_ratio=min_ratio,
        support_reject_on_unsupported_numbers=True,
    )
    engine._langchain_enabled = True
    engine._chain = _FakeChain(verification.answer)
    engine.lc_retriever = _FakeRetriever(_Outcome([_chunk()]))
    engine._chain_build_error = None
    engine.verifier = _FakeVerifier(verification)
    from app.core.prompt_manager import PromptManager

    engine.prompt_manager = PromptManager(prompts_dir="prompts")
    return engine


def test_classify_refusal_support_source():
    assert classify_refusal(False, "本文使用 800 字切片", support_refused=True) == SUPPORT
    # 开关未触发时维持原判定
    assert classify_refusal(False, "本文使用 800 字切片") == "none"


def test_support_gate_replaces_answer_when_ratio_low():
    ver = _FakeVerification(
        answer="该模型显存占用为 24GB，训练时长约 300 小时 [来源 1]",
        supported_ratio=0.0,
        unsupported=["24", "300"],
    )
    engine = _engine(ver, gate_enabled=True, min_ratio=0.35)
    result = engine.query("显存占用是多少?", collection="c")
    assert result.refused_by == SUPPORT
    assert result.no_context is False
    assert "support_gate_refusal" in result.verification["notes"]
    # 答案被换成支撑闸可读话术，不再保留模型编造的数值
    assert "24GB" not in result.answer
    assert result.verification["supported_claim_ratio"] == 0.0


def test_support_gate_disabled_keeps_normal_answer():
    ver = _FakeVerification(
        answer="本文采用 BGE-M3 嵌入，向量维度 1024 [来源 1]",
        supported_ratio=0.9,
        unsupported=[],
    )
    engine = _engine(ver, gate_enabled=False, min_ratio=0.35)
    result = engine.query("用了什么嵌入?", collection="c")
    assert result.refused_by == "none"
    assert result.answer == ver.answer


def test_support_gate_keeps_model_text_refusal_verdict():
    # 模型已开头拒答：优先记 answer 闸，不被 support 覆盖
    ver = _FakeVerification(
        answer="抱歉，资料中未提及该模型的显存占用。",
        supported_ratio=0.0,
        unsupported=[],
    )
    engine = _engine(ver, gate_enabled=True, min_ratio=0.35)
    result = engine.query("显存占用是多少?", collection="c")
    assert result.refused_by == "answer"


def test_branch_gate_overrides_threshold():
    """分分支门槛：doc_01 属 ocr_markdown，分支门槛 0.5；分数 0.4 被分支门槛挡掉"""
    store_chunks = [
        type(
            "C",
            (),
            {
                "chunk_id": "c1",
                "text": "片段甲",
                "score": 0.4,
                "source": "甲.pdf",
                "metadata": {"doc_id": "doc_01", "section_title": "摘要"},
            },
        )(),
        type(
            "C",
            (),
            {
                "chunk_id": "c2",
                "text": "片段乙",
                "score": 0.6,
                "source": "乙.pdf",
                "metadata": {"doc_id": "doc_02", "section_title": "摘要"},
            },
        )(),
    ]

    class _Store:
        def search(self, collection_name, query_embedding, top_k=5, where=None):
            return store_chunks

    class _Embedder:
        dimension = 8

        def embed_query(self, text):
            return [0.1] * 8

        def embed(self, texts):
            return [[0.1] * 8 for _ in texts]

    class _FixedReranker:
        """按候选自带分数原样返回，保证门槛判定可预期"""

        name = "fixed"

        def rerank(self, query, documents, top_n=None):
            from app.core.reranker import RerankOutcome

            order = [(i, float(c.score)) for i, c in enumerate(store_chunks)]
            order.sort(key=lambda x: x[1], reverse=True)
            return RerankOutcome(order=order, model="fixed")

    retriever = build_langchain_retriever(
        vector_store=_Store(),
        embedder=_Embedder(),
        reranker=_FixedReranker(),
        evidence_min_score=0.30,
        branch_by_doc_id={"doc_01": "ocr_markdown"},
        evidence_min_score_by_branch={"ocr_markdown": 0.50},
    )
    outcome = retriever.retrieve_with_meta("任意问题", "kb")
    kept_ids = [c.chunk_id for c in outcome.chunks]
    # doc_01 分数 0.4 < 分支门槛 0.50 被挡；doc_02 走统一阈值 0.30 保留
    assert kept_ids == ["c2"]
