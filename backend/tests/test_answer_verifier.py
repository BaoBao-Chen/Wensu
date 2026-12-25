"""测试: 答案校验器（引用合法性 / 支撑度 / 数字核对）"""
from __future__ import annotations

from app.core.answer_verifier import AnswerVerifier, strip_citation_markers

CITATIONS = [
    {"index": 1, "text": "评估指标包括 Recall@5、答案准确率、MRR 与平均响应时间。"},
    {"index": 2, "text": "实验环境的操作系统为 Windows，内存 16GB。"},
]


class TestCitationValidation:
    def test_valid_citation_kept(self):
        answer = "评估指标包括 Recall@5、答案准确率与 MRR [来源 1]"
        result = AnswerVerifier().verify(answer, CITATIONS)
        assert result.citation_indices == [1]
        assert result.invalid_indices == []
        assert "[来源 1]" in result.answer

    def test_invalid_citation_stripped_and_recorded(self):
        answer = "评估指标包括 Recall@5 [来源 1]，另外还有未提供的结论 [来源 7]"
        result = AnswerVerifier().verify(answer, CITATIONS)
        assert result.invalid_indices == [7]
        assert result.stripped_citations == 1
        assert "[来源 7]" not in result.answer
        assert "[来源 1]" in result.answer
        assert "invalid_citations_stripped" in result.notes

    def test_fullwidth_marker_supported(self):
        result = AnswerVerifier().verify("结论【来源 2】", CITATIONS)
        assert result.citation_indices == [2]

    def test_no_citation_flagged_when_evidence_exists(self):
        result = AnswerVerifier().verify("评估指标包括 Recall@5 与 MRR。", CITATIONS)
        assert result.passed is False
        assert "no_citation" in result.notes

    def test_all_citations_stripped_falls_back_to_no_citation(self):
        result = AnswerVerifier().verify("结论 [来源 9]", CITATIONS)
        assert result.invalid_indices == [9]
        assert result.passed is False
        assert "no_citation" in result.notes


class TestSupportScore:
    def test_grounded_answer_passes(self):
        answer = "评估指标包括 Recall@5、答案准确率、MRR 与平均响应时间 [来源 1]"
        result = AnswerVerifier().verify(answer, CITATIONS)
        assert result.support_score >= 0.35
        assert result.passed is True

    def test_off_topic_answer_flagged_low_support(self):
        answer = "电机实验系统采用 LabVIEW 采集电路信号 [来源 1]"
        result = AnswerVerifier().verify(answer, CITATIONS)
        assert result.support_score < 0.35
        assert result.passed is False
        assert "low_support" in result.notes

    def test_unsupported_claims_detected(self):
        answer = "评估指标包括 Recall@5 与 MRR，准确率达到 91.7% [来源 1]"
        result = AnswerVerifier().verify(answer, CITATIONS)
        assert "91.7" in result.unsupported_claims
        assert "unsupported_claims" in result.notes
        metric = result.metric()
        # 字段名统一为 unsupported_claims，不再保留旧名 unsupported_numbers
        assert "unsupported_claims" in metric
        assert "unsupported_numbers" not in metric

    def test_numbers_present_in_evidence_are_ok(self):
        answer = "实验环境内存为 16GB [来源 2]"
        result = AnswerVerifier().verify(answer, CITATIONS)
        assert result.unsupported_claims == []


class TestHelpers:
    def test_strip_citation_markers(self):
        text, indices = strip_citation_markers("甲 [来源 1] 乙【来源 3】")
        assert indices == [1, 3]
        assert "[来源" not in text and "【来源" not in text