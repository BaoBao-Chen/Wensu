"""AC-19 安全基线：上传接口的路径穿越与文件类型防护

覆盖两类攻击面：
1. filename 里带 ``..`` / 绝对路径 / 盘符 —— 不得写出上传目录
2. 扩展名不在白名单 —— 直接拒绝，不落盘
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.api.routes_documents import safe_upload_name


@pytest.fixture
def client(temp_chroma_path, fake_embedder, monkeypatch, tmp_path):
    """带 mock engine 的测试客户端（与 test_api.py 同一套构造方式）"""
    monkeypatch.setenv("VECTOR_DB_PATH", temp_chroma_path)
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("LLM_API_KEY", "sk-test")

    from app.config import get_settings
    from app.services.engine_provider import get_rag_engine

    get_settings.cache_clear()
    get_rag_engine.cache_clear()

    from app.core.chunker import RecursiveTextChunker
    from app.core.document_loader import DocumentLoader
    from app.core.prompt_manager import PromptManager
    from app.core.rag_engine import RAGEngine
    from app.core.retriever import Retriever
    from app.core.vector_store import ChromaVectorStore

    mock_llm = MagicMock()
    mock_llm.chat.return_value = "mock 答案 [来源 1]"
    mock_llm.chat_stream.return_value = iter(["mock"])

    store = ChromaVectorStore(persist_path=temp_chroma_path)
    engine = RAGEngine(
        loader=DocumentLoader(),
        chunker=RecursiveTextChunker(chunk_size=200, chunk_overlap=20),
        embedder=fake_embedder,
        vector_store=store,
        retriever=Retriever(
            vector_store=store, embedder=fake_embedder, similarity_threshold=0.0
        ),
        llm_client=mock_llm,
        prompt_manager=PromptManager(),
    )

    from app import main as app_main
    from app.services.engine_provider import get_rag_engine as dep_func

    app_main.app.dependency_overrides = {dep_func: lambda: engine}
    with TestClient(app_main.app) as c:
        yield c
    app_main.app.dependency_overrides = {}


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("report.pdf", "report.pdf"),
        ("../../evil.md", "evil.md"),
        (r"..\..\evil.txt", "evil.txt"),
        ("/etc/passwd.txt", "passwd.txt"),
        (r"C:\Windows\system32\x.docx", "x.docx"),
        ("..\\....\\a.html", "a.html"),
    ],
)
def test_safe_upload_name_strips_traversal(raw, expected):
    assert safe_upload_name(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", None, "....", "..\\.."])
def test_safe_upload_name_rejects_empty(raw):
    with pytest.raises(HTTPException) as exc:
        safe_upload_name(raw)
    assert exc.value.status_code == 400


@pytest.mark.parametrize("raw", ["run.exe", "shell.sh", "noext", "a.tar.gz.bat"])
def test_safe_upload_name_rejects_bad_suffix(raw):
    with pytest.raises(HTTPException) as exc:
        safe_upload_name(raw)
    assert exc.value.status_code == 400


def test_upload_traversal_is_contained(client, tmp_path):
    """端到端：带 ../ 的文件名必须被收敛到 upload_dir 内"""
    payload = "路径穿越测试".encode("utf-8")
    r = client.post(
        "/api/documents/upload",
        files={"files": ("../../escape.txt", payload, "text/plain")},
        data={"collection": "upload_kb"},
    )
    assert r.status_code == 200
    results = r.json()
    assert len(results) == 1
    # 保存名已被收敛为 escape.txt，且没有写到 upload_dir 之外
    assert results[0]["filename"].endswith("escape.txt")
    escaped = Path(tmp_path).parent / "escape.txt"
    assert not escaped.exists()


def test_upload_rejects_unsupported_suffix(client, tmp_path):
    r = client.post(
        "/api/documents/upload",
        files={"files": ("payload.exe", b"MZ\x00\x00", "application/octet-stream")},
        data={"collection": "upload_kb"},
    )
    assert r.status_code == 200
    results = r.json()
    assert results[0]["success"] is False
    assert "不支持的文件类型" in results[0]["error"]