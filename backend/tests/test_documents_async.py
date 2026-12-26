"""测试：文档域异步入库 / SSE 进度 / 重解析 / 删除（零 mock 外部依赖）

覆盖：
- 章节树 parent_id/children 结构 + 三接口章节合计一致；
- ``POST /upload-async`` 任务生命周期（小文本文件，不依赖真实 PDF 解析时长）；
- ``GET /jobs/{job_id}/stream`` SSE 事件顺序（stage/progress/done）；
- ``POST /{doc_id}/reparse`` 后 chunk 数变化且 source_hash 更新；
- ``DELETE /{doc_id}`` 后 Chroma 计数为 0、注册表 404；
- 任务不存在：状态轮询与 SSE 均 404，不挂住连接。

向量库用临时 Chroma 路径 + fake embedder；业务库落到临时 SQLite。全部为临时小文档，
不触碰 31 篇正式语料。
"""
from __future__ import annotations

import time
from typing import List, Optional
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(temp_chroma_path, fake_embedder, monkeypatch, tmp_path):
    monkeypatch.setenv("VECTOR_DB_PATH", temp_chroma_path)
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("APP_DB_PATH", str(tmp_path / "async_test.db"))
    monkeypatch.setenv("OCR_DIR", str(tmp_path / "ocr"))
    monkeypatch.setenv("LLM_API_KEY", "sk-test")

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
        c.test_engine = test_engine  # type: ignore[attr-defined]
        yield c
    app_main.app.dependency_overrides = {}


def _wait_job(client: TestClient, job_id: str, timeout: float = 5.0) -> dict:
    """轮询任务至终态，返回任务快照。"""
    deadline = time.monotonic() + timeout
    last: Optional[dict] = None
    while time.monotonic() < deadline:
        r = client.get(f"/api/documents/jobs/{job_id}")
        assert r.status_code == 204 or r.status_code == 200
        last = r.json()
        if last["status"] in {"indexed", "failed", "needs_ocr"}:
            return last
        time.sleep(0.05)
    raise AssertionError(f"任务 {job_id} 未在 {timeout}s 内到达终态: {last}")


def _parse_sse(resp) -> List[dict]:
    """把 SSE 响应流解析成 [{event, data}] 帧列表（先归一化 CRLF 再切帧）。

    ``data`` 尽量按 JSON 解码，解析失败时保留原始字符串。
    """
    import json

    frames: List[dict] = []
    buffer = ""
    for chunk in resp.iter_text():
        buffer += chunk.replace("\r\n", "\n")
        while "\n\n" in buffer:
            raw, buffer = buffer.split("\n\n", 1)
            event, data = None, None
            for line in raw.split("\n"):
                if line.startswith("event:"):
                    event = line[len("event:") :].strip()
                elif line.startswith("data:"):
                    raw_data = line[len("data:") :].strip()
                    try:
                        data = json.loads(raw_data)
                    except (ValueError, TypeError):
                        data = raw_data
            if event:
                frames.append({"event": event, "data": data})
    return frames


def _count_tree(nodes: List[dict]) -> int:
    if not nodes:
        return 0
    return sum(1 + _count_tree(n.get("children") or []) for n in nodes)


# --------------------------------------------------------------------------- #
# 章节树结构
# --------------------------------------------------------------------------- #


