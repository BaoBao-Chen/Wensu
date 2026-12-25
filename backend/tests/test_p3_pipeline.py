"""P3 文档域管线测试：扫描件降级 / 目录排除 / 章节树切块元数据 / 注册表回填。

口径来自《解析与切块实测报告》：
- 纯图扫描件打 ``needs_ocr``，不切块、不向量化、不伪造 chunk；
- 目录页整页排除，chunk 文本不残留“引导线 + 行尾页码”的目录条目样式；
- v2 切块每块带 ``page / section_id / section_path / para_index`` 锚点元数据。
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app import db
from app.config import get_settings
from app.core.chunker import RecursiveTextChunker
from app.core.document_loader import (
    DocumentLoader,
    _TOC_ENTRY_RE,
    extract_summary_one_line,
)
from app.core.rag_engine import RAGEngine
from app.core.retriever import Retriever
from app.core.sectionizer import (
    CHUNKER_VERSION,
    CHUNK_STRATEGY_V1,
    CHUNK_STRATEGY_V2,
    chunk_document,
)
from app.core.vector_store import ChromaVectorStore
from app.services import registry_service


@pytest.fixture
def registry_db(tmp_path, monkeypatch):
    """注册表落到临时 SQLite：覆盖环境变量并清掉配置缓存，避免写真实库。"""
    db_file = tmp_path / "p3_registry.db"
    monkeypatch.setenv("APP_DB_PATH", str(db_file))
    get_settings.cache_clear()
    db.init_db()
    yield db_file
    get_settings.cache_clear()


def _make_engine(chroma_path, fake_embedder):
    store = ChromaVectorStore(persist_path=chroma_path)
    retriever = Retriever(
        vector_store=store, embedder=fake_embedder, similarity_threshold=0.0
    )
    return RAGEngine(
        loader=DocumentLoader(),
        chunker=RecursiveTextChunker(chunk_size=200, chunk_overlap=20),
        embedder=fake_embedder,
        vector_store=store,
        retriever=retriever,
        llm_client=MagicMock(),
    )


def _blank_pdf(path: Path) -> Path:
    """用 pypdf 生成一页无文本层的空白 PDF（模拟纯图扫描件的字符层特征）。"""
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    writer.write(str(path))
    return path


class TestScannedDegradation:
    def test_blank_pdf_marked_needs_ocr(self, tmp_path):
        pdf = _blank_pdf(tmp_path / "scanned.pdf")
        doc = DocumentLoader().load(pdf)
        assert doc.metadata["needs_ocr"] == "true"
        assert doc.blocks == []
        # 扫描件不回填正文词条数与摘要
        assert doc.metadata["word_count"] == "0"
        assert doc.metadata["summary_one_line"] == ""

    def test_ingest_scanned_skips_chunk_and_embed(self, temp_chroma_path, fake_embedder, tmp_path):
        pdf = _blank_pdf(tmp_path / "scanned.pdf")
        engine = _make_engine(temp_chroma_path, fake_embedder)
        # 包裹一层 mock，便于断言嵌入接口未被调用
        engine.embedder.embed = MagicMock(side_effect=engine.embedder.embed)
        result = engine.ingest_file(pdf, collection="scan_kb")

        assert result.needs_ocr is True
        assert result.status == registry_service.STATUS_NEEDS_OCR
        assert result.success is True
        assert result.num_chunks == 0
        assert result.num_sections == 0
        assert result.words == 0
        # 扫描件不得调用嵌入接口、不得写入向量库
        engine.embedder.embed.assert_not_called()
        assert engine.vector_store.collection_count("scan_kb") == 0

    def test_registry_records_needs_ocr(self, temp_chroma_path, fake_embedder, registry_db, tmp_path):
        pdf = _blank_pdf(tmp_path / "scanned.pdf")
        engine = _make_engine(temp_chroma_path, fake_embedder)
        result = engine.ingest_file(pdf, collection="scan_kb")

        registry_service.upsert_document(
            doc_id=result.doc_id,
            filename=result.filename,
            pages=result.pages,
            words=result.words,
            chapters=result.num_sections,
            chunks=result.num_chunks,
            status=registry_service.STATUS_NEEDS_OCR,
            stage="ocr",
            progress=0,
            collection="scan_kb",
            summary_one_line=result.summary_one_line,
        )
        rows = registry_service.list_documents(status=registry_service.STATUS_NEEDS_OCR)
        assert rows["total"] >= 1
        row = next(d for d in rows["items"] if d["doc_id"] == result.doc_id)
        assert row["chunks"] == 0
        assert row["chapters"] == 0
        assert row["words"] == 0
        # 待 OCR 文档可按状态筛出，前端据此提示“扫描件待 OCR”
        indexed = registry_service.list_documents(status=registry_service.STATUS_INDEXED)
        assert all(d["doc_id"] != result.doc_id for d in indexed["items"])


class TestSummaryExtraction:
    def test_extract_first_chinese_sentence(self):
        page_lines = {
            4: [
                "中北大学学位论文",
                "移动目标定位系统设计研究",
                "摘 要",
                "近年来随着研究深入，定位技术取得了长足进步。",
                "本文在此基础上完成了终端设计。",
            ]
        }
        regions = {4: "abstract_cn"}
        summary = extract_summary_one_line(page_lines, regions, noise={"中北大学学位论文"})
        assert summary == "近年来随着研究深入，定位技术取得了长足进步。"

    def test_extract_strips_inline_label(self):
        page_lines = {3: ["摘要：高校是体育人口密集区，场地简易，便于开展。", "关键词：排球"]}
        regions = {3: "abstract_cn"}
        summary = extract_summary_one_line(page_lines, regions)
        assert summary == "高校是体育人口密集区，场地简易，便于开展。"


class TestChunkMetadata:
    def _build_docx(self, path: Path):
        from docx import Document

        d = Document()
        d.add_heading("第1章 绪论", level=1)
        d.add_paragraph("本文研究定位与监控系统的总体设计背景与意义。" * 3)
        d.add_heading("1.1 研究背景", level=2)
        d.add_paragraph("现有定位技术在功耗与成本方面仍有改进空间。" * 3)
        d.save(str(path))

    def test_chunk_carries_anchor_metadata(self, tmp_path):
        f = tmp_path / "meta.docx"
        self._build_docx(f)
        doc = DocumentLoader().load(f)
        chunks = chunk_document(doc, doc_id="meta-doc", window=200, overlap=20)
        assert chunks, "应切出至少一个块"
        for c in chunks:
            m = c.metadata
            # 任务要求的四类锚点元数据
            assert m["section_id"]
            assert m["section_path"]
            assert m["page"] is not None
            assert m["para_index"] is not None
            # 策略与版本落进每个 chunk 元数据
            assert m["chunk_strategy"] == CHUNK_STRATEGY_V2
            assert m["chunker_version"] == CHUNKER_VERSION

    def test_chunk_ids_are_unique(self, tmp_path):
        f = tmp_path / "ids.docx"
        self._build_docx(f)
        doc = DocumentLoader().load(f)
        chunks = chunk_document(doc, doc_id="ids-doc", window=200, overlap=20)
        ids = [c.chunk_id for c in chunks]
        assert len(ids) == len(set(ids))

    def test_toc_entry_regex_detects_directory_lines(self):
        # 目录条目：引导线 + 行尾页码 → 命中；普通正文行 → 不命中
        assert _TOC_ENTRY_RE.search("第1章 绪论......................................................................1")
        assert _TOC_ENTRY_RE.search("1.1 研究背景....................................................................2")
        assert not _TOC_ENTRY_RE.search("这是真正的绪论正文，描述系统研究背景。")


class TestConfigStrategy:
    def test_default_strategy_is_v2(self):
        settings = get_settings()
        assert settings.chunk_strategy == CHUNK_STRATEGY_V2

    def test_v1_is_retained_fallback_value(self):
        # 旧策略标识仍作为可回退选项存在，不被删除
        assert CHUNK_STRATEGY_V1 == "section_window_v1"
        settings = get_settings()
        assert settings.chunk_strategy in (CHUNK_STRATEGY_V1, CHUNK_STRATEGY_V2)
