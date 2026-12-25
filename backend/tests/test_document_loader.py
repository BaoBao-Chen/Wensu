"""测试: 文档加载器（块序列 / 标题识别 / 阅读顺序）"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.core.document_loader import Block, DocumentLoader, LoadedDocument


class TestDocumentLoader:
    def test_load_txt(self, tmp_path):
        f = tmp_path / "test.txt"
        f.write_text("Hello 你好 SmartKB", encoding="utf-8")
        doc = DocumentLoader().load(f)
        assert isinstance(doc, LoadedDocument)
        assert "Hello" in doc.content
        assert "你好" in doc.content
        assert doc.filename == "test.txt"
        assert doc.metadata["extension"] == ".txt"

    def test_load_markdown(self, tmp_path):
        f = tmp_path / "doc.md"
        f.write_text("# 标题\n\n正文内容\n\n- 列表 1\n- 列表 2", encoding="utf-8")
        doc = DocumentLoader().load(f)
        # 标题的井号在清洗阶段被去掉，但文本与层级保留
        assert "标题" in doc.content
        assert "列表 1" in doc.content
        assert doc.blocks[0].is_heading is True
        assert doc.blocks[0].level == 1

    def test_load_html(self, tmp_path):
        f = tmp_path / "page.html"
        f.write_text(
            "<html><body><h1>测试页面</h1><script>alert('x')</script>"
            "<p>这是正文</p></body></html>",
            encoding="utf-8",
        )
        doc = DocumentLoader().load(f)
        assert "测试页面" in doc.content
        assert "这是正文" in doc.content
        # script 内容应被去除
        assert "alert" not in doc.content

    def test_load_docx(self, tmp_path):
        from docx import Document

        f = tmp_path / "test.docx"
        d = Document()
        d.add_paragraph("第一段:测试段落")
        d.add_paragraph("第二段:更多内容")
        d.save(str(f))

        doc = DocumentLoader().load(f)
        assert "第一段" in doc.content
        assert "第二段" in doc.content
        # DOCX 无真实分页 → 估算页码回填，前端溯源与 PDF 表现一致
        assert doc.has_real_pages is False
        assert doc.page_count >= 1
        assert doc.metadata.get("page_count_estimated") == "true"
        assert all(b.page and b.page_estimated for b in doc.blocks)

    def test_estimated_pages_never_exceed_page_count(self, tmp_path):
        from docx import Document

        f = tmp_path / "long.docx"
        d = Document()
        # 约 3700 字 → 估算 4 页；末块必须 <= 4
        for i in range(12):
            d.add_paragraph(f"第{i}段" + "正文内容" * 60)
        d.save(str(f))

        doc = DocumentLoader().load(f)
        page_count = doc.estimated_page_count
        assert page_count == int(doc.metadata["estimated_page_count"])
        for b in doc.blocks:
            assert 1 <= b.page <= page_count
        # 与 1200 字/页 口径自洽（向上取整）
        assert page_count == max(1, -(-len(doc.content) // 1200))

    def test_unsupported_extension(self, tmp_path):
        f = tmp_path / "x.zip"
        f.write_bytes(b"PK\x03\x04")
        with pytest.raises(ValueError, match="不支持的文件类型"):
            DocumentLoader().load(f)

    def test_nonexistent_file(self):
        with pytest.raises(FileNotFoundError):
            DocumentLoader().load("/nonexistent/path/file.txt")

    def test_load_batch_skips_failures(self, tmp_path):
        good = tmp_path / "good.txt"
        good.write_text("ok", encoding="utf-8")
        bad = tmp_path / "bad.zip"  # 不支持的格式

        results = DocumentLoader().load_batch([good, bad])
        # bad 被跳过,只剩 good
        assert len(results) == 1
        assert results[0].filename == "good.txt"


class TestDocxStructure:
    def _build_docx(self, path):
        from docx import Document

        d = Document()
        d.add_heading("第1章 绪论", level=1)
        d.add_paragraph("本文研究仿真系统的结构与功能设计。")
        d.add_heading("1.1 研究背景", level=2)
        d.add_paragraph("传统关键词检索难以理解自然语言提问。")
        table = d.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "模块"
        table.cell(0, 1).text = "职责"
        table.cell(1, 0).text = "解析"
        table.cell(1, 1).text = "PDF/DOCX"
        d.add_paragraph("表后段落，用于验证表格在阅读顺序中的位置。")
        d.save(str(path))

    def test_blocks_and_heading_levels(self, tmp_path):
        f = tmp_path / "s.docx"
        self._build_docx(f)
        doc = DocumentLoader().load(f)

        kinds = [b.kind for b in doc.blocks]
        assert kinds.count("heading") == 2
        assert "table" in kinds

        h1 = [b for b in doc.blocks if b.is_heading and b.level == 1][0]
        assert h1.title == "第1章 绪论"

    def test_body_order_keeps_table_position(self, tmp_path):
        """表格必须出现在"1.1 研究背景"之后、"表后段落"之前"""
        f = tmp_path / "order.docx"
        self._build_docx(f)
        doc = DocumentLoader().load(f)

        texts = [b.text for b in doc.blocks]
        idx_table = next(i for i, t in enumerate(texts) if "解析 | PDF/DOCX" in t)
        idx_before = next(i for i, t in enumerate(texts) if "传统关键词检索" in t)
        idx_after = next(i for i, t in enumerate(texts) if "表后段落" in t)
        assert idx_before < idx_table < idx_after

    def test_content_offsets_match_blocks(self, tmp_path):
        f = tmp_path / "offsets.docx"
        self._build_docx(f)
        doc = DocumentLoader().load(f)
        for b in doc.blocks:
            assert doc.content[b.char_start : b.char_end] == b.text
        assert doc.metadata["heading_count"] == "2"

    def test_toc_entries_are_stripped(self, tmp_path):
        """目录里的条目（Normal 样式）不能被当成真实章节"""
        from docx import Document

        d = Document()
        d.add_heading("目录", level=1)
        for line in ["第1章 绪论", "1.1 研究背景", "1.2 研究意义", "第2章 相关技术"]:
            d.add_paragraph(line)  # Normal 样式，模拟目录条目
        d.add_heading("第1章 绪论", level=1)
        d.add_paragraph("这里是真正的第一章正文。")
        d.add_heading("1.1 研究背景", level=1)
        d.add_paragraph("这里是 1.1 的正文。")
        f = tmp_path / "toc.docx"
        d.save(str(f))

        doc = DocumentLoader().load(f)
        titles = [b.title for b in doc.blocks if b.is_heading]
        assert "目录" not in titles
        # 目录里的 1.2 研究意义 不应残留
        assert "1.2 研究意义" not in titles
        assert titles.count("第1章 绪论") == 1


class TestHeadingDetection:
    def test_chapter_title_is_heading(self):
        from app.core.document_loader import detect_heading_level

        assert detect_heading_level("第4章 系统设计") == 1
        assert detect_heading_level("第 7 章 总结与展望") == 1

    def test_chapter_sentence_is_not_heading(self):
        from app.core.document_loader import detect_heading_level

        # 正文里罗列各章内容的长句，不能当成章节标题
        assert (
            detect_heading_level(
                "第4章给出系统设计；第5章说明系统实现；第6章开展系统测试与评估；第7章"
            )
            is None
        )
        assert detect_heading_level("第5章介绍了相关技术，并对比了两种方案。") is None


class TestPdfHelpers:
    def test_line_grouping_by_doctop(self):
        def ch(text, doctop, x0, size=10.0):
            return {"text": text, "doctop": doctop, "x0": x0, "size": size}

        page = SimpleNamespace(
            chars=[
                ch("标题", 10.0, 50, size=18.0),
                ch("正文", 30.0, 50),
                ch("第一行", 30.1, 70),
                ch("第二行", 60.0, 50),
            ]
        )
        lines = DocumentLoader._pdf_lines(page)
        texts = [t for t, *_ in lines]
        assert texts == ["标题", "正文第一行", "第二行"]
        # 标题行字号更大
        assert lines[0][1] == 18.0
        # 行顶坐标用于判断折行是否属于同一段
        assert lines[1][2] == 30.0

    def test_wrapped_lines_merged_into_paragraph(self):
        def ch(text, doctop, x0, size=10.0):
            return {"text": text, "doctop": doctop, "x0": x0, "size": size}

        # 一段被折成三行，第二行末尾没有句末标点
        page = SimpleNamespace(
            chars=[
                ch("评估指标包括", 100.0, 50),
                ch("Recall@5与答案准确率，", 113.0, 50),
                ch("并与基线对比。", 126.0, 50),
                ch("下一段开始。", 160.0, 50),
            ]
        )
        loader = DocumentLoader()
        lines = DocumentLoader._pdf_lines(page)
        blocks = loader._lines_to_blocks(lines, 1, 10.0, set())
        assert len(blocks) == 2
        assert blocks[0].text == "评估指标包括Recall@5与答案准确率，并与基线对比。"
        assert blocks[1].text == "下一段开始。"

    def test_toc_page_detection(self):
        heading_blocks = [
            Block(text=f"第{i}章 标题", kind="heading", level=1, page=1) for i in range(1, 7)
        ]
        assert DocumentLoader._is_toc_page(heading_blocks) is True
        mixed = heading_blocks[:3] + [Block(text="正文段落", kind="paragraph", page=1)]
        assert DocumentLoader._is_toc_page(mixed) is False

    def test_merge_wrapped_headings(self):
        blocks = [
            Block(text="化工仿真系统的研究与开", kind="heading", level=1, page=1, style="s"),
            Block(text="发", kind="heading", level=1, page=1, style="s"),
            Block(text="1.1 研究背景", kind="heading", level=1, page=1, style="s"),
        ]
        merged = DocumentLoader._merge_wrapped_headings(blocks)
        assert merged[0].text == "化工仿真系统的研究与开发"
        # 有编号的独立标题不能被合并
        assert len(merged) == 2
