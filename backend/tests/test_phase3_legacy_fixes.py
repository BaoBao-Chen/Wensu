"""阶段3 遗留 A2/A3/A4/A5 回归测试

- A2：全文摘要按章并发（ThreadPoolExecutor）+ SSE 进度事件 chapter_started/chapter_done
- A3：未传 conversation_id 时按 session_key 在窗口内复用最近会话
- A4：summary_max_chapter_chars 真正参与分批阈值判断
- A5：chapter_summaries 按 collection 隔离，摘要列表不串台

全部注入假 LLM / 假向量库 / 替身引擎，不打真实网络。
"""
from __future__ import annotations

import json
import os
import time
from typing import Any, AsyncIterator, Dict, List, Optional

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from app import db
from app.services.summary_service import SummaryService


# --------------------------------------------------------------------------- #
# 假向量库 / 假 LLM
# --------------------------------------------------------------------------- #


def _chunk(
    idx: int,
    section_id: str,
    text: str,
    *,
    title: Optional[str] = None,
    doc_id: str = "doc_01",
) -> Dict[str, Any]:
    return {
        "chunk_id": f"chunk-{section_id}-{idx}",
        "text": text,
        "metadata": {
            "doc_id": doc_id,
            "section_id": section_id,
            "section_title": title or f"章节 {section_id}",
            "section_path": f"第1章 绪论 > {title or section_id}",
            "section_level": "2",
            "chunk_index_in_section": idx - 1,
            "page_start": idx,
            "page_end": idx,
            "chunker_version": "1.0",
            "filename": "thesis.pdf",
        },
    }


class _FakeCollection:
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


class _FakeStore:
    def __init__(self, chunks: List[Dict[str, Any]]):
        self._col = _FakeCollection(chunks)

    def get_or_create_collection(self, name: str) -> _FakeCollection:
        return self._col


class _SleepyLLM:
    """模拟真实 LLM 延迟的假模型：记录并发峰值与调用次数"""

    model_name = "test-model"

    def __init__(self, responses: List[str], delay: float = 0.15):
        self._inner = FakeListChatModel(responses=responses)
        self._delay = delay
        self.call_count = 0
        self.max_inflight = 0
        self._inflight = 0

    def invoke(self, messages, *args, **kwargs):
        self._inflight += 1
        self.max_inflight = max(self.max_inflight, self._inflight)
        self.call_count += 1
        try:
            time.sleep(self._delay)
            return self._inner.invoke(messages, *args, **kwargs)
        finally:
            self._inflight -= 1


def _json_response(summary: str, points: int = 3) -> str:
    return json.dumps(
        {"summary": summary, "key_points": [f"要点{i} [来源 1]" for i in range(1, points + 1)]},
        ensure_ascii=False,
    )


def _service(
    chunks: List[Dict[str, Any]], llm: Any, db_file, collection: str = "kb_test"
) -> SummaryService:
    return SummaryService(llm=llm, db_path=str(db_file), vector_store=_FakeStore(chunks))


def _four_chapter_chunks() -> List[Dict[str, Any]]:
    return [_chunk(1, f"sec-{i}", f"第 {i} 章正文，论述研究目标与方法。") for i in (1, 2, 3, 4)]


# --------------------------------------------------------------------------- #
# A2：并发 + 进度事件
# --------------------------------------------------------------------------- #


class TestConcurrentDocumentSummary:
    def test_chapters_run_in_parallel_and_keep_order(self, tmp_path, monkeypatch):
        chunks = _four_chapter_chunks()
        db_file = tmp_path / "a2.db"
        db.init_db(str(db_file))

        monkeypatch.setenv("SUMMARY_CONCURRENCY", "4")
        from app.config import get_settings

        get_settings.cache_clear()

        llm = _SleepyLLM([_json_response("全文摘要。")] * 8, delay=0.15)
        events: List[tuple] = []
        started = time.perf_counter()
        out = _service(chunks, llm, db_file).summarize(
            "doc_01",
            scope="document",
            collection="kb_test",
            on_event=lambda kind, payload: events.append((kind, payload)),
        )
        concurrent_elapsed = time.perf_counter() - started

        assert out["scope"] == "document"
        assert out["cached"] is False
        # 4 章 + 1 次二级汇总
        assert llm.call_count == 5
        assert llm.max_inflight > 1, "章节之间应真正并发（峰值并发 > 1）"

        kinds = [k for k, _ in events]
        assert kinds.count("chapter_started") == 4
        assert kinds.count("chapter_done") == 4

        # 串行对照：同一批数据把并发压到 1
        monkeypatch.setenv("SUMMARY_CONCURRENCY", "1")
        get_settings.cache_clear()
        serial_llm = _SleepyLLM([_json_response("全文摘要。")] * 8, delay=0.15)
        db.init_db(str(tmp_path / "a2_serial.db"))
        started = time.perf_counter()
        _service(chunks, serial_llm, tmp_path / "a2_serial.db").summarize(
            "doc_01", scope="document", collection="kb_test"
        )
        serial_elapsed = time.perf_counter() - started
        assert serial_llm.max_inflight == 1

        assert concurrent_elapsed < serial_elapsed, (
            f"并发应显著快于串行：并发 {concurrent_elapsed:.2f}s vs 串行 {serial_elapsed:.2f}s"
        )
        get_settings.cache_clear()

    def test_chapter_done_payload_carries_index_and_total(self, tmp_path):
        chunks = _four_chapter_chunks()
        db_file = tmp_path / "a2_payload.db"
        db.init_db(str(db_file))
        llm = _SleepyLLM([_json_response("全文摘要。")] * 8, delay=0.0)
        events: List[tuple] = []

        _service(chunks, llm, db_file).summarize(
            "doc_01",
            scope="document",
            collection="kb_test",
            on_event=lambda kind, payload: events.append((kind, payload)),
        )

        done = [p for k, p in events if k == "chapter_done"]
        assert len(done) == 4
        assert {p["index"] for p in done} == {1, 2, 3, 4}
        assert all(p["total"] == 4 for p in done)
        assert all(p["section_id"] for p in done)
        assert all("elapsed_ms" in p for p in done)

    def test_event_callback_failure_does_not_break_summary(self, tmp_path):
        chunks = _four_chapter_chunks()
        db_file = tmp_path / "a2_cb.db"
        db.init_db(str(db_file))
        llm = _SleepyLLM([_json_response("全文摘要。")] * 8, delay=0.0)

        def boom(kind, payload):
            raise RuntimeError("callback exploded")

        out = _service(chunks, llm, db_file).summarize(
            "doc_01", scope="document", collection="kb_test", on_event=boom
        )
        assert out["scope"] == "document" and out["summary"]


# --------------------------------------------------------------------------- #
# A2：SSE 进度端点
# --------------------------------------------------------------------------- #


@pytest.fixture
def summary_client(tmp_path, monkeypatch):
    """临时库 + 替身摘要服务的 TestClient（不触真实 Chroma / LLM）"""
    monkeypatch.setenv("APP_DB_PATH", str(tmp_path / "stream.db"))
    monkeypatch.setenv("SUMMARY_CONCURRENCY", "2")
    from app.config import get_settings

    get_settings.cache_clear()
    db.init_db()

    from fastapi.testclient import TestClient

    from app.api.routes_summaries import get_summary_service
    from app.main import app

    chunks = _four_chapter_chunks()
    llm = _SleepyLLM([_json_response("流式全文摘要。")] * 8, delay=0.05)
    service = SummaryService(
        llm=llm,
        db_path=os.environ["APP_DB_PATH"],
        vector_store=_FakeStore(chunks),
    )
    app.dependency_overrides[get_summary_service] = lambda: service
    with TestClient(app) as client:
        yield client
    app.dependency_overrides = {}
    get_settings.cache_clear()


def test_stream_endpoint_emits_progress_events(summary_client):
    with summary_client.stream(
        "POST",
        "/api/documents/doc_01/summaries/stream",
        json={"scope": "document", "collection": "kb_test"},
    ) as resp:
        assert resp.status_code == 200
        text = "".join(resp.iter_text())

    events = [
        line[len("event: ") :].strip()
        for line in text.splitlines()
        if line.startswith("event: ")
    ]
    assert events[0] == "started"
    assert events[-1] == "done"
    assert events.count("chapter_started") == 4
    assert events.count("chapter_done") == 4
    # chapter_started 出现在对应 chapter_done 之前
    assert events.index("chapter_started") < events.index("chapter_done")

    done_payload = None
    for block in text.split("\n\n"):
        if block.startswith("event: done"):
            done_payload = json.loads(block.split("data: ", 1)[1])
    assert done_payload and done_payload["summary"]
    assert done_payload["cached"] is False


def test_stream_endpoint_second_call_reports_cache_hit(summary_client):
    body = {"scope": "chapter", "section_id": "sec-1", "collection": "kb_test"}
    with summary_client.stream(
        "POST", "/api/documents/doc_01/summaries/stream", json=body
    ) as resp:
        "".join(resp.iter_text())
    with summary_client.stream(
        "POST", "/api/documents/doc_01/summaries/stream", json=body
    ) as resp:
        text = "".join(resp.iter_text())
    events = [
        line[len("event: ") :].strip()
        for line in text.splitlines()
        if line.startswith("event: ")
    ]
    assert "cache_hit" in events
    assert events[-1] == "done"


# --------------------------------------------------------------------------- #
# A4：summary_max_chapter_chars 参与分批判定
# --------------------------------------------------------------------------- #


class TestChapterCharsThreshold:
    def _chunks(self) -> List[Dict[str, Any]]:
        # 每段 ~300 字符，3 段合计 ~900
        para = "本段讨论研究方法与实验设置，" * 25
        return [_chunk(i, "sec-1", para) for i in (1, 2, 3)]

    def test_small_chapter_limit_forces_batching(self, tmp_path, monkeypatch):
        from app.config import get_settings

        monkeypatch.setenv("SUMMARY_MAX_CHAPTER_CHARS", "300")
        monkeypatch.setenv("SUMMARY_MAX_INPUT_CHARS", "12000")
        get_settings.cache_clear()
        db.init_db(str(tmp_path / "a4_small.db"))

        llm = _SleepyLLM([_json_response("分批摘要。")] * 8, delay=0.0)
        _service(self._chunks(), llm, tmp_path / "a4_small.db").summarize(
            "doc_01", scope="chapter", section_id="sec-1", collection="kb_test"
        )
        batched_calls = llm.call_count
        get_settings.cache_clear()
        assert batched_calls >= 3, f"章内超限应分批 map + reduce，实际调用 {batched_calls} 次"

    def test_large_chapter_limit_single_call(self, tmp_path, monkeypatch):
        from app.config import get_settings

        monkeypatch.setenv("SUMMARY_MAX_CHAPTER_CHARS", "24000")
        monkeypatch.setenv("SUMMARY_MAX_INPUT_CHARS", "12000")
        get_settings.cache_clear()
        db.init_db(str(tmp_path / "a4_big.db"))

        llm = _SleepyLLM([_json_response("单次摘要。")] * 8, delay=0.0)
        _service(self._chunks(), llm, tmp_path / "a4_big.db").summarize(
            "doc_01", scope="chapter", section_id="sec-1", collection="kb_test"
        )
        get_settings.cache_clear()
        assert llm.call_count == 1


# --------------------------------------------------------------------------- #
# A5：摘要按 collection 隔离
# --------------------------------------------------------------------------- #


class TestCollectionIsolation:
    def test_summaries_do_not_leak_across_collections(self, tmp_path):
        db_file = tmp_path / "a5.db"
        db.init_db(str(db_file))
        chunks = [_chunk(1, "sec-1", "正文内容。")]

        llm_a = _SleepyLLM([_json_response("A 库摘要。")], delay=0.0)
        _service(chunks, llm_a, db_file, collection="kb_a").summarize(
            "doc_01", scope="chapter", section_id="sec-1", collection="kb_a"
        )
        llm_b = _SleepyLLM([_json_response("B 库摘要。")], delay=0.0)
        service_b = _service(chunks, llm_b, db_file, collection="kb_b")
        service_b.summarize("doc_01", scope="chapter", section_id="sec-1", collection="kb_b")

        rows_a = service_b.list_summaries("doc_01", collection="kb_a")
        rows_b = service_b.list_summaries("doc_01", collection="kb_b")
        assert [r["summary"] for r in rows_a] == ["A 库摘要。"]
        assert [r["summary"] for r in rows_b] == ["B 库摘要。"]

        with db.session(str(db_file)) as conn:
            total = conn.execute("SELECT COUNT(*) AS n FROM chapter_summaries").fetchone()["n"]
            collections = {
                r["collection"]
                for r in conn.execute("SELECT collection FROM chapter_summaries").fetchall()
            }
        assert total == 2
        assert collections == {"kb_a", "kb_b"}

    def test_cache_hit_scoped_per_collection(self, tmp_path):
        db_file = tmp_path / "a5_hit.db"
        db.init_db(str(db_file))
        chunks = [_chunk(1, "sec-1", "正文内容。")]

        llm_a = _SleepyLLM([_json_response("A 库摘要。")], delay=0.0)
        service_a = _service(chunks, llm_a, db_file, collection="kb_a")
        first = service_a.summarize(
            "doc_01", scope="chapter", section_id="sec-1", collection="kb_a"
        )
        assert first["cached"] is False

        # 同库同内容 -> 命中缓存
        again = service_a.summarize(
            "doc_01", scope="chapter", section_id="sec-1", collection="kb_a"
        )
        assert again["cached"] is True
        assert llm_a.call_count == 1

        # 另建库同 doc/section -> 不得误命中 kb_a 的缓存
        llm_b = _SleepyLLM([_json_response("B 库摘要。")], delay=0.0)
        service_b = _service(chunks, llm_b, db_file, collection="kb_b")
        other = service_b.summarize(
            "doc_01", scope="chapter", section_id="sec-1", collection="kb_b"
        )
        assert other["cached"] is False
        assert other["summary"] == "B 库摘要。"


# --------------------------------------------------------------------------- #
# A3：未传 conversation_id 时复用最近会话
# --------------------------------------------------------------------------- #


def _citation():
    from app.core.rag_engine import Citation

    return Citation(
        index=1,
        source="doc_01.pdf",
        text_snippet="片段",
        score=0.9,
        doc_id="doc_01",
        section_title="第1章",
        section_path="第1章 > 1.1",
        page_start=1,
        page_end=1,
        chunk_id="chunk-1",
    )


class _FakeEngine:
    def __init__(self) -> None:
        self.queries: List[str] = []

    def query(
        self,
        question: str,
        collection: Optional[str] = None,
        history: Any = None,
        doc_ids=None,
        deep: bool = False,
        force_cite: bool = True,
    ):
        from app.core.rag_engine import RAGAnswer

        self.queries.append(question)
        return RAGAnswer(
            question=question,
            answer="答案 [来源 1]。",
            citations=[_citation()],
            no_context=False,
            verification={"passed": True},
            retrieval={"recall_top_k": 20},
        )

    async def aquery_stream(
        self,
        question: str,
        collection: Optional[str] = None,
        history: Any = None,
        doc_ids=None,
        deep: bool = False,
        force_cite: bool = True,
    ) -> AsyncIterator[dict]:
        self.queries.append(question)
        yield {"type": "citations", "data": [_citation().to_dict()]}
        yield {"type": "delta", "data": "答案"}
        yield {"type": "done", "data": None}


@pytest.fixture
def chat_client(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_DB_PATH", str(tmp_path / "chat.db"))
    monkeypatch.setenv("CONVERSATION_REUSE_WINDOW_MINUTES", "30")
    from app.config import get_settings

    get_settings.cache_clear()

    from fastapi.testclient import TestClient

    from app.db import init_db
    from app.main import app
    from app.services.engine_provider import get_rag_engine

    init_db()
    engine = _FakeEngine()
    app.dependency_overrides[get_rag_engine] = lambda: engine
    with TestClient(app) as client:
        client.fake_engine = engine  # type: ignore[attr-defined]
        yield client
    app.dependency_overrides = {}
    get_settings.cache_clear()


class TestConversationReuse:
    def test_two_requests_without_conversation_id_share_one_conversation(self, chat_client):
        from app.services import history_service

        first = chat_client.post("/api/chat", json={"question": "第一问"}).json()
        second = chat_client.post("/api/chat", json={"question": "第二问"}).json()

        assert first["conversation_id"] == second["conversation_id"], "窗口内应复用同一会话"

        conv = history_service.get_conversation(first["conversation_id"], with_messages=True)
        assert conv is not None
        assert len(conv["messages"]) == 4
        assert [m["role"] for m in conv["messages"]] == [
            "user",
            "assistant",
            "user",
            "assistant",
        ]
        assert chat_client.get("/api/conversations").json()["total"] == 1

    def test_different_session_key_gets_separate_conversation(self, chat_client):
        a = chat_client.post(
            "/api/chat", json={"question": "甲的问法", "session_key": "client-A"}
        ).json()
        b = chat_client.post(
            "/api/chat", json={"question": "乙的问法", "session_key": "client-B"}
        ).json()
        assert a["conversation_id"] != b["conversation_id"]
        assert chat_client.get("/api/conversations").json()["total"] == 2

    def test_reuse_disabled_by_zero_window(self, chat_client, monkeypatch):
        from app.config import get_settings

        monkeypatch.setenv("CONVERSATION_REUSE_WINDOW_MINUTES", "0")
        get_settings.cache_clear()

        first = chat_client.post("/api/chat", json={"question": "问一"}).json()
        second = chat_client.post("/api/chat", json={"question": "问二"}).json()
        assert first["conversation_id"] != second["conversation_id"]
        get_settings.cache_clear()

    def test_explicit_conversation_id_still_wins(self, chat_client):
        first = chat_client.post("/api/chat", json={"question": "第一问"}).json()
        other = chat_client.post(
            "/api/chat", json={"question": "另起会话", "session_key": "another-client"}
        ).json()
        assert other["conversation_id"] != first["conversation_id"]

        again = chat_client.post(
            "/api/chat",
            json={"question": "回到第一个会话", "conversation_id": first["conversation_id"]},
        ).json()
        assert again["conversation_id"] == first["conversation_id"]