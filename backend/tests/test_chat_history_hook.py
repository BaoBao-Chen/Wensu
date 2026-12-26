"""阶段3 集成测试：问答接口的历史落库钩子 + 主应用路由注册

覆盖 ORG 侧集成代码（不属于 P8/P9/P10 任何一条线）：
- `app/main.py` 注册 routes_summaries / routes_compare / routes_conversations，并在 lifespan 建表
- `app/api/routes_chat.py` 的会话解析与 `record_turn` 写入钩子
- SSE 事件序列新增 `conversation`，且顺序不破坏原有 citations→retrieval→…→verification→done
"""
from __future__ import annotations

import json
from typing import Any, AsyncIterator, List

import pytest
from fastapi.testclient import TestClient

from app.core.rag_engine import RAGAnswer, Citation


def _citation(index: int = 1) -> Citation:
    return Citation(
        index=index,
        source="doc_03.pdf",
        text_snippet="传染病模型采用李雅普诺夫函数分析解的稳定性……",
        score=0.98,
        doc_id="doc_03",
        section_title="第4章 实验",
        section_path="第4章 实验 > 4.2 评价指标",
        page_start=7,
        page_end=7,
        chunk_id="chunk-abc",
    )


class _FakeEngine:
    """替身引擎：不碰 Chroma / LLM"""

    def __init__(self) -> None:
        self.queries: List[str] = []

    def query(
        self,
        question: str,
        collection: str | None = None,
        history: Any = None,
        doc_ids=None,
        deep: bool = False,
        force_cite: bool = True,
    ):
        self.queries.append(question)
        return RAGAnswer(
            question=question,
            answer="该系统用准确率、召回率与 F1 评估 [来源 1]。",
            citations=[_citation()],
            no_context=False,
            verification={"passed": True, "support_score": 0.71, "notes": []},
            retrieval={"recall_top_k": 20, "rerank_degraded": False},
        )

    async def aquery_stream(
        self,
        question: str,
        collection: str | None = None,
        history: Any = None,
        doc_ids=None,
        deep: bool = False,
        force_cite: bool = True,
    ) -> AsyncIterator[dict]:
        self.queries.append(question)
        yield {"type": "citations", "data": [_citation().to_dict()]}
        yield {"type": "retrieval", "data": {"recall_top_k": 20, "rerank_degraded": False}}
        yield {"type": "delta", "data": "答案"}
        yield {"type": "delta", "data": "片段"}
        yield {"type": "verification", "data": {"passed": True, "support_score": 0.71}}
        yield {"type": "done", "data": None}


@pytest.fixture
def app_client(tmp_path, monkeypatch):
    """临时 SQLite + 替身引擎的主应用客户端"""
    monkeypatch.setenv("APP_DB_PATH", str(tmp_path / "app.db"))
    from app.config import get_settings

    get_settings.cache_clear()

    from app import main as app_main
    from app.db import init_db
    from app.services.engine_provider import get_rag_engine

    init_db()

    engine = _FakeEngine()
    app_main.app.dependency_overrides[get_rag_engine] = lambda: engine
    with TestClient(app_main.app) as client:
        client.fake_engine = engine  # type: ignore[attr-defined]
        yield client
    app_main.app.dependency_overrides = {}
    get_settings.cache_clear()


def _messages_of(conversation_id: str) -> List[dict]:
    from app.services import history_service

    conv = history_service.get_conversation(conversation_id, with_messages=True)
    assert conv is not None
    return conv["messages"]


def test_chat_returns_conversation_id_and_persists(app_client):
    resp = app_client.post("/api/chat", json={"question": "这篇论文用了哪些评价指标？"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["conversation_id"], "同步问答应回传会话 ID"

    messages = _messages_of(body["conversation_id"])
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[0]["content"] == "这篇论文用了哪些评价指标？"
    assert "F1" in messages[1]["content"]
    # 引用（含 doc_id/章节/页码）必须落库
    citations = messages[1]["citations"]
    assert citations and citations[0]["doc_id"] == "doc_03"
    assert citations[0]["section_title"] == "第4章 实验"
    assert citations[0]["page_start"] == 7
    # 检索与校验指标一并留存
    meta = messages[1]["retrieval"]
    assert meta["retrieval"]["recall_top_k"] == 20
    assert meta["verification"]["passed"] is True


def test_chat_with_existing_conversation_id_appends(app_client):
    first = app_client.post("/api/chat", json={"question": "第一个问题"}).json()
    conv_id = first["conversation_id"]

    second = app_client.post(
        "/api/chat", json={"question": "第二个问题", "conversation_id": conv_id}
    ).json()
    assert second["conversation_id"] == conv_id

    messages = _messages_of(conv_id)
    assert len(messages) == 4
    assert [m["turn_index"] for m in messages] == sorted(m["turn_index"] for m in messages)
    assert messages[2]["content"] == "第二个问题"


def test_chat_with_unknown_conversation_id_creates_new(app_client):
    resp = app_client.post(
        "/api/chat", json={"question": "会话不存在时也要能答", "conversation_id": "conv_missing"}
    )
    assert resp.status_code == 200
    new_id = resp.json()["conversation_id"]
    assert new_id and new_id != "conv_missing"
    assert len(_messages_of(new_id)) == 2


def test_stream_emits_conversation_event_first_and_records(app_client):
    with app_client.stream(
        "POST", "/api/chat/stream", json={"question": "流式问一个指标问题"}
    ) as resp:
        assert resp.status_code == 200
        text = "".join(resp.iter_text())

    events = [
        line[len("event: "):].strip()
        for line in text.splitlines()
        if line.startswith("event: ")
    ]
    assert events[0] == "conversation"
    assert events[1] == "citations"
    assert events[2] == "steps"
    assert events[3] == "retrieval"
    assert events[-3:] == ["verification", "message", "done"]

    conv_id = json.loads(
        [
            text.split("event: conversation")[1].split("data: ")[1].split("\n")[0]
        ][0]
    )["conversation_id"]
    assert conv_id

    messages = _messages_of(conv_id)
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[1]["content"] == "答案片段"
    assert messages[1]["first_token_ms"] is not None


def test_phase3_routers_registered(app_client):
    paths = app_client.get("/openapi.json").json()["paths"]
    for expected in (
        "/api/documents/{doc_id}/summaries",
        "/api/compare",
        "/api/conversations",
        "/api/conversations/{conversation_id}",
        "/api/conversations/{conversation_id}/export",
    ):
        assert expected in paths, f"未注册路由: {expected}"


def test_conversations_endpoint_works_through_main_app(app_client):
    app_client.post("/api/chat", json={"question": "会话列表里应能看到我"})
    listing = app_client.get("/api/conversations").json()
    assert listing["total"] >= 1
    assert listing["items"][0]["title"].startswith("会话列表里应能看到我"[:10])


class _SilentEngine(_FakeEngine):
    """流式但没有任何产出（模拟异常中断 / 客户端提前断开）"""

    async def aquery_stream(
        self,
        question: str,
        collection: str | None = None,
        history: Any = None,
        doc_ids=None,
        deep: bool = False,
        force_cite: bool = True,
    ) -> AsyncIterator[dict]:
        self.queries.append(question)
        yield {"type": "citations", "data": []}
        yield {"type": "retrieval", "data": {"recall_top_k": 20, "no_evidence": True}}
        yield {"type": "done", "data": None}


def test_stream_without_output_discards_empty_conversation(app_client):
    from app import main as app_main
    from app.services.engine_provider import get_rag_engine

    before = app_client.get("/api/conversations").json()["total"]
    app_main.app.dependency_overrides[get_rag_engine] = lambda: _SilentEngine()

    with app_client.stream("POST", "/api/chat/stream", json={"question": "无产出的一轮"}) as resp:
        text = "".join(resp.iter_text())

    conv_id = json.loads(
        text.split("event: conversation")[1].split("data: ")[1].split("\n")[0]
    )["conversation_id"]
    assert conv_id
    # 空会话被回收：既读不到，也不占用列表
    assert app_client.get(f"/api/conversations/{conv_id}").status_code == 404
    assert app_client.get("/api/conversations").json()["total"] == before


# --------------------------------------------------------------------------- #
# 重复提问不产生并列重复会话（侧栏去重）
# --------------------------------------------------------------------------- #


def test_same_question_same_session_key_reuses_conversation(app_client):
    """同一客户端反复问同一句：只落一条会话，第二轮追加在同一会话里。"""
    q = "同一个问题重复提问不应该在侧栏出现两条"
    first = app_client.post("/api/chat", json={"question": q, "session_key": "sk-dup"}).json()
    second = app_client.post("/api/chat", json={"question": q, "session_key": "sk-dup"}).json()
    third = app_client.post("/api/chat", json={"question": q, "session_key": "sk-dup"}).json()

    assert first["conversation_id"] == second["conversation_id"] == third["conversation_id"]
    messages = _messages_of(first["conversation_id"])
    assert [m["role"] for m in messages] == ["user", "assistant"] * 3
    assert len(messages) == 6

    listing = app_client.get("/api/conversations").json()
    titles = [item["title"] for item in listing["items"]]
    assert titles.count(titles[titles.index(q[:20])]) == 1, "侧栏不应出现并列重复标题"


def test_same_question_different_session_key_reuses_single_turn_conversation(app_client):
    """换了 session_key 又问同一句：若那条会话还只有一轮，直接复用（脚本/多标签页场景）。"""
    q = "换了客户端标识再问同一句"
    first = app_client.post("/api/chat", json={"question": q, "session_key": "sk-a"}).json()
    second = app_client.post("/api/chat", json={"question": q, "session_key": "sk-b"}).json()
    assert first["conversation_id"] == second["conversation_id"]

    listing = app_client.get("/api/conversations").json()
    assert listing["total"] == 1


def test_different_questions_create_separate_conversations(app_client):
    """不同问题不该被误合并：两条会话各自独立。"""
    a = app_client.post("/api/chat", json={"question": "问题甲：评价指标是什么", "session_key": "sk-x"}).json()
    b = app_client.post("/api/chat", json={"question": "问题乙：实验用了什么数据集", "session_key": "sk-y"}).json()
    assert a["conversation_id"] != b["conversation_id"]
    assert app_client.get("/api/conversations").json()["total"] == 2


def test_find_conversation_by_first_question_ignores_multi_turn(app_client):
    """已经聊过两轮以上的会话不参与"换 session_key 复用"，避免把新对话并回旧会话。"""
    from app.services import history_service

    q = "这句会先聊两轮"
    first = app_client.post("/api/chat", json={"question": q, "session_key": "sk-m"}).json()
    app_client.post(
        "/api/chat",
        json={"question": "再追问一句", "conversation_id": first["conversation_id"]},
    )
    assert (
        history_service.find_conversation_by_first_question(
            q, collection=None, session_key="other-key"
        )
        is None
    )