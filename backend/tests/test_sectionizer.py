"""测试: 章节树与章节内滑动窗口切片（锚点可回查）"""
from __future__ import annotations

from app.core.chunker import TextChunk
from app.core.document_loader import Block, DocumentLoader, LoadedDocument, detect_heading_level
from app.core.sectionizer import (
    CHUNK_STRATEGY,
    build_section_tree,
    chunk_document,
)


def _make_doc(raw_blocks, source="F:/tmp/thesis.pdf", filename="thesis.pdf") -> LoadedDocument:
    """把 (kind, text, level, page) 元组列表组装成 LoadedDocument"""
    blocks = [
        Block(text=text, kind=kind, level=level, page=page)
        for kind, text, level, page in raw_blocks
    ]
    content = DocumentLoader._assemble(blocks)
    return LoadedDocument(
        source=source,
        filename=filename,
        content=content,
        metadata={"extension": ".pdf"},
        blocks=blocks,
    )


SAMPLE = [
    ("heading", "第1章 绪论", 1, 1),
    ("paragraph", "本文研究电机实验系统的结构与功能设计。", None, 1),
    ("heading", "1.1 研究背景", 2, 1),
    ("paragraph", "随着文档数量增长，传统关键词检索难以满足需求。", None, 1),
    ("paragraph", "因此引入检索增强生成（RAG）方案。", None, 2),
    ("heading", "第2章 相关技术", 1, 2),
    ("paragraph", "本章介绍向量检索与重排序技术。", None, 2),
]


class TestHeadingDetection:
    def test_chapter_and_section(self):
        assert detect_heading_level("第1章 绪论") == 1
        assert detect_heading_level("1.1 研究背景") == 2
        assert detect_heading_level("2.3.1 向量检索") == 3
        assert detect_heading_level("摘要") == 1
        assert detect_heading_level("参考文献") == 1

    def test_not_heading(self):
        # 正文、关键词行、英文句子都不能被当成标题
        assert detect_heading_level("关键词：检索增强生成；智能问答；向量检索") is None
        assert detect_heading_level("1.8 seconds.") is None
        assert detect_heading_level("本文研究电机实验系统的结构与功能设计，包含四个模块。" * 2) is None


class TestSectionTree:
    def test_tree_structure(self):
        doc = _make_doc(SAMPLE)
        tree = build_section_tree(doc.blocks, doc_id="d1")

        assert tree.root is not None
        chapters = [s for s in tree.sections.values() if s.level == 1 and s.title != "(正文)"]
        assert [c.title for c in chapters] == ["第1章 绪论", "第2章 相关技术"]

        ch1 = chapters[0]
        assert len(ch1.child_ids) == 1
        sub = tree.sections[ch1.child_ids[0]]
        assert sub.title == "1.1 研究背景"
        assert sub.path == "第1章 绪论 > 1.1 研究背景"
        assert sub.parent_id == ch1.section_id

    def test_page_and_paragraph_ranges(self):
        doc = _make_doc(SAMPLE)
        tree = build_section_tree(doc.blocks, doc_id="d1")
        ch1 = next(s for s in tree.sections.values() if s.title == "第1章 绪论")
        # 第1章包含 1.1 子节的段落，页码范围覆盖 1~2 页
        assert ch1.page_start == 1
        assert ch1.page_end == 2
        assert ch1.paragraph_start is not None
        assert ch1.paragraph_end >= ch1.paragraph_start


