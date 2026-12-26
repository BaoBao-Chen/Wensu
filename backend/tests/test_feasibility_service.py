"""测试: 文档可比性判断服务（全部打桩，不触网 / 不接真实语料）

覆盖：
- 三信号合成分计算与默认权重
- 学科打标失败（degraded）时按剩余信号重归一化权重
- 学科匹配分矩阵（l2 相同 / l1 相同 / 相近大类 / 其余 / 标签缺失）
- 术语 2-gram Jaccard、主题余弦钳制
- 中文 reason 生成（可比 / 不可比 / 降级备注 / 标签缺失分支）
- judge 入参校验（同 id 400、空 id 400、未知文档 404）与阈值边界
- 接口层 200 / 400 / 404 映射
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

from app.services.feasibility_service import (
    FeasibilityNotFoundError,
    FeasibilityService,
    FeasibilityValidationError,
    build_reason,
    compose_score,
    discipline_score,
    get_feasibility_service,
    term_overlap_score,
    topic_cosine_score,
)


# ============================================================
# 信号合成
# ============================================================


class TestComposeScore:
    def test_default_weights_all_available(self):
        signals = {"topic_cosine": 0.8, "discipline_match": 1.0, "term_overlap": 0.4}
        score, weights, missing = compose_score(signals)
        assert score == pytest.approx(0.78, abs=1e-4)
        assert missing == []
        assert weights == pytest.approx(
            {"topic_cosine": 0.5, "discipline_match": 0.3, "term_overlap": 0.2}, abs=1e-4
        )

    def test_degraded_renormalizes_over_available_signals(self):
        # 学科信号不可用：cos / overlap 权重按 0.5 : 0.2 重归一化
        signals = {"topic_cosine": 0.8, "discipline_match": None, "term_overlap": 0.4}
        score, weights, missing = compose_score(signals)
        assert missing == ["discipline_match"]
        # 归一化后权重：0.5/0.7、0.2/0.7
        assert weights["topic_cosine"] == pytest.approx(0.5 / 0.7, abs=1e-4)
        assert weights["term_overlap"] == pytest.approx(0.2 / 0.7, abs=1e-4)
        # (0.5*0.8 + 0.2*0.4) / 0.7
        assert score == pytest.approx(0.48 / 0.7, abs=1e-4)

    def test_all_missing_returns_zero(self):
        score, weights, missing = compose_score(
            {"topic_cosine": None, "discipline_match": None, "term_overlap": None}
        )
        assert score == 0.0
        assert weights == {}
        assert set(missing) == {"topic_cosine", "discipline_match", "term_overlap"}

    def test_custom_weights(self):
        signals = {"topic_cosine": 0.5, "term_overlap": 0.5}
        score, weights, _ = compose_score(signals, weights={"topic_cosine": 0.6, "term_overlap": 0.4})
        assert score == pytest.approx(0.5, abs=1e-4)
        assert weights == pytest.approx({"topic_cosine": 0.6, "term_overlap": 0.4}, abs=1e-4)


# ============================================================
# 学科匹配
# ============================================================


class TestDisciplineScore:
    def test_l2_equal(self):
        a = {"l1": "教育学", "l2": "教育心理学"}
        b = {"l1": "教育学", "l2": "教育心理学"}
        assert discipline_score(a, b) == 1.0

    def test_l1_equal_l2_different(self):
        a = {"l1": "心理学", "l2": "认知心理学"}
        b = {"l1": "心理学", "l2": "社会心理学"}
        assert discipline_score(a, b) == 0.7

    def test_close_pair(self):
        a = {"l1": "教育学", "l2": "高等教育"}
        b = {"l1": "心理学", "l2": "发展心理"}
        assert discipline_score(a, b) == 0.35
        c = {"l1": "机械工程", "l2": "辊弯成型"}
        d = {"l1": "材料科学", "l2": "纳米材料"}
        assert discipline_score(c, d) == 0.35

    def test_unrelated(self):
        a = {"l1": "机械工程", "l2": "辊弯成型"}
        b = {"l1": "心理学", "l2": "认知心理"}
        assert discipline_score(a, b) == 0.0

    def test_missing_tag_is_none(self):
        assert discipline_score(None, {"l1": "心理学"}) is None
        assert discipline_score({"l1": "心理学"}, None) is None
        assert discipline_score(None, None) is None


# ============================================================
# 术语重合 / 主题余弦
# ============================================================


class TestTermOverlap:
    def test_jaccard(self):
        a = ["教育心理学", "学习倦怠 大学生"]
        b = ["教育心理学", "大学生 学习投入"]
        score = term_overlap_score(a, b)
        assert 0.0 < score < 1.0

    def test_empty_side_is_zero(self):
        assert term_overlap_score([], ["教育心理学"]) == 0.0
        assert term_overlap_score(["教育心理学"], []) == 0.0

    def test_punctuation_and_digits_dropped(self):
        # 标点 / 空白 / 纯数字不参与 2-gram
        a = ["大学生 123 学习倦怠！"]
        b = ["大学生 学习倦怠"]
        assert term_overlap_score(a, b) == pytest.approx(1.0, abs=1e-4)


class TestTopicCosine:
    def test_dot_product(self):
        assert topic_cosine_score([1.0, 0.0], [1.0, 0.0]) == 1.0

    def test_negative_clamped_to_zero(self):
        assert topic_cosine_score([1.0, 0.0], [-1.0, 0.0]) == 0.0

    def test_missing_or_mismatch_dimension_zero(self):
        assert topic_cosine_score(None, [1.0]) == 0.0
        assert topic_cosine_score([1.0, 0.0], [1.0]) == 0.0


# ============================================================
# reason 生成
# ============================================================


class TestBuildReason:
    def test_feasible_same_group(self):
        reason = build_reason(
            feasible=True, cos=0.71, disc_score=1.0, overlap=0.34,
            tag_a={"l1": "教育学", "l2": "教育心理学"},
            tag_b={"l1": "教育学", "l2": "教育心理学"},
            degraded=False,
        )
        assert "两篇同属教育学（教育心理学）" in reason
        assert "主题重合度 0.71" in reason
        assert "术语重合 0.34" in reason
        assert "可以对比" in reason

    def test_infeasible_different_l1(self):
        reason = build_reason(
            feasible=False, cos=0.08, disc_score=0.0, overlap=0.05,
            tag_a={"l1": "机械工程", "l2": "辊弯成型"},
            tag_b={"l1": "心理学", "l2": "认知心理学"},
            degraded=False,
        )
        assert "分别属于机械工程与心理学" in reason
        assert "主题重合度 0.08" in reason
        assert "不具备可比性" in reason

    def test_degraded_suffix(self):
        reason = build_reason(
            feasible=True, cos=0.6, disc_score=None, overlap=0.3,
            tag_a=None, tag_b=None, degraded=True,
        )
        assert "学科标签暂不可用" in reason

    def test_tags_missing_branch(self):
        reason = build_reason(
            feasible=False, cos=0.2, disc_score=None, overlap=0.1,
            tag_a=None, tag_b=None, degraded=False,
        )
        assert "主题重合度 0.20" in reason
        assert "不具备可比性" in reason

    def test_tier_full_match_1_0(self):
        reason = build_reason(
            feasible=True, cos=0.71, disc_score=1.0, overlap=0.34,
            tag_a={"l1": "教育学", "l2": "教育心理学"},
            tag_b={"l1": "教育学", "l2": "教育心理学"},
            degraded=False,
        )
        assert "两篇同属教育学（教育心理学）" in reason
        assert "可以对比" in reason
        # 全同学科不得出现“教育学 与 教育学”式自相矛盾
        assert "教育学 与 教育学" not in reason

    def test_tier_same_l1_diff_l2_0_7(self):
        reason = build_reason(
            feasible=False, cos=0.6638, disc_score=0.7, overlap=0.0299,
            tag_a={"l1": "心理学", "l2": "社会心理学"},
            tag_b={"l1": "心理学", "l2": "认知心理学"},
            degraded=False,
        )
        assert "两篇同属心理学，但分属不同方向（社会心理学 / 认知心理学）" in reason
        # 同学科簇不可比：主因归主题 / 术语不足，不归学科不同
        assert "主题重合度 0.66" in reason
        assert "术语重合 0.03" in reason
        assert "不足" in reason
        assert "学科方向不同" not in reason
        assert "心理学与心理学" not in reason

    def test_tier_close_l1_same_l2_0_35(self):
        reason = build_reason(
            feasible=False, cos=0.5, disc_score=0.35, overlap=0.1,
            tag_a={"l1": "教育学", "l2": "教育心理学"},
            tag_b={"l1": "心理学", "l2": "教育心理学"},
            degraded=False,
        )
        assert "两篇分属教育学与心理学，方向相近（教育心理学）" in reason
        assert "学科方向不同" in reason

    def test_tier_cross_l1_0_0(self):
        reason = build_reason(
            feasible=False, cos=0.08, disc_score=0.0, overlap=0.05,
            tag_a={"l1": "机械工程", "l2": "辊弯成型"},
            tag_b={"l1": "心理学", "l2": "认知心理学"},
            degraded=False,
        )
        assert "两篇分别属于机械工程与心理学" in reason
        assert "学科方向不同" in reason


# ============================================================
# judge 主流程（产物打桩）
# ============================================================


def _artifact(doc_id: str, tags: Dict[str, Any], centroid: List[float], title: str) -> Dict[str, Any]:
    return {
        "doc_id": doc_id,
        "path": f"/fake/{doc_id}.pdf",
        "title": title,
        "abstract": "测试摘要。",
        "centroid": centroid,
        "section_titles": ["研究对象", "研究方法"],
        "tags": tags,
    }


def _make_stub_service(tmp_path: Path, threshold: float = 0.55) -> FeasibilityService:
    service = FeasibilityService(cache_dir=tmp_path / "cache", threshold=threshold)
    a = tmp_path / "a.pdf"
    b = tmp_path / "b.pdf"
    a.write_text("x", encoding="utf-8")
    b.write_text("x", encoding="utf-8")
    service._path_index = {"doc_a": a, "doc_b": b}
    return service


class TestJudgeValidation:
    def test_same_id_raises_400(self, tmp_path):
        service = _make_stub_service(tmp_path)
        with pytest.raises(FeasibilityValidationError):
            service.judge("doc_a", "doc_a")

    def test_empty_id_raises_400(self, tmp_path):
        service = _make_stub_service(tmp_path)
        with pytest.raises(FeasibilityValidationError):
            service.judge("  ", "doc_b")

    def test_unknown_doc_raises_404(self, tmp_path):
        service = _make_stub_service(tmp_path)
        with pytest.raises(FeasibilityNotFoundError):
            service.judge("ghost_a", "doc_b")


class TestJudgeFlow:
    def test_happy_path_stubbed_artifacts(self, tmp_path):
        service = _make_stub_service(tmp_path)
        art_a = _artifact(
            "doc_a",
            {"l1": "教育学", "l2": "教育心理学", "keywords": ["学习倦怠", "大学生"]},
            [0.7071, 0.7071],
            "大学生学习倦怠研究",
        )
        art_b = _artifact(
            "doc_b",
            {"l1": "教育学", "l2": "教育心理学", "keywords": ["学习投入", "大学生"]},
            [0.7071, 0.7071],
            "大学生学习投入研究",
        )
        service._prepare_artifact = lambda doc_id, path: art_a if doc_id == "doc_a" else art_b  # type: ignore[method-assign]

        result = service.judge("doc_a", "doc_b")

        assert result["signals_version"] == "v1"
        assert result["degraded"] is False
        assert result["threshold"] == pytest.approx(0.55)
        assert set(result["components"].keys()) >= {
            "topic_cosine", "discipline_match", "term_overlap", "discipline", "effective_weights",
        }
        assert result["components"]["discipline"]["left"]["l1"] == "教育学"
        assert result["components"]["discipline"]["right"]["l1"] == "教育学"
        assert result["components"]["discipline_match"] == 1.0
        # 同向量 → 主题余弦 1.0；合成分高于阈值
        assert result["components"]["topic_cosine"] == pytest.approx(1.0, abs=1e-4)
        assert result["feasible"] is True
        assert "可以对比" in result["reason"]

    def test_degraded_when_tag_missing(self, tmp_path):
        service = _make_stub_service(tmp_path)
        art_a = _artifact("doc_a", None, [0.9, 0.1], "甲")
        art_b = _artifact("doc_b", None, [0.2, 0.9], "乙")
        service._prepare_artifact = lambda doc_id, path: art_a if doc_id == "doc_a" else art_b  # type: ignore[method-assign]

        result = service.judge("doc_a", "doc_b")

        assert result["degraded"] is True
        assert result["components"]["discipline_match"] is None
        # 降级后只保留 cos / overlap 的归一化权重
        assert set(result["components"]["effective_weights"].keys()) == {
            "topic_cosine", "term_overlap",
        }
        assert "学科标签暂不可用" in result["reason"]

    def test_threshold_boundary_score_equals_threshold(self, tmp_path):
        # 分数恰好等于阈值：>= 判为可比
        service = _make_stub_service(tmp_path, threshold=0.5)
        art_a = _artifact("doc_a", {"l1": "心理学", "l2": "认知"}, [1.0, 0.0], "甲")
        art_b = _artifact("doc_b", {"l1": "心理学", "l2": "认知"}, [1.0, 0.0], "乙")
        service._prepare_artifact = lambda doc_id, path: art_a if doc_id == "doc_a" else art_b  # type: ignore[method-assign]
        result = service.judge("doc_a", "doc_b")
        assert result["score"] >= 0.5
        assert result["feasible"] is True

    def test_low_score_infeasible(self, tmp_path):
        service = _make_stub_service(tmp_path, threshold=0.55)
        art_a = _artifact(
            "doc_a", {"l1": "机械工程", "l2": "辊弯成型"}, [1.0, 0.0], "甲",
        )
        art_b = _artifact(
            "doc_b", {"l1": "心理学", "l2": "认知心理学"}, [0.0, 1.0], "乙",
        )
        service._prepare_artifact = lambda doc_id, path: art_a if doc_id == "doc_a" else art_b  # type: ignore[method-assign]
        result = service.judge("doc_a", "doc_b")
        assert result["feasible"] is False
        assert "不具备可比性" in result["reason"]


# ============================================================
# 接口层
# ============================================================


class TestFeasibilityRoute:
    def _client(self, service: FeasibilityService) -> TestClient:
        from app import main as app_main

        app_main.app.dependency_overrides[get_feasibility_service] = lambda: service
        return TestClient(app_main.app)

    def _reset(self) -> None:
        from app import main as app_main

        app_main.app.dependency_overrides = {}

    def test_post_feasibility_200(self, tmp_path):
        service = _make_stub_service(tmp_path)
        art_a = _artifact(
            "doc_a", {"l1": "教育学", "l2": "教育心理学"}, [0.7071, 0.7071], "甲",
        )
        art_b = _artifact(
            "doc_b", {"l1": "教育学", "l2": "教育心理学"}, [0.7071, 0.7071], "乙",
        )
        service._prepare_artifact = lambda doc_id, path: art_a if doc_id == "doc_a" else art_b  # type: ignore[method-assign]
        client = self._client(service)
        try:
            resp = client.post("/api/compare/feasibility", json={"left_doc_id": "doc_a", "right_doc_id": "doc_b"})
            assert resp.status_code == 200
            body = resp.json()
            assert body["signals_version"] == "v1"
            assert "feasible" in body and "score" in body and "reason" in body
        finally:
            self._reset()

    def test_post_feasibility_400_same_id(self, tmp_path):
        service = _make_stub_service(tmp_path)
        client = self._client(service)
        try:
            resp = client.post("/api/compare/feasibility", json={"left_doc_id": "doc_a", "right_doc_id": "doc_a"})
            assert resp.status_code == 400
        finally:
            self._reset()

    def test_post_feasibility_404_unknown(self, tmp_path):
        service = _make_stub_service(tmp_path)
        client = self._client(service)
        try:
            resp = client.post("/api/compare/feasibility", json={"left_doc_id": "ghost", "right_doc_id": "doc_b"})
            assert resp.status_code == 404
        finally:
            self._reset()
