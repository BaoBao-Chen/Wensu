"""测试：跨文档对比的引用展示口径（A1，2026-12-23）

验收口径：
- 送模型的证据用「[来源 N]」序号标识，上下文里不出现 chunk 哈希；
- 返回的每个 citation 必须补齐 `doc_id / doc_name / section_title / page_start`；
- 展示文案（cell.text / conclusion / differences）里不得出现裸哈希（`[0-9a-f]{8,}`）；
- 模型若引用「别的文档的来源编号」，该引用必须被丢弃（防张冠李戴）。
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from app.core.vector_store import SearchResult
from app.services.compare_service import CompareService, NO_EVIDENCE_TEXT

HASH_RE = re.compile(r"[0-9a-f]{8,}")


class _FakeEmbedder:
    def embed_query(self, text: str) -> List[float]:
        return [0.1] * 8

    def embed(self, texts: List[str]) -> List[List[float]]:
        return [[0.1] * 8 for _ in texts]


class _FakeCollection:
    def __init__(self, doc_ids: List[str]):
        self._metadatas = [{"doc_id": d} for d in doc_ids]

    def get(self, include: Optional[List[str]] = None) -> Dict[str, Any]:
        return {"metadatas": self._metadatas}


class _FakeStore:
    def __init__(self, results: Dict[str, List[SearchResult]]):
        self.results = results

    def search(self, collection_name, query_embedding, top_k=5, where=None):
        return list(self.results.get((where or {}).get("doc_id"), []))

    def get_or_create_collection(self, name):
        return _FakeCollection(list(self.results.keys()))


class _RecordingLLM:
    """记录送进去的 prompt，便于断言上下文格式"""

    def __init__(self, responses: List[str]):
        self._inner = FakeListChatModel(responses=list(responses))
        self.prompts: List[str] = []

    def invoke(self, input: Any, config: Any = None, **kwargs: Any) -> Any:
        human = input[-1].content if isinstance(input, list) else str(input)
        self.prompts.append(human)
        return self._inner.invoke(input, config, **kwargs)

    @property
    def model_name(self) -> str:
        return "fake-llm"


def _res(chunk_id: str, text: str, doc_id: str, section: str) -> SearchResult:
    return SearchResult(
        chunk_id=chunk_id,
        text=text,
        score=0.62,
        metadata={
            "doc_id": doc_id,
            "doc_code": doc_id,
            "filename": f"{doc_id}_论文.pdf",
            "section_title": section,
            "section_path": f"第4章 实验 > {section}",
            "page_start": 7,
            "page_end": 8,
            "source": f"{doc_id}_论文.pdf",
        },
        source=f"{doc_id}_论文.pdf",
    )


STORE = _FakeStore(
    {
        "doc_03": [
            _res("af7c34e26fce1b20", "doc_03 用准确率、F1 评估", "doc_03", "4.2 评价指标"),
            _res("d553e0cd936170b8", "doc_03 用 BERT 微调", "doc_03", "4.1 实验设置"),
        ],
        "doc_04": [
            _res("1b504e7c84c09563", "doc_04 用 MAE、RMSE 评估", "doc_04", "5.1 评价指标"),
        ],
    }
)

DOCS = ["doc_03", "doc_04"]
DIMS = ["评价指标"]


def _service(responses: List[str], tmp_path) -> tuple[CompareService, _RecordingLLM]:
    llm = _RecordingLLM(responses)
    return (
        CompareService(
            embedder=_FakeEmbedder(),
            vector_store=STORE,
            reranker=None,
            llm=llm,
            db_path=str(tmp_path / "cmp.db"),
        ),
        llm,
    )


def _payload(cites: Dict[str, List[Any]], text_extra: str = "") -> str:
    cells = [
        {
            "doc_id": doc,
            "text": f"{doc} 的结论 {text_extra}",
            "citations": cites.get(doc, []),
            "note": "",
        }
        for doc in DOCS
    ]
    return json.dumps(
        {
            "matrix": [{"dimension": "评价指标", "cells": cells}],
            "conclusion": f"总体结论 {text_extra}",
            "differences": [f"差异一 {text_extra}"],
        },
        ensure_ascii=False,
    )


def test_context_uses_source_numbers_and_hides_chunk_ids(tmp_path):
    """上下文用「[来源 N]」，且不把 chunk 哈希暴露给模型"""
    service, llm = _service([_payload({"doc_03": [1], "doc_04": [3]})], tmp_path)
    service.compare(DOCS, DIMS)

    prompt = llm.prompts[0]
    assert "[来源 1]" in prompt and "[来源 3]" in prompt
    assert "chunk_id" not in prompt
    assert HASH_RE.search(prompt) is None, "上下文里不应出现 chunk 哈希"


def test_citations_are_enriched_and_ordered_by_ref(tmp_path):
    """每个 citation 必须补齐 doc_name / section_title / page_start，且带 ref"""
    service, _ = _service([_payload({"doc_03": [1, 2], "doc_04": [3]})], tmp_path)
    result = service.compare(DOCS, DIMS)

    cells = result["matrix"][0]["cells"]
    doc03, doc04 = cells[0], cells[1]

    assert doc03["found"] is True and doc04["found"] is True
    for cell in (doc03, doc04):
        for c in cell["citations"]:
            assert c["doc_id"] == cell["doc_id"]
            assert c["doc_name"], "doc_name 不能为空"
            assert c["section_title"], "section_title 不能为空"
            assert c["page_start"] is not None, "page_start 不能为空"
            assert isinstance(c["ref"], int) and c["ref"] >= 1

    assert [c["ref"] for c in doc03["citations"]] == [1, 2]
    assert doc03["citations"][0]["doc_name"] == "doc_03_论文.pdf"
    assert doc03["citations"][0]["section_title"] == "4.2 评价指标"
    assert doc03["citations"][0]["page_start"] == 7


def test_cross_document_ref_is_dropped(tmp_path):
    """模型给 doc_03 那格填了 doc_04 的来源编号 → 引用非法，该格降级"""
    service, _ = _service([_payload({"doc_03": [3], "doc_04": [3]})], tmp_path)
    result = service.compare(DOCS, DIMS)

    doc03, doc04 = result["matrix"][0]["cells"]
    assert doc03["found"] is False
    assert doc03["text"] == NO_EVIDENCE_TEXT
    assert doc03["note"] == "citation_doc_mismatch"
    assert doc04["found"] is True


def test_display_text_never_contains_hash(tmp_path):
    """即便模型在文案里塞了哈希，展示层也要清掉"""
    hashed = "（af7c34e26fce1b20）"
    service, _ = _service(
        [_payload({"doc_03": [1], "doc_04": [3]}, text_extra=hashed)], tmp_path
    )
    result = service.compare(DOCS, DIMS)

    blobs = [result["conclusion"], *result["differences"]]
    for cell in result["matrix"][0]["cells"]:
        blobs.append(cell["text"])
    for blob in blobs:
        assert HASH_RE.search(blob) is None, f"展示文案残留哈希: {blob}"
    assert "（）" not in result["conclusion"]


def test_legacy_chunk_id_citation_still_supported(tmp_path):
    """旧格式（citations 里给 chunk_id）仍能解析，保证历史对比可读"""
    service, _ = _service(
        [_payload({"doc_03": ["af7c34e26fce1b20"], "doc_04": [3]})], tmp_path
    )
    result = service.compare(DOCS, DIMS)
    doc03 = result["matrix"][0]["cells"][0]
    assert doc03["found"] is True
    assert doc03["citations"][0]["chunk_id"] == "af7c34e26fce1b20"