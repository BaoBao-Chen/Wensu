"""嵌入向量生成器 - 仅云端 SiliconFlow (OpenAI 兼容 /v1/embeddings)

本模块不再包含本地离线模型实现,也不提供 local / openai 等其他服务商的
回退;只通过 SiliconFlow 的 OpenAI 兼容接口生成向量。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, List, Optional

from app.config import get_settings


class EmbeddingDimensionMismatchError(ValueError):
    """嵌入向量维度与预期不一致时抛出。

    Attributes:
        expected: 预期维度
        actual: 实际(冲突)维度
    """

    def __init__(self, expected: int, actual: int, message: str = ""):
        self.expected = expected
        self.actual = actual
        if not message:
            message = (
                f"嵌入向量维度不一致:预期 {expected} 维,实际 {actual} 维。"
                "处理建议:确认当前 collection 使用的嵌入模型与配置一致;"
                "若更换过嵌入模型或服务商,请清空旧向量库后重新入库;"
                "不要在同一 collection 中混用不同模型产生的向量。"
            )
        super().__init__(message)


class BaseEmbedder(ABC):
    """嵌入器抽象基类"""

    @abstractmethod
    def embed(self, texts: List[str]) -> List[List[float]]:
        """对文本列表生成向量"""

    @abstractmethod
    def embed_query(self, text: str) -> List[float]:
        """对查询生成向量 (某些模型对 query/document 用不同前缀)"""

    @property
    @abstractmethod
    def dimension(self) -> int:
        """向量维度"""


class SiliconFlowEmbedder(BaseEmbedder):
    """通过 OpenAI 兼容协议调用 SiliconFlow 嵌入接口

    - 自动按 ``batch_size`` 分批请求,避免单次请求文本过多
    - 按返回项的 ``index`` 排序,保证输出顺序与输入一致
    - 空输入不发请求;对返回条数、空向量、向量维度做校验
    """

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        dimension: int,
        batch_size: int = 32,
        timeout_seconds: float = 60.0,
        max_retries: int = 2,
        client: Optional[Any] = None,
    ):
        if not api_key or not api_key.strip():
            raise ValueError("SiliconFlow 嵌入器需要有效的 API Key")
        if not model or not model.strip():
            raise ValueError("SiliconFlow 嵌入器需要指定模型名")
        if not base_url or not base_url.strip():
            raise ValueError("SiliconFlow 嵌入器需要指定接口基础地址")

        self.model = model
        self._dimension = dimension
        self.batch_size = max(1, int(batch_size))

        if client is not None:
            # 测试或外部注入的客户端 (如 Mock),不发起真实网络请求
            self._client = client
        else:
            from openai import OpenAI

            # 密钥仅在构造客户端时使用,不保留到实例属性中,避免进入 repr / 日志
            self._client = OpenAI(
                api_key=api_key,
                base_url=base_url,
                timeout=timeout_seconds,
                max_retries=max_retries,
            )

    def _embed_batch(self, batch: List[str]) -> List[List[float]]:
        resp = self._client.embeddings.create(model=self.model, input=batch)

        # 按 item.index 排序,兼容接口返回顺序与输入不一致的情况
        items = sorted(resp.data, key=lambda item: item.index)
        if len(items) != len(batch):
            raise ValueError(
                f"嵌入返回条数不一致:请求 {len(batch)} 条,实际返回 {len(items)} 条"
            )

        vectors: List[List[float]] = []
        for item in items:
            vec = list(item.embedding)
            if not vec:
                raise ValueError("嵌入接口返回了空向量")
            if len(vec) != self._dimension:
                raise EmbeddingDimensionMismatchError(
                    expected=self._dimension, actual=len(vec)
                )
            vectors.append(vec)
        return vectors

    def embed(self, texts: List[str]) -> List[List[float]]:
        if not texts:
            return []

        results: List[List[float]] = []
        for start in range(0, len(texts), self.batch_size):
            batch = texts[start : start + self.batch_size]
            results.extend(self._embed_batch(batch))
        return results

    def embed_query(self, text: str) -> List[float]:
        if not text or not text.strip():
            raise ValueError("查询文本不能为空")
        return self.embed([text])[0]

    @property
    def dimension(self) -> int:
        return self._dimension


def build_embedder() -> BaseEmbedder:
    """根据配置构建嵌入器实例

    仅构建 SiliconFlow 实现;provider 非 ``siliconflow`` 或缺少
    API Key / 模型名 / 接口地址时抛出清晰的 ValueError,绝不回退本地模型。
    """
    settings = get_settings()

    provider = settings.embedding_provider
    if provider != "siliconflow":
        raise ValueError(
            f"当前仅支持 siliconflow 嵌入服务商,配置的 provider={provider!r} 不受支持;"
            "系统不提供 local / openai 等其他回退实现,请检查 EMBEDDING_PROVIDER 配置。"
        )

    if not settings.embedding_api_key.strip():
        raise ValueError(
            "使用 SiliconFlow 嵌入需要配置 EMBEDDING_API_KEY(API Key;密钥不会写入日志)"
        )
    if not settings.embedding_model.strip():
        raise ValueError("嵌入模型名未配置:请检查 EMBEDDING_MODEL")
    if not settings.embedding_base_url.strip():
        raise ValueError("嵌入接口地址未配置:请检查 EMBEDDING_BASE_URL")

    return SiliconFlowEmbedder(
        api_key=settings.embedding_api_key,
        base_url=settings.embedding_base_url,
        model=settings.embedding_model,
        dimension=settings.embedding_dimension,
        batch_size=settings.embedding_batch_size,
        timeout_seconds=settings.embedding_timeout_seconds,
        max_retries=settings.embedding_max_retries,
    )