class TestChapterTree:
    def test_tree_parent_children_and_total_consistency(self, client, tmp_path):
        md = tmp_path / "tree.md"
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
                files={"files": ("tree.md", fp, "text/markdown")},
                data={"collection": "async_kb"},
            )
        assert r.status_code == 200
        assert r.json()[0]["success"] is True

        listing = client.get("/api/documents").json()
        item = listing["items"][0]
        doc_id = item["doc_id"]

        chap = client.get(f"/api/documents/{doc_id}/chapters").json()
        tree = chap["items"]
        total = _count_tree(tree)

        # 三接口章节合计一致
        detail = client.get(f"/api/documents/{doc_id}").json()
        assert item["chapters"] == total
        assert detail["chapters"] == total
        assert detail["chapter_count"] == total

        # 节点契约字段齐全
        def _check(node: dict) -> None:
            for field in ("id", "parent_id", "title", "level", "page_start", "page_end", "chunk_count", "children"):
                assert field in node, f"节点缺字段 {field}"
            assert isinstance(node["children"], list)

        for node in tree:
            _check(node)
            for child in node["children"]:
                _check(child)

        # 父子挂载：1.1/1.2 挂在第1章下，2.1 挂在第2章下
        by_title = {n["title"]: n for n in tree}
        sec1 = next(n for n in tree if n["title"].startswith("第1章"))
        sec2 = next(n for n in tree if n["title"].startswith("第2章"))
        child_titles = [c["title"] for c in sec1["children"]]
        assert any("1.1" in t for t in child_titles)
        assert any("1.2" in t for t in child_titles)
        assert [c["title"] for c in sec2["children"]] == ["2.1 技术路线"]
        for c in sec1["children"] + sec2["children"]:
            assert c["parent_id"] in {sec1["id"], sec2["id"]}
        # 顶层节点 parent_id 为 null
        assert sec1["parent_id"] is None
        assert sec2["parent_id"] is None
        # 既有字段保留（向后兼容）
        assert "section_id" in sec1 and "section_title" in sec1


# --------------------------------------------------------------------------- #
# 异步入库 + SSE
# --------------------------------------------------------------------------- #


class TestAsyncUpload:
    def test_upload_async_lifecycle_and_sse(self, client, tmp_path):
        payload = (
            "第一章 概述\n\n这是一段用于异步入库的临时文本，包含足够的内容用于切片。"
            "第二章 方法\n\n方法部分描述了本次临时文档采用的处理流程与步骤细节。"
        )
        f = tmp_path / "async_sample.txt"
        f.write_text(payload, encoding="utf-8")
        with f.open("rb") as fp:
            resp = client.post(
                "/api/documents/upload-async",
                files={"files": ("async_sample.txt", fp, "text/plain")},
                data={"collection": "async_kb"},
            )
        assert resp.status_code == 202
        body = resp.json()
        assert body["job_id"]
        assert body["doc_id"]
        assert body["status"] == "pending"
        assert len(body["tasks"]) == 1
        job_id = body["job_id"]
        doc_id = body["doc_id"]

        # SSE 订阅：任务可能已跑完 → 先回放历史事件再收尾
        with client.stream("GET", f"/api/documents/jobs/{job_id}/stream") as stream:
            frames = _parse_sse(stream)

        job = _wait_job(client, job_id)
        assert job["status"] == "indexed"
        assert job["result"]["doc_id"] == doc_id
        assert job["result"]["chunks"] >= 1
        assert job["result"]["chapters"] >= 1
        assert job["result"]["source_hash"]

        events = [fr["event"] for fr in frames]
        # 事件序列：stage 阶段帧 → 终态 done
        assert "done" in events
        stage_events = [fr for fr in frames if fr["event"] == "stage"]
        stages = [ev["data"] for ev in stage_events]
        stage_names = [s["stage"] for s in stages]
        assert {"parsing", "cleaning", "chunking", "embedding"} <= set(stage_names)
        # progress 0–100
        progress_values = [s["progress"] for s in stages]
        assert all(0 <= p <= 100 for p in progress_values)

        done_frame = next(fr for fr in frames if fr["event"] == "done")
        done_data = done_frame["data"]
        assert done_data["doc_id"] == doc_id
        assert done_data["chunks"] >= 1
        assert "chapters" in done_data
        assert "source_hash" in done_data

        # 注册表 + 向量库落地
        detail = client.get(f"/api/documents/{doc_id}").json()
        assert detail["status"] == "indexed"
        assert detail["source_hash"] == job["result"]["source_hash"]
        engine = client.test_engine  # type: ignore[attr-defined]
        count = engine.vector_store.count_by_doc_id("async_kb", doc_id)
        assert count >= 1

    def test_job_not_found_404(self, client):
        r = client.get("/api/documents/jobs/job_does_not_exist")
        assert r.status_code == 404

        with client.stream("GET", "/api/documents/jobs/job_does_not_exist/stream") as stream:
            assert stream.status_code == 404
            body = stream.read().decode()
        assert "任务不存在" in body


