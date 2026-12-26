"""测试: 批量候选可比性接口 ``POST /api/compare/feasibility/candidates``

新架构读路径走编排层本地计算（不调 judge / LLM / embedding）；这里打桩
``compare_pair``，只校验批量接口的结构与错误映射，不触网、不接真实语料。

覆盖：
- 一次批量返回首篇之外的全部候选，排除自身
- 每条候选返回稳定结构（feasible/score/reason/cached/degraded/cache_age_s）
- 按 score 降序
- 单篇判断异常不影响整体（该候选记不可比 + 兜底理由，其余保留）
- 入参 400 / 未知文档 404 映射
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

from app.services.feasibility_service import (
    FeasibilityNotFoundError,
    FeasibilityService,
    get_feasibility_service,
)


def _make_stub_service(tmp_path: Path) -> FeasibilityService:
    service = FeasibilityService(cache_dir=tmp_path / "cache", threshold=0.55)
    files = {doc_id: tmp_path / f"{doc_id}.pdf" for doc_id in ("left", "doc_b", "doc_c", "doc_d")}
    for path in files.values():
        path.write_text("x", encoding="utf-8")
    service._path_index = files  # type: ignore[attr-defined]
    return service


def _verdict(feasible: bool, score: float, reason: str, cached: bool = True) -> Dict[str, Any]:
    return {
        "doc_id": "",
        "feasible": feasible,
        "score": score,
        "threshold": 0.55,
        "reason": reason,
        "cached": cached,
        "degraded": False,
        "cache_age_s": 0.01,
        "components": {"topic_cosine": score, "discipline_match": 1.0, "term_overlap": 0.1},
    }


@pytest.fixture()
def client_factory(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_DB_PATH", str(tmp_path / "app.db"))
    monkeypatch.setenv("COMPARABILITY_DIR", str(tmp_path / "comparability"))
    from app.config import get_settings
    from app.db import init_db
    from app.services.comparability_cache import get_cache

    get_settings.cache_clear()
    init_db()
    get_cache().reset()

    clients: List[TestClient] = []

    def _factory(service: FeasibilityService) -> TestClient:
        from app import main as app_main

        app_main.app.dependency_overrides[get_feasibility_service] = lambda: service
        client = TestClient(app_main.app)
        clients.append(client)
        return client

    yield _factory

    from app import main as app_main

    get_cache().reset()
    get_settings.cache_clear()
    app_main.app.dependency_overrides = {}
    for client in clients:
        client.close()


def _patch_compare(monkeypatch, verdicts: Dict[str, Dict[str, Any]], raise_for: str | None = None):
    """把编排层 compare_pair 打桩到路由命名空间。"""
    from app.api import routes_feasibility

    def fake_compare(left: str, right: str, **_: Any) -> Dict[str, Any]:
        if raise_for and right == raise_for:
            raise FeasibilityNotFoundError(f"文档不存在: {right}")
        v = dict(verdicts[right])
        v["doc_id"] = right
        return v

    monkeypatch.setattr(routes_feasibility, "compare_pair", fake_compare)


class TestCandidatesBatch:
    def test_batch_returns_all_except_self(self, tmp_path, client_factory, monkeypatch):
        service = _make_stub_service(tmp_path)
        verdicts = {
            "doc_b": _verdict(True, 0.78, "两篇同属教育心理学，可以对比。"),
            "doc_c": _verdict(False, 0.31, "两篇分别属于心理学与机械工程，不具备可比性。"),
            "doc_d": _verdict(True, 0.66, "两篇同属计算机，可以对比。"),
        }
        _patch_compare(monkeypatch, verdicts)
        client = client_factory(service)

        resp = client.post("/api/compare/feasibility/candidates", json={"doc_id": "left"})

        assert resp.status_code == 200
        body = resp.json()
        returned_ids = [item["doc_id"] for item in body["items"]]
        assert set(returned_ids) == {"doc_b", "doc_c", "doc_d"}
        assert "left" not in returned_ids
        assert body["left_doc_id"] == "left"

    def test_item_shape_and_order(self, tmp_path, client_factory, monkeypatch):
        service = _make_stub_service(tmp_path)
        verdicts = {
            "doc_b": _verdict(True, 0.78, "可以对比。"),
            "doc_c": _verdict(False, 0.31, "不具备可比性。"),
            "doc_d": _verdict(True, 0.66, "可以对比。"),
        }
        _patch_compare(monkeypatch, verdicts)
        client = client_factory(service)

        body = client.post("/api/compare/feasibility/candidates", json={"doc_id": "left"}).json()

        required = {"doc_id", "feasible", "score", "reason", "cached", "degraded", "cache_age_s"}
        for item in body["items"]:
            assert required <= set(item.keys())
        scores = [item["score"] for item in body["items"]]
        assert scores == sorted(scores, reverse=True)

    def test_infeasible_still_returns_reason(self, tmp_path, client_factory, monkeypatch):
        service = _make_stub_service(tmp_path)
        verdicts = {
            "doc_b": _verdict(True, 0.78, "两篇同属教育心理学，可以对比。"),
            "doc_c": _verdict(False, 0.31, "两篇分别属于心理学与机械工程，不具备可比性。"),
            "doc_d": _verdict(False, 0.20, "两篇主题重合度很低，不具备可比性。"),
        }
        _patch_compare(monkeypatch, verdicts)
        client = client_factory(service)

        body = client.post("/api/compare/feasibility/candidates", json={"doc_id": "left"}).json()
        by_id = {item["doc_id"]: item for item in body["items"]}
        assert by_id["doc_c"]["feasible"] is False
        assert by_id["doc_c"]["reason"].endswith("不具备可比性。")
        assert by_id["doc_d"]["feasible"] is False
        assert "不具备可比性" in by_id["doc_d"]["reason"]

    def test_single_failure_does_not_break_batch(self, tmp_path, client_factory, monkeypatch):
        service = _make_stub_service(tmp_path)
        verdicts = {
            "doc_b": _verdict(True, 0.78, "两篇同属教育心理学，可以对比。"),
            "doc_d": _verdict(True, 0.66, "两篇同属计算机，可以对比。"),
        }
        _patch_compare(monkeypatch, verdicts, raise_for="doc_c")
        client = client_factory(service)

        resp = client.post("/api/compare/feasibility/candidates", json={"doc_id": "left"})
        assert resp.status_code == 200
        body = resp.json()

        by_id = {item["doc_id"]: item for item in body["items"]}
        assert by_id["doc_c"]["feasible"] is False
        assert by_id["doc_c"]["score"] == 0.0
        assert "doc_c" in by_id["doc_c"]["reason"]
        assert by_id["doc_b"]["feasible"] is True
        assert by_id["doc_d"]["feasible"] is True
        assert len(body["items"]) == 3

    def test_400_empty_doc_id(self, tmp_path, client_factory):
        service = _make_stub_service(tmp_path)
        client = client_factory(service)
        resp = client.post("/api/compare/feasibility/candidates", json={"doc_id": "  "})
        assert resp.status_code == 400

    def test_404_unknown_doc(self, tmp_path, client_factory):
        service = _make_stub_service(tmp_path)
        client = client_factory(service)
        resp = client.post("/api/compare/feasibility/candidates", json={"doc_id": "ghost"})
        assert resp.status_code == 404
