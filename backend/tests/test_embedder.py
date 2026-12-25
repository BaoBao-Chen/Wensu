"""测试: SiliconFlow 嵌入器(全部使用 mock 客户端,不发起真实网络请求)"""
from __future__ import annotations

from typing import List
from unittest.mock import MagicMock

import pytest

from app.core.embedder import (
    EmbeddingDimensionMismatchError,
    SiliconFlowEmbedder,
    build_embedder,
)


class _FakeItem:
    def __init__(self, index: int, embedding: List[float]):
        self.index = index
        self.embedding = embedding


class _FakeResp:
    def __init__(self, items: List[_FakeItem]):
        self.data = items


def _make_client(vectors: List[List[float]]) -> MagicMock:
    """按调用顺序为每批返回对应向量的 mock 客户端"""
    client = MagicMock()
    client.embeddings.create.side_effect = [
        _FakeResp([_FakeItem(i, vec) for i, vec in enumerate(batch)])
        for batch in vectors
    ]
    return client


def _make_embedder(
    dimension: int = 8, batch_size: int = 2, client: MagicMock | None = None
) -> SiliconFlowEmbedder:
    return SiliconFlowEmbedder(
        api_key="sk-test",
        base_url="http://localhost:1/v1",
        model="test-embedding-model",
        dimension=dimension,
        batch_size=batch_size,
        client=client,
    )


class TestSiliconFlowEmbedder:
    def test_empty_input_does_not_call_api(self):
        client = MagicMock()
        embedder = _make_embedder(client=client)
        assert embedder.embed([]) == []
        client.embeddings.create.assert_not_called()

    def test_batch_splitting(self):
        # 5 条文本,batch_size=2 → 3 次请求
        vectors = [
            [[0.1] * 8, [0.2] * 8],
            [[0.3] * 8, [0.4] * 8],
            [[0.5] * 8],
        ]
        client = _make_client(vectors)
        embedder = _make_embedder(batch_size=2, client=client)

        result = embedder.embed(["t1", "t2", "t3", "t4", "t5"])
        assert len(result) == 5
        assert client.embeddings.create.call_count == 3
        # 输出顺序与输入对齐
        assert result[0] == [0.1] * 8
        assert result[4] == [0.5] * 8

    def test_results_sorted_by_index(self):
        # 返回顺序被打乱:index=1 在前,index=0 在后,应按 index 归位
        resp = _FakeResp([_FakeItem(1, [0.2] * 8), _FakeItem(0, [0.1] * 8)])
        client = MagicMock()
        client.embeddings.create.return_value = resp
        embedder = _make_embedder(client=client)

        result = embedder.embed(["a", "b"])
        assert result == [[0.1] * 8, [0.2] * 8]

    def test_dimension_mismatch_raises(self):
        # 配置 8 维,接口实际返回 7 维
        resp = _FakeResp([_FakeItem(0, [0.1] * 7)])
        client = MagicMock()
        client.embeddings.create.return_value = resp
        embedder = _make_embedder(dimension=8, client=client)

        with pytest.raises(EmbeddingDimensionMismatchError) as exc:
            embedder.embed(["x"])
        assert exc.value.expected == 8
        assert exc.value.actual == 7

    def test_empty_vector_raises(self):
        resp = _FakeResp([_FakeItem(0, [])])
        client = MagicMock()
        client.embeddings.create.return_value = resp
        embedder = _make_embedder(client=client)

        with pytest.raises(ValueError, match="空向量"):
            embedder.embed(["x"])

    def test_returned_count_mismatch_raises(self):
        # 请求 2 条,接口只返回 1 条
        resp = _FakeResp([_FakeItem(0, [0.1] * 8)])
        client = MagicMock()
        client.embeddings.create.return_value = resp
        embedder = _make_embedder(client=client)

        with pytest.raises(ValueError, match="条数"):
            embedder.embed(["a", "b"])

    def test_embed_query_returns_single_vector(self):
        client = _make_client([[[0.9] * 8]])
        embedder = _make_embedder(client=client)
        vec = embedder.embed_query("查询")
        assert len(vec) == 8

    def test_dimension_property(self):
        assert _make_embedder(dimension=8).dimension == 8


def _fake_settings(**overrides) -> MagicMock:
    settings = MagicMock()
    settings.embedding_provider = "siliconflow"
    settings.embedding_api_key = "sk-test-embedding"
    settings.embedding_model = "test-embedding-model"
    settings.embedding_base_url = "http://localhost:1/v1"
    settings.embedding_dimension = 8
    settings.embedding_batch_size = 32
    settings.embedding_timeout_seconds = 60.0
    settings.embedding_max_retries = 2
    for key, value in overrides.items():
        setattr(settings, key, value)
    return settings


class TestBuildEmbedder:
    def test_build_siliconflow_embedder(self, monkeypatch):
        from app.config import get_settings
        from app.core import embedder as embedder_module

        monkeypatch.setenv("EMBEDDING_PROVIDER", "siliconflow")
        monkeypatch.setenv("EMBEDDING_API_KEY", "sk-test-embedding")
        monkeypatch.setenv("EMBEDDING_BASE_URL", "http://localhost:1/v1")
        monkeypatch.setenv("EMBEDDING_MODEL", "test-embedding-model")
        monkeypatch.setenv("EMBEDDING_DIMENSION", "8")
        get_settings.cache_clear()
        try:
            embedder = build_embedder()
            assert isinstance(embedder, SiliconFlowEmbedder)
            assert embedder.model == "test-embedding-model"
            assert embedder.dimension == 8
        finally:
            get_settings.cache_clear()

    def test_missing_api_key_raises(self, monkeypatch):
        from app.core import embedder as embedder_module

        monkeypatch.setattr(
            embedder_module,
            "get_settings",
            lambda: _fake_settings(embedding_api_key=""),
        )
        with pytest.raises(ValueError, match="API Key"):
            build_embedder()

    def test_reject_non_siliconflow_provider(self, monkeypatch):
        from app.core import embedder as embedder_module

        # 不提供 local / openai 等回退,任何其他 provider 直接拒绝
        monkeypatch.setattr(
            embedder_module,
            "get_settings",
            lambda: _fake_settings(embedding_provider="local"),
        )
        with pytest.raises(ValueError, match="siliconflow"):
            build_embedder()

    def test_no_local_embedder_exported(self):
        import inspect

        import app.core.embedder as module

        # 本地嵌入器与旧 OpenAI 嵌入器均已移除
        assert not hasattr(module, "LocalEmbedder")
        assert not hasattr(module, "OpenAIEmbedder")
        # 模块源码中不得再出现本地模型依赖的导入引用
        assert "sentence_transformers" not in inspect.getsource(module)