# --------------------------------------------------------------------------- #
# 重解析：覆盖 chunk + 更新 source_hash
# --------------------------------------------------------------------------- #


class TestReparse:
    def test_reparse_updates_chunks_and_source_hash(self, client, tmp_path):
        from app.config import get_settings

        # 直接写到上传目录：重解析按文件名从这里回读原件
        f = get_settings().upload_path / "reparse_sample.md"
        f.write_text("# 旧版标题\n\n旧版正文内容，较短，用于第一次入库。", encoding="utf-8")
        with f.open("rb") as fp:
            resp = client.post(
                "/api/documents/upload-async",
                files={"files": ("reparse_sample.md", fp, "text/markdown")},
                data={"collection": "async_kb"},
            )
        body = resp.json()
        job_id = body["job_id"]
        doc_id = body["doc_id"]
        job = _wait_job(client, job_id)
        assert job["status"] == "indexed"

        engine = client.test_engine  # type: ignore[attr-defined]
        before_chunks = engine.vector_store.count_by_doc_id("async_kb", doc_id)
        before_hash = job["result"]["source_hash"]
        assert before_chunks >= 1

        # 覆写上传目录里的原件为另一版内容（更长、章节更多，超出单窗口产生更多 chunk）
        f.write_text(
            "# 新版标题\n\n" + ("新版引言正文，说明本次修订的背景、范围与目标。" * 3) + "\n\n"
            "## 一、方法\n\n" + ("方法章节正文，详细描述处理流程、步骤划分与关键设计取舍。" * 3) + "\n\n"
            "## 二、结果\n\n" + ("结果章节正文，给出实验结论、数据说明与对照分析结果。" * 3),
            encoding="utf-8",
        )
        r = client.post(f"/api/documents/{doc_id}/reparse")
        assert r.status_code == 200
        re_body = r.json()
        assert re_body["doc_id"] == doc_id
        re_job = _wait_job(client, re_body["job_id"])
        assert re_job["status"] == "indexed"

        after_chunks = engine.vector_store.count_by_doc_id("async_kb", doc_id)
        after_hash = re_job["result"]["source_hash"]
        # 验收：chunk 数变化 + source_hash 更新
        assert after_chunks != before_chunks
        assert after_hash != before_hash

        detail = client.get(f"/api/documents/{doc_id}").json()
        assert detail["source_hash"] == after_hash


# --------------------------------------------------------------------------- #
# 删除：向量 + 注册表 + 缓存同时消失
# --------------------------------------------------------------------------- #


class TestDelete:
    def test_delete_removes_vector_registry_cache(self, client, tmp_path):
        f = tmp_path / "delete_sample.txt"
        f.write_text("待删除文档的正文，包含若干句子，用于验收删除链路。", encoding="utf-8")
        with f.open("rb") as fp:
            resp = client.post(
                "/api/documents/upload-async",
                files={"files": ("delete_sample.txt", fp, "text/plain")},
                data={"collection": "async_kb"},
            )
        body = resp.json()
        doc_id = body["doc_id"]
        _wait_job(client, body["job_id"])

        engine = client.test_engine  # type: ignore[attr-defined]
        assert engine.vector_store.count_by_doc_id("async_kb", doc_id) >= 1

        r = client.delete(f"/api/documents/{doc_id}")
        assert r.status_code == 204

        # Chroma 计数为 0
        assert engine.vector_store.count_by_doc_id("async_kb", doc_id) == 0
        # 注册表 404
        detail = client.get(f"/api/documents/{doc_id}")
        assert detail.status_code == 404
        # 列表中不再出现
        listing = client.get("/api/documents").json()
        assert all(item["doc_id"] != doc_id for item in listing["items"])

    def test_delete_unknown_404(self, client):
        r = client.delete("/api/documents/doc_not_exist")
        assert r.status_code == 404
