"""测试：会话历史与导出服务（历史会话线）

覆盖：
- 建会话 / 列表分页 / 标题搜索 / 消息正文搜索 / 重命名 / 置顶排序 / 删除级联
- record_turn 自动建会话与标题、追加到已有会话且 turn_index 递增
- md / json / docx 三种导出（引用三要素、JSON 结构、docx 可重新打开）
- 非法格式报错、会话不存在 404

库：tmp_path 上的 SQLite（monkeypatch APP_DB_PATH + cache_clear + init_db）。
"""
from __future__ import annotations

import json
from io import BytesIO

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import db
from app.config import get_settings
from app.services import history_service
from app.services.history_service import ConversationNotFound, export_conversation


# --------------------------------------------------------------------------- #
# fixtures
# --------------------------------------------------------------------------- #

SAMPLE_CITATION = {
    "index": 1,
    "source": "doc_001.pdf",
    "text_snippet": "注意力机制通过加权求和聚合检索到的片段信息",
    "score": 0.82,
    "doc_id": "doc_001",
    "section_title": "第三章 方法",
    "section_path": "第三章/3.2 注意力",
    "page_start": 5,
    "page_end": 6,
    "chunk_id": "chunk-001",
}


@pytest.fixture
def history_db(tmp_path, monkeypatch):
    """临时 SQLite 库：隔离环境变量 + 清配置缓存 + 建表"""
    db_file = tmp_path / "history_test.db"
    monkeypatch.setenv("APP_DB_PATH", str(db_file))
    get_settings.cache_clear()
    db.init_db()
    yield db_file
    get_settings.cache_clear()


@pytest.fixture
def api_client():
    """只挂历史会话路由的测试客户端（不经过 app/main.py）"""
    from app.api import routes_conversations

    app = FastAPI()
    app.include_router(routes_conversations.router)
    return TestClient(app)


# --------------------------------------------------------------------------- #
# 服务层：CRUD
# --------------------------------------------------------------------------- #

class TestConversationCrud:
    def test_create_and_get_conversation(self, history_db):
        conv = history_service.create_conversation(
            title="测试会话", collection="thesis_bge_m3"
        )
        got = history_service.get_conversation(conv["id"])
        assert got is not None
        assert got["title"] == "测试会话"
        assert got["collection"] == "thesis_bge_m3"
        assert got["pinned"] is False
        assert got["messages"] == []

    def test_list_pagination(self, history_db):
        for i in range(7):
            history_service.create_conversation(title=f"分页会话 {i}")
        page1 = history_service.list_conversations(page=1, page_size=3)
        assert page1["total"] == 7
        assert len(page1["items"]) == 3
        assert page1["page"] == 1
        assert page1["page_size"] == 3
        page3 = history_service.list_conversations(page=3, page_size=3)
        assert len(page3["items"]) == 1

    def test_search_by_title(self, history_db):
        history_service.create_conversation(title="RAG 检索原理入门")
        history_service.create_conversation(title="年假政策说明")
        res = history_service.list_conversations(query="RAG")
        assert res["total"] == 1
        assert res["items"][0]["title"] == "RAG 检索原理入门"

    def test_search_by_message_body(self, history_db):
        history_service.record_turn(
            "如何提交请假申请", "登录 OA 系统提交申请，上级审批后生效。"
        )
        history_service.record_turn("年假多少天", "满一年享有 5 天带薪年假。")
        res = history_service.list_conversations(query="OA 系统")
        assert res["total"] == 1
        assert res["items"][0]["title"] == "如何提交请假申请"

    def test_rename_conversation(self, history_db):
        conv = history_service.create_conversation(title="旧标题")
        updated = history_service.rename_conversation(conv["id"], "新标题")
        assert updated is not None
        assert updated["title"] == "新标题"
        assert history_service.get_conversation(conv["id"])["title"] == "新标题"

    def test_pinned_sorting(self, history_db):
        first = history_service.create_conversation(title="普通会话 A")
        second = history_service.create_conversation(title="普通会话 B")
        history_service.set_pinned(first["id"], True)
        res = history_service.list_conversations()
        assert res["items"][0]["id"] == first["id"]
        assert res["items"][0]["pinned"] is True
        assert res["items"][1]["id"] == second["id"]

    def test_delete_cascades_messages(self, history_db):
        cid = history_service.record_turn("问题一", "回答一", citations=[SAMPLE_CITATION])
        assert history_service.get_conversation(cid) is not None
        with db.session() as conn:
            msg_count = conn.execute(
                "SELECT COUNT(*) FROM messages WHERE conversation_id = ?", (cid,)
            ).fetchone()[0]
        assert msg_count == 2

        assert history_service.delete_conversation(cid) is True
        assert history_service.get_conversation(cid) is None
        with db.session() as conn:
            remaining = conn.execute(
                "SELECT COUNT(*) FROM messages WHERE conversation_id = ?", (cid,)
            ).fetchone()[0]
        assert remaining == 0

    def test_get_conversation_not_found(self, history_db):
        assert history_service.get_conversation("conv_not_exist") is None


