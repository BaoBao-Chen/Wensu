"""测试：原文文件接口的两条取件路径（上传目录 / 真实语料目录）。

背景（真实踩坑）：真实学位论文是批量导入的，没有复制到 `data/uploads`，
于是 `/api/documents/{id}/file` 一律 404，前端「点角标 → 打开原文第 N 页」直接断链。
修复后接口按「文件名」依次在 uploads 与 corpus 两个根目录里找，并对每个根目录做路径穿越校验。
本文件锁住这三条语义：语料目录兜底命中、两处都没有则 404、文件名带 `..` 不得越权。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(temp_chroma_path, fake_embedder, monkeypatch, tmp_path):
    uploads = tmp_path / "uploads"
    corpus = tmp_path / "corpus"
    uploads.mkdir()
    corpus.mkdir()
    monkeypatch.setenv("VECTOR_DB_PATH", temp_chroma_path)
    monkeypatch.setenv("UPLOAD_DIR", str(uploads))
    monkeypatch.setenv("CORPUS_DIR", str(corpus))
    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    monkeypatch.setenv("APP_DB_PATH", str(tmp_path / "file_api_test.db"))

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

    from unittest.mock import MagicMock

    mock_llm = MagicMock()
    mock_llm.chat.return_value = "mock 答案"
    mock_llm.chat_stream.return_value = iter(["mock"])

    store = ChromaVectorStore(persist_path=temp_chroma_path)
    retriever = Retriever(
        vector_store=store, embedder=fake_embedder, similarity_threshold=0.0
    )
    engine = RAGEngine(
        loader=DocumentLoader(),
        chunker=RecursiveTextChunker(chunk_size=120, chunk_overlap=20),
        embedder=fake_embedder,
        vector_store=store,
        retriever=retriever,
        llm_client=mock_llm,
        prompt_manager=PromptManager(),
    )

    from app import main as app_main

    app_main.app.dependency_overrides = {}
    app_main.app.dependency_overrides[get_rag_engine] = lambda: engine
    with TestClient(app_main.app) as c:
        c.corpus_dir = corpus
        c.upload_dir = uploads
        yield c
    app_main.app.dependency_overrides = {}
    get_settings.cache_clear()
    get_rag_engine.cache_clear()


def _ingest(client: TestClient) -> str:
    r = client.post(
        "/api/documents/ingest-text",
        json={
            "text": "第三章 系统设计\n3.1 硬件模块\n主控采用 TMS320VC33，定位采用 iTrax02，通信采用 TC35i。",
            "source": "基于DSP_GPS_GSM_GIS的移动定位系统.pdf",
            "collection": "file_fallback_kb",
        },
    )
    assert r.status_code == 200, r.text
    doc_id = client.get("/api/documents").json()["items"][0]["doc_id"]
    return doc_id


def test_file_falls_back_to_corpus_dir(client):
    """批量导入的语料只存在 corpus 目录时，/file 必须能取到（否则角标跳原文全断）"""
    doc_id = _ingest(client)
    target = client.corpus_dir / "基于DSP_GPS_GSM_GIS的移动定位系统.pdf"
    payload = b"%PDF-1.4 fake bytes for range test"
    target.write_bytes(payload)

    r = client.get(f"/api/documents/{doc_id}/file")
    assert r.status_code == 200
    assert r.headers["content-disposition"].startswith("inline;")

    r = client.get(f"/api/documents/{doc_id}/file", headers={"Range": "bytes=0-7"})
    assert r.status_code == 206
    assert r.headers["content-range"] == f"bytes 0-7/{len(payload)}"
    assert r.content == b"%PDF-1.4"


def test_upload_dir_takes_priority(client):
    """两处同名时优先 uploads（后上传的新版本不应被旧语料盖住）"""
    doc_id = _ingest(client)
    name = "基于DSP_GPS_GSM_GIS的移动定位系统.pdf"
    (client.corpus_dir / name).write_bytes(b"CORPUS-OLD")
    (client.upload_dir / name).write_bytes(b"UPLOAD-NEW")

    r = client.get(f"/api/documents/{doc_id}/file")
    assert r.status_code == 200
    assert r.content == b"UPLOAD-NEW"


def test_missing_in_both_roots_404(client):
    doc_id = _ingest(client)
    r = client.get(f"/api/documents/{doc_id}/file")
    assert r.status_code == 404
    assert r.json()["detail"] == "原始文件不存在"


def test_filename_traversal_blocked(client, tmp_path):
    """文件名里带 .. 时不得读到根目录之外的文件"""
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET", encoding="utf-8")

    doc_id = _ingest(client)
    from app.services import registry_service

    registry_service.upsert_document(
        doc_id=doc_id,
        filename="../secret.txt",
        doc_name="恶意文件名",
        file_type="pdf",
        collection="file_fallback_kb",
    )
    r = client.get(f"/api/documents/{doc_id}/file")
    assert r.status_code in (400, 404)
    assert "TOP-SECRET" not in r.text