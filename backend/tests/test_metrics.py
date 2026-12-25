"""指标单测（G4-4）：全部手算校验

覆盖 Recall@k / Hit@k / MRR / nDCG@k（章节级与 chunk 级同一套函数），
以及答案侧的关键词覆盖、引用准确率、拒答/误拒率聚合。
"""
from __future__ import annotations

import math

import pytest

from eval.metrics import (
    answer_side_metrics,
    average_metrics,
    citation_accuracy,
    dedup_keep_order,
    evaluate_ranking,
    first_relevant_rank,
    hit_at_k,
    is_keyword_correct,
    keyword_coverage,
    looks_refusal,
    ndcg_at_k,
    recall_at_k,
    reciprocal_rank,
)


class TestRankingMetrics:
    def test_hit_and_recall_single_gold(self):
        ranked = ["a", "b", "c", "d"]
        gold = {"c"}
        assert hit_at_k(ranked, gold, 1) == 0.0
        assert hit_at_k(ranked, gold, 3) == 1.0
        assert recall_at_k(ranked, gold, 3) == 1.0
        assert recall_at_k(ranked, gold, 2) == 0.0

    def test_recall_with_multi_gold(self):
        ranked = ["a", "b", "c", "d"]
        gold = {"b", "d"}
        # 前 3 位命中 1 个 gold -> 1/2
        assert recall_at_k(ranked, gold, 3) == pytest.approx(0.5)
        assert recall_at_k(ranked, gold, 4) == pytest.approx(1.0)
        assert hit_at_k(ranked, gold, 2) == 1.0

    def test_mrr_and_first_rank(self):
        ranked = ["x", "b", "a"]
        gold = {"a"}
        assert reciprocal_rank(ranked, gold) == pytest.approx(1 / 3)
        assert first_relevant_rank(ranked, gold) == 3
        assert reciprocal_rank(["a"], gold) == pytest.approx(1.0)
        assert reciprocal_rank(["x", "y"], gold) == 0.0
        assert first_relevant_rank(["x"], gold) == 0

    def test_ndcg_binary_hand_calc(self):
        # gold 在第 3 位：DCG = 1/log2(4)；IDCG = 1/log2(2) = 1
        ranked = ["x", "y", "a"]
        gold = {"a"}
        expected = (1 / math.log2(4)) / 1.0
        assert ndcg_at_k(ranked, gold, 6) == pytest.approx(expected)
        # k=2 时命中不到 -> 0
        assert ndcg_at_k(ranked, gold, 2) == 0.0

    def test_ndcg_two_gold(self):
        # gold = {a, c}，ranked 前两位恰好是 a、c -> nDCG@2 = 1
        ranked = ["a", "c", "b"]
        gold = {"a", "c"}
        assert ndcg_at_k(ranked, gold, 2) == pytest.approx(1.0)
        # 只有 a 在首位，c 掉到第 4：DCG=(1+1/log2(5))，IDCG=(1+1/log2(3))
        ranked2 = ["a", "b", "x", "c"]
        dcg = 1.0 + 1 / math.log2(5)
        idcg = 1.0 + 1 / math.log2(3)
        assert ndcg_at_k(ranked2, gold, 4) == pytest.approx(dcg / idcg)

    def test_empty_gold_is_zero(self):
        assert hit_at_k(["a"], set(), 5) == 0.0
        assert recall_at_k(["a"], set(), 5) == 0.0
        assert reciprocal_rank(["a"], set()) == 0.0
        assert ndcg_at_k(["a"], set(), 5) == 0.0

    def test_evaluate_ranking_keys(self):
        out = evaluate_ranking(["a", "b"], {"b"}, ks=(1, 3))
        assert set(out) == {
            "first_rank", "mrr", "hit@1", "recall@1", "ndcg@1", "hit@3", "recall@3", "ndcg@3"
        }
        assert out["first_rank"] == 2.0
        assert out["hit@1"] == 0.0 and out["hit@3"] == 1.0

    def test_dedup_keep_order(self):
        assert dedup_keep_order(["b", "a", "b", "", "c", "a"]) == ["b", "a", "c"]


class TestAggregate:
    def test_average_metrics_hand_calc(self):
        rows = [
            {"answerable": True, "mrr": 1.0, "first_rank": 1, "hit@1": 1.0, "recall@1": 1.0, "ndcg@1": 1.0},
            {"answerable": True, "mrr": 0.5, "first_rank": 2, "hit@1": 0.0, "recall@1": 0.0, "ndcg@1": 0.5},
            {"answerable": True, "mrr": 0.0, "first_rank": 0, "hit@1": 0.0, "recall@1": 0.0, "ndcg@1": 0.0},
        ]
        out = average_metrics(rows, ks=(1,))
        assert out["n"] == 3
        assert out["mrr"] == pytest.approx(0.5, abs=1e-4)
        # gold 平均位次只统计命中题： (1+2)/2 = 1.5
        assert out["gold_avg_rank"] == pytest.approx(1.5)
        assert out["gold_miss"] == 1
        assert out["hit@1"] == pytest.approx(1 / 3, abs=1e-4)

    def test_average_metrics_skips_unanswerable(self):
        rows = [
            {"answerable": True, "mrr": 1.0, "first_rank": 1},
            {"answerable": False, "mrr": 0.0, "first_rank": 0},
        ]
        out = average_metrics(rows)
        assert out["n"] == 1
        assert out["mrr"] == 1.0


class TestAnswerMetrics:
    def test_keyword_coverage_and_threshold(self):
        answer = "采用滑动窗口切片，窗口长度 500 字，重叠 50 字。"
        kws = ["500 字", "50 字", "滑动窗口"]
        assert keyword_coverage(answer, kws) == pytest.approx(1.0)
        assert is_keyword_correct(answer, kws)
        assert keyword_coverage("窗口 500 字", kws) == pytest.approx(1 / 3)
        assert not is_keyword_correct("窗口 500 字", kws)

    def test_keyword_coverage_case_and_space_insensitive(self):
        assert keyword_coverage("使用 BM25 与 bge-m3", ["bm25", "BGE-M3"]) == 1.0

    def test_citation_accuracy(self):
        cites = [
            {"doc_id": "doc_01", "section_title": "6.2 系统测试与评估"},
            {"doc_id": "doc_01", "section_title": "摘要"},
        ]
        out = citation_accuracy(cites, ["doc_01"], ["系统测试与评估"])
        assert out["doc_ok"] == 1.0
        assert out["section_ok"] == 1.0
        # 引用跨到了别的文档 -> doc_ok = 0
        bad = citation_accuracy(
            [{"doc_id": "doc_02", "section_title": "摘要"}], ["doc_01"], ["系统测试与评估"]
        )
        assert bad["doc_ok"] == 0.0 and bad["section_ok"] == 0.0
        # 无引用 -> 0
        assert citation_accuracy([], ["doc_01"]) == {"doc_ok": 0.0, "section_ok": 0.0}

    def test_citation_section_matches_with_chapter_prefix(self):
        """gold 带「第2章」前缀、引用只有 section_title 时也应算命中"""
        cites = [
            {
                "doc_id": "doc_01",
                "section_title": "2.2 向量嵌入与相似度检索",
                "section_path": "第2章 相关技术 > 2.2 向量嵌入与相似度检索",
            }
        ]
        out = citation_accuracy(
            cites, ["doc_01"], ["第2章 2.2 向量嵌入与相似度检索"]
        )
        assert out["doc_ok"] == 1.0
        assert out["section_ok"] == 1.0

    def test_answer_side_metrics(self):
        rows = [
            {"answerable": True, "keyword_correct": True, "refused_by": "none",
             "cite_doc_ok": 1.0, "cite_section_ok": 1.0, "latency_ms": 1000},
            {"answerable": True, "keyword_correct": False, "refused_by": "answer",
             "cite_doc_ok": 0.0, "cite_section_ok": 0.0, "latency_ms": 3000},
            {"answerable": False, "keyword_correct": False, "refused_by": "answer",
             "cite_doc_ok": 0.0, "cite_section_ok": 0.0, "latency_ms": 500},
        ]
        out = answer_side_metrics(rows)
        assert out["n_answerable"] == 2 and out["n_unanswerable"] == 1
        assert out["answer_accuracy"] == pytest.approx(0.5)
        # 误拒率按"任一闸"合计；再按闸拆分
        assert out["false_refusal_rate"] == pytest.approx(0.5)
        assert out["gate_false_refusal_rate"] == pytest.approx(0.0)
        assert out["answer_false_refusal_rate"] == pytest.approx(0.5)
        # 不可答题：这一题由模型文本拒答兜住，gate 一次没触发
        assert out["gate_refusal_rate"] == pytest.approx(0.0)
        assert out["answer_refusal_rate"] == pytest.approx(1.0)
        assert out["unanswerable_refusal_accuracy"] == pytest.approx(1.0)
        # A5：无区分度的老字段已删除
        assert "abstention_accuracy" not in out
        assert out["citation_doc_accuracy"] == pytest.approx(0.5)
        assert out["latency_avg_ms"] == pytest.approx(1500.0)

    def test_answer_side_metrics_backward_compatible(self):
        """阶段4 的老记录只有 no_context / refused，也要能算出新三列"""
        rows = [
            {"answerable": True, "keyword_correct": True, "no_context": True},
            {"answerable": False, "keyword_correct": False, "no_context": False,
             "refused": True},
        ]
        out = answer_side_metrics(rows)
        assert out["gate_false_refusal_rate"] == pytest.approx(1.0)
        assert out["gate_refusal_rate"] == pytest.approx(0.0)
        assert out["answer_refusal_rate"] == pytest.approx(1.0)

    def test_looks_refusal(self):
        assert looks_refusal("根据现有资料无法回答。资料中只包含封面信息 [来源 1]")
        assert looks_refusal("抱歉，我在已上传的文档里没有找到能支撑这个问题的内容。")
        assert looks_refusal("资料中未提及该模型的参数量。")
        # 正常回答里出现"未提及"但在后段，不算拒答
        assert not looks_refusal(
            "该论文采用 BGE-large-zh 嵌入模型，输出 1024 维向量；这一点在摘要中明确说明，"
            "但并未提及任何微调细节。"
        )
        assert not looks_refusal("该论文使用滑动窗口切片，窗口 500 字、重叠 50 字。")