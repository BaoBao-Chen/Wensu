"""测试: 重排（SiliconFlow /v1/rerank）与降级"""
from __future__ import annotations

import pytest

from app.core.reranker import (
    KeywordOverlapReranker,
    RerankError,
    SiliconFlowReranker,
    build_reranker,
)


class _FakeResponse:
    def __init__(self, payload, status_code=200, text=""):
        self._payload = payload
        self.status_code = status_code
        self.text = text or ""

    def json(self):
        return self._payload


class _FakeClient:
    def __init__(self, response=None, raises=None):
        self.response = response
        self.raises = raises
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "timeout": timeout})
        if self.raises:
            raise self.raises
        return self.response


def _reranker(client, **kwargs):
    return SiliconFlowReranker(
        api_key="sk-test-rerank",
        base_url="https://api.siliconflow.cn/v1",
        model="Qwen/Qwen3-Reranker-8B",
        client=client,
        **kwargs,
    )


class TestSiliconFlowReranker:
    def test_returns_sorted_scores(self):
        client = _FakeClient(
            _FakeResponse(
                {
                    "results": [
                        {"index": 2, "relevance_score": 0.12},
                        {"index": 0, "relevance_score": 0.93},
                        {"index": 1, "relevance_score": 0.002},
                    ]
                }
            )
        )
        out = _reranker(client).rerank("问题", ["a", "b", "c"], top_n=3)
        assert out.degraded is False
        assert out.order[0] == (0, 0.93)
        assert [i for i, _ in out.order] == [0, 2, 1]
        # 请求体符合 SiliconFlow 约定
        body = client.calls[0]["json"]
        assert body["model"] == "Qwen/Qwen3-Reranker-8B"
        assert body["query"] == "问题"
        assert body["documents"] == ["a", "b", "c"]
        assert body["top_n"] == 3
        assert body["return_documents"] is False

    def test_logits_are_squashed_to_unit_interval(self):
        client = _FakeClient(
            _FakeResponse({"results": [{"index": 0, "relevance_score": 6.0}]})
        )
        out = _reranker(client).rerank("q", ["a"])
        score = out.order[0][1]
        assert 0.99 < score <= 1.0

    def test_http_error_raises_rerank_error(self):
        client = _FakeClient(_FakeResponse({}, status_code=429, text="rate limited"))
        with pytest.raises(RerankError):
            _reranker(client).rerank("q", ["a"])

    def test_timeout_raises_rerank_error(self):
        client = _FakeClient(raises=TimeoutError("read timeout"))
        with pytest.raises(RerankError):
            _reranker(client).rerank("q", ["a"])

    def test_bad_payload_raises(self):
        client = _FakeClient(_FakeResponse({"results": []}))
        with pytest.raises(RerankError):
            _reranker(client).rerank("q", ["a"])
        client = _FakeClient(_FakeResponse({"results": [{"index": 5, "relevance_score": 0.5}]}))
        with pytest.raises(RerankError):
            _reranker(client).rerank("q", ["a"])

    def test_empty_documents_returns_empty(self):
        client = _FakeClient(_FakeResponse({"results": []}))
        out = _reranker(client).rerank("q", [])
        assert out.order == []
        assert client.calls == []


class TestKeywordFallback:
    def test_keyword_overlap_orders_by_relevance(self):
        docs = [
            "本文讨论电机实验系统与数据采集",
            "评估指标包括 Recall@5、答案准确率与 MRR",
        ]
        out = KeywordOverlapReranker().rerank("评估指标 Recall@5", docs)
        assert out.degraded is True
        assert out.order[0][0] == 1

    def test_blends_vector_scores(self):
        out = KeywordOverlapReranker(vector_scores=[0.9, 0.1]).rerank("x", ["a", "b"])
        assert out.order[0][0] == 0
        assert out.order[0][1] == pytest.approx(0.7 * 0.9, abs=1e-6)


class TestBuildReranker:
    def test_returns_none_when_disabled(self, monkeypatch):
        import app.core.reranker as mod

        class _S:
            rerank_enabled = False
            rerank_api_key = "k"
            embedding_api_key = "k"
            rerank_base_url = "https://api.siliconflow.cn/v1"
            rerank_model = "m"
            rerank_timeout_seconds = 3.0
            rerank_max_retries = 0

        monkeypatch.setattr(mod, "get_settings", lambda: _S())
        assert build_reranker() is None

    def test_falls_back_to_embedding_key(self, monkeypatch):
        import app.core.reranker as mod

        class _S:
            rerank_enabled = True
            rerank_api_key = ""
            embedding_api_key = "sk-embedding"
            rerank_base_url = "https://api.siliconflow.cn/v1"
            rerank_model = "Qwen/Qwen3-Reranker-8B"
            rerank_timeout_seconds = 3.0
            rerank_max_retries = 0

        monkeypatch.setattr(mod, "get_settings", lambda: _S())
        reranker = build_reranker()
        assert isinstance(reranker, SiliconFlowReranker)

    def test_no_key_returns_none(self, monkeypatch):
        import app.core.reranker as mod

        class _S:
            rerank_enabled = True
            rerank_api_key = ""
            embedding_api_key = ""
            rerank_base_url = "https://api.siliconflow.cn/v1"
            rerank_model = "m"
            rerank_timeout_seconds = 3.0
            rerank_max_retries = 0

        monkeypatch.setattr(mod, "get_settings", lambda: _S())
        assert build_reranker() is None