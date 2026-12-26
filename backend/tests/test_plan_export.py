"""M-005/006/008/009/010/027/028/029 后端导出修复实测

- PDF（qa / compare / chapter / document / 会话打包，单条与多条 ZIP）产出合法
  %PDF、可被 pypdf 打开、有页数、中文不乱码；
- retrieval / verification 开关在 Markdown 与 PDF 中都有可见区块，关闭即消失；
- 体积估算基于真实序列化内容，不再固定 6KB/条；
- metadata 只输出真实具备的字段，不编造 token 用量；
- JSON manifest 写明自定义归档格式标识与说明，不宣称 DeepSeek 原生兼容。

测试隔离：tmp_path 临时库 + monkeypatch 环境变量；不连 8000、不触网、不碰主库。
"""
from __future__ import annotations

import io
import json
import zipfile
from typing import Any, Dict, List, Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pypdf import PdfReader

from app.api.routes_export import router as export_router
from app.config import get_settings
from app.db import session, utc_now
from app.models.export import ExportInclude


# ------------------------------------------------------------ #
# 隔离库与种子数据
# ------------------------------------------------------------ #


@pytest.fixture()
def isolated_db(monkeypatch, tmp_path):
    db_path = tmp_path / "plan_export.db"
    monkeypatch.setenv("APP_DB_PATH", str(db_path))
    get_settings.cache_clear()
    from app import db

    db.init_db(db_path)
    assert str(db.get_db_path()).startswith(str(tmp_path))
    yield
    get_settings.cache_clear()


def _seed_conversation(
    conv_id: str,
    title: str,
    *,
    retrieval: Optional[Dict[str, Any]] = None,
    verification: Optional[Dict[str, Any]] = None,
    citations: Optional[List[Dict[str, Any]]] = None,
    answer: str = "答案正文：检索到的材料足以支撑结论。",
    question: str = "用户问题：该系统如何组织模块？",
    model: str = "test-model",
    latency_ms: int = 120,
    first_token_ms: int = 40,
    usage: Optional[Dict[str, Any]] = None,
) -> None:
    now = utc_now()
    meta: Dict[str, Any] = {"retrieval": retrieval, "verification": verification}
    if usage is not None:
        meta["usage"] = usage
    with session() as conn:
        conn.execute(
            "INSERT INTO conversations (id, title, collection, user_id, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (conv_id, title, "test-kb", "local", now, now),
        )
        conn.execute(
            "INSERT INTO messages (id, conversation_id, turn_index, role, content, "
            "citations_json, retrieval_meta_json, model, no_context, latency_ms, "
            "first_token_ms, feedback, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)",
            (
                f"msg_{conv_id}_u",
                conv_id,
                0,
                "user",
                question,
                None,
                None,
                model,
                0,
                latency_ms,
                first_token_ms,
                now,
            ),
        )
        conn.execute(
            "INSERT INTO messages (id, conversation_id, turn_index, role, content, "
            "citations_json, retrieval_meta_json, model, no_context, latency_ms, "
            "first_token_ms, feedback, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)",
            (
                f"msg_{conv_id}_a",
                conv_id,
                1,
                "assistant",
                answer,
                json.dumps(citations, ensure_ascii=False) if citations else None,
                json.dumps(meta, ensure_ascii=False),
                model,
                0,
                latency_ms,
                first_token_ms,
                now,
            ),
        )


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(export_router)
    return TestClient(app)


def _read_pdf_text(data: bytes) -> str:
    reader = PdfReader(io.BytesIO(data))
    assert len(reader.pages) >= 1
    raw = "\n".join(page.extract_text() or "" for page in reader.pages)
    # PDF 排版折行可能在 CJK 字符间插入空格，归一化后再做子串断言
    import re

    return re.sub(r"\s+", "", raw)


def _assert_valid_pdf(data: bytes) -> None:
    assert data[:5] == b"%PDF-"
    reader = PdfReader(io.BytesIO(data))
    assert len(reader.pages) >= 1


# ------------------------------------------------------------ #
# M-005 / M-006：四类 PDF 路径全部可打开
# ------------------------------------------------------------ #


class TestPdfBackends:
    def test_qa_and_compare_pdf_valid(self, isolated_db):
        client = _client()
        body = {
            "kind": "qa",
            "format": "pdf",
            "question": "什么是 RAG",
            "answer": "检索增强生成。",
            "citations": [],
        }
        r = client.post("/api/export", json=body)
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("application/pdf")
        _assert_valid_pdf(r.content)

        body["kind"] = "compare"
        body["comparison"] = {"conclusion": "两篇工作互补", "differences": [], "docs": [], "matrix": []}
        r = client.post("/api/export", json=body)
        assert r.status_code == 200
        _assert_valid_pdf(r.content)

    def test_blocks_pdf_chapter_document_valid(self, isolated_db):
        """章节 / 文档 PDF 路径（_blocks_to_pdf）产出合法 PDF 且中文可提取。"""
        from app.services.export_service import _blocks_to_pdf

        blocks = [
            {"type": "head", "text": "全文摘要"},
            {"type": "paragraph", "text": "这是一段中文摘要正文，用于验证 PDF 中文不乱码。"},
            {
                "type": "citations",
                "items": [
                    {
                        "doc_name": "化工仿真系统的研究_郭艳军.pdf",
                        "section_path": "第2章 > 系统设计",
                        "page_start": 12,
                        "page_end": 12,
                        "text_snippet": "仿真系统由建模、参数配置与结果输出组成。",
                        "score": 0.82,
                    }
                ],
            },
        ]
        data = _blocks_to_pdf("文档摘要", [("文档", "示例文档")], blocks)
        _assert_valid_pdf(data)
        text = _read_pdf_text(data)
        assert "全文摘要" in text
        assert "仿真系统由建模" in text
        assert "第12页" in text

    def test_session_pdf_single_and_multi_zip(self, isolated_db):
        citations = [
            {
                "doc_id": "doc_03",
                "doc_name": "化工仿真系统的研究_郭艳军.pdf",
                "section_title": "系统设计",
                "section_path": "第2章 > 系统设计",
                "page_start": 12,
                "page_end": 12,
                "text_snippet": "化工仿真系统由建模、参数配置与结果输出三个模块组成。",
                "score": 0.82,
            }
        ]
        _seed_conversation("conv_pdf1", "PDF 单会话", citations=citations)

        client = _client()
        r = client.post(
            "/api/export/conversations",
            json={"scope": "all", "format": "pdf", "include": ExportInclude().model_dump()},
        )
        assert r.status_code == 200
        # 单会话直接回 PDF
        assert r.headers["content-type"].startswith("application/pdf")
        _assert_valid_pdf(r.content)
        text = _read_pdf_text(r.content)
        # M-009：原文引用片段与页码真实呈现
        assert "化工仿真系统由建模" in text
        assert "第12页" in text

        # 第二条会话 → 多会话打成 ZIP，包内每个 PDF 合法
        _seed_conversation("conv_pdf2", "PDF 多会话", citations=citations)
        r = client.post(
            "/api/export/conversations",
            json={"scope": "all", "format": "pdf", "include": ExportInclude().model_dump()},
        )
        assert r.status_code == 200
        assert r.headers["content-type"] == "application/zip"
        with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
            pdf_names = [n for n in zf.namelist() if n.endswith(".pdf")]
            assert len(pdf_names) == 2
            for name in pdf_names:
                _assert_valid_pdf(zf.read(name))

    def test_get_file_pdf_route(self, isolated_db):
        _seed_conversation("conv_get", "GET 路由会话")
        client = _client()
        r = client.get("/api/export/conversations/file", params={"scope": "all", "format": "pdf"})
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("application/pdf")
        _assert_valid_pdf(r.content)


# ------------------------------------------------------------ #
# M-008 / M-010：retrieval / verification 在 MD、PDF 中可见且随开关裁剪
# ------------------------------------------------------------ #


def _seed_with_meta():
    retrieval = {
        "candidates": 6,
        "rerank_model": "Qwen/Qwen3-Reranker-8B",
        "rerank_degraded": False,
        "recall_latency_ms": 35.2,
    }
    verification = {
        "passed": True,
        "support_score": 0.8,
        "supported_claim_ratio": 0.75,
        "unsupported_claims": ["某关键断言在原文中无支撑"],
        "refused_by": "answer_support_gate",
        "notes": ["checked"],
    }
    _seed_conversation("conv_meta", "检索与校验", retrieval=retrieval, verification=verification)


class TestRetrievalVerificationBlocks:
    def test_md_renders_blocks_when_on(self, isolated_db):
        _seed_with_meta()
        client = _client()
        r = client.post(
            "/api/export/conversations",
            json={
                "scope": "all",
                "format": "markdown",
                "include": ExportInclude().model_dump(),
            },
        )
        assert r.status_code == 200
        text = r.content.decode("utf-8")
        # 检索过程区块（M-008）
        assert "检索过程" in text
        assert "Qwen/Qwen3-Reranker-8B" in text
        assert "检索耗时(ms)" in text
        # 答案校验与无依据声明区块（M-010，语义不是文档清单）
        assert "答案校验与无依据声明" in text
        assert "无依据断言" in text
        assert "某关键断言在原文中无支撑" in text
        assert "拒答来源" in text

    def test_pdf_renders_blocks_when_on(self, isolated_db):
        _seed_with_meta()
        client = _client()
        r = client.post(
            "/api/export/conversations",
            json={
                "scope": "all",
                "format": "pdf",
                "include": ExportInclude().model_dump(),
            },
        )
        assert r.status_code == 200
        _assert_valid_pdf(r.content)
        text = _read_pdf_text(r.content)
        assert "检索过程" in text
        assert "答案校验与无依据声明" in text
        assert "无依据断言" in text
        assert "某关键断言在原文中无支撑" in text

    def test_blocks_hidden_when_switches_off(self, isolated_db):
        _seed_with_meta()
        client = _client()
        include = ExportInclude(retrieval=False, verification=False).model_dump()
        r = client.post(
            "/api/export/conversations",
            json={"scope": "all", "format": "markdown", "include": include},
        )
        assert r.status_code == 200
        text = r.content.decode("utf-8")
        assert "检索过程" not in text
        assert "答案校验与无依据声明" not in text
        assert "Qwen/Qwen3-Reranker-8B" not in text

        r = client.post(
            "/api/export/conversations",
            json={"scope": "all", "format": "pdf", "include": include},
        )
        assert r.status_code == 200
        text = _read_pdf_text(r.content)
        assert "检索过程" not in text
        assert "答案校验与无依据声明" not in text


# ------------------------------------------------------------ #
# M-028：metadata 只输出真实字段，不编造 token 用量
# ------------------------------------------------------------ #


class TestMetadataFields:
    def test_metadata_real_fields_only(self, isolated_db):
        _seed_conversation(
            "conv_meta2",
            "元数据",
            model="deepseek-chat",
            latency_ms=150,
            first_token_ms=42,
            usage={"prompt_tokens": 100, "completion_tokens": 50},
        )
        client = _client()
        r = client.post(
            "/api/export/conversations",
            json={"scope": "all", "format": "json", "include": ExportInclude().model_dump()},
        )
        assert r.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
            session_files = [n for n in zf.namelist() if n.startswith("chat_sessions/") and n.endswith(".json")]
            assert len(session_files) == 1
            payload = json.loads(zf.read(session_files[0]).decode("utf-8"))
        assistant = [m for m in payload["messages"] if m["role"] == "assistant"][0]
        meta = assistant["metadata"]
        assert meta["model"] == "deepseek-chat"
        assert meta["latency_ms"] == 150
        assert meta["first_token_ms"] == 42
        # 真实 usage 透传；无持久化用量时不编造 prompt_tokens / completion_tokens 占位
        assert meta["usage"] == {"prompt_tokens": 100, "completion_tokens": 50}

    def test_metadata_omitted_when_no_real_fields(self, isolated_db):
        # 不带任何耗时 / 模型字段：metadata 不应出现空壳或编造用量
        _seed_conversation("conv_meta3", "空元数据", model=None, latency_ms=None, first_token_ms=None)
        client = _client()
        r = client.post(
            "/api/export/conversations",
            json={"scope": "all", "format": "json", "include": ExportInclude().model_dump()},
        )
        assert r.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
            session_files = [n for n in zf.namelist() if n.startswith("chat_sessions/") and n.endswith(".json")]
            payload = json.loads(zf.read(session_files[0]).decode("utf-8"))
        assistant = [m for m in payload["messages"] if m["role"] == "assistant"][0]
        assert "metadata" not in assistant


# ------------------------------------------------------------ #
# M-027：体积估算基于真实内容，不再固定 6KB/条
# ------------------------------------------------------------ #


class TestPreviewEstimate:
    def test_short_session_estimate_not_fixed(self, isolated_db):
        # 3 条极短会话，正文合计远不足 500 字节；旧口径固定 3×6KB=18KB
        for i in range(3):
            _seed_conversation(
                f"conv_short{i}",
                f"短{i}",
                answer="短答",
                question="短问",
            )
        client = _client()
        r = client.get("/api/export/conversations/preview", params={"scope": "all"})
        assert r.status_code == 200
        body = r.json()
        assert body["total"] == 3
        # 极短会话不应再报 18KB；未压缩体积为真实统计
        assert body["estimated_kb"] < 18
        assert body["estimated_uncompressed_kb"] > 0
        assert body["estimate_basis"]

    def test_estimate_grows_with_content(self, isolated_db):
        _seed_conversation("conv_big", "长会话", answer="材料充分。" * 200)
        _seed_conversation("conv_small", "短会话", answer="短答")
        client = _client()
        r = client.get("/api/export/conversations/preview", params={"scope": "all"})
        assert r.status_code == 200
        body = r.json()
        assert body["total"] == 2
        assert body["estimated_kb"] > 0
        # 未压缩字节与序列化内容同量级（口径自检）
        assert body["estimated_uncompressed_kb"] >= body["estimated_kb"]

    def test_preview_matches_real_export_archive(self, isolated_db):
        """预览估算与真实 JSON ZIP 落盘字节比值落在 0.5–2.0 内（M-027 验收口径）。"""
        _seed_conversation("conv_ratio1", "比值一", answer="短答一", question="短问一")
        _seed_conversation("conv_ratio2", "比值二", answer="短答二", question="短问二")
        client = _client()

        pr = client.get("/api/export/conversations/preview", params={"scope": "all"})
        assert pr.status_code == 200
        preview = pr.json()

        r = client.post(
            "/api/export/conversations",
            json={"scope": "all", "format": "json", "include": ExportInclude().model_dump()},
        )
        assert r.status_code == 200
        assert r.headers["content-type"] == "application/zip"
        with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
            actual_uncompressed = sum(len(zf.read(n)) for n in zf.namelist())
        actual_zip_bytes = len(r.content)

        est_uncompressed = preview["estimated_uncompressed_kb"] * 1024
        est_zip = preview["estimated_kb"] * 1024
        assert actual_uncompressed > 0 and actual_zip_bytes > 0
        assert 0.5 <= est_uncompressed / actual_uncompressed <= 2.0
        assert 0.5 <= est_zip / actual_zip_bytes <= 2.0


# ------------------------------------------------------------ #
# M-029：manifest 自定义格式标识与说明，不宣称 DeepSeek 兼容
# ------------------------------------------------------------ #


class TestManifestFormat:
    def test_manifest_custom_format(self, isolated_db):
        _seed_conversation("conv_manifest", "归档")
        client = _client()
        r = client.post(
            "/api/export/conversations",
            json={"scope": "all", "format": "json", "include": ExportInclude().model_dump()},
        )
        assert r.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
            names = zf.namelist()
            assert "manifest.json" in names
            assert "user.json" in names
            assert "chat_session_index.json" in names
            session_files = [n for n in names if n.startswith("chat_sessions/") and n.endswith(".json")]
            assert len(session_files) == 1
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["format_id"] == "wensu-conversation-archive/v1"
        assert manifest["compatibility"] == "custom"
        assert manifest["format_name"] == "文溯自定义会话归档"
        # 保留原有会话清单键
        assert "sessions" in manifest
        assert manifest["conversation_count"] == 1
        # 不宣称任何厂商原生兼容 / 可直接导入
        blob = json.dumps(manifest, ensure_ascii=False).lower()
        assert "deepseek" not in blob
        assert "原生导入" not in blob


# ------------------------------------------------------------ #
# 回归保护：空范围 400
# ------------------------------------------------------------ #


class TestRegression:
    def test_empty_scope_400(self, isolated_db):
        client = _client()
        r = client.post(
            "/api/export/conversations",
            json={"scope": "all", "format": "json", "include": ExportInclude().model_dump()},
        )
        assert r.status_code == 400
        assert "当前范围下没有可导出的会话记录" in r.json()["detail"]