# --------------------------------------------------------------------------- #
# 服务层：record_turn
# --------------------------------------------------------------------------- #

class TestRecordTurn:
    def test_record_turn_auto_creates_conversation_and_title(self, history_db):
        question = "请解释一下大模型注意力机制的基本原理"
        cid = history_service.record_turn(question, "注意力机制通过加权求和聚合信息。")
        conv = history_service.get_conversation(cid)
        # 标题取问题前 20 字
        assert conv["title"] == question[:20]
        assert len(conv["messages"]) == 2
        assert conv["messages"][0]["role"] == "user"
        assert conv["messages"][1]["role"] == "assistant"

    def test_record_turn_empty_question_title_is_default(self, history_db):
        cid = history_service.record_turn("   ", "一个没有问题的答案。")
        conv = history_service.get_conversation(cid)
        assert conv["title"] == "新对话"

    def test_record_turn_appends_existing_and_turn_index_increments(self, history_db):
        conv = history_service.create_conversation(title="多轮会话")
        cid1 = history_service.record_turn(
            "第一轮问题", "第一轮回答", conversation_id=conv["id"]
        )
        cid2 = history_service.record_turn(
            "第二轮问题", "第二轮回答", conversation_id=conv["id"]
        )
        assert cid1 == conv["id"]
        assert cid2 == conv["id"]
        got = history_service.get_conversation(conv["id"])
        turns = [m["turn_index"] for m in got["messages"]]
        assert turns == [0, 1, 2, 3]
        roles = [m["role"] for m in got["messages"]]
        assert roles == ["user", "assistant", "user", "assistant"]

    def test_record_turn_accepts_citation_objects_with_to_dict(self, history_db):
        class FakeCitation:
            def to_dict(self):
                return dict(SAMPLE_CITATION)

        cid = history_service.record_turn(
            "引用对象列表", "答案", citations=[FakeCitation()]
        )
        conv = history_service.get_conversation(cid)
        assistant_msg = next(m for m in conv["messages"] if m["role"] == "assistant")
        assert assistant_msg["citations"][0]["doc_id"] == "doc_001"

    def test_record_turn_unknown_conversation_raises(self, history_db):
        with pytest.raises(ConversationNotFound):
            history_service.record_turn("q", "a", conversation_id="conv_missing")


# --------------------------------------------------------------------------- #
# 服务层：导出
# --------------------------------------------------------------------------- #

class TestExport:
    def _seed_turn(self, history_db):
        return history_service.record_turn(
            "第三章讲了什么方法",
            "第三章提出了注意力加权聚合方法。",
            citations=[SAMPLE_CITATION],
            retrieval={"recall_top_k": 20},
            verification={"passed": True},
        )

    def test_export_md_contains_doc_id_section_page(self, history_db):
        cid = self._seed_turn(history_db)
        data, filename, media_type = export_conversation(cid, "md")
        text = data.decode("utf-8")
        assert filename.endswith(".md")
        assert "doc_001" in text
        assert "第三章 方法" in text
        assert "第 5-6 页" in text
        assert "【问】" in text and "【答】" in text
        assert "片段" in text

    def test_export_json_loads_and_citations_structure(self, history_db):
        cid = self._seed_turn(history_db)
        data, filename, media_type = export_conversation(cid, "json")
        assert filename.endswith(".json")
        payload = json.loads(data.decode("utf-8"))
        assert "conversation" in payload
        assert "messages" in payload
        assistant_msg = next(
            m for m in payload["messages"] if m["role"] == "assistant"
        )
        citation = assistant_msg["citations"][0]
        assert citation["doc_id"] == "doc_001"
        assert citation["section_title"] == "第三章 方法"
        assert citation["page_start"] == 5
        assert citation["page_end"] == 6
        # 检索元数据合并保存
        assert assistant_msg["retrieval"]["retrieval"]["recall_top_k"] == 20

    def test_export_docx_reopenable(self, history_db):
        from docx import Document

        cid = self._seed_turn(history_db)
        data, filename, media_type = export_conversation(cid, "docx")
        assert filename.endswith(".docx")
        assert (
            media_type
            == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )
        doc = Document(BytesIO(data))
        assert len(doc.paragraphs) > 0
        texts = [p.text for p in doc.paragraphs]
        assert any("第三章讲了什么方法" in t for t in texts)

    def test_export_invalid_format_raises(self, history_db):
        cid = self._seed_turn(history_db)
        with pytest.raises(ValueError):
            export_conversation(cid, "xml")

    def test_export_missing_conversation_raises(self, history_db):
        with pytest.raises(ConversationNotFound):
            export_conversation("conv_missing", "md")


# --------------------------------------------------------------------------- #
# 接口层
# --------------------------------------------------------------------------- #

class TestConversationAPI:
    def test_create_list_patch_delete_flow(self, history_db, api_client):
        r = api_client.post(
            "/api/conversations",
            json={"title": "接口会话", "collection": "thesis_bge_m3"},
        )
        assert r.status_code == 201
        cid = r.json()["id"]

        r = api_client.get("/api/conversations")
        assert r.status_code == 200
        assert r.json()["total"] == 1

        r = api_client.patch(
            f"/api/conversations/{cid}", json={"title": "改后标题", "pinned": True}
        )
        assert r.status_code == 200
        body = r.json()
        assert body["title"] == "改后标题"
        assert body["pinned"] is True

        r = api_client.delete(f"/api/conversations/{cid}")
        assert r.status_code == 204

    def test_get_conversation_404(self, history_db, api_client):
        r = api_client.get("/api/conversations/conv_not_exist")
        assert r.status_code == 404

    def test_delete_conversation_404(self, history_db, api_client):
        r = api_client.delete("/api/conversations/conv_not_exist")
        assert r.status_code == 404

    def test_export_not_found_404(self, history_db, api_client):
        r = api_client.get("/api/conversations/conv_not_exist/export?format=md")
        assert r.status_code == 404

    def test_export_bad_format_400(self, history_db, api_client):
        r = api_client.post(
            "/api/conversations", json={"title": "待导出", "collection": "thesis_bge_m3"}
        )
        cid = r.json()["id"]
        r = api_client.get(f"/api/conversations/{cid}/export?format=xml")
        assert r.status_code == 400

    def test_export_endpoint_returns_file_stream(self, history_db, api_client):
        r = api_client.post(
            "/api/conversations", json={"title": "导出流", "collection": "thesis_bge_m3"}
        )
        cid = r.json()["id"]
        history_service.record_turn("流测试", "答案", citations=[SAMPLE_CITATION])
        r = api_client.get(f"/api/conversations/{cid}/export?format=docx")
        assert r.status_code == 200
        assert r.headers["content-type"] == (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )
        assert "attachment" in r.headers["content-disposition"]
