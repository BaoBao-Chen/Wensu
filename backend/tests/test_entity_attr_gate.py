"""测试: 第 1 层实体—属性共现核验（确定性，不打网络）"""
from __future__ import annotations

from app.core.entity_attr_gate import (
    EvidenceView,
    check_cooccurrence,
    extract_entities,
    extract_families,
)


def _views(*texts: str) -> list[EvidenceView]:
    return [
        EvidenceView(text=t, doc_id=f"doc{i}", section_title="章节", section_path="路径")
        for i, t in enumerate(texts)
    ]


class TestExtraction:
    def test_spec_family_and_entity(self):
        q = "本文采用水热法制备 TiO2 时使用的水热反应釜型号是哪一款？"
        fam = extract_families(q)
        assert fam and fam[0]["family"] == "spec"
        ents = extract_entities(q)
        assert "水热反应釜" in ents

    def test_income_family(self):
        q = "选择外资或三资企业的大学生，其平均期望月薪是多少？"
        fam = extract_families(q)
        assert fam[0]["family"] == "income"
        ents = extract_entities(q)
        assert any("三资企业" in e or "外资" in e for e in ents)

    def test_category_question_skipped(self):
        # “哪一类”是类别选择，不是价值型属性诉求，本层不触发
        q = "中北大学女生性别角色类型中人数最多的是哪一类？"
        assert extract_families(q) == []

    def test_generic_numeric_family(self):
        q = "现行沙滩排球规则中比赛场地尺寸是多少？"
        fam = extract_families(q)
        assert fam and fam[0]["family"] == "generic"


class TestCooccurrence:
    def test_s16_model_missing_refused(self):
        # S16 型：证据只提到反应釜，没有型号 / 型号串 → 拒答
        q = "本文采用水热法制备 TiO2 时使用的水热反应釜型号是哪一款？"
        views = _views(
            "实验在特制的封闭反应釜中，以水溶液为介质进行水热反应，搅拌数小时后离心收集产物。",
            "TiO2 中空微管的形貌受煅烧温度影响较大。",
        )
        result = check_cooccurrence(q, views, window_chars=40)
        assert result.refused is True
        assert result.skip_reason == "topic_hit_only"
        assert result.entities and result.families == ["spec"]

    def test_s32_cross_tab_missing_refused(self):
        # S32 型：三资企业旁边只有就业比例，月薪分布在另一块且无实体 → 拒答
        q = "选择外资或三资企业的大学生，其平均期望月薪是多少？"
        views = _views(
            "选择外资或三资企业的占 16.4%，选择私营企业的占 4.8%。",
            "图 3.3 期望月薪标准统计图：大学生期望的月薪标准在 4500 元以上的占 14.0%。",
        )
        result = check_cooccurrence(q, views, window_chars=40)
        assert result.refused is True
        assert result.families == ["income"]

    def test_spec_with_model_token_not_refused(self):
        # 可答题：实体旁边出现型号串 → 不拒答
        q = "设计中采用的烧结炉是什么型号？"
        views = _views(
            "设计中烧结所采用的烧结炉是恒力公司生产的 RSK30072 红外烧结炉，具有 7 温区。",
        )
        result = check_cooccurrence(q, views, window_chars=40)
        assert result.refused is False
        assert result.matched, "应至少命中一对实体—规格信号"

    def test_window_too_tight_no_match(self):
        # 实体与型号串距离超过窗口 → 判为无共现
        q = "设计中采用的烧结炉是什么型号？"
        views = _views(
            "烧结炉是关键设备。" + "无关内容" * 20 + "RSK30072 红外烧结炉。",
        )
        tight = check_cooccurrence(q, views, window_chars=10)
        wide = check_cooccurrence(q, views, window_chars=120)
        assert tight.refused is True
        assert wide.refused is False

    def test_value_token_required_flag(self):
        q = "本次网上问卷投放了多少份？"
        views = _views("网络调查问卷采取随机发放形式，通过线上渠道回收有效问卷。")
        off = check_cooccurrence(q, views, window_chars=40, require_value_token=False)
        on = check_cooccurrence(q, views, window_chars=40, require_value_token=True)
        assert off.refused is True and on.refused is True

    def test_no_entity_skip(self):
        q = "本文的研究背景是什么？"
        views = _views("背景部分介绍了研究的由来与意义。")
        result = check_cooccurrence(q, views)
        assert result.refused is False
        assert result.skip_reason in {"no_attribute", "no_entity"}
