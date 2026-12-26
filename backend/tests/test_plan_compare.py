"""计划内缺陷修复回归测试（M-021 / M-035 / M-045）

全部隔离环境、全部 mock：
- SQLite 落到 ``tmp_path``（``APP_DB_PATH`` + 清 ``get_settings`` 缓存 + ``init_db``），
  断言 ``app.db.get_db_path()`` 位于临时目录；不碰真实主库 / Chroma / LLM / embedding 网络。
- 可行性判断用桩服务注入，不发起真实嵌入 / 模型调用。

覆盖：
- M-035：quick search 的 LIKE 通配符（``%`` / ``_``）按字面转义，不放大匹配；空关键词仅返回页内导航。
- M-045：对比题面空串 / 纯空格 / 全角空格 / 超长题面 422；正常题面（含 ``<script>`` 字面串）不被转义清洗。
- M-021：``/api/compare/detail`` 生成/落库前走可行性闸门；不可比组合 409 且不写 comparisons 表；
  历史结果缓存命中可直接回读（不重复过闸）；未知文档先 404。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from app import db
from app.api import routes_compare, routes_search
from app.config import get_settings
from app.core.vector_store import SearchResult
from app.services.compare_service import (
    CompareService,
    CompareValidationError,
    InfeasibleComparisonError,
    build_default_feasibility_checker,
    get_compare_service,
)
from app.models.compare import CompareDetailRequest, MAX_QUESTION_LENGTH


# ============================================================
# 通用替身
# ============================================================


class FakeEmbedder:
    def embed_query(self, text: str) -> List[float]:
        return [0.1] * 8

    def embed(self, texts: List[str]) -> List[List[float]]:
        return [[0.1] * 8 for _ in texts]


class FakeCollection:
    def __init__(self, doc_ids: List[str]):
        self._metadatas = [{"doc_id": d} for d in doc_ids]

    def get(self, include: Optional[List[str]] = None) -> Dict[str, Any]:
        return {"metadatas": self._metadatas}


class FakeStore:
    def __init__(self, results: Dict[str, List[SearchResult]], known: Optional[List[str]] = None):
        self.results = results
        self.known = known or list(results.keys())

    def search(self, collection_name, query_embedding, top_k=5, where=None):
        doc_id = (where or {}).get("doc_id")
        return list(self.results.get(doc_id, []))

    def get_or_create_collection(self, name: str) -> FakeCollection:
        return FakeCollection(self.known)


class CountingFakeLLM:
    def __init__(self, responses: List[str]):
        self._inner = FakeListChatModel(responses=list(responses))
        self.calls = 0

    def invoke(self, input: Any, config: Any = None, **kwargs: Any) -> Any:
        self.calls += 1
        return self._inner.invoke(input, config, **kwargs)

    @property
    def model_name(self) -> str:
        return "fake-llm"


def _res(chunk_id: str, text: str, score: float, doc_id: str) -> SearchResult:
    return SearchResult(
        chunk_id=chunk_id,
        text=text,
        score=score,
        metadata={
            "doc_id": doc_id,
            "section_title": "测试章节",
            "section_path": "第1章 > 测试章节",
            "page_start": 3,
            "page_end": 3,
            "source": f"{doc_id}.pdf",
        },
        source=f"{doc_id}.pdf",
    )


class StubFeasibility:
    """桩可行性服务：按预设 verdict 应答，记录调用对。"""

    def __init__(self, verdicts: Dict[tuple, Dict[str, Any]]):
        self._verdicts = verdicts
        self.calls: List[tuple] = []

    def judge(self, left_doc_id: str, right_doc_id: str) -> Dict[str, Any]:
        self.calls.append((left_doc_id, right_doc_id))
        return self._verdicts[(left_doc_id, right_doc_id)]


def _make_compare_client(
    service: CompareService,
) -> TestClient:
    app = FastAPI()
    app.include_router(routes_compare.router)
    app.dependency_overrides[get_compare_service] = lambda: service
    return TestClient(app)


def _seed_search_rows(conn: Any) -> None:
    conn.execute(
        "INSERT INTO documents (doc_id, filename, doc_name, status, uploaded_at) "
        "VALUES (?, ?, ?, ?, ?)",
        ("doc_pct", "risk%.pdf", "风险%评估报告", "indexed", "2026-01-01T00:00:00"),
    )
    conn.execute(
        "INSERT INTO documents (doc_id, filename, doc_name, status, uploaded_at) "
        "VALUES (?, ?, ?, ?, ?)",
        ("doc_under", "guide_.pdf", "使用_说明手册", "indexed", "2026-01-01T00:00:00"),
    )
    conn.execute(
        "INSERT INTO documents (doc_id, filename, doc_name, status, uploaded_at) "
        "VALUES (?, ?, ?, ?, ?)",
        ("doc_normal", "thesis.pdf", "大学生学习倦怠研究", "indexed", "2026-01-01T00:00:00"),
    )
    for conv_id, title in (
        ("conv_pct", "占比%分析"),
        ("conv_under", "变量_相关性"),
        ("conv_normal", "学习投入讨论"),
    ):
        conn.execute(
            "INSERT INTO conversations "
            "(id, title, collection, user_id, pinned, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (conv_id, title, "thesis_bge_m3", "local", 0,
             "2026-01-01T00:00:00", "2026-01-01T00:00:00"),
        )


# ============================================================
# 隔离库 fixtures
# ============================================================


@pytest.fixture
def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "plan_compare.db"
    monkeypatch.setenv("APP_DB_PATH", str(db_file))
    get_settings.cache_clear()
    db.init_db()
    # 断言业务库确实落在临时目录，不碰真实主库
    assert str(db.get_db_path()).startswith(str(tmp_path))
    yield db_file
    get_settings.cache_clear()


@pytest.fixture
def search_client(isolated_db: Path) -> TestClient:
    app = FastAPI()
    app.include_router(routes_search.router)
    with db.session() as conn:
        _seed_search_rows(conn)
    return TestClient(app)


# ============================================================
# M-035：quick search LIKE 通配符转义
# ============================================================


class TestQuickSearchEscape:
    def test_percent_is_literal_not_wildcard(self, search_client: TestClient):
        r = search_client.get("/api/search/quick", params={"q": "%"})
        assert r.status_code == 200
        body = r.json()
        doc_ids = [i["id"] for i in body["items"] if i["type"] == "document"]
        conv_ids = [i["id"] for i in body["items"] if i["type"] == "conversation"]
        # 只有字面含 % 的文档/会话命中，不能被通配符放大成全量
        assert doc_ids == ["doc_pct"]
        assert conv_ids == ["conv_pct"]

    def test_underscore_is_literal_not_wildcard(self, search_client: TestClient):
        r = search_client.get("/api/search/quick", params={"q": "_"})
        assert r.status_code == 200
        body = r.json()
        doc_ids = [i["id"] for i in body["items"] if i["type"] == "document"]
        conv_ids = [i["id"] for i in body["items"] if i["type"] == "conversation"]
        assert doc_ids == ["doc_under"]
        assert conv_ids == ["conv_under"]

    def test_plain_substring_still_matches(self, search_client: TestClient):
        r = search_client.get("/api/search/quick", params={"q": "学习"})
        assert r.status_code == 200
        body = r.json()
        doc_ids = [i["id"] for i in body["items"] if i["type"] == "document"]
        conv_ids = [i["id"] for i in body["items"] if i["type"] == "conversation"]
        assert "doc_normal" in doc_ids
        assert "conv_normal" in conv_ids
        # 含通配符的两篇不被普通子串误命中
        assert "doc_pct" not in doc_ids and "doc_under" not in doc_ids

    def test_empty_keyword_returns_only_pages(self, search_client: TestClient):
        r = search_client.get("/api/search/quick", params={"q": ""})
        assert r.status_code == 200
        body = r.json()
        assert all(i["type"] == "page" for i in body["items"])
        assert body["total"] == len(body["items"]) == 4

    def test_injection_string_returns_no_match(self, search_client: TestClient):
        r = search_client.get("/api/search/quick", params={"q": "' OR 1=1 --"})
        assert r.status_code == 200
        body = r.json()
        assert not any(i["type"] == "document" for i in body["items"])
        assert not any(i["type"] == "conversation" for i in body["items"])


# ============================================================
# M-045：题面判空 / 长度上限 / 字面保留
# ============================================================


class TestQuestionValidation:
    @pytest.mark.parametrize("blank", ["", "   ", "　", " \t　 "])
    def test_blank_question_rejected_422(self, blank: str, isolated_db: Path):
        service = CompareService(db_path=str(isolated_db))
        client = _make_compare_client(service)
        r = client.post(
            "/api/compare/detail",
            json={"doc_ids": ["doc_03", "doc_04"], "question": blank},
        )
        assert r.status_code == 422

    def test_overlong_question_rejected_422(self, isolated_db: Path):
        service = CompareService(db_path=str(isolated_db))
        client = _make_compare_client(service)
        r = client.post(
            "/api/compare/detail",
            json={"doc_ids": ["doc_03", "doc_04"], "question": "x" * (MAX_QUESTION_LENGTH + 1)},
        )
        assert r.status_code == 422

    def test_script_string_kept_literal(self):
        # 模型层：含 <script> 的题面按字面字符串保留，不做 HTML 转义
        payload = "<script>alert(1)</script>"
        req = CompareDetailRequest(doc_ids=["a", "b"], question=payload)
        assert req.question == payload

    def test_service_layer_rejects_blank_and_overlong(self, isolated_db: Path):
        store = FakeStore({"doc_03": [], "doc_04": []})
        service = CompareService(
            embedder=FakeEmbedder(), vector_store=store, llm=CountingFakeLLM([]),
            db_path=str(isolated_db),
        )
        with pytest.raises(CompareValidationError):
            service.compare_detail(doc_ids=["doc_03", "doc_04"], question="   ")
        with pytest.raises(CompareValidationError):
            service.compare_detail(doc_ids=["doc_03", "doc_04"], question="　")
        with pytest.raises(CompareValidationError):
            service.compare_detail(
                doc_ids=["doc_03", "doc_04"], question="x" * (MAX_QUESTION_LENGTH + 1)
            )

    def test_service_layer_keeps_normal_question_literal(self, isolated_db: Path):
        store = FakeStore({"doc_03": [], "doc_04": []})
        service = CompareService(
            embedder=FakeEmbedder(), vector_store=store, llm=CountingFakeLLM([]),
            db_path=str(isolated_db),
        )
        result = service.compare_detail(
            doc_ids=["doc_03", "doc_04"],
            question="<script>alert(1)</script> 与 正常题面",
        )
        # 空证据降级路径也不应对题面做转义/清洗
        assert result["question"] == "<script>alert(1)</script> 与 正常题面"


# ============================================================
# M-021：detail 可行性闸门
# ============================================================


def _legacy_payload() -> str:
    return json.dumps(
        {
            "docs": [
                {"doc_id": "doc_03", "summary": "摘要三"},
                {"doc_id": "doc_04", "summary": "摘要四"},
            ],
            "conclusion": "互补",
            "differences": ["差异一"],
        },
        ensure_ascii=False,
    )


class TestDetailFeasibilityGate:
    def _store(self) -> FakeStore:
        return FakeStore(
            {
                "doc_03": [_res("c31", "化工仿真系统的建模与功能模块", 0.9, "doc_03")],
                "doc_04": [_res("c41", "移动目标定位与监控方案设计", 0.85, "doc_04")],
            }
        )

    def test_infeasible_combo_rejected_409_and_not_saved(
        self, isolated_db: Path, monkeypatch: pytest.MonkeyPatch
    ):
        stub = StubFeasibility(
            {
                ("doc_03", "doc_04"): {
                    "feasible": False,
                    "reason": "两篇分别属于机械工程与心理学，主题重合度 0.08、术语重合 0.05，不具备可比性。",
                }
            }
        )
        monkeypatch.setattr(
            "app.services.feasibility_service.get_feasibility_service", lambda: stub
        )
        service = CompareService(
            embedder=FakeEmbedder(),
            vector_store=self._store(),
            llm=CountingFakeLLM(["不该被调用"]),
            db_path=str(isolated_db),
            feasibility_checker=build_default_feasibility_checker(),
        )
        client = _make_compare_client(service)

        r = client.post(
            "/api/compare/detail",
            json={"doc_ids": ["doc_03", "doc_04"], "question": "研究方法差异"},
        )
        assert r.status_code == 409
        assert "不具备可比性" in r.json()["detail"]
        # 闸门已调用预检同一套 judge
        assert stub.calls == [("doc_03", "doc_04")]

        # 不可比组合不得写 comparisons 表
        with db.session() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM comparisons").fetchone()
        assert row["n"] == 0

    def test_feasible_combo_passes_gate_and_saves(
        self, isolated_db: Path, monkeypatch: pytest.MonkeyPatch
    ):
        stub = StubFeasibility(
            {("doc_03", "doc_04"): {"feasible": True, "reason": "两篇同属教育学（教育心理学），可以对比。"}}
        )
        monkeypatch.setattr(
            "app.services.feasibility_service.get_feasibility_service", lambda: stub
        )
        service = CompareService(
            embedder=FakeEmbedder(),
            vector_store=self._store(),
            llm=CountingFakeLLM([_legacy_payload()]),
            db_path=str(isolated_db),
            feasibility_checker=build_default_feasibility_checker(),
        )
        client = _make_compare_client(service)

        r = client.post(
            "/api/compare/detail",
            json={"doc_ids": ["doc_03", "doc_04"], "question": "研究方法差异"},
        )
        assert r.status_code == 200
        assert stub.calls == [("doc_03", "doc_04")]
        with db.session() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM comparisons").fetchone()
        assert row["n"] == 1

    def test_history_cache_hit_readback_skips_gate(
        self, isolated_db: Path, monkeypatch: pytest.MonkeyPatch
    ):
        feasible = StubFeasibility(
            {("doc_03", "doc_04"): {"feasible": True, "reason": "可以对比。"}}
        )
        store = self._store()
        service = CompareService(
            embedder=FakeEmbedder(),
            vector_store=store,
            llm=CountingFakeLLM([_legacy_payload()]),
            db_path=str(isolated_db),
            feasibility_checker=lambda docs: feasible.judge(docs[0], docs[1]),
        )
        client = _make_compare_client(service)

        # 首次：正常生成并落库
        r = client.post(
            "/api/compare/detail",
            json={"doc_ids": ["doc_03", "doc_04"], "question": "研究方法差异"},
        )
        assert r.status_code == 200
        assert len(feasible.calls) == 1

        # 换成“不可比”闸门：历史结果命中应直接回读，不重复过闸、不被误拒
        raising = StubFeasibility(
            {("doc_03", "doc_04"): {"feasible": False, "reason": "不具备可比性。"}}
        )
        service._feasibility_checker = lambda docs: raising.judge(docs[0], docs[1])

        r = client.post(
            "/api/compare/detail",
            json={"doc_ids": ["doc_03", "doc_04"], "question": "研究方法差异"},
        )
        assert r.status_code == 200
        assert r.json().get("reused") is True
        assert raising.calls == []

    def test_unknown_doc_404_before_gate(self, isolated_db: Path):
        gate_called = {"n": 0}

        def checker(docs: List[str]) -> None:
            gate_called["n"] += 1
            raise AssertionError("未知文档应先 404，不应到达可行性闸门")

        store = FakeStore({"doc_03": [], "doc_99": []}, known=["doc_03", "doc_99"])
        service = CompareService(
            embedder=FakeEmbedder(), vector_store=store, llm=CountingFakeLLM([]),
            db_path=str(isolated_db), feasibility_checker=checker,
        )
        client = _make_compare_client(service)

        r = client.post(
            "/api/compare/detail",
            json={"doc_ids": ["doc_03", "doc_ghost"], "question": "研究方法差异"},
        )
        assert r.status_code == 404
        assert gate_called["n"] == 0

    def test_service_layer_infeasible_raises(self, isolated_db: Path):
        def checker(docs: List[str]) -> None:
            raise InfeasibleComparisonError("所选文档不具备可比性，请更换对比组合")

        store = FakeStore({"doc_03": [], "doc_04": []})
        service = CompareService(
            embedder=FakeEmbedder(), vector_store=store, llm=CountingFakeLLM([]),
            db_path=str(isolated_db), feasibility_checker=checker,
        )
        with pytest.raises(InfeasibleComparisonError):
            service.compare_detail(doc_ids=["doc_03", "doc_04"], question="研究方法")
