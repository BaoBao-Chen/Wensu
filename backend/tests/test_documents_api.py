"""测试：文档域 HTTP 接口（P0）

- ``GET /api/documents`` 空库 200 + 空数组（不允许 500）；
- ``GET /api/stats/overview`` 统计字段；
- 入库后列表 / 详情 / 章节 / 原文文件接口；
- 原文文件不存在 → 404；上传后 → 200 + inline Content-Disposition。

向量库用临时 Chroma 路径 + fake embedder，LLM mock，不依赖外网。
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(temp_chroma_path, fake_embedder, monkeypatch, tmp_path):
    monkeypatch.setenv("VECTOR_DB_PATH", temp_chroma_path)
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    # 业务库隔离到用例临时目录，避免与同会话其他用例的历史/注册表串扰
    monkeypatch.setenv("APP_DB_PATH", str(tmp_path / "api_test.db"))

    from app import db
    from app.config import get_settings
    from app.services.engine_provider import get_rag_engine

    get_settings.cache_clear()
    db.init_db()
    get_rag_engine.cache_clear()

    from app.core.chunker import RecursiveTextChunker
    from app.core.document_loader import DocumentLoader
    from app.core.prompt_manager import PromptManager
    from app.core.rag_engine import RAGEngine
    from app.core.retriever import Retriever
    from app.core.vector_store import ChromaVectorStore

    mock_llm = MagicMock()
    mock_llm.chat.return_value = "mock 答案 [来源 1]"
    mock_llm.chat_stream.return_value = iter(["mock", "答案"])

    store = ChromaVectorStore(persist_path=temp_chroma_path)
    retriever = Retriever(
        vector_store=store, embedder=fake_embedder, similarity_threshold=0.0
    )
    test_engine = RAGEngine(
        loader=DocumentLoader(),
        chunker=RecursiveTextChunker(chunk_size=200, chunk_overlap=20),
        embedder=fake_embedder,
        vector_store=store,
        retriever=retriever,
        llm_client=mock_llm,
        prompt_manager=PromptManager(),
    )

    from app import main as app_main

    app_main.app.dependency_overrides = {}
    app_main.app.dependency_overrides[get_rag_engine] = lambda: test_engine
    with TestClient(app_main.app) as c:
        yield c
    app_main.app.dependency_overrides = {}


class TestStatsOverview:
    def test_overview_empty_db(self, client):
        r = client.get("/api/stats/overview")
        assert r.status_code == 200
        data = r.json()
        assert data["documents"] == 0
        assert data["chapters"] == 0
        assert data["chunks"] == 0
        assert data["unsupported_claims"] == 0
        assert data["citation_coverage"] is None
        assert data["recent_documents"] == []

    def test_documents_list_empty(self, client):
        r = client.get("/api/documents")
        assert r.status_code == 200
        data = r.json()
        assert data["items"] == []
        assert data["total"] == 0
        assert data["page"] == 1
        assert data["page_size"] == 20


class TestDocumentsLifecycle:
    def _ingest(self, client, source="hr_policy.md"):
        r = client.post(
            "/api/documents/ingest-text",
            json={
                "text": "员工年假满一年享有 5 天带薪年假；满十年享有 15 天。"
                "请假需在 OA 系统提交申请，由直属上级审批。",
                "source": source,
                "collection": "doc_api_kb",
            },
        )
        assert r.status_code == 200
        assert r.json()["success"] is True
        return r.json()

    def test_list_detail_chapters_file(self, client):
        self._ingest(client)

        # 列表
        r = client.get("/api/documents")
        assert r.status_code == 200
        listing = r.json()
        assert listing["total"] == 1
        item = listing["items"][0]
        doc_id = item["doc_id"]
        assert item["filename"] == "hr_policy.md"
        assert item["file_type"] == "md"
        assert item["chunks"] >= 1
        assert item["status"] == "indexed"

        # 详情
        r = client.get(f"/api/documents/{doc_id}")
        assert r.status_code == 200
        detail = r.json()
        assert detail["doc_id"] == doc_id
        assert "chapter_count" in detail
        assert "chunk_strategy" in detail
        assert "parser" in detail

        # 章节结构（纯文本入库无章节锚点 → 空数组，但 200）
        r = client.get(f"/api/documents/{doc_id}/chapters")
        assert r.status_code == 200
        body = r.json()
        assert body["doc_id"] == doc_id
        assert body["items"] == []

        # 原文文件：纯文本入库未落原件 → 404
        r = client.get(f"/api/documents/{doc_id}/file")
        assert r.status_code == 404

    @staticmethod
    def _count_tree(nodes) -> int:
        """章节接口返回树形结构（items[].children[]），按节点总数统计。"""
        if not nodes:
            return 0
        return sum(1 + TestDocumentsLifecycle._count_tree(n.get("children") or []) for n in nodes)

    def test_list_chapters_match_chapters_endpoint(self, client, tmp_path):
        """回归：/api/documents 的 chapters 与 /{id}/chapters 树节点总数严格相等。"""
        md = tmp_path / "thesis.md"
        md.write_text(
            "# 第1章 绪论\n\n研究背景正文，介绍本文的研究缘起与范围。\n\n"
            "## 1.1 研究背景\n\n背景段落内容，说明选题的现实依据。\n\n"
            "## 1.2 研究意义\n\n意义段落内容，说明理论与实践价值。\n\n"
            "# 第2章 相关技术\n\n技术综述正文。\n\n"
            "## 2.1 技术路线\n\n路线段落内容。\n",
            encoding="utf-8",
        )
        with md.open("rb") as fp:
            r = client.post(
                "/api/documents/upload",
                files={"files": ("thesis.md", fp, "text/markdown")},
                data={"collection": "doc_api_kb"},
            )
        assert r.status_code == 200
        assert r.json()[0]["success"] is True

        listing = client.get("/api/documents").json()
        assert listing["total"] == 1
        item = listing["items"][0]
        doc_id = item["doc_id"]

        chapters = client.get(f"/api/documents/{doc_id}/chapters").json()
        tree_count = self._count_tree(chapters["items"])
        # 列表 chapters 与 /chapters 返回的树节点总数严格相等
        assert item["chapters"] == tree_count

        detail = client.get(f"/api/documents/{doc_id}").json()
        assert detail["chapter_count"] == tree_count
        assert detail["chapters"] == tree_count

    def test_file_not_found_404(self, client):
        r = client.get("/api/documents/doc_not_exist/file")
        assert r.status_code == 404

    def test_upload_then_file_download(self, client, tmp_path):
        f = tmp_path / "政策说明.txt"
        f.write_text("上传文件原文内容：年假与请假流程。", encoding="utf-8")
        with f.open("rb") as fp:
            r = client.post(
                "/api/documents/upload",
                files={"files": ("政策说明.txt", fp, "text/plain")},
                data={"collection": "doc_api_kb"},
            )
        assert r.status_code == 200
        results = r.json()
        assert len(results) == 1
        assert results[0]["success"] is True

        listing = client.get("/api/documents").json()
        doc_id = listing["items"][0]["doc_id"]

        r = client.get(f"/api/documents/{doc_id}/file")
        assert r.status_code == 200
        assert r.headers["content-disposition"].startswith("inline;")
        assert "filename*=UTF-8''" in r.headers["content-disposition"]
        assert "上传文件原文内容" in r.text

    def test_overview_after_ingest(self, client):
        self._ingest(client)
        r = client.get("/api/stats/overview")
        assert r.status_code == 200
        data = r.json()
        assert data["documents"] == 1
        assert data["chunks"] >= 1
        assert len(data["recent_documents"]) == 1
