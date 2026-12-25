"""测试: LangChain Retriever 适配 + LCEL 链 + RAGEngine 集成（全部 mock，不打真实网络）"""
from __future__ import annotations

from typing import List

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from app.core.answer_verifier import AnswerVerifier
from app.core.langchain_chain import RagChain, build_evidence_block, to_lc_template
from app.core.langchain_retriever import EvidenceChunk, build_langchain_retriever
from app.core.prompt_manager import PromptManager
from app.core.rag_engine import RAGEngine
from app.core.reranker import RerankError, RerankOutcome
from app.core.vector_store import SearchResult


class FakeStore:
    """只实现 search 的向量库替身"""

    def __init__(self, results: List[SearchResult]):
        self.results = results
        self.queries: List[str] = []

    def search(self, collection_name, query_embedding, top_k=5, where=None):
        self.queries.append(collection_name)
        return self.results[:top_k]


class FixedReranker:
    """按给定分数排序的重排器替身"""

    name = "fixed"

    def __init__(self, scores: List[float]):
        self.scores = scores
        self.calls = 0

    def rerank(self, query, documents, top_n=None):
        self.calls += 1
        order = sorted(
            enumerate(self.scores[: len(documents)]), key=lambda x: x[1], reverse=True
        )
        return RerankOutcome(order=[(i, float(s)) for i, s in order], model="fixed")


class RecordingReranker:
    """记录送重排的文档，便于断言前缀拼接策略"""

    name = "recording"

    def __init__(self, scores: List[float]):
        self.scores = scores
        self.documents: List[str] = []

    def rerank(self, query, documents, top_n=None):
        self.documents = list(documents)
        order = sorted(
            enumerate(self.scores[: len(documents)]), key=lambda x: x[1], reverse=True
        )
        return RerankOutcome(order=[(i, float(s)) for i, s in order], model="recording")


class FailingReranker:
    name = "failing"

    def rerank(self, query, documents, top_n=None):
        raise RerankError("HTTP 503")


def _result(idx: int, text: str, score: float, doc_id="doc_01") -> SearchResult:
    return SearchResult(
        chunk_id=f"chunk-{idx}",
        text=text,
        score=score,
        metadata={
            "doc_id": doc_id,
            "section_title": f"6.{idx} 系统测试",
            "section_path": f"第6章 系统测试与评估 > 6.{idx} 系统测试",
            "page_start": 10 + idx,
            "page_end": 10 + idx,
            "char_start": 100 * idx,
            "char_end": 100 * idx + 50,
        },
        source="中北大学开设沙滩排球选项课的可行性研究_李士荣.pdf",
    )


TEXTS = [
    "评估指标包括 Recall@5、答案准确率、MRR 与平均响应时间。",
    "本模拟文档仅用于功能测试与效果评估。",
    "实验在实验室工作站上完成，内存 16GB，Python 环境为 3.13。",
]


def _retriever(scores, reranker, top_k=20, rerank_top_k=6, gate=0.35):
    store = FakeStore(
        [_result(i + 1, TEXTS[i], 0.9 - i * 0.1) for i in range(len(TEXTS))]
    )
    return (
        build_langchain_retriever(
            vector_store=store,
            embedder=_embedder(),
            reranker=reranker,
            top_k=top_k,
            rerank_top_k=rerank_top_k,
            evidence_min_score=gate,
        ),
        store,
    )


def _embedder():
    from tests.conftest import fake_embedder as _fixture  # noqa: F401

    class _E:
        def embed_query(self, text):
            return [0.1] * 8

        def embed(self, texts):
            return [[0.1] * 8 for _ in texts]

        @property
        def dimension(self):
            return 8

    return _E()


class TestThesisRetriever:
    def test_filters_below_evidence_gate(self):
        retriever, _ = _retriever([0.9, 0.2, 0.1], FixedReranker([0.9, 0.2, 0.1]))
        outcome = retriever.retrieve_with_meta("评估指标", "kb")
        assert outcome.candidates == 3
        assert len(outcome.chunks) == 1
        assert outcome.chunks[0].index == 1
        assert outcome.evidence_passed is True

    def test_no_top3_fallback_when_all_below_gate(self):
        retriever, _ = _retriever(
            [0.2, 0.1, 0.05], FixedReranker([0.2, 0.1, 0.05]), gate=0.35
        )
        outcome = retriever.retrieve_with_meta("无关问题", "kb")
        assert outcome.chunks == []
        assert outcome.evidence_passed is False

    def test_degrades_to_keyword_on_rerank_error(self):
        retriever, _ = _retriever([0.9, 0.8, 0.7], FailingReranker(), gate=0.35)
        outcome = retriever.retrieve_with_meta("评估指标 Recall@5", "kb")
        assert outcome.rerank_degraded is True
        assert outcome.rerank_reason.startswith("rerank_error")
        assert outcome.chunks, "降级后仍应有关键词得分过门槛的片段"

    def test_caps_to_rerank_top_k(self):
        retriever, _ = _retriever(
            [0.9, 0.9, 0.9], FixedReranker([0.9, 0.9, 0.9]), rerank_top_k=2
        )
        outcome = retriever.retrieve_with_meta("q", "kb")
        assert len(outcome.chunks) == 2
        assert [c.index for c in outcome.chunks] == [1, 2]

    def test_documents_carry_anchor_metadata(self):
        retriever, _ = _retriever([0.9, 0.1, 0.1], FixedReranker([0.9, 0.1, 0.1]))
        docs = retriever.invoke("评估指标")
        assert len(docs) == 1
        meta = docs[0].metadata
        assert meta["doc_id"] == "doc_01"
        assert meta["section_title"]
        assert meta["page_start"] == 11
        assert meta["chunk_id"] == "chunk-1"

    def test_rerank_documents_include_section_path_by_default(self):
        spy = RecordingReranker([0.9, 0.1, 0.1])
        retriever, _ = _retriever([0.9, 0.1, 0.1], spy)
        retriever.retrieve_with_meta("评估指标", "kb")
        assert spy.documents, "重排应收到候选文本"
        assert all(d.startswith("章节：第6章 系统测试与评估") for d in spy.documents)

    def test_rerank_documents_skip_section_path_when_disabled(self):
        spy = RecordingReranker([0.9, 0.1, 0.1])
        retriever, _ = _retriever([0.9, 0.1, 0.1], spy)
        retriever.rerank_include_section_path = False
        retriever.retrieve_with_meta("评估指标", "kb")
        assert spy.documents == TEXTS

    def test_empty_collection_returns_no_evidence(self):
        store = FakeStore([])
        retriever = build_langchain_retriever(
            vector_store=store, embedder=_embedder(), reranker=None
        )
        outcome = retriever.retrieve_with_meta("q", "kb")
        assert outcome.chunks == []
        assert outcome.candidates == 0


class TestRagChain:
    def _chain(self, responses):
        return RagChain(
            prompt_manager=PromptManager(prompts_dir="prompts"),
            llm=FakeListChatModel(responses=responses),
        )

    def test_invoke_returns_answer(self):
        chain = self._chain(["结论 A [来源 1]"])
        assert chain.invoke("证据文本", "问题") == "结论 A [来源 1]"

    def test_stream_yields_tokens(self):
        chain = self._chain(["甲乙丙"])
        tokens = list(chain.stream("证据", "问题"))
        assert "".join(tokens) == "甲乙丙"
        assert len(tokens) >= 1

    async def test_astream_yields_tokens(self):
        chain = self._chain(["甲乙"])
        tokens = [t async for t in chain.astream("证据", "问题")]
        assert "".join(tokens) == "甲乙"

    def test_template_conversion(self):
        assert to_lc_template("资料: $context 问题: $question") == "资料: {context} 问题: {question}"

    def test_evidence_block_contains_anchors(self):
        chunk = EvidenceChunk(
            index=1,
            chunk_id="c1",
            text="正文",
            score=0.9,
            vector_score=0.8,
            metadata={
                "doc_id": "doc_01",
                "section_path": "第6章 > 6.3 评估",
                "page_start": 12,
                "page_end": 12,
            },
        )
        block = build_evidence_block([chunk])
        assert "[资料 1]" in block
        assert "6.3 评估" in block
        assert "第 12 页" in block


def _engine(reranker, responses, store=None, verifier=None):
    store = store or FakeStore(
        [_result(i + 1, TEXTS[i], 0.9 - i * 0.1) for i in range(len(TEXTS))]
    )
    pm = PromptManager(prompts_dir="prompts")
    return RAGEngine(
        embedder=_embedder(),
        vector_store=store,
        prompt_manager=pm,
        chain=RagChain(prompt_manager=pm, llm=FakeListChatModel(responses=responses)),
        reranker=reranker,
        verifier=verifier or AnswerVerifier(),
    )


class TestEngineWithChain:
    def test_query_returns_anchored_citations(self):
        engine = _engine(FixedReranker([0.92, 0.9, 0.1]), ["评估指标包括 Recall@5 与 MRR [来源 1]"])
        result = engine.query("评估指标有哪些", collection="kb")
        assert result.no_context is False
        assert len(result.citations) == 2  # 0.92 / 0.9 过门槛，0.1 被丢弃
        first = result.citations[0]
        assert first.doc_id == "doc_01"
        assert first.section_title
        assert first.page_start == 11
        assert first.chunk_id.startswith("chunk-")
        assert result.retrieval["evidence_passed"] is True
        assert result.verification is not None

    def test_query_refuses_without_evidence(self):
        engine = _engine(FixedReranker([0.1, 0.05, 0.01]), ["不该被调用"])
        result = engine.query("完全无关的问题", collection="kb")
        assert result.no_context is True
        assert result.citations == []
        assert "[来源" not in result.answer
        assert result.verification["notes"] == ["no_evidence_refusal"]

    def test_query_marks_rerank_degraded(self):
        engine = _engine(FailingReranker(), ["答案 [来源 1]"])
        result = engine.query("评估指标 Recall@5", collection="kb")
        assert result.retrieval["rerank_degraded"] is True
        assert result.retrieval["rerank_reason"].startswith("rerank_error")

    async def test_stream_emits_post_gen_timings_monotonic(self):
        """生成后三步耗时：秒表读数必须物理单调，不允许回填出造假时间。"""
        engine = _engine(FixedReranker([0.95, 0.9, 0.1]), ["评估指标 [来源 1]"])
        events = [e async for e in engine.aquery_stream("评估指标", collection="kb")]
        types = [e["type"] for e in events]
        timings = next(e["data"] for e in events if e["type"] == "step_timings")

        # 实测耗时非 null 且非负；chat 链路 conflict 无检测器，保持 null
        assert timings["compose_ms"] is not None and timings["compose_ms"] >= 0
        assert timings["crosscheck_ms"] is not None and timings["crosscheck_ms"] >= 0
        assert timings["conflict_ms"] is None
        # 物理先后：生成开始 ≤ 生成完成 ≤ 校验完成
        assert timings["compose_started_at"] <= timings["compose_finished_at"]
        assert timings["compose_finished_at"] <= timings["crosscheck_finished_at"]
        # step_timings 必须在 verification 之后、done 之前
        assert types.index("verification") < types.index("step_timings") < types.index("done")

    def test_stream_event_order(self):
        engine = _engine(FixedReranker([0.95, 0.9, 0.1]), ["评估指标 [来源 1]"])
        events = list(engine.query_stream("评估指标", collection="kb"))
        types = [e["type"] for e in events]
        assert types[0] == "citations"
        assert types[1] == "retrieval"
        assert "delta" in types
        # 校验事件之后补发 step_timings（生成后三步实测耗时），最后才是 done
        assert types[-3:] == ["verification", "step_timings", "done"]
        assert types.count("delta") >= 1

    def test_stream_refusal_order_and_no_citations(self):
        engine = _engine(FixedReranker([0.1, 0.05, 0.01]), ["不会被调用"])
        events = list(engine.query_stream("无关问题", collection="kb"))
        types = [e["type"] for e in events]
        assert types == ["citations", "retrieval", "delta", "verification", "done"]
        assert events[0]["data"] == []
        assert "[来源" not in str(events[2]["data"])

    async def test_async_stream_event_order(self):
        engine = _engine(FixedReranker([0.95, 0.9, 0.1]), ["评估指标 [来源 1]"])
        types = [
            event["type"]
            async for event in engine.aquery_stream("评估指标", collection="kb")
        ]
        assert types[0] == "citations" and types[1] == "retrieval"
        assert types[-3:] == ["verification", "step_timings", "done"]