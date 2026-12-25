"""测试：章节 / 全文摘要服务（阶段3：章节总结线）

覆盖：
- 章级生成（summary + key_points ≥3 + chunk 级 citations）
- 全文两级 map-reduce（先按章 reduce，再二级汇总，不一次性塞全文）
- 缓存命中（cached=true）、force_refresh 强制重算、source_hash 变化失效
- 非法引用编号剥离（越界 [来源 X] 不进 citations）
- 空文档 / 未知章节 404、章级缺 section_id 400
- 超长章节分批 map 再 reduce

全部注入假 LLM（FakeListChatModel 子类），不打真实网络 / 嵌入接口。
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from app import db
from app.services.summary_service import (
    SummaryBadRequest,
    SummaryNotFound,
    SummaryService,
)


# --------------------------------------------------------------------------- #
# 假向量库 / 假 LLM
# --------------------------------------------------------------------------- #


def _chunk(
    idx: int,
    section_id: str = "sec-1",
    title: str = "1.1 研究背景",
    path: str = "第1章 绪论 > 1.1 研究背景",
    text: Optional[str] = None,
    doc_id: str = "doc_01",
) -> Dict[str, Any]:
    return {
        "chunk_id": f"chunk-{idx}",
        "text": text
        or f"第 {idx} 段正文：围绕研究背景、目标与方法展开的具体论述内容。",
        "metadata": {
            "doc_id": doc_id,
            "section_id": section_id,
            "section_title": title,
            "section_path": path,
            "section_level": "2",
            "chunk_index_in_section": idx - 1,
            "page_start": idx,
            "page_end": idx,
            "chunker_version": "1.0",
            "filename": "thesis.pdf",
        },
    }


class FakeCollection:
    """只实现 Chroma collection.get 的替身"""

    def __init__(self, chunks: List[Dict[str, Any]]):
        self._chunks = chunks

    def get(self, where: Optional[Dict[str, Any]] = None, include=None) -> Dict[str, Any]:
        doc_id = (where or {}).get("doc_id")
        rows = [c for c in self._chunks if c["metadata"].get("doc_id") == doc_id]
        return {
            "ids": [c["chunk_id"] for c in rows],
            "documents": [c["text"] for c in rows],
            "metadatas": [c["metadata"] for c in rows],
        }


class FakeStore:
    def __init__(self, chunks: List[Dict[str, Any]]):
        self._col = FakeCollection(chunks)

    def get_or_create_collection(self, name: str) -> FakeCollection:
        return self._col


class RecordingFakeLLM:
    """记录调用次数与提示词的假聊天模型（组合 FakeListChatModel，不发起真实请求）"""

    model_name = "test-model"

    def __init__(self, responses: List[str]):
        self._inner = FakeListChatModel(responses=responses)
        self.call_count = 0
        self.prompts: List[str] = []

    def invoke(self, messages, *args, **kwargs):
        self.call_count += 1
        self.prompts.append(messages[-1].content if messages else "")
        return self._inner.invoke(messages, *args, **kwargs)


def _json_response(summary: str, points: List[str]) -> str:
    return json.dumps({"summary": summary, "key_points": points}, ensure_ascii=False)


def _make_service(
    store: FakeStore, llm: RecordingFakeLLM, tmp_path, db_name: str = "summary_test.db"
) -> SummaryService:
    db_file = tmp_path / db_name
    db.init_db(str(db_file))
    return SummaryService(llm=llm, db_path=str(db_file), vector_store=store)


# --------------------------------------------------------------------------- #
# 服务层测试
# --------------------------------------------------------------------------- #


class TestChapterSummary:
    def test_chapter_generation_returns_summary_and_citations(self, tmp_path):
        chunks = [_chunk(1), _chunk(2), _chunk(3)]
        llm = RecordingFakeLLM(
            [
                _json_response(
                    "本章概述研究背景、采用的方法与主要结果。",
                    ["研究背景与目标 [来源 1]", "采用的技术方法 [来源 2]", "主要实验结果 [来源 3]"],
                )
            ]
        )
        service = _make_service(FakeStore(chunks), llm, tmp_path)

        out = service.summarize(
            "doc_01", scope="chapter", section_id="sec-1", collection="test_kb"
        )

        assert out["scope"] == "chapter"
        assert out["section_id"] == "sec-1"
        assert out["cached"] is False
        assert out["summary"]
        assert len(out["key_points"]) >= 3
        citations = out["citations"]
        assert len(citations) == 3
        first = citations[0]
        assert first["chunk_id"] == "chunk-1"
        assert first["section_title"] == "1.1 研究背景"
        assert first["section_path"] == "第1章 绪论 > 1.1 研究背景"
        assert first["page_start"] == 1
        assert first["page_end"] == 1
        assert first["text_snippet"]
        # 每条要点的引用编号都落在本次上下文范围内
        for kp in out["key_points"]:
            for c in kp["citations"]:
                assert 1 <= c["index"] <= 3

    def test_chapter_lookup_by_title_prefix(self, tmp_path):
        chunks = [_chunk(1), _chunk(2)]
        llm = RecordingFakeLLM(
            [_json_response("章节概述。", ["要点一 [来源 1]", "要点二 [来源 2]", "要点三 [来源 1]"])]
        )
        service = _make_service(FakeStore(chunks), llm, tmp_path)

        out = service.summarize(
            "doc_01", scope="chapter", section_id="第1章 绪论", collection="test_kb"
        )
        assert out["scope"] == "chapter"
        assert out["title"] == "1.1 研究背景"
        assert len(out["citations"]) == 2


class TestDocumentSummary:
    def test_document_summary_uses_two_level_map_reduce(self, tmp_path):
        chunks = [
            _chunk(1, section_id="sec-1", title="1.1 研究背景", path="第1章 绪论 > 1.1 研究背景"),
            _chunk(2, section_id="sec-1", title="1.1 研究背景", path="第1章 绪论 > 1.1 研究背景"),
            _chunk(3, section_id="sec-2", title="2.1 相关技术", path="第2章 相关技术 > 2.1 相关技术"),
            _chunk(4, section_id="sec-2", title="2.1 相关技术", path="第2章 相关技术 > 2.1 相关技术"),
        ]
        responses = [
            _json_response("第一章摘要。", ["背景要点 [来源 1]", "方法要点 [来源 2]", "结果要点 [来源 1]"]),
            _json_response("第二章摘要。", ["技术要点 [来源 3]", "对比要点 [来源 4]", "局限要点 [来源 3]"]),
            _json_response(
                "全文围绕研究目标、技术路线与实验结果展开。",
                ["研究目标 [来源 1]", "技术路线 [来源 3]", "实验结果 [来源 4]"],
            ),
        ]
        llm = RecordingFakeLLM(responses)
        service = _make_service(FakeStore(chunks), llm, tmp_path)

        out = service.summarize("doc_01", scope="document", collection="test_kb")

        assert out["scope"] == "document"
        assert out["section_id"] is None
        assert len(out["key_points"]) >= 3
        # 两级结构：2 个章节各自 map + 1 次全文二级汇总，共 3 次 LLM 调用
        assert llm.call_count == 3
        # 二级汇总的提示词面向章节摘要，而不是全文 chunk 原文
        assert any("章节摘要" in p or "全文汇总" in p for p in llm.prompts)
        cited = {c["index"] for c in out["citations"]}
        assert cited <= {1, 2, 3, 4}
        assert cited


class TestCache:
    def test_second_call_hits_cache(self, tmp_path):
        chunks = [_chunk(1), _chunk(2), _chunk(3)]
        llm = RecordingFakeLLM(
            [_json_response("概述。", ["要点一 [来源 1]", "要点二 [来源 2]", "要点三 [来源 3]"])]
        )
        service = _make_service(FakeStore(chunks), llm, tmp_path)

        first = service.summarize("doc_01", scope="chapter", section_id="sec-1")
        second = service.summarize("doc_01", scope="chapter", section_id="sec-1")

        assert first["cached"] is False
        assert second["cached"] is True
        assert llm.call_count == 1  # 二次调用不重算
        assert second["summary"] == first["summary"]

    def test_force_refresh_recomputes(self, tmp_path):
        chunks = [_chunk(1), _chunk(2), _chunk(3)]
        llm = RecordingFakeLLM(
            [
                _json_response("第一次摘要。", ["要点一 [来源 1]", "要点二 [来源 2]", "要点三 [来源 3]"]),
                _json_response("第二次摘要。", ["要点一 [来源 1]", "要点二 [来源 2]", "要点三 [来源 3]"]),
            ]
        )
        service = _make_service(FakeStore(chunks), llm, tmp_path)

        first = service.summarize("doc_01", scope="chapter", section_id="sec-1")
        second = service.summarize(
            "doc_01", scope="chapter", section_id="sec-1", force_refresh=True
        )

        assert first["cached"] is False
        assert second["cached"] is False
        assert llm.call_count == 2
        assert second["summary"] == "第二次摘要。"

    def test_source_hash_change_invalidates_cache(self, tmp_path):
        chunks_v1 = [_chunk(1, text="原始正文第一段，描述研究背景。")]
        llm = RecordingFakeLLM(
            [
                _json_response("版本一摘要。", ["要点一 [来源 1]", "要点二 [来源 1]", "要点三 [来源 1]"]),
                _json_response("版本二摘要。", ["要点一 [来源 1]", "要点二 [来源 1]", "要点三 [来源 1]"]),
            ]
        )
        service_a = _make_service(FakeStore(chunks_v1), llm, tmp_path, db_name="hash.db")
        service_a.summarize("doc_01", scope="chapter", section_id="sec-1")
        row_v1 = service_a._lookup("doc_01", "sec-1", "chapter")
        assert row_v1 is not None
        hash_v1 = row_v1["source_hash"]

        # chunk 内容变化（id / 元数据不变），换服务实例复用同一库
        chunks_v2 = [_chunk(1, text="改写后的正文第一段，内容发生了实质变化。")]
        service_b = SummaryService(
            llm=llm, db_path=str(tmp_path / "hash.db"), vector_store=FakeStore(chunks_v2)
        )
        out = service_b.summarize("doc_01", scope="chapter", section_id="sec-1")

        assert out["cached"] is False  # hash 不一致，缓存失效重算
        row_v2 = service_b._lookup("doc_01", "sec-1", "chapter")
        assert row_v2["source_hash"] != hash_v1
        assert llm.call_count == 2


class TestCitationValidation:
    def test_invalid_citation_indices_are_stripped(self, tmp_path):
        chunks = [_chunk(1), _chunk(2), _chunk(3)]
        llm = RecordingFakeLLM(
            [
                _json_response(
                    "结论 A [来源 1]，另见 [来源 9]。",
                    ["合法要点 [来源 2]", "越界要点 [来源 5]"],
                )
            ]
        )
        service = _make_service(FakeStore(chunks), llm, tmp_path)

        out = service.summarize("doc_01", scope="chapter", section_id="sec-1")

        summary = out["summary"]
        assert "[来源 1]" in summary
        assert "[来源 9]" not in summary
        assert "[来源 5]" not in summary
        cited = sorted(c["index"] for c in out["citations"])
        assert cited == [1, 2]
        for kp in out["key_points"]:
            for c in kp["citations"]:
                assert c["index"] in (1, 2)


class TestErrorCases:
    def test_empty_doc_raises_not_found(self, tmp_path):
        service = _make_service(FakeStore([]), RecordingFakeLLM([]), tmp_path)
        with pytest.raises(SummaryNotFound):
            service.summarize("doc_missing", scope="document")

    def test_unknown_section_raises_not_found(self, tmp_path):
        chunks = [_chunk(1), _chunk(2)]
        service = _make_service(
            FakeStore(chunks), RecordingFakeLLM([]), tmp_path
        )
        with pytest.raises(SummaryNotFound):
            service.summarize("doc_01", scope="chapter", section_id="sec-99")

    def test_chapter_scope_requires_section_id(self, tmp_path):
        chunks = [_chunk(1)]
        service = _make_service(FakeStore(chunks), RecordingFakeLLM([]), tmp_path)
        with pytest.raises(SummaryBadRequest):
            service.summarize("doc_01", scope="chapter", section_id=None)

    def test_unknown_scope_raises_bad_request(self, tmp_path):
        chunks = [_chunk(1)]
        service = _make_service(FakeStore(chunks), RecordingFakeLLM([]), tmp_path)
        with pytest.raises(SummaryBadRequest):
            service.summarize("doc_01", scope="section")


class TestBatchedMapReduce:
    def test_long_chapter_is_batched_map_then_reduce(self, tmp_path):
        # 每段约 320 字，单次输入上限压到 300 字 → 一段一批，必然分批
        chunks = [
            _chunk(i, text=f"第 {i} 段正文。" + "细节论述内容。" * 40)
            for i in range(1, 6)
        ]
        llm = RecordingFakeLLM(
            [_json_response("分批/汇总摘要。", ["要点一 [来源 1]", "要点二 [来源 1]", "要点三 [来源 1]"])]
        )
        service = _make_service(FakeStore(chunks), llm, tmp_path)
        original_limit = service.settings.summary_max_input_chars
        service.settings.summary_max_input_chars = 300
        try:
            out = service.summarize("doc_01", scope="chapter", section_id="sec-1")
        finally:
            service.settings.summary_max_input_chars = original_limit

        # 5 批 map + 1 次章级 reduce
        assert llm.call_count >= 6
        assert any("汇总各分批摘要" in p for p in llm.prompts)
        assert out["scope"] == "chapter"
        assert out["citations"]
        assert len(out["key_points"]) >= 3


# --------------------------------------------------------------------------- #
# 接口层测试（只挂 summaries 路由，不经过 app/main.py）
# --------------------------------------------------------------------------- #


@pytest.fixture
def api_client(tmp_path):
    chunks = [_chunk(1), _chunk(2), _chunk(3)]
    store = FakeStore(chunks)
    llm = RecordingFakeLLM(
        [_json_response("接口概述。", ["要点一 [来源 1]", "要点二 [来源 2]", "要点三 [来源 3]"])]
    )
    db_file = tmp_path / "api_summary.db"
    db.init_db(str(db_file))
    service = SummaryService(llm=llm, db_path=str(db_file), vector_store=store)

    from app.api.routes_summaries import get_summary_service, router

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_summary_service] = lambda: service
    return TestClient(app)


class TestSummaryAPI:
    def test_post_summary_returns_cached_payload(self, api_client):
        r = api_client.post(
            "/api/documents/doc_01/summaries",
            json={"scope": "chapter", "section_id": "sec-1", "collection": "test_kb"},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["doc_id"] == "doc_01"
        assert body["scope"] == "chapter"
        assert body["cached"] is False
        assert len(body["key_points"]) >= 3
        assert len(body["citations"]) == 3
        assert {"index", "chunk_id", "section_title", "section_path", "page_start", "page_end", "text_snippet"} <= set(body["citations"][0])

    def test_get_list_returns_cached_items(self, api_client):
        api_client.post(
            "/api/documents/doc_01/summaries",
            json={"scope": "chapter", "section_id": "sec-1"},
        )
        r = api_client.get("/api/documents/doc_01/summaries?scope=chapter")
        assert r.status_code == 200
        items = r.json()
        assert len(items) == 1
        assert items[0]["cached"] is True
        assert items[0]["doc_id"] == "doc_01"

    def test_post_missing_section_id_returns_400(self, api_client):
        r = api_client.post(
            "/api/documents/doc_01/summaries",
            json={"scope": "chapter"},
        )
        assert r.status_code == 400
        assert "section_id" in r.json()["detail"]

    def test_post_unknown_doc_returns_404(self, api_client):
        r = api_client.post(
            "/api/documents/doc_missing/summaries",
            json={"scope": "document"},
        )
        assert r.status_code == 404
