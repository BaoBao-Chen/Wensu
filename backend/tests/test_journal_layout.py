"""期刊分支（journal_layout）用例

这些用例锁的是实测踩过的四个坑：
1. 双栏被拼成一行（按 doctop 聚行后左右栏同高）→ 必须在跨中线栏缝处切开；
2. 居中标题带字间距 → 不能按"任意 >6pt 间隙"切，否则标题被拆散、作者与单位交错；
3. 页眉页脚：刊名年卷期、单独页码、CNKI 水印、作者简介、作者名与单位行；
4. 参考文献整段排除（"参考文献"/"［参考文献］"两种写法）。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.core import journal_layout as jl
from app.core.document_loader import DocumentLoader

CORPUS = Path(__file__).resolve().parents[1] / "data" / "corpus" / "theses"


class TestCleanLine:
    @pytest.mark.parametrize(
        "text",
        [
            "-706-",
            "·66·",
            "2010,Vol.18,No.5,705–710",
            "第24卷第4期",
            "AdvancesinPsychologicalScience",
            "内蒙古师范大学学报(教育科学版)",
            "DOI:10.16719/j.cnki.1671-6981.2008.01.021",
            "中图分类号:G44文献标识码:A文章编号:1671-0916(2011)04-0066-03",
            "收稿日期:2011-01-05",
            "基金项目:国家社科基金项目(10BSH034)",
            "作者简介:李海燕(1972-)，女，讲师",
            "(南京师范大学心理学研究所,南京210097)",
            "○李海燕1，马超2",
            # Symbol 字体抽坏出来的公式行（私用区字符）
            "\uf064\uf03d\uf079\uf073(1)",
        ],
    )
    def test_noise_dropped(self, text):
        assert jl.clean_line(text) is None

    @pytest.mark.parametrize(
        "text",
        [
            "具身认知强调身体在认知的实现中发挥着关键作用。",
            # "中心含义"里含"中心"，不能因为"单位关键词"就误删（叶浩生篇实测）
            "摘要具身认知强调身体在认知的实现中发挥着关键作用。其中心含义包括:(1)认知过程",
        ],
    )
    def test_body_kept(self, text):
        assert jl.clean_line(text) == text


class TestHeading:
    @pytest.mark.parametrize(
        "text,level",
        [
            ("一、两个体系", 1),
            ("二、三大理论", 1),
            ("(一)行为主义", 2),
            ("1.1定量的研究方法", 2),
            ("2.1.1单因素实验设计", 3),
            ("1 引言", 1),
            ("摘要", 1),
            ("参考文献", 1),
            ("［参考文献］", 1),
        ],
    )
    def test_levels(self, text, level):
        assert jl.detect_journal_heading(text) == level

    @pytest.mark.parametrize(
        "text",
        [
            "3.20和1.08,对总体方差的解释率分别为53.4%",
            "教育心理学是通过科学方法研究学与教基本规律的科学。",
            "由表2可知，实验组显著高于控制组。",
        ],
    )
    def test_not_heading(self, text):
        assert jl.detect_journal_heading(text) is None


class TestLooksLikeJournal:
    def test_journal_yes(self):
        assert jl.looks_like_journal(6, "摘要 本文讨论…… 关键词 心理学")

    def test_thesis_no_because_chapter(self):
        assert not jl.looks_like_journal(6, "摘要 关键词 第一章 绪论")

    def test_book_no_because_long(self):
        assert not jl.looks_like_journal(80, "摘要 关键词")


@pytest.mark.skipif(
    not (CORPUS / "具身认知_认知心理学的新取向_叶浩生.pdf").exists(),
    reason="语料不入库，缺 PDF 时跳过",
)
class TestRealJournalPdf:
    def test_two_column_reordered_and_refs_dropped(self):
        """叶浩生篇：6 页双栏，摘要必须完整（曾因"中心含义"被当单位行截断）。"""
        doc = DocumentLoader().load(CORPUS / "具身认知_认知心理学的新取向_叶浩生.pdf")
        assert doc.metadata["journal_branch"] == "journal_v1"
        assert int(doc.metadata["journal_two_column_pages"]) >= 5
        assert "其中心含义包括" in doc.content
        assert doc.content.lstrip().startswith("具身认知:认知心理学的新取向")
        # 参考文献整段排除：正文里不应再出现文献条目特征
        assert "参考文献" not in doc.content
        assert "[J]" not in doc.content and "［J］" not in doc.content

    def test_refs_bracket_style_dropped(self):
        """章恩友篇用的是「［参考文献］」，同样要整段排除。"""
        path = CORPUS / "中小学校园欺凌现象的心理学思考_章恩友.pdf"
        doc = DocumentLoader().load(path)
        assert "［参考文献］" not in doc.content
        assert "中国青年报，2016" not in doc.content