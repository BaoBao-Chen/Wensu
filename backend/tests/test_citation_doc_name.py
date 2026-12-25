"""回归：任意引用（问答 / 章节总结 / 跨文档对比）的 doc_name 必须非空

背景：阶段1 只把 ``source``（绝对路径）写进 chunk metadata，``doc_name`` 依赖
尚未实现的文档注册表，导致引用卡片显示空文件名。修复口径是
``app.utils.doc_label.doc_name_from_metadata``：filename > 标题类字段 >
source 的 basename > doc_code/doc_id。本文件锁住这条口径，防止回归。
"""
from __future__ import annotations

import pytest

from app.utils.doc_label import doc_name_from_metadata


# 真实本地语料（backend/data/corpus/theses，版权归原作者，仅本地评测）
CORPUS_DIR = r"F:\project\Wensu\backend\data\corpus\theses"

PDF_META = {
    "doc_id": "doc_01",
    "doc_code": "doc_01",
    "filename": "中北大学开设沙滩排球选项课的可行性研究_李士荣.pdf",
    "source": CORPUS_DIR + r"\中北大学开设沙滩排球选项课的可行性研究_李士荣.pdf",
    "section_id": "932d18589a2d",
    "section_title": "6.3 性能与准确性评估",
    "page_start": 12,
}

DOCX_META = {
    "doc_id": "doc_04",
    "doc_code": "doc_04",
    "filename": "doc_04_论文草稿.docx",
    "source": r"F:\project\Wensu\backend\data\uploads\doc_04_论文草稿.docx",
    "section_title": "摘要",
    "page_start": 1,
}


@pytest.mark.parametrize("meta", [PDF_META, DOCX_META])
def test_doc_name_uses_filename_for_pdf_and_docx(meta):
    name = doc_name_from_metadata(meta)
    assert name
    assert name == meta["filename"]
    assert name.endswith((".pdf", ".docx"))


def test_doc_name_falls_back_to_source_basename():
    """没有 filename 时（历史数据），从 source 取 basename，PDF/DOCX 都成立"""
    pdf = {"doc_id": "doc_02", "source": CORPUS_DIR + r"\传染病模型的稳定性分析_王俊芳.pdf"}
    docx = {"doc_id": "doc_04", "source": r"F:\project\Wensu\backend\data\uploads\doc_04_论文草稿.docx"}
    assert doc_name_from_metadata(pdf) == "传染病模型的稳定性分析_王俊芳.pdf"
    assert doc_name_from_metadata(docx) == "doc_04_论文草稿.docx"


def test_doc_name_falls_back_to_doc_id_when_nothing_else():
    assert doc_name_from_metadata({"doc_id": "doc_03"}) == "doc_03"
    assert doc_name_from_metadata({}, fallback="unknown") == "unknown"


def test_doc_name_ignores_placeholder_source():
    """source 只剩占位文件名时不要返回 ".gitkeep" 这种展示不出来的名字"""
    assert doc_name_from_metadata({"doc_id": "doc_09", "source": "/tmp/.gitkeep"}) == "doc_09"


def test_chat_citation_carries_doc_name():
    """问答 citation 必须带非空 doc_name（走 RAGEngine._to_citations）"""
    from app.core.rag_engine import RAGEngine
    from app.core.langchain_retriever import EvidenceChunk

    chunk = EvidenceChunk(
        index=1,
        chunk_id="c1",
        text="实验数据与评测记录保存在关系型数据库",
        score=0.91,
        vector_score=0.55,
        metadata=DOCX_META,
    )
    cites = RAGEngine._to_citations([chunk])
    assert cites[0].doc_name == DOCX_META["filename"]
    assert cites[0].to_dict()["doc_name"] == DOCX_META["filename"]


def test_summary_citation_carries_doc_name():
    """章节总结 citation 同样带 doc_name / doc_id"""
    from app.services.summary_service import SummaryService

    class _Chunk:
        index = 1
        chunk_id = "c1"
        text = "摘要片段"
        metadata = PDF_META

    out = SummaryService._citation(object.__new__(SummaryService), _Chunk())
    assert out["doc_name"] == PDF_META["filename"]
    assert out["doc_id"] == "doc_01"


def test_compare_citation_carries_doc_name():
    """跨文档对比的 citation 走同一映射，缺 filename 时用 source basename"""
    from app.services.compare_service import Candidate

    meta = dict(DOCX_META)
    meta.pop("filename")
    chunk = Candidate(
        chunk_id="c1",
        text="片段",
        score=0.9,
        vector_score=0.5,
        doc_id="doc_04",
        metadata=meta,
    )
    assert chunk.doc_name == "doc_04_论文草稿.docx"
    assert chunk.citation()["doc_name"] == chunk.doc_name