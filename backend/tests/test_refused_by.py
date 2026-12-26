"""阶段4.1 / A1：refused_by 分闸标注（gate / answer / none）

两道闸的口径必须能分开：
- gate：检索层过门槛后没证据 → 直接回模板，压根不调 LLM
- answer：证据进了 prompt，但模型自己判定"资料没覆盖" → 文本拒答
- none：正常作答

这里用假 retriever / 假 chain 覆盖三条路径，不打真实网络。
"""
from __future__ import annotations

from typing import Any, Dict, Iterator, List

import pytest

from app.core.rag_engine import RAGEngine
from app.core.refusal import classify_refusal, looks_refusal


class _FakeRetriever:
    """可控的检索器：直接把预设 outcome 交回去"""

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
    """可控的生成链：返回预设文本"""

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


def _engine(outcome, answer_text: str) -> RAGEngine:
    """构造一个只替换检索与生成的引擎（其余组件不初始化真实依赖）"""
    engine = object.__new__(RAGEngine)
    from app.config import get_settings

    engine.settings = get_settings()
    engine._langchain_enabled = True
    engine._chain = _FakeChain(answer_text)
    engine.lc_retriever = _FakeRetriever(outcome)
    engine._chain_build_error = None

    class _Verifier:
        def verify(self, answer, citations, evidence_texts):
            class _R:
                def __init__(self, a):
                    self.answer = a
                    self.passed = True
                    self.citation_indices: List[int] = []
                    self.invalid_indices: List[int] = []
                    self.stripped_citations = 0
                    self.support_score = 0.9
                    self.unsupported_claims: List[str] = []
                    self.notes: List[str] = []

                def metric(self) -> Dict[str, Any]:
                    return {
                        "passed": self.passed,
                        "citation_indices": self.citation_indices,
                        "invalid_indices": self.invalid_indices,
                        "stripped_citations": self.stripped_citations,
                        "support_score": self.support_score,
                        "unsupported_claims": self.unsupported_claims,
                        "notes": self.notes,
                    }

            return _R(answer)

    engine.verifier = _Verifier()

    from app.core.prompt_manager import PromptManager

    engine.prompt_manager = PromptManager(prompts_dir="prompts")
    return engine


class _Outcome:
    def __init__(self, has_evidence: bool, chunks=None):
        self.has_evidence = has_evidence
        self.chunks = chunks or []

    def metric(self) -> Dict[str, Any]:
        return {
            "recalled": len(self.chunks),
            "kept": len(self.chunks),
            "no_evidence": not self.has_evidence,
            "evidence_max_score": 0.5 if self.chunks else 0.0,
        }


@pytest.fixture()
def engine_no_evidence():
    return _engine(_Outcome(False), "不会被调用")


def test_gate_refusal_sets_refused_by_gate(engine_no_evidence):
    result = engine_no_evidence.query("知识库里有没有 X?", collection="c")
    assert result.refused_by == "gate"
    assert result.no_context is True
    assert result.citations == []
    assert result.verification is not None
    assert result.verification["refused_by"] == "gate"
    assert "no_evidence_refusal" in result.verification["notes"]
    # 回归：校验字段统一为 unsupported_claims，不再保留旧名 unsupported_numbers
    assert result.verification["unsupported_claims"] == []
    assert "unsupported_numbers" not in result.verification


def test_answer_refusal_sets_refused_by_answer():
    chunk = type(
        "C",
        (),
        {
            "index": 1,
            "chunk_id": "abc12345",
            "doc_id": "doc_01",
            "text": "本文采用 BGE-M3 嵌入。",
            "score": 0.61,
            "vector_score": 0.55,
            "section_title": "2.2 向量嵌入",
            "section_path": "第2章 > 2.2 向量嵌入",
            "page_start": 3,
            "page_end": 3,
            "metadata": {"source": "doc_01.docx"},
        },
    )()
    text = "根据现有资料无法回答。资料中未提及该模型在 GPU 上的显存占用。"
    engine = _engine(_Outcome(True, [chunk]), text)
    result = engine.query("Qwen3-8B 的显存占用是多少?", collection="c")
    assert result.refused_by == "answer"
    assert result.no_context is False  # 证据是有的，拒答发生在答案层
    assert result.verification["refused_by"] == "answer"


def test_normal_answer_sets_refused_by_none():
    chunk = type(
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
    engine = _engine(_Outcome(True, [chunk]), "本文使用 BGE-M3 嵌入，向量维度为 1024 [1]。")
    result = engine.query("用了什么嵌入模型?", collection="c")
    assert result.refused_by == "none"
    assert result.verification["refused_by"] == "none"


def test_stream_verification_carries_refused_by():
    chunk = type(
        "C",
        (),
        {
            "index": 1,
            "chunk_id": "abc12345",
            "doc_id": "doc_01",
            "text": "本文采用 BGE-M3 嵌入。",
            "score": 0.61,
            "vector_score": 0.55,
            "section_title": "2.2 向量嵌入",
            "section_path": "第2章 > 2.2 向量嵌入",
            "page_start": 3,
            "page_end": 3,
            "metadata": {"source": "doc_01.docx"},
        },
    )()
    engine = _engine(_Outcome(True, [chunk]), "抱歉，已上传的文档没有涉及这个问题。")
    events = list(engine.query_stream("有没有讲部署?", collection="c"))
    kinds = [e["type"] for e in events]
    assert kinds[0] == "citations" and kinds[1] == "retrieval"
    verification = next(e for e in events if e["type"] == "verification")
    assert verification["data"]["refused_by"] == "answer"
    assert kinds[-1] == "done"


def test_gate_refusal_stream_marks_gate():
    engine = _engine(_Outcome(False), "不会被调用")
    events = list(engine.query_stream("知识库里有没有 X?", collection="c"))
    verification = next(e for e in events if e["type"] == "verification")
    assert verification["data"]["refused_by"] == "gate"
    # 流式帧同样只暴露 unsupported_claims
    assert verification["data"]["unsupported_claims"] == []
    assert "unsupported_numbers" not in verification["data"]


def test_classify_prefers_gate_over_answer():
    assert classify_refusal(True, "根据现有资料无法回答") == "gate"
    assert classify_refusal(False, "根据现有资料无法回答") == "answer"
    assert classify_refusal(False, "该论文使用 800 字切片") == "none"
    assert looks_refusal("") is False