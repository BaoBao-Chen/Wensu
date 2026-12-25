"""测试：会话重命名接口（PATCH /api/conversations/{id}）

覆盖口径：
- 正常重命名：标题去空白后落库，会话返回新标题；
- 会话不存在：404；
- 空串 / 纯空白标题：400；
- 超过 80 字：400；
- 仅传 ``pinned`` 的 PATCH 不受标题校验影响。

库：tmp_path 上的 SQLite（monkeypatch APP_DB_PATH + cache_clear + init_db），
不打真实网络。
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import db
from app.config import get_settings
from app.services import history_service


@pytest.fixture
def history_db(tmp_path, monkeypatch):
    """临时 SQLite 库：隔离环境变量 + 清配置缓存 + 建表"""
    db_file = tmp_path / "rename_test.db"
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


def _create(client, title="旧标题"):
    r = client.post(
        "/api/conversations",
        json={"title": title, "collection": "thesis_bge_m3"},
    )
    assert r.status_code == 201
    return r.json()["id"]


class TestRenameService:
    def test_rename_updates_title(self, history_db):
        conv = history_service.create_conversation(title="旧标题")
        updated = history_service.rename_conversation(conv["id"], "新标题")
        assert updated is not None
        assert updated["title"] == "新标题"
        assert history_service.get_conversation(conv["id"])["title"] == "新标题"

    def test_rename_missing_returns_none(self, history_db):
        assert history_service.rename_conversation("conv_not_exist", "x") is None


class TestRenameAPI:
    def test_patch_rename_success(self, history_db, api_client):
        cid = _create(api_client)
        r = api_client.patch(
            f"/api/conversations/{cid}", json={"title": "  改后标题  "}
        )
        assert r.status_code == 200
        body = r.json()
        assert body["title"] == "改后标题"

    def test_patch_rename_missing_404(self, history_db, api_client):
        r = api_client.patch(
            "/api/conversations/conv_not_exist", json={"title": "任意标题"}
        )
        assert r.status_code == 404

    def test_patch_empty_title_400(self, history_db, api_client):
        cid = _create(api_client)
        for bad in ("", "   ", "\t\n"):
            r = api_client.patch(f"/api/conversations/{cid}", json={"title": bad})
            assert r.status_code == 400, f"title={bad!r} 应返回 400"

    def test_patch_title_too_long_400(self, history_db, api_client):
        cid = _create(api_client)
        # 81 字标题，超出 80 字上限
        long_title = "字" * 81
        r = api_client.patch(
            f"/api/conversations/{cid}", json={"title": long_title}
        )
        assert r.status_code == 400

    def test_patch_pinned_only_still_works(self, history_db, api_client):
        cid = _create(api_client)
        r = api_client.patch(f"/api/conversations/{cid}", json={"pinned": True})
        assert r.status_code == 200
        assert r.json()["pinned"] is True
        # 标题保持原值
        assert r.json()["title"] == "旧标题"

    def test_patch_valid_boundary_length_80(self, history_db, api_client):
        cid = _create(api_client)
        title = "字" * 80
        r = api_client.patch(f"/api/conversations/{cid}", json={"title": title})
        assert r.status_code == 200
        assert r.json()["title"] == title
