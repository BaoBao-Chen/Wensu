"""本次计划缺陷修复回归测试（M-007/018/019/020/031/032/033/034/036/037）。

全部用 ``tmp_path`` 隔离：业务库 / 上传目录 / 语料目录 / Chroma 均落到临时目录，
mock LLM 与嵌入网络请求，不触碰真实 ``data`` 目录与 8000/5173 端口。
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import List, Optional
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(temp_chroma_path, fake_embedder, monkeypatch, tmp_path):
    monkeypatch.setenv("VECTOR_DB_PATH", temp_chroma_path)
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("CORPUS_DIR", str(tmp_path / "corpus"))
    monkeypatch.setenv("APP_DB_PATH", str(tmp_path / "plan_docs.db"))
    monkeypatch.setenv("OCR_DIR", str(tmp_path / "ocr"))
    monkeypatch.setenv("LLM_API_KEY", "sk-test")

    from app import db
    from app.config import get_settings
    from app.services.engine_provider import get_rag_engine

    get_settings.cache_clear()
    db.init_db()
    get_rag_engine.cache_clear()
    # 隔离断言：业务库必须落在 tmp_path，不得指向真实 data 目录
    assert str(db.get_db_path()).startswith(str(tmp_path))
    # 关掉后台预热线程，避免生命周期竞态与连真实库
    from app.services import comparability_orchestrator

    monkeypatch.setattr(comparability_orchestrator, "warm_up", lambda: None)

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
        c.test_engine = test_engine  # type: ignore[attr-defined]
        yield c
    app_main.app.dependency_overrides = {}
    get_settings.cache_clear()
    get_rag_engine.cache_clear()


def _wait_job(client: TestClient, job_id: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    last: Optional[dict] = None
    while time.monotonic() < deadline:
        r = client.get(f"/api/documents/jobs/{job_id}")
        assert r.status_code in (200, 204)
        last = r.json()
        if last["status"] in {"indexed", "failed", "needs_ocr", "cancelled"}:
            return last
        time.sleep(0.05)
    raise AssertionError(f"任务 {job_id} 未在 {timeout}s 内到达终态: {last}")


# --------------------------------------------------------------------------- #
# M-033：文件名清洗（单元 + HTTP）
# --------------------------------------------------------------------------- #


class TestSafeUploadName:
    def test_strips_traversal(self):
        from app.api.routes_documents import safe_upload_name

        assert safe_upload_name("../../evil.md") == "evil.md"
        assert safe_upload_name(r"..\..\evil.txt") == "evil.txt"
        assert safe_upload_name("/etc/passwd.txt") == "passwd.txt"
        assert safe_upload_name(r"C:\Windows\system32\x.docx") == "x.docx"

    def test_replaces_reserved_chars(self):
        from app.api.routes_documents import safe_upload_name

        assert safe_upload_name('a"<>b.md') == "a___b.md"
        cleaned = safe_upload_name("<script>alert(1)</script>.md")
        assert "<" not in cleaned and ">" not in cleaned and "/" not in cleaned
        assert cleaned.endswith(".md")
        cleaned2 = safe_upload_name("a%20b&c=d#e?.md")
        assert "?" not in cleaned2
        assert cleaned2.endswith(".md")

    def test_reserved_device_names_prefixed(self):
        from app.api.routes_documents import safe_upload_name

        assert safe_upload_name("NUL.pdf") == "_NUL.pdf"
        assert safe_upload_name("COM1.txt") == "_COM1.txt"
        assert safe_upload_name("PRN.md") == "_PRN.md"

    def test_long_name_truncated_with_extension(self):
        from app.api.routes_documents import safe_upload_name

        long_stem = "中" * 200
        cleaned = safe_upload_name(f"{long_stem}.md")
        assert len(cleaned) <= 120
        assert cleaned.endswith(".md")


# --------------------------------------------------------------------------- #
# M-037：上传契约（doc_id 回传 / 不暴露绝对路径 / 孤儿文件清理 / 流式大小校验）
# --------------------------------------------------------------------------- #


class TestUploadContract:
    def test_success_response_has_doc_id_and_relative_source(self, client, tmp_path):
        f = tmp_path / "契约样例.txt"
        f.write_text("上传契约样例正文，包含若干句子用于验证字段与落盘。", encoding="utf-8")
        with f.open("rb") as fp:
            r = client.post(
                "/api/documents/upload",
                files={"files": ("契约样例.txt", fp, "text/plain")},
                data={"collection": "plan_docs"},
            )
        assert r.status_code == 200
        item = r.json()[0]
        assert item["success"] is True
        assert item["doc_id"]
        assert item["source"] == "契约样例.txt"
        assert ":\\" not in item["source"]
        assert "/project/" not in item["source"]

    def test_failed_upload_returns_doc_id_and_cleans_orphan(self, client, tmp_path):
        # 伪装 PDF：正文不是合法 PDF，解析失败落 failed
        r = client.post(
            "/api/documents/upload",
            files={"files": ("坏结构.pdf", b"%PDF-1.4 not-a-real-pdf", "application/pdf")},
            data={"collection": "plan_docs"},
        )
        assert r.status_code == 200
        item = r.json()[0]
        assert item["success"] is False
        assert item["doc_id"]
        assert item["source"] == "坏结构.pdf"
        assert ":\\" not in item["source"]
        # 孤儿文件已清理，不再残留在上传目录
        from app.config import get_settings

        upload_dir = get_settings().upload_path
        assert not (upload_dir / "坏结构.pdf").exists()

    def test_async_upload_returns_doc_id(self, client, tmp_path):
        f = tmp_path / "异步契约.txt"
        f.write_text("异步上传契约样例正文，包含若干句子用于验证任务句柄。", encoding="utf-8")
        with f.open("rb") as fp:
            r = client.post(
                "/api/documents/upload-async",
                files={"files": ("异步契约.txt", fp, "text/plain")},
                data={"collection": "plan_docs"},
            )
        assert r.status_code == 202
        body = r.json()
        assert body["doc_id"]
        task = body["tasks"][0]
        assert task["doc_id"]
        job = _wait_job(client, body["job_id"])
        assert job["status"] == "indexed"

    def test_job_snapshot_exposes_filename_only(self, client, tmp_path):
        f = tmp_path / "快照路径样例.txt"
        f.write_text("任务快照路径收敛样例正文，包含若干句子用于验证。", encoding="utf-8")
        with f.open("rb") as fp:
            r = client.post(
                "/api/documents/upload-async",
                files={"files": ("快照路径样例.txt", fp, "text/plain")},
                data={"collection": "plan_docs"},
            )
        body = r.json()
        _wait_job(client, body["job_id"])

        r2 = client.get(f"/api/documents/jobs/{body['job_id']}")
        assert r2.status_code == 200
        # 序列化后的响应不得含盘符绝对路径
        assert ":\\" not in r2.text
        assert "/project/" not in r2.text
        snap = r2.json()
        assert snap["source"] == "快照路径样例.txt"
        assert snap["filename"] == "快照路径样例.txt"


    def test_http_special_filename_no_errno(self, client, tmp_path):
        payload = "特殊文件名测试正文，包含足够内容用于入库。".encode("utf-8")
        r = client.post(
            "/api/documents/upload",
            files={"files": ('<script>alert(1)</script>.md', payload, "text/markdown")},
            data={"collection": "plan_docs"},
        )
        assert r.status_code == 200
        item = r.json()[0]
        assert item["success"] is True
        assert "Errno" not in (item["error"] or "")
        assert "WinError" not in (item["error"] or "")


# --------------------------------------------------------------------------- #
# M-007：原文回传安全（主动内容强制下载 + nosniff；PDF/文本保持 inline）
# --------------------------------------------------------------------------- #


class TestFileEndpointSecurity:
    def _ingest_registered(self, client: TestClient, source: str, text: str) -> str:
        r = client.post(
            "/api/documents/ingest-text",
            json={"text": text, "source": source, "collection": "plan_docs"},
        )
        assert r.status_code == 200
        return client.get("/api/documents").json()["items"][0]["doc_id"]

    def test_active_html_forced_attachment_and_nosniff(self, client, tmp_path):
        doc_id = self._ingest_registered(
            client, "xss_doc.html", "含脚本的 HTML 原件内容，用于验证回传隔离。"
        )
        from app.config import get_settings

        target = get_settings().upload_path / "xss_doc.html"
        target.write_text(
            "<html><script>document.title='XSS'</script><body>hi</body></html>",
            encoding="utf-8",
        )
        r = client.get(f"/api/documents/{doc_id}/file")
        assert r.status_code == 200
        assert r.headers["content-disposition"].startswith("attachment;")
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["content-type"].startswith("text/plain")
        assert not r.headers["content-type"].startswith("text/html")

    def test_svg_forced_attachment(self, client, tmp_path):
        doc_id = self._ingest_registered(
            client, "logo.svg", "SVG 原件内容，用于验证不被当作页面执行。"
        )
        from app.config import get_settings

        target = get_settings().upload_path / "logo.svg"
        target.write_text("<svg xmlns='http://www.w3.org/2000/svg'></svg>", encoding="utf-8")
        r = client.get(f"/api/documents/{doc_id}/file")
        assert r.status_code == 200
        assert r.headers["content-disposition"].startswith("attachment;")
        assert r.headers["x-content-type-options"] == "nosniff"

    def test_pdf_and_text_stay_inline_with_nosniff(self, client, tmp_path):
        doc_id = self._ingest_registered(
            client, "样例.txt", "纯文本原件内容，用于验证安全类型保持内联。"
        )
        from app.config import get_settings

        target = get_settings().upload_path / "样例.txt"
        target.write_text("纯文本原件内容", encoding="utf-8")
        r = client.get(f"/api/documents/{doc_id}/file")
        assert r.status_code == 200
        assert r.headers["content-disposition"].startswith("inline;")
        assert r.headers["x-content-type-options"] == "nosniff"

    def test_pdf_range_206_preserved(self, client, tmp_path):
        doc_id = self._ingest_registered(
            client, "样例.pdf", "PDF 原件占位内容，用于验证分片预览不被破坏。"
        )
        from app.config import get_settings

        target = get_settings().upload_path / "样例.pdf"
        payload = b"%PDF-1.4 fake bytes for range test"
        target.write_bytes(payload)
        r = client.get(f"/api/documents/{doc_id}/file", headers={"Range": "bytes=0-7"})
        assert r.status_code == 206
        assert r.headers["content-range"] == f"bytes 0-7/{len(payload)}"
        assert r.headers["x-content-type-options"] == "nosniff"


# --------------------------------------------------------------------------- #
# M-034：列表 LIKE 通配符转义
# --------------------------------------------------------------------------- #


class TestLikeEscape:
    def test_wildcards_match_literal(self, client):
        from app.services import registry_service

        registry_service.upsert_document(
            doc_id="doc-percent", filename="报告%摘要.md", doc_name="报告%摘要.md",
            collection="plan_docs", status=registry_service.STATUS_INDEXED, chunks=1,
        )
        registry_service.upsert_document(
            doc_id="doc-underscore", filename="备注_下划线.md", doc_name="备注_下划线.md",
            collection="plan_docs", status=registry_service.STATUS_INDEXED, chunks=1,
        )
        registry_service.upsert_document(
            doc_id="doc-plain", filename="普通文档.md", doc_name="普通文档.md",
            collection="plan_docs", status=registry_service.STATUS_INDEXED, chunks=1,
        )

        # % 只命中字面含 % 的文档
        r = client.get("/api/documents", params={"query": "%"})
        assert r.json()["total"] == 1
        # _ 只命中字面含 _ 的文档
        r = client.get("/api/documents", params={"query": "_"})
        assert r.json()["total"] == 1
        # 普通中文检索不受影响
        r = client.get("/api/documents", params={"query": "普通"})
        assert r.json()["total"] == 1
        # 无匹配空态
        r = client.get("/api/documents", params={"query": "不存在的关键词xyz"})
        assert r.json()["total"] == 0


# --------------------------------------------------------------------------- #
# M-036：PATCH 标题清洗
# --------------------------------------------------------------------------- #


class TestPatchTitle:
    def _make_doc(self, client) -> str:
        r = client.post(
            "/api/documents/ingest-text",
            json={"text": "标题清洗样例正文。", "source": "标题样例.md", "collection": "plan_docs"},
        )
        assert r.status_code == 200
        return client.get("/api/documents").json()["items"][0]["doc_id"]

    def test_control_chars_collapsed(self, client):
        doc_id = self._make_doc(client)
        r = client.patch(
            f"/api/documents/{doc_id}",
            json={"title": "换行\n标题\t制表<script>alert(1)</script>  尾部"},
        )
        assert r.status_code == 200
        name = r.json()["doc_name"]
        assert "\n" not in name and "\t" not in name
        assert "<script>" in name  # 字面字符保留，不做 HTML 实体转义

    def test_empty_title_rejected(self, client):
        doc_id = self._make_doc(client)
        r = client.patch(f"/api/documents/{doc_id}", json={"title": "   \n\t  "})
        assert r.status_code == 400

    def test_overlong_title_rejected(self, client):
        doc_id = self._make_doc(client)
        r = client.patch(f"/api/documents/{doc_id}", json={"title": "长" * 81})
        assert r.status_code == 400


# --------------------------------------------------------------------------- #
# M-031：0 页 / 损坏 PDF 判 failed；扫描件（有页无文字）仍 needs_ocr（回归保护）
# --------------------------------------------------------------------------- #


class TestPdfStatusRouting:
    def test_zero_page_pdf_raises_chinese(self, tmp_path):
        from pypdf import PdfWriter
        from app.core.document_loader import DocumentLoader

        p = tmp_path / "zero.pdf"
        PdfWriter().write(str(p))  # 不添加任何页面
        with pytest.raises(ValueError) as exc:
            DocumentLoader().load(p)
        assert "0 页" in str(exc.value) or "损坏" in str(exc.value)

    def test_blank_one_page_pdf_still_needs_ocr(self, tmp_path):
        from pypdf import PdfWriter
        from app.core.document_loader import DocumentLoader

        p = tmp_path / "blank.pdf"
        writer = PdfWriter()
        writer.add_blank_page(width=612, height=792)
        writer.write(str(p))
        doc = DocumentLoader().load(p)
        assert doc.metadata["needs_ocr"] == "true"


# --------------------------------------------------------------------------- #
# M-032：异常错误文案非空 + 加密 PDF 中文提示
# --------------------------------------------------------------------------- #


class TestFriendlyError:
    def test_empty_message_mapped(self):
        from app.services.async_jobs import _friendly_error

        class IncorrectPasswordError(Exception):
            pass

        assert "加密" in _friendly_error(IncorrectPasswordError(""))
        assert "损坏" in _friendly_error(RuntimeError(""))
        assert _friendly_error(ValueError("文档内容为空")) == "文档内容为空"

    def test_async_failed_error_non_empty_chinese(self, client, tmp_path, monkeypatch):
        from app.services import async_jobs

        class EmptyPasswordError(Exception):
            pass

        def _raise(_path):
            raise EmptyPasswordError("")

        client.test_engine.loader.load = MagicMock(side_effect=_raise)  # type: ignore[attr-defined]

        f = tmp_path / "加密样例.pdf"
        f.write_bytes(b"%PDF-1.4 encrypted")
        with f.open("rb") as fp:
            r = client.post(
                "/api/documents/upload-async",
                files={"files": ("加密样例.pdf", fp, "application/pdf")},
                data={"collection": "plan_docs"},
            )
        assert r.status_code == 202
        job = _wait_job(client, r.json()["job_id"])
        assert job["status"] == "failed"
        assert job["error"]
        assert "加密" in job["error"] or "损坏" in job["error"]


# --------------------------------------------------------------------------- #
# M-018：解析超时收敛为 failed，不永久停留 parsing
# --------------------------------------------------------------------------- #


class TestParseTimeout:
    def test_hung_parse_times_out(self, client, tmp_path, monkeypatch):
        from app.services import async_jobs

        monkeypatch.setattr(async_jobs, "PARSE_TIMEOUT_SECONDS", 0.25)
        monkeypatch.setattr(async_jobs, "EMBED_TIMEOUT_SECONDS", 0.25)

        def _slow(_path):
            time.sleep(0.6)
            raise RuntimeError("unreachable")

        client.test_engine.loader.load = MagicMock(side_effect=_slow)  # type: ignore[attr-defined]

        f = tmp_path / "卡死样例.txt"
        f.write_text("卡死解析样例正文。", encoding="utf-8")
        with f.open("rb") as fp:
            r = client.post(
                "/api/documents/upload-async",
                files={"files": ("卡死样例.txt", fp, "text/plain")},
                data={"collection": "plan_docs"},
            )
        assert r.status_code == 202
        body = r.json()
        job = _wait_job(client, body["job_id"], timeout=4.0)
        assert job["status"] == "failed"
        assert job["error"]
        assert "超时" in job["error"]

        from app.services import registry_service

        row = registry_service.get_document(body["doc_id"])
        assert row is not None
        assert row["status"] == "failed"
        assert row["error"]


# --------------------------------------------------------------------------- #
# M-019：同名不同内容二次上传，旧 chunk 不残留
# --------------------------------------------------------------------------- #


class TestReuploadCleanup:
    def test_old_chunks_removed_on_reupload(self, client, tmp_path):
        coll = "plan_docs"
        name = "同名重传.md"

        def _upload(content: str) -> dict:
            f = tmp_path / name
            f.write_text(content, encoding="utf-8")
            with f.open("rb") as fp:
                r = client.post(
                    "/api/documents/upload-async",
                    files={"files": (name, fp, "text/markdown")},
                    data={"collection": coll},
                )
            body = r.json()
            return _wait_job(client, body["job_id"])

        job1 = _upload("AAA 旧版正文内容，心理学综述研究概述，用于第一次入库。")
        assert job1["status"] == "indexed"
        doc_id = job1["result"]["doc_id"]

        job2 = _upload("BBB 新版正文内容，心理学综述研究概述，用于第二次覆盖入库。")
        assert job2["status"] == "indexed"

        store = client.test_engine.vector_store  # type: ignore[attr-defined]
        assert store.count_by_doc_id(coll, doc_id) >= 1
        col = store.get_or_create_collection(coll)
        got = col.get(include=["documents"])
        docs = " ".join(got.get("documents") or [])
        assert "AAA" not in docs
        assert "BBB" in docs


# --------------------------------------------------------------------------- #
# M-020：rebuild-index 进程内互斥，并发只允许一个在跑
# --------------------------------------------------------------------------- #


class TestRebuildMutex:
    def test_concurrent_rebuild_second_gets_409(self, client, monkeypatch):
        engine = client.test_engine  # type: ignore[attr-defined]

        def _slow_ingest(*args, **kwargs):
            time.sleep(0.6)
            return MagicMock(success=True, num_chunks=1, num_sections=0, chunks=1)

        engine.ingest_file = MagicMock(side_effect=_slow_ingest)

        # 放一个待处理文件，保证重建线程在窗口内持有互斥锁
        from app.config import get_settings

        (get_settings().upload_path / "rebuild_sample.md").write_text(
            "重建索引样例正文。", encoding="utf-8"
        )

        r1 = client.post("/api/documents/rebuild-index")
        assert r1.status_code == 200
        r2 = client.post("/api/documents/rebuild-index")
        assert r2.status_code == 409
        assert "重建" in r2.json()["detail"]
        r3 = client.post("/api/documents/rebuild-index")
        assert r3.status_code == 409