class TestPseudoSectionMounting:
    """回归：伪一级板块不参与父子挂载，子节不得串挂到 Abstract / 参考文献 等下面。"""

    PSEUDO_BLOCKS = [
        ("heading", "摘要", 1, 1),
        ("paragraph", "本文摘要内容。", None, 1),
        ("heading", "Abstract", 1, 1),
        ("paragraph", "Abstract body.", None, 1),
        # 第 1 章标题在文本层缺失：1.4 / 1.5 出现在 Abstract 之后
        ("heading", "1.4 研究的思路和方法", 2, 2),
        ("paragraph", "思路方法正文。", None, 2),
        ("heading", "1.4.1 研究的思路", 3, 2),
        ("paragraph", "思路正文。", None, 2),
        ("heading", "1.5 研究中的创新点", 2, 3),
        ("paragraph", "创新点正文。", None, 3),
        # 真实一级章节出现后，后续子节正常挂到它下面
        ("heading", "第2章 相关技术", 1, 4),
        ("paragraph", "技术正文。", None, 4),
        ("heading", "2.1 技术路线", 2, 4),
        ("paragraph", "路线正文。", None, 4),
        # 后置伪板块
        ("heading", "参考文献", 1, 5),
        ("paragraph", "[1] 文献条目。", None, 5),
        ("heading", "致谢", 1, 5),
        ("paragraph", "感谢正文。", None, 5),
        ("heading", "附录", 1, 6),
        ("paragraph", "附录正文。", None, 6),
    ]

    def _tree(self, blocks):
        return build_section_tree(_make_doc(blocks).blocks, doc_id="d-pseudo")

    def test_subsections_not_under_abstract(self):
        tree = self._tree(self.PSEUDO_BLOCKS)
        by_title = {s.title: s for s in tree.sections.values()}

        sec_14 = by_title["1.4 研究的思路和方法"]
        assert "Abstract" not in sec_14.path
        assert "摘要" not in sec_14.path
        assert sec_14.path == "1.4 研究的思路和方法"
        # 前面没有真实一级章节 → 作为顶层节点
        assert sec_14.parent_id == tree.root.section_id

        sec_141 = by_title["1.4.1 研究的思路"]
        assert sec_141.path == "1.4 研究的思路和方法 > 1.4.1 研究的思路"

        sec_15 = by_title["1.5 研究中的创新点"]
        assert sec_15.path == "1.5 研究中的创新点"
        assert sec_15.parent_id == tree.root.section_id

        # 真实章节之后的子节正常挂载
        sec_21 = by_title["2.1 技术路线"]
        assert sec_21.path == "第2章 相关技术 > 2.1 技术路线"

    def test_no_pseudo_prefix_in_any_path(self):
        tree = self._tree(self.PSEUDO_BLOCKS)
        pseudo_titles = {"摘要", "Abstract", "参考文献", "致谢", "附录"}
        for sec in tree.sections.values():
            first = sec.path.split(">")[0].strip()
            if first in pseudo_titles:
                continue  # 伪板块自身平级标注
            for pseudo in pseudo_titles:
                assert pseudo not in sec.path.split(" > "), f"{sec.path} 串挂到 {pseudo}"

    def test_pseudo_sections_flat_with_own_title_path(self):
        tree = self._tree(self.PSEUDO_BLOCKS)
        for title in ("摘要", "Abstract", "参考文献", "致谢", "附录"):
            sec = next(s for s in tree.sections.values() if s.title == title)
            assert sec.path == title
            assert sec.parent_id == tree.root.section_id

    def test_later_real_chapter_still_retained_after_pseudo(self):
        blocks = [
            ("heading", "第1章 绪论", 1, 1),
            ("paragraph", "正文。", None, 1),
            ("heading", "1.1 研究背景", 2, 1),
            ("paragraph", "背景正文。", None, 1),
            ("heading", "参考文献", 1, 2),
            ("paragraph", "[1] 条目。", None, 2),
            ("heading", "1.2 研究意义", 2, 2),
            ("paragraph", "意义正文。", None, 2),
        ]
        tree = self._tree(blocks)
        by_title = {s.title: s for s in tree.sections.values()}
        # 1.2 仍挂在第1章下，不被参考文献挤出栈
        assert by_title["1.2 研究意义"].path == "第1章 绪论 > 1.2 研究意义"

    def test_garbled_heading_is_not_a_parent(self):
        # 解析残片（单个假名/字母）不是真实章节，其后的子节作顶层节点
        blocks = [
            ("heading", "ｎ", 1, 1),
            ("heading", "1.2 国内外研究现状", 2, 2),
            ("paragraph", "现状正文。", None, 2),
            ("heading", "1.2.1 国内研究现状", 3, 2),
            ("paragraph", "国内正文。", None, 2),
        ]
        tree = self._tree(blocks)
        by_title = {s.title: s for s in tree.sections.values()}
        sec_12 = by_title["1.2 国内外研究现状"]
        assert sec_12.path == "1.2 国内外研究现状"
        assert sec_12.parent_id == tree.root.section_id
        assert by_title["1.2.1 国内研究现状"].path == (
            "1.2 国内外研究现状 > 1.2.1 国内研究现状"
        )

    def test_chunk_metadata_path_matches_tree(self):
        doc = _make_doc(self.PSEUDO_BLOCKS)
        chunks = chunk_document(doc, doc_id="d-pseudo")
        for chunk in chunks:
            path = chunk.metadata["section_path"]
            for pseudo in ("Abstract", "摘要", "参考文献", "致谢", "附录"):
                assert not path.startswith(f"{pseudo} > "), f"chunk 路径串挂: {path}"


class TestSectionChunks:
    def test_basic_chunks_and_metadata(self):
        doc = _make_doc(SAMPLE)
        chunks = chunk_document(doc, doc_id="d1", window=500, overlap=50)

        assert chunks
        assert all(isinstance(c, TextChunk) for c in chunks)
        for c in chunks:
            assert c.metadata["chunk_strategy"] == CHUNK_STRATEGY
            assert c.metadata["doc_id"] == "d1"
            assert int(c.metadata["paragraph_start"]) <= int(c.metadata["paragraph_end"])

    def test_anchor_maps_back_to_content(self):
        """每个 chunk 的 char 区间必须能在全文里原样取回（重叠部分也一致）"""
        doc = _make_doc(SAMPLE)
        chunks = chunk_document(doc, doc_id="d1", window=60, overlap=20)
        assert len(chunks) >= 2
        for c in chunks:
            start = int(c.metadata["char_start"])
            end = int(c.metadata["char_end"])
            assert doc.content[start:end] == c.text

    def test_no_cross_section(self):
        """章节之间不共享 chunk：第 2 章的内容不会出现在第 1 章的 chunk 里"""
        doc = _make_doc(SAMPLE)
        chunks = chunk_document(doc, doc_id="d1", window=500, overlap=50)
        ch2 = [c for c in chunks if c.metadata["section_title"] == "第2章 相关技术"]
        assert ch2, "第2章应至少产生一个 chunk"
        for c in ch2:
            assert "第1章" not in c.text
            assert "1.1 研究背景" not in c.text

    def test_window_and_overlap(self):
        raw = [("heading", "第1章 测试", 1, 1)]
        for i in range(12):
            raw.append(("paragraph", f"第{i}段：" + "这是一段用于验证滑动窗口的中文内容。" * 3, None, 1))
        doc = _make_doc(raw)
        window, overlap = 200, 40
        chunks = chunk_document(doc, doc_id="d2", window=window, overlap=overlap)
        assert len(chunks) > 1
        for c in chunks:
            # 正文不超过窗口，额外只会带上一块尾部 overlab 前缀
            assert len(c.text) <= window + overlap + 2

    def test_long_block_is_split(self):
        raw = [
            ("heading", "第1章 长段落", 1, 1),
            ("paragraph", "长" * 1200, None, 1),
        ]
        doc = _make_doc(raw)
        chunks = chunk_document(doc, doc_id="d3", window=300, overlap=50)
        assert len(chunks) >= 4
        for c in chunks:
            assert len(c.text) <= 300
            start, end = int(c.metadata["char_start"]), int(c.metadata["char_end"])
            assert doc.content[start:end] == c.text

    def test_docx_pages_are_estimated_not_empty(self):
        doc = _make_doc(
            [("heading", "摘要", 1, None), ("paragraph", "本文研究……", None, None)],
            source="F:/tmp/a.docx",
            filename="a.docx",
        )
        chunks = chunk_document(doc, doc_id="d4")
        assert chunks
        for c in chunks:
            assert "page_start" in c.metadata, "无真实分页也必须回填估算页码"
            assert c.metadata["page_start_estimated"] == "true"
            assert c.metadata["page_count_estimated"] == "true"
            assert 1 <= int(c.metadata["page_start"]) <= int(c.metadata["page_count"])
            assert int(c.metadata["page_end"]) <= int(c.metadata["page_count"])

    def test_pdf_pages_recorded(self):
        doc = _make_doc(SAMPLE)
        chunks = chunk_document(doc, doc_id="d5")
        assert all("page_start" in c.metadata for c in chunks)
        assert all(int(c.metadata["page_start"]) >= 1 for c in chunks)
        # PDF 有真实页码，不应被标记为估算
        assert all("page_start_estimated" not in c.metadata for c in chunks)

    def test_overlap_must_be_smaller_than_window(self):
        doc = _make_doc(SAMPLE)
        try:
            chunk_document(doc, doc_id="d6", window=100, overlap=100)
        except ValueError as exc:
            assert "overlap" in str(exc)
        else:  # pragma: no cover
            raise AssertionError("overlap >= window 应当报错")