"""测试：半自动 OCR 触发（探测标状态 / 幂等 / 可重试 / 离线缓存兜底 / SSE 帧序）。

全部打桩：假 OCR 客户端 + 临时 Chroma + 临时 SQLite，不真调云端 OCR，
不触碰 31 篇正式语料与现有 5 篇离线缓存。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, List, Optional
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient


PAGE_MD = (
    "# 第1章 绪论\n\n"
    "本文研究背景与意义部分，包含足够的正文内容用于完成切片。\n\n"
    "## 1.1 研究背景\n\n"
    "研究背景段落，介绍选题缘起、研究范围与现存问题。\n"
)


def _jsonl_record(text: str) -> bytes:
    return json.dumps(
        {"result": {"layoutParsingResults": [{"markdown": {"text": text}}]}},
        ensure_ascii=False,
    ).encode("utf-8")


class FakeOcrClient:
    """打桩云端客户端：记录调用次数；不发起任何真实网络请求。"""

    instances: List["FakeOcrClient"] = []

    def __init__(self, config: Optional[dict] = None, **_kw: Any):
        self.config = config
        self.submit_calls = 0
        self.poll_calls = 0
        FakeOcrClient.instances.append(self)

    def submit(self, pdf_path: Path) -> str:
        self.submit_calls += 1
        return "cloud_job_1"

    def poll(self, cloud_job_id: str) -> dict:
        self.poll_calls += 1
        return {"resultUrl": {"jsonUrl": "local://result.jsonl"}}

    def download_result(self, json_url: str) -> bytes:
        return _jsonl_record(PAGE_MD)


class FailingOcrClient(FakeOcrClient):
    def submit(self, pdf_path: Path) -> str:
        from app.services.ocr_jobs import OcrNetworkError

        raise OcrNetworkError("云端 OCR 连接失败（ConnectionError），请检查网络后重试")


@pytest.fixture
def client(temp_chroma_path, fake_embedder, monkeypatch, tmp_path):
    monkeypatch.setenv("VECTOR_DB_PATH", temp_chroma_path)
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("APP_DB_PATH", str(tmp_path / "ocr_test.db"))
    monkeypatch.setenv("OCR_DIR", str(tmp_path / "ocr"))
    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    # 测试环境不读取真实 .env 的云端密钥
    monkeypatch.delenv("PADDLEOCR_TOKEN", raising=False)

    from app import db
    from app.config import get_settings
    from app.services import ocr_jobs, registry_service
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
    retriever = Retriever(vector_store=store, embedder=fake_embedder, similarity_threshold=0.0)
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

    # 云端探测在测试里一律视为可用；不可用场景用单独用例 monkeypatch 覆盖
    from app.api import routes_ocr

    routes_ocr._probe_cloud_cached = lambda: {
        "configured": True,
        "available": True,
        "retryable": False,
        "reason": "云端 OCR 可用",
    }

    FakeOcrClient.instances.clear()
    ocr_jobs._jobs.clear()

    with TestClient(app_main.app) as c:
        c.test_engine = test_engine  # type: ignore[attr-defined]
        c.registry = registry_service  # type: ignore[attr-defined]
        c.ocr_jobs = ocr_jobs  # type: ignore[attr-defined]
        yield c
    # 收尾等待后台 OCR 线程退出，避免写库线程残留到下一个用例造成 database is locked
    ocr_jobs.join_threads(2.0)
    app_main.app.dependency_overrides = {}


def _wait_job(client: TestClient, job_id: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    last: Optional[dict] = None
    while time.monotonic() < deadline:
        r = client.get(f"/api/ocr/jobs/{job_id}")
        assert r.status_code == 200
        last = r.json()
        if last["status"] in {"indexed", "ocr_failed"}:
            return last
        time.sleep(0.05)
    raise AssertionError(f"任务 {job_id} 未在 {timeout}s 内到达终态: {last}")


def _parse_sse(resp) -> List[dict]:
    frames: List[dict] = []
    buffer = ""
    for chunk in resp.iter_text():
        buffer += chunk.replace("\r\n", "\n")
        while "\n\n" in buffer:
            raw, buffer = buffer.split("\n\n", 1)
            event, data = None, None
            for line in raw.split("\n"):
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    raw_data = line[5:].strip()
                    try:
                        data = json.loads(raw_data)
                    except (ValueError, TypeError):
                        data = raw_data
            if event:
                frames.append({"event": event, "data": data})
    return frames


def _seed_doc(client: TestClient, doc_id: str, filename: str, status: str = "needs_ocr") -> None:
    upload_dir = Path(client.test_engine.settings.upload_path)  # type: ignore[attr-defined]
    upload_dir.mkdir(parents=True, exist_ok=True)
    (upload_dir / filename).write_bytes(b"%PDF-1.4 fake source")
    client.registry.upsert_document(  # type: ignore[attr-defined]
        doc_id=doc_id,
        filename=filename,
        doc_name=filename,
        size_bytes=18,
        chapters=0,
        chunks=0,
        status=status,
        stage="ocr",
        progress=0,
        collection="ocr_kb",
    )


def _write_cache(tmp_path: Path, doc_id: str, text: str = PAGE_MD) -> None:
    ocr_dir = tmp_path / "ocr" / doc_id
    ocr_dir.mkdir(parents=True, exist_ok=True)
    (ocr_dir / "page_0001.md").write_text(text, encoding="utf-8")


# --------------------------------------------------------------------------- #
# 探测：无文本层 PDF 标 needs_ocr，主链路不调云端
# --------------------------------------------------------------------------- #

class TestProbeMarksNeedsOcr:
    def test_blank_pdf_marked_needs_ocr(self, client, tmp_path, monkeypatch):
        from reportlab.pdfgen import canvas

        pdf = tmp_path / "blank_scan.pdf"
        c = canvas.Canvas(str(pdf))
        c.rect(50, 50, 400, 700)  # 只画矩形，不写任何文字
        c.showPage()
        c.save()

        with pdf.open("rb") as fp:
            r = client.post(
                "/api/documents/upload-async",
                files={"files": ("blank_scan.pdf", fp, "application/pdf")},
                data={"collection": "ocr_kb"},
            )
        assert r.status_code == 202
        body = r.json()
        job_id = body["job_id"]
        doc_id = body["doc_id"]

        deadline = time.monotonic() + 5.0
        last = None
        while time.monotonic() < deadline:
            r = client.get(f"/api/documents/jobs/{job_id}")
            last = r.json()
            if last["status"] in {"indexed", "failed", "needs_ocr"}:
                break
            time.sleep(0.05)
        assert last["status"] == "needs_ocr"

        detail = client.get(f"/api/documents/{doc_id}").json()
        assert detail["status"] == "needs_ocr"
        # 没有向量片段
        assert client.test_engine.vector_store.count_by_doc_id("ocr_kb", doc_id) == 0


# --------------------------------------------------------------------------- #
# 幂等：重复触发只起一个任务
# --------------------------------------------------------------------------- #

class TestTriggerIdempotent:
    def test_second_trigger_reuses_existing_job(self, client, tmp_path, monkeypatch):
        _write_cache(tmp_path, "doc_idem0001")
        _seed_doc(client, "doc_idem0001", "idem.pdf")

        r1 = client.post("/api/documents/doc_idem0001/ocr")
        assert r1.status_code == 200
        body1 = r1.json()
        assert body1["reused"] is False
        job_id_1 = body1["job_id"]

        # 第二次触发：任务仍在排队/运行 → 复用句柄，不起第二个
        r2 = client.post("/api/documents/doc_idem0001/ocr")
        assert r2.status_code == 200
        body2 = r2.json()
        assert body2["reused"] is True
        assert body2["job_id"] == job_id_1

        job = _wait_job(client, job_id_1)
        assert job["status"] == "indexed"

        # 账本里该文档只有一条任务
        ledger = client.ocr_jobs.latest_for_doc("doc_idem0001")  # type: ignore[attr-defined]
        assert ledger["job_id"] == job_id_1

    def test_trigger_indexed_doc_rejected(self, client, tmp_path):
        _seed_doc(client, "docidx00001", "already.pdf", status="indexed")
        r = client.post("/api/documents/docidx00001/ocr")
        assert r.status_code == 409


# --------------------------------------------------------------------------- #
# 离线缓存兜底：命中缓存不调云端，直接问答可用
# --------------------------------------------------------------------------- #

class TestOfflineCacheFallback:
    def test_cache_hit_does_not_call_cloud(self, client, tmp_path, monkeypatch):
        monkeypatch.setattr(client.ocr_jobs, "PaddleOcrClient", FakeOcrClient)  # type: ignore[attr-defined]
        _write_cache(tmp_path, "doccache001")
        _seed_doc(client, "doccache001", "cached.pdf")

        r = client.post("/api/documents/doccache001/ocr")
        assert r.status_code == 200
        body = r.json()
        assert body["has_cache"] is True
        job = _wait_job(client, body["job_id"])
        assert job["status"] == "indexed"

        # 云端客户端从未实例化
        assert FakeOcrClient.instances == []
        # 片段已入库
        assert client.test_engine.vector_store.count_by_doc_id("ocr_kb", "doccache001") >= 1

        status_map = client.get("/api/documents/ocr-status").json()
        assert status_map["items"]["doccache001"]["has_cache"] is True
        assert status_map["items"]["doccache001"]["status"] == "indexed"


# --------------------------------------------------------------------------- #
# 失败可重试：网络错误可重试；失败后再次触发起新任务
# --------------------------------------------------------------------------- #

class TestFailureRetry:
    def test_network_failure_marks_ocr_failed_and_retryable(self, client, tmp_path, monkeypatch):
        monkeypatch.setattr(client.ocr_jobs, "PaddleOcrClient", FailingOcrClient)  # type: ignore[attr-defined]
        _seed_doc(client, "docfail0001", "fail.pdf")

        r = client.post("/api/documents/docfail0001/ocr")
        assert r.status_code == 200
        body = r.json()
        job = _wait_job(client, body["job_id"])
        assert job["status"] == "ocr_failed"
        assert job["retryable"] is True
        assert "连接失败" in job["error"]

        detail = client.get("/api/documents/docfail0001").json()
        assert detail["status"] == "ocr_failed"
        assert detail["error"]

    def test_retry_after_failure_starts_new_job(self, client, tmp_path, monkeypatch):
        monkeypatch.setattr(client.ocr_jobs, "PaddleOcrClient", FailingOcrClient)  # type: ignore[attr-defined]
        _seed_doc(client, "docretry001", "retry.pdf")

        r1 = client.post("/api/documents/docretry001/ocr")
        job1 = _wait_job(client, r1.json()["job_id"])
        assert job1["status"] == "ocr_failed"

        # 失败后允许再次触发：起新任务，不复用旧失败任务
        r2 = client.post("/api/documents/docretry001/ocr")
        assert r2.status_code == 200
        body2 = r2.json()
        assert body2["reused"] is False
        assert body2["job_id"] != job1["job_id"]

        # 换成打桩成功客户端，新任务跑完
        monkeypatch.setattr(client.ocr_jobs, "PaddleOcrClient", FakeOcrClient)  # type: ignore[attr-defined]
        job2 = _wait_job(client, body2["job_id"])
        assert job2["status"] == "indexed"


# --------------------------------------------------------------------------- #
# 云端不可用：503 + 中文原因
# --------------------------------------------------------------------------- #

class TestCloudUnavailable:
    def test_trigger_without_cache_returns_503(self, client, tmp_path, monkeypatch):
        from app.api import routes_ocr

        routes_ocr._probe_cloud_cached = lambda: {
            "configured": False,
            "available": False,
            "retryable": False,
            "reason": "未配置云端 OCR 密钥",
        }
        _seed_doc(client, "docnocloud1", "nocloud.pdf")

        r = client.post("/api/documents/docnocloud1/ocr")
        assert r.status_code == 503
        assert "云端 OCR" in r.json()["detail"]

    def test_cloud_status_endpoint(self, client, monkeypatch):
        from app.api import routes_ocr

        routes_ocr._probe_cloud_cached = lambda: {
            "configured": True,
            "available": False,
            "retryable": True,
            "reason": "云端 OCR 连接失败（Timeout），请检查网络后重试",
            "provider": "PaddleOCR-VL-1.8",
        }
        r = client.get("/api/ocr/status")
        assert r.status_code == 200
        data = r.json()
        assert data["available"] is False
        assert data["retryable"] is True
        assert "连接失败" in data["reason"]


# --------------------------------------------------------------------------- #
# SSE 帧序：stage → progress → done/error；重启后账本回放
# --------------------------------------------------------------------------- #

class TestSseFrames:
    def test_frame_order_and_done_payload(self, client, tmp_path, monkeypatch):
        _write_cache(tmp_path, "docsse00001")
        _seed_doc(client, "docsse00001", "sse.pdf")
        r = client.post("/api/documents/docsse00001/ocr")
        body = r.json()
        job = _wait_job(client, body["job_id"])

        with client.stream("GET", f"/api/ocr/jobs/{body['job_id']}/stream") as stream:
            frames = _parse_sse(stream)

        events = [fr["event"] for fr in frames]
        assert "done" in events
        assert events[-1] == "done"
        # stage / progress 先于终态
        first_done = events.index("done")
        assert "stage" in events[:first_done]
        done_frame = next(fr for fr in frames if fr["event"] == "done")
        assert done_frame["data"]["doc_id"] == "docsse00001"
        assert done_frame["data"]["chunks"] >= 1
        assert "chapters" in done_frame["data"]
        assert "source_hash" in done_frame["data"]

    def test_ledger_replay_after_restart(self, client, tmp_path, monkeypatch):
        _write_cache(tmp_path, "docrestart1")
        _seed_doc(client, "docrestart1", "restart.pdf")
        r = client.post("/api/documents/docrestart1/ocr")
        body = r.json()
        job = _wait_job(client, body["job_id"])
        assert job["status"] == "indexed"

        # 模拟进程重启：清空内存镜像，账本（SQLite）仍在
        client.ocr_jobs._jobs.clear()  # type: ignore[attr-defined]

        snap = client.get(f"/api/ocr/jobs/{body['job_id']}").json()
        assert snap["status"] == "indexed"
        assert snap["result"]["doc_id"] == "docrestart1"

        with client.stream("GET", f"/api/ocr/jobs/{body['job_id']}/stream") as stream:
            frames = _parse_sse(stream)
        events = [fr["event"] for fr in frames]
        assert events[-1] == "done"
        assert any(fr["event"] == "stage" for fr in frames)

    def test_job_not_found_404(self, client):
        r = client.get("/api/ocr/jobs/ocrjob_doesnotexist")
        assert r.status_code == 404
        with client.stream("GET", "/api/ocr/jobs/ocrjob_doesnotexist/stream") as stream:
            assert stream.status_code == 404
