"""OCR Markdown 分支（扫描件）适配器回归测试

覆盖三件容易被改坏的事：
1. 页码映射：``page_XXXX.md`` 的页号必须原样成为块的真实页码（1-based，与 PDF 物理页一致）；
2. 标题判定：编号优先、列表项降级、目录页/前置页排除、题名行不参与挂载；
3. 锚点四元数据：``page / section_id / section_path / para_index`` 一个都不能缺。
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from app.core import ocr_markdown as om
from app.core.document_loader import DocumentLoader
from app.core.sectionizer import chunk_document

BACKEND = Path(__file__).resolve().parent.parent
OCR_ROOT = BACKEND / "data" / "ocr"
CORPUS = BACKEND / "data" / "corpus" / "theses"

OCR_DOCS = {
    "b9f6984397e5": "基于LabVIEW的电机实验系统研究与设计_林爽.pdf",
    "4556c3ac35cb": "形貌可控纳米TiO_2的制备及光催化性能_赵静贤.pdf",
    "dcc566739fc2": "面向对象的电动助力转向系统仿真分析_董亮.pdf",
    "fa6512869e40": "高等教育大众化背景下大学生的择业观研究_宋林艳.pdf",
}


# ---------------------------------------------------------------- 纯函数


def test_html_table_to_markdown_pads_ragged_rows():
    html = (
        "<table border=1><tr><td>药品</td><td>纯度</td><td>厂家</td></tr>"
        "<tr><td>乙醇</td><td>分析纯</td></tr></table>"
    )
    md = om.html_table_to_markdown(html)
    lines = md.splitlines()
    assert lines[0] == "| 药品 | 纯度 | 厂家 |"
    assert lines[1] == "| --- | --- | --- |"
    # 缺列的行补空，保证下游按列对齐
    assert lines[2] == "| 乙醇 | 分析纯 |  |"


def test_html_table_to_markdown_empty_returns_blank():
    assert om.html_table_to_markdown("<table></table>") == ""


@pytest.mark.parametrize(
    "title,level",
    [
        ("1 绪论", 1),
        ("1. 绪论", 1),
        ("1.2 虚拟仪器技术", 2),
        ("1.2.3 半导体光催化剂的特点", 3),
        ("3.2.1.4 极深层级截断", 4),
        ("第3章 系统设计", 1),
    ],
)
def test_level_from_numbering(title, level):
    assert om._level_from_numbering(title) == level


def test_first_heading_without_numbering_is_zero_level():
    assert om._level_from_numbering("摘要") is None
    assert om._level_from_numbering("Chapter I Introduction") is None


def test_list_like_titles_are_detected():
    for t in ("(2) 纳米TiO2的掺杂和改性", "（3） 电动机", "①虚拟仪器系统的硬件构成", "• 要点"):
        assert om._is_list_like(t), t
    assert not om._is_list_like("1.2 虚拟仪器技术")


def test_toc_page_detection():
    toc = "## 目录\n\n1.1 纳米晶型.....1  \n1.2 光催化机理.....2  \n1.3 制备方法.....6  \n" \
          "2.1 试剂.....15  \n2.2 表征.....16  \n"
    assert om._is_toc_page(toc)
    body = "## 1 前言\n\n环境污染是我们当代人最关心的一大问题。\n"
    assert not om._is_toc_page(body)


def test_parse_pages_skips_front_matter_and_toc():
    pages = [
        (1, "# 某某大学\n\n硕士学位论文\n"),
        (2, "# 论文题名\n\n作者：张三\n"),
        (3, "## 摘要\n\n本文研究了……\n"),
        (4, "## 目录\n\n1.1 背景.....1  \n1.2 意义.....2  \n1.3 方法.....3  \n1.4 结论.....4  \n1.5 展望.....5  \n"),
        (5, "## 1 绪论\n\n### 1.1 背景\n\n正文一段。\n"),
    ]
    items, stats = om.parse_pages(pages)
    assert stats["front_pages_skipped"] == 2
    assert stats["toc_pages"] == 1
    headings = [(it.page, it.text, it.level) for it in items if it.kind == "heading"]
    assert headings[0] == (3, "摘要", 2)
    assert headings[-1] == (5, "1.1 背景", 3)
    # 页号必须原样保留（1-based 物理页）
    assert {it.page for it in items} == {3, 5}


def test_build_document_demotes_duplicate_chapter_number(tmp_path):
    ocr_dir = tmp_path / "ocr" / "deadbeefcafe"
    ocr_dir.mkdir(parents=True)
    (ocr_dir / "page_0001.md").write_text("## 摘要\n\n摘要正文。\n", encoding="utf-8")
    (ocr_dir / "page_0002.md").write_text(
        "## 1 绪论\n\n### 1.3 组成\n\n### 1. 电动助力转向系统工作原理\n\n正文。\n",
        encoding="utf-8",
    )
    doc = om.build_ocr_document(
        tmp_path / "论文.pdf", doc_id="deadbeefcafe", ocr_root=tmp_path / "ocr",
        title_hint="论文",
    )
    assert doc is not None
    headings = [b.title for b in doc.blocks if b.is_heading]
    assert "1 绪论" in headings
    # 章号 1 已被占用 → "1. xxx" 是列表项，降级为正文
    assert "1. 电动助力转向系统工作原理" not in headings
    assert any(
        (not b.is_heading) and b.text.startswith("1. 电动助力") for b in doc.blocks
    )


def test_title_like_heading_is_demoted():
    pages = [
        (1, "## 摘要\n\n摘要正文。\n"),
        (2, "# 论微信对大学生思想政治教育的影响研究\n\n## 1 导论\n\n正文。\n"),
    ]
    items, _ = om.parse_pages(pages)
    freq = {}
    for it in items:
        if it.kind == "heading":
            freq[om.normalize_title(it.text)] = freq.get(om.normalize_title(it.text), 0) + 1
    items = om._demote_title_like(items, "论微信对大学生思想政治教育的影响研究", set())
    assert not any(it.kind == "heading" and it.text.startswith("论微信") for it in items)


# ---------------------------------------------------------------- 真实产物


pytestmark_real = pytest.mark.skipif(
    not (OCR_ROOT / "b9f6984397e5").is_dir(), reason="缺少 OCR 产物，跳过真实数据用例"
)


@pytestmark_real
@pytest.mark.parametrize("doc_id,filename", sorted(OCR_DOCS.items()))
def test_real_ocr_doc_page_mapping_and_anchors(doc_id, filename):
    pdf = CORPUS / filename
    if not pdf.exists():
        pytest.skip(f"缺少语料 {filename}")
    doc = om.build_ocr_document(pdf, doc_id=doc_id, ocr_root=OCR_ROOT, title_hint=pdf.stem.split("_")[0])
    assert doc is not None
    assert doc.metadata["ocr_source"] == "paddleocr-vl"
    assert doc.metadata["needs_ocr"] == "false"
    assert doc.metadata["page_count"] == doc.metadata["ocr_pages"]

    pages = {b.page for b in doc.blocks if b.page}
    assert min(pages) >= 1
    assert max(pages) <= int(doc.metadata["page_count"])

    chunks = chunk_document(doc, doc_id=doc_id)
    assert chunks, "OCR 文档必须能切出 chunk"
    for c in chunks:
        for key in ("page", "section_id", "section_path", "para_index"):
            assert c.metadata.get(key) not in (None, ""), f"{filename} 缺 {key}"
        assert 1 <= int(c.metadata["page_start"]) <= int(doc.metadata["page_count"])
        assert 1 <= int(c.metadata["page_end"]) <= int(doc.metadata["page_count"])


@pytestmark_real
@pytest.mark.parametrize("doc_id,filename", sorted(OCR_DOCS.items()))
def test_real_ocr_doc_no_pseudo_parent(doc_id, filename):
    """伪一级板块（摘要/Abstract/参考文献/致谢/附录/目录）只能是自身节点，不得作为父节点。

    ``section_path`` 允许等于 ``摘要``（摘要正文本身要可检索），但绝不允许
    ``Abstract > 1.4 ...`` 这类把真实章节挂到伪板块下的串挂。
    """
    pdf = CORPUS / filename
    if not pdf.exists():
        pytest.skip(f"缺少语料 {filename}")
    doc = om.build_ocr_document(pdf, doc_id=doc_id, ocr_root=OCR_ROOT, title_hint=pdf.stem.split("_")[0])
    chunks = chunk_document(doc, doc_id=doc_id)
    pseudo = {"摘要", "Abstract", "ABSTRACT", "目录", "参考文献", "致谢", "附录"}
    for c in chunks:
        path = c.metadata["section_path"]
        parts = [p.strip() for p in path.split(" > ")]
        assert not (set(parts[:-1]) & pseudo), path


# ---------------------------------------------------------------- 加载器集成


def test_loader_uses_ocr_when_available(monkeypatch):
    pdf = CORPUS / OCR_DOCS["b9f6984397e5"]
    if not pdf.exists() or not (OCR_ROOT / "b9f6984397e5").is_dir():
        pytest.skip("缺少语料或 OCR 产物")
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "ocr_dir", str(OCR_ROOT), raising=False)
    doc = DocumentLoader().load(pdf)
    assert doc.metadata["needs_ocr"] == "false"
    assert doc.metadata["ocr_source"] == "paddleocr-vl"
    assert doc.blocks and doc.has_real_pages


def test_loader_falls_back_to_needs_ocr_without_artifacts(monkeypatch, tmp_path):
    pdf = CORPUS / OCR_DOCS["b9f6984397e5"]
    if not pdf.exists():
        pytest.skip("缺少语料")
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "ocr_dir", str(tmp_path), raising=False)
    doc = DocumentLoader().load(pdf)
    assert doc.metadata["needs_ocr"] == "true"
    assert doc.blocks == []