"""P7 多文档证据合并救援：单元 + 引擎集成测试（全部 mock，不打真实网络）

覆盖任务要求的救援侧用例：
1. 跨文档意图命中 → 触发合并，多篇证据进入同一结果；
2. 合并后仍无可用证据 → 保持原拒答，不把该拒的答成话；
3. 开关关闭时行为与改造前一致（不触发救援、不额外检索）。
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, Iterator, List

from app.core.evidence_rescue import attempt_rescue
from app.core.langchain_retriever import EvidenceChunk
from app.core.reranker import RerankOutcome
from app.core.vector_store import SearchResult
from app.core.rag_engine import RAGEngine


# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #

class FakeEmbedder:
    def embed_query(self, text: str) -> List[float]:
        return [0.1] * 8

    def embed(self, texts: List[str]) -> List[List[float]]:
        return [[0.1] * 8 for _ in texts]


class FakeReranker:
    name = "fake"

    def __init__(self, scores: List[float]):
        self.scores = scores
        self.calls = 0

    def rerank(self, query: str, documents: List[str], top_n=None) -> RerankOutcome:
        self.calls += 1
        order = sorted(
            enumerate(self.scores[: len(documents)]), key=lambda x: x[1], reverse=True
        )
        return RerankOutcome(
            order=[(i, float(s)) for i, s in order], model="fake"
        )


class FakeStore:
    """按 ``where.doc_id`` 过滤的向量库替身；pool: doc_id -> List[SearchResult]"""

    def __init__(self, pool: Dict[str, List[SearchResult]]):
        self.pool = pool
        self.search_calls: List[Any] = []

    def search(self, collection_name, query_embedding, top_k=5, where=None):
        self.search_calls.append(where)
        if where and where.get("doc_id"):
            return list(self.pool.get(where["doc_id"], []))[:top_k]
        out: List[SearchResult] = []
        for rows in self.pool.values():
            out.extend(rows)
        return out[:top_k]


def _result(chunk_id: str, doc_id: str, text: str, score: float, title="6.1 方法") -> SearchResult:
    return SearchResult(
        chunk_id=chunk_id,
        text=text,
        score=score,
        metadata={
            "doc_id": doc_id,
            "section_id": f"sec-{doc_id}",
            "section_title": title,
            "section_path": f"第6章 > {title}",
            "page_start": 3,
            "page_end": 3,
            "source": f"{doc_id}.pdf",
        },
        source=f"{doc_id}.pdf",
    )


def _settings(**over: Any) -> SimpleNamespace:
    base = dict(
        p7_rescue_enabled=True,
        p7_rescue_min_docs=2,
        p7_rescue_per_doc_k=3,
        p7_rescue_per_doc_candidates=10,
        p7_rescue_entry_min_score=0.15,
        rerank_include_section_path=True,
    )
    base.update(over)
    return SimpleNamespace(**base)


# --------------------------------------------------------------------------- #
# 1. 跨文档意图触发合并
# --------------------------------------------------------------------------- #

def test_rescue_triggers_on_explicit_cross_doc_intent():
    pool = {
        "doc_01": [
            _result("c1", "doc_01", "第一篇的方案 A 细节。", 0.42),
            _result("c2", "doc_01", "第一篇的方案 A 补充。", 0.38),
        ],
        "doc_02": [
            _result("c3", "doc_02", "第二篇的方案 B 细节。", 0.41),
            _result("c4", "doc_02", "第二篇的方案 B 补充。", 0.37),
        ],
    }
    store = FakeStore(pool)
    reranker = FakeReranker([0.55, 0.5, 0.52, 0.48])

    outcome = attempt_rescue(
        question="对比 doc_01 与 doc_02 的方案",
        collection="kb",
        vector_store=store,
        embedder=FakeEmbedder(),
        reranker=reranker,
        settings=_settings(),
        current_chunks=[],
        intent_doc_ids=["doc_01", "doc_02"],
    )

    assert outcome.triggered is True
    assert set(outcome.docs_matched) == {"doc_01", "doc_02"}
    assert len(outcome.chunks) == 4
    assert {c.doc_id for c in outcome.chunks} == {"doc_01", "doc_02"}
    assert outcome.reason == "explicit_cross_doc_intent"


# --------------------------------------------------------------------------- #
# 2. 合并后仍无证据 → 保持拒答
# --------------------------------------------------------------------------- #

def test_rescue_not_triggered_when_below_entry_floor():
    # 两篇都有候选，但向量分低于救援探针下限 → 分组通道无证据
    pool = {
        "doc_01": [_result("c1", "doc_01", "弱相关 A。", 0.05)],
        "doc_02": [_result("c2", "doc_02", "弱相关 B。", 0.04)],
    }
    store = FakeStore(pool)
    outcome = attempt_rescue(
        question="对比 doc_01 与 doc_02",
        collection="kb",
        vector_store=store,
        embedder=FakeEmbedder(),
        reranker=FakeReranker([0.5, 0.5]),
        settings=_settings(),
        current_chunks=[],
        intent_doc_ids=["doc_01", "doc_02"],
    )
    assert outcome.triggered is False
    assert outcome.chunks == []


def test_rescue_not_triggered_when_broad_pool_single_doc():
    # 无显式文档标识，宽池探针只有 1 篇过探针下限 < min_docs=2 → 不触发
    pool = {
        "doc_01": [_result("c1", "doc_01", "单篇相关。", 0.30)],
    }
    store = FakeStore(pool)
    outcome = attempt_rescue(
        question="这篇论文的方法是什么",
        collection="kb",
        vector_store=store,
        embedder=FakeEmbedder(),
        reranker=FakeReranker([0.5]),
        settings=_settings(),
        current_chunks=[],
        intent_doc_ids=[],
    )
    assert outcome.triggered is False
    assert outcome.chunks == []


# --------------------------------------------------------------------------- #
# 引擎层：无证据时救援不触发 → 维持 gate 拒答
# --------------------------------------------------------------------------- #

class _FakeRetriever:
    def __init__(self, outcome):
        self._outcome = outcome

    def retrieve_with_meta(
        self, question, collection, doc_ids=None, top_k=None, rerank_top_k=None
    ):
        return self._outcome


class _FakeChain:
    usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0}

    def __init__(self, text: str):
        self.text = text
        self.llm = None

    def invoke(self, context, question, history=None) -> str:
        return self.text

    def invoke_with_meta(self, context, question, history=None) -> tuple:
        return self.text, {
            "finish_reason": "stop", "reasoning_tokens": 0,
            "body_len": len(self.text), "attempts": 1, "generation_flag": "ok",
        }

    def stream(self, context, question, history=None) -> Iterator[str]:
        for ch in self.text:
            yield ch


class _EmptyOutcome:
    has_evidence = False
    chunks: List[EvidenceChunk] = []

    def metric(self):
        return {"kept": 0, "evidence_passed": False}


def _bare_engine(store: FakeStore, rescue_enabled: bool = True) -> RAGEngine:
    from app.config import get_settings

    settings = get_settings().model_copy()
    settings.p7_rescue_enabled = rescue_enabled
    engine = object.__new__(RAGEngine)
    engine.settings = settings
    engine._langchain_enabled = True
    engine._chain = _FakeChain("不该被调用")
    engine.lc_retriever = _FakeRetriever(_EmptyOutcome())
    engine._chain_build_error = None
    engine.vector_store = store
    engine.embedder = FakeEmbedder()
    engine.reranker = FakeReranker([])
    engine.prompt_manager = None
    engine.verifier = None

    class _Verifier:
        def verify(self, answer, citations, evidence_texts):
            class _R:
                answer = answer
                passed = True
                citation_indices: List[int] = []
                invalid_indices: List[int] = []
                stripped_citations = 0
                support_score = 0.0
                unsupported_claims: List[str] = []
                notes: List[str] = []

                def metric(self):
                    return {"passed": True, "notes": [], "unsupported_claims": []}

            return _R()

    engine.verifier = _Verifier()
    from app.core.prompt_manager import PromptManager

    engine.prompt_manager = PromptManager(prompts_dir="prompts")
    return engine


def test_engine_keeps_refusal_when_rescue_yields_no_evidence():
    store = FakeStore({"doc_01": [_result("c1", "doc_01", "单篇。", 0.30)]})
    engine = _bare_engine(store)
    result = engine.query("这篇论文讲了什么", collection="kb")
    assert result.no_context is True
    assert result.citations == []
    assert result.refused_by == "gate"


# --------------------------------------------------------------------------- #
# 3. 开关关闭：不触发救援、不额外检索，行为与改造前一致
# --------------------------------------------------------------------------- #

def test_rescue_disabled_skips_retrieval_and_refuses():
    store = FakeStore({"doc_01": [_result("c1", "doc_01", "单篇。", 0.30)]})
    engine = _bare_engine(store, rescue_enabled=False)
    result = engine.query("这篇论文讲了什么", collection="kb")

    assert result.refused_by == "gate"
    assert result.citations == []
    # 开关关闭：救援通道不允许再打向量库
    assert store.search_calls == []


def test_rescue_disabled_does_not_call_attempt_rescue(monkeypatch):
    store = FakeStore({"doc_01": [_result("c1", "doc_01", "单篇。", 0.30)]})
    engine = _bare_engine(store, rescue_enabled=False)

    import app.core.rag_engine as rag_engine_mod

    called = {"n": 0}
    orig = rag_engine_mod.attempt_rescue

    def _spy(**kwargs):
        called["n"] += 1
        return orig(**kwargs)

    monkeypatch.setattr(rag_engine_mod, "attempt_rescue", _spy)
    engine.query("这篇论文讲了什么", collection="kb")
    assert called["n"] == 0