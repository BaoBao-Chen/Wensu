"""测试: FastAPI 接口集成测试 (LLM mock)"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(temp_chroma_path, fake_embedder, monkeypatch, tmp_path):
    """带 mock 的 FastAPI 测试客户端"""
    # 在导入 app 前 patch 关键依赖
    monkeypatch.setenv("VECTOR_DB_PATH", temp_chroma_path)
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("LLM_API_KEY", "sk-test")

    # 清缓存,确保新配置生效
    from app.config import get_settings
    from app.services.engine_provider import get_rag_engine

    get_settings.cache_clear()
    get_rag_engine.cache_clear()

    # 构造一个用 fake_embedder + mock LLM 的 engine
    from app.core.chunker import RecursiveTextChunker
    from app.core.document_loader import DocumentLoader
    from app.core.prompt_manager import PromptManager
    from app.core.rag_engine import RAGEngine
    from app.core.retriever import Retriever
    from app.core.vector_store import ChromaVectorStore

    mock_llm = MagicMock()
    mock_llm.chat.return_value = "这是一个 mock 答案 [来源 1]"
    mock_llm.chat_stream.return_value = iter(["mock", " ", "答案"])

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

    # 注入 engine
    from app import main as app_main

    app_main.app.dependency_overrides = {}
    from app.services.engine_provider import get_rag_engine as dep_func

    app_main.app.dependency_overrides[dep_func] = lambda: test_engine

    with TestClient(app_main.app) as c:
        yield c

    app_main.app.dependency_overrides = {}


class TestHealthAPI:
    def test_health_check(self, client):
        r = client.get("/api/health")
        assert r.status_code == 200
        data = r.json()
        assert data["status"] == "ok"
        assert "version" in data
        # 新增的嵌入只读字段
        assert data["embedding_provider"] == "siliconflow"
        assert data["embedding_model"] == "test-embedding-model"
        assert data["embedding_dimension"] == 8
        assert "embedding_base_url" in data
        # 切片策略与默认知识库口径（P3 起默认 section_tree_v2，v1 保留为回退开关）
        assert data["chunk_strategy"] == "section_tree_v2"
        assert data["chunker_version"]
        assert data["default_collection"]
        assert data["chunk_size"] > 0
        # 健康检查不得泄露 API key
        assert "embedding_api_key" not in data
        assert "sk-test-embedding" not in r.text

    def test_root(self, client):
        r = client.get("/")
        assert r.status_code == 200
        assert r.json()["name"] == "SmartKB"


class TestDocumentsAPI:
    def test_ingest_text(self, client):
        r = client.post(
            "/api/documents/ingest-text",
            json={
                "text": "测试内容:员工年假 5 天",
                "source": "test_doc",
                "collection": "api_test_kb",
            },
        )
        assert r.status_code == 200
        data = r.json()
        assert data["success"] is True
        assert data["num_chunks"] >= 1

    def test_upload_file(self, client, tmp_path):
        f = tmp_path / "u.txt"
        f.write_text("API 上传测试内容", encoding="utf-8")
        with f.open("rb") as fp:
            r = client.post(
                "/api/documents/upload",
                files={"files": ("u.txt", fp, "text/plain")},
                data={"collection": "upload_kb"},
            )
        assert r.status_code == 200
        results = r.json()
        assert len(results) == 1
        assert results[0]["success"] is True

    def test_list_files(self, client):
        r = client.get("/api/documents/list")
        assert r.status_code == 200
        assert "files" in r.json()


class TestKnowledgeAPI:
    def test_list_collections_empty(self, client):
        r = client.get("/api/knowledge/collections")
        assert r.status_code == 200
        assert "collections" in r.json()

    def test_create_then_delete_collection(self, client):
        # 先创建
        client.post(
            "/api/documents/ingest-text",
            json={
                "text": "占位内容",
                "source": "x",
                "collection": "to_delete_kb",
            },
        )
        # 列出
        r = client.get("/api/knowledge/collections")
        names = [c["name"] for c in r.json()["collections"]]
        assert "to_delete_kb" in names
        # 删除
        r = client.delete("/api/knowledge/collections/to_delete_kb")
        assert r.status_code == 200


class TestChatAPI:
    def test_chat_sync(self, client):
        # 先入库
        client.post(
            "/api/documents/ingest-text",
            json={
                "text": "员工年假满一年享 5 天",
                "source": "hr_test",
                "collection": "chat_kb",
            },
        )
        r = client.post(
            "/api/chat",
            json={
                "question": "年假多少天?",
                "collection": "chat_kb",
            },
        )
        assert r.status_code == 200
        data = r.json()
        assert "answer" in data
        assert "citations" in data
        assert data["collection"] == "chat_kb"

    def test_chat_dimension_mismatch_returns_409(
        self, client, fake_embedder, monkeypatch
    ):
        client.post(
            "/api/documents/ingest-text",
            json={
                "text": "员工年假满一年享 5 天",
                "source": "hr_test",
                "collection": "dim_mismatch_kb",
            },
        )
        # 模拟查询向量变为 7 维,与已入库的 8 维 collection 冲突
        monkeypatch.setattr(fake_embedder, "embed_query", lambda text: [0.1] * 7)
        r = client.post(
            "/api/chat",
            json={"question": "年假多少天?", "collection": "dim_mismatch_kb"},
        )
        assert r.status_code == 409
        assert "维度" in r.json()["detail"]

    def test_chat_stream_param_rejects_in_sync_endpoint(self, client):
        r = client.post(
            "/api/chat",
            json={"question": "x", "stream": True, "collection": "any"},
        )
        # 同步端点拒绝 stream=True
        assert r.status_code == 400


class TestDimensionGuardOnWrite:
    """写入侧的维度治理：冲突必须以 409 返回，而不是被吞成"导入失败"""

    def test_ingest_text_dimension_mismatch_returns_409(
        self, client, temp_chroma_path, fake_embedder, monkeypatch
    ):
        from app.core.vector_store import ChromaVectorStore

        # 预置一个 4 维向量的 collection（元数据与向量都按 4 维写），再让 8 维嵌入去写
        store = ChromaVectorStore(persist_path=temp_chroma_path)
        col = store.client.get_or_create_collection(
            name="dim_write_kb",
            metadata={"hnsw:space": "cosine", "embedding_dimension": 4},
        )
        col.upsert(
            ids=["seed-1"],
            documents=["已有内容"],
            embeddings=[[0.1, 0.2, 0.3, 0.4]],
            metadatas=[{"source": "seed"}],
        )

        r = client.post(
            "/api/documents/ingest-text",
            json={
                "text": "新内容，应当因为维度不一致被拒绝",
                "source": "new_doc",
                "collection": "dim_write_kb",
            },
        )
        assert r.status_code == 409
        detail = r.json()["detail"]
        assert "维度" in detail
        assert "4" in detail and "8" in detail
