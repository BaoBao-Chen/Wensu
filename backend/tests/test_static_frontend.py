"""单端口托管（FastAPI 提供前端 dist）的边界测试。

覆盖 5 条真实会踩的坑：
1. dist 不存在 → 不挂载，行为与之前完全一致（开发期走 Vite）。
2. dist 存在 → 根路径返回 SPA 首页。
3. 前端深链（/library）回落 index.html，交给 react-router。
4. /api/** 拼错必须真 404，不能返回 HTML。
5. 带扩展名的静态资源缺失 → 404（不能回落成 HTML，否则浏览器按 text/html 解析 JS 报错）。
"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.static_frontend import mount_frontend, resolve_dist_index


def _make_dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>SPA</title>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    return dist


def test_resolve_dist_index_missing(tmp_path):
    assert resolve_dist_index(tmp_path / "nope") is None


def test_resolve_dist_index_exists(tmp_path):
    dist = _make_dist(tmp_path)
    assert resolve_dist_index(dist) == (dist / "index.html").resolve()


def test_mount_returns_false_without_dist(tmp_path):
    app = FastAPI()
    assert mount_frontend(app, tmp_path / "nope") is False


def test_mount_serves_spa(tmp_path):
    dist = _make_dist(tmp_path)
    app = FastAPI()

    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    assert mount_frontend(app, dist) is True
    client = TestClient(app)

    # 2. 根路径 = SPA 首页
    r = client.get("/")
    assert r.status_code == 200
    assert "SPA" in r.text

    # 3. 前端深链回落 index.html
    for deep in ("/library", "/compare", "/history"):
        r = client.get(deep)
        assert r.status_code == 200
        assert "SPA" in r.text

    # 真实静态资源按原样返回
    r = client.get("/assets/app.js")
    assert r.status_code == 200
    assert "console" in r.text

    # 已注册 API 不受影响
    assert client.get("/api/health").json() == {"status": "ok"}


def test_api_path_never_falls_back_to_html(tmp_path):
    dist = _make_dist(tmp_path)
    app = FastAPI()
    mount_frontend(app, dist)
    client = TestClient(app)

    r = client.get("/api/not-exist")
    assert r.status_code == 404
    assert r.headers["content-type"].startswith("application/json")


def test_missing_asset_with_suffix_is_404(tmp_path):
    dist = _make_dist(tmp_path)
    app = FastAPI()
    mount_frontend(app, dist)
    client = TestClient(app)

    r = client.get("/assets/missing.js")
    assert r.status_code == 404
    assert r.headers["content-type"].startswith("application/json")


def test_path_traversal_blocked(tmp_path):
    dist = _make_dist(tmp_path)
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    app = FastAPI()
    mount_frontend(app, dist)
    client = TestClient(app)

    r = client.get("/../secret.txt")
    assert r.status_code in (200, 404)
    if r.status_code == 200:  # 客户端可能已归一化路径，则必须回落到 SPA 而非吐出 secret
        assert "secret" not in r.text


@pytest.mark.parametrize("reserved", ["/docs", "/redoc", "/openapi.json"])
def test_reserved_paths_not_hijacked(tmp_path, reserved):
    """FastAPI 自带的文档路由必须先于 SPA 兜底命中"""
    dist = _make_dist(tmp_path)
    app = FastAPI()
    mount_frontend(app, dist)
    client = TestClient(app)

    r = client.get(reserved)
    assert r.status_code == 200
    assert "SPA" not in r.text