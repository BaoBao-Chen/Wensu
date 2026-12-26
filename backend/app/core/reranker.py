"""语义重排 - SiliconFlow /v1/rerank (Qwen/Qwen3-Reranker-8B)

设计要点：
- 只负责"给候选片段打分排序"，不碰向量库、不改文档处理；
- 任何失败（超时、非 200、返回结构异常、鉴权失败）都抛 ``RerankError``，
  由上层决定降级为关键词重排，绝不让请求 500；
- 关键词重排（``KeywordOverlapReranker``）保留为降级与论文对照基线
  （等价于 ``app.core.retriever.Retriever._rerank_with_keyword_overlap`` 的打分方式）。
"""
from __future__ import annotations

import math
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, List, Optional, Sequence, Tuple

from app.config import get_settings
from app.utils.logger import logger


class RerankError(RuntimeError):
    """重排调用失败（超时 / 非 200 / 结构异常 / 鉴权失败）"""


# 连接类故障对外使用的脱敏文案：requests 异常串里带 host/port/URL，
# 绝不进 reason / 落库；原始异常只写日志。
_PUBLIC_CONNECTION_ERROR = "重排序服务连接超时或暂不可用，已降级为关键词检索"


def _is_connection_error(exc: BaseException) -> bool:
    """判断是否为 requests / 网络层连接类异常（超时 / 拒连 / DNS / 代理等）。"""
    try:
        import requests.exceptions as req_exc

        return isinstance(
            exc, (req_exc.RequestException, TimeoutError, OSError, ConnectionError)
        )
    except Exception:  # pragma: no cover - requests 缺失时退化为按类型名判断
        return isinstance(exc, (TimeoutError, OSError, ConnectionError))


@dataclass
class RerankOutcome:
    """一次重排的结果

    ``order`` 为 ``[(原候选下标, 重排得分)]``，已按得分降序；``degraded=True``
    表示语义重排没成功，得分来自关键词重排基线。
    """

    order: List[Tuple[int, float]] = field(default_factory=list)
    model: str = ""
    degraded: bool = False
    reason: str = ""
    latency_ms: float = 0.0
    tokens: int = 0  # P7-rerank: 接口返回的计费 token 数（成本台账用，无则 0）

    def top(self, k: int) -> List[Tuple[int, float]]:
        return self.order[: max(1, k)]


def _norm_keyword(query: str, text: str) -> float:
    """关键词重合度（中文按字、英文按词），与旧 Retriever 的打分方式一致"""
    cn_chars = set(re.findall(r"[一-鿿]", query))
    en_words = {w for w in re.findall(r"[A-Za-z]+", query.lower()) if len(w) > 1}
    total = max(len(cn_chars) + len(en_words), 1)
    text_lower = text.lower()
    cn_overlap = sum(1 for ch in cn_chars if ch in text)
    en_overlap = sum(1 for w in en_words if w in text_lower)
    return (cn_overlap + en_overlap) / total


class BaseReranker:
    """重排器接口"""

    name: str = "base"

    def rerank(
        self, query: str, documents: Sequence[str], top_n: Optional[int] = None
    ) -> RerankOutcome:
        raise NotImplementedError


class KeywordOverlapReranker(BaseReranker):
    """关键词重合度重排：降级路径 + 论文对照基线（E1/E2 用）"""

    name = "keyword_overlap"

    def __init__(self, vector_scores: Optional[Sequence[float]] = None):
        # 传入向量相似度时按 "0.7*向量 + 0.3*关键词" 组合，保持与旧实现可比
        self.vector_scores = list(vector_scores) if vector_scores else None

    def rerank(
        self, query: str, documents: Sequence[str], top_n: Optional[int] = None
    ) -> RerankOutcome:
        scored: List[Tuple[int, float]] = []
        for idx, text in enumerate(documents):
            kw = min(_norm_keyword(query, text), 1.0)
            if self.vector_scores is not None and idx < len(self.vector_scores):
                score = 0.7 * float(self.vector_scores[idx]) + 0.3 * kw
            else:
                score = kw
            scored.append((idx, round(score, 6)))
        scored.sort(key=lambda x: x[1], reverse=True)
        if top_n:
            scored = scored[:top_n]
        return RerankOutcome(
            order=scored, model=self.name, degraded=True, reason="keyword_overlap"
        )


class SiliconFlowReranker(BaseReranker):
    """SiliconFlow 重排接口客户端（OpenAI 之外的原生 /v1/rerank）"""

    name = "siliconflow_rerank"

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        timeout_seconds: float = 8.0,
        max_retries: int = 0,
        client: Optional[Any] = None,
        # P7-rerank 工程优化：默认值与线上现状完全一致，关闭即等价旧行为
        max_chars_per_doc: int = 0,
        batch_size: int = 0,
        concurrency: int = 1,
    ):
        if not api_key or not api_key.strip():
            raise ValueError("重排需要有效的 API Key（RERANK_API_KEY 或 EMBEDDING_API_KEY）")
        self._api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self._client = client  # 测试注入
        # P7-rerank: 单条文档截断字符数（0=不截断）；单请求文档条数（0=全部一批）；
        # 分批并发线程数（1=串行）。三项只影响请求切分与文本长度，不改打分口径。
        self.max_chars_per_doc = int(max_chars_per_doc or 0)
        self.batch_size = int(batch_size or 0)
        self.concurrency = max(1, int(concurrency or 1))

    # ---- P7-rerank 文本截断（纯函数，便于单测）----
    @staticmethod
    def _truncate(text: str, limit: int) -> str:
        if limit <= 0:
            return text
        return text if len(text) <= limit else text[:limit]

    # ---- HTTP ----
    def _post(self, payload: dict) -> dict:
        url = f"{self.base_url}/rerank"
        if self._client is not None:
            resp = self._client.post(
                url,
                json=payload,
                headers={"Authorization": f"Bearer {self._api_key}"},
                timeout=self.timeout_seconds,
            )
        else:  # pragma: no cover - 真实网络路径
            import requests

            resp = requests.post(
                url,
                json=payload,
                headers={"Authorization": f"Bearer {self._api_key}"},
                timeout=self.timeout_seconds,
            )

        status = getattr(resp, "status_code", 200)
        if status != 200:
            raise RerankError(f"重排接口返回 HTTP {status}: {_short(getattr(resp, 'text', ''))}")
        try:
            return resp.json()
        except Exception as exc:  # pragma: no cover
            raise RerankError(f"重排接口返回非 JSON: {exc}") from exc

    def _batch_slices(self, truncated: List[str]) -> List[Tuple[int, List[str]]]:
        if self.batch_size > 0:
            return [
                (i, truncated[i : i + self.batch_size])
                for i in range(0, len(truncated), self.batch_size)
            ]
        return [(0, truncated)] if truncated else []

    def _post_batch(
        self,
        query: str,
        batch: List[str],
        batch_offset: int,
        top_n: Optional[int],
    ) -> Tuple[List[Tuple[int, float]], int]:
        payload: dict = {
            "model": self.model,
            "query": query,
            "documents": batch,
            "return_documents": False,
        }
        if top_n:
            payload["top_n"] = int(top_n)
        data = self._post(payload)
        order = self._parse(data, len(batch), batch_offset)
        tokens = _extract_tokens(data)
        return order, tokens

    def rerank(
        self, query: str, documents: Sequence[str], top_n: Optional[int] = None
    ) -> RerankOutcome:
        if not documents:
            return RerankOutcome(order=[], model=self.model)

        truncated = [
            self._truncate(str(doc), self.max_chars_per_doc) for doc in documents
        ]
        slices = self._batch_slices(truncated)

        started = time.perf_counter()
        last_error: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            try:
                orders: List[Tuple[int, float]] = []
                tokens = 0
                if self.concurrency > 1 and len(slices) > 1:
                    with ThreadPoolExecutor(max_workers=self.concurrency) as executor:
                        futures = [
                            executor.submit(self._post_batch, query, batch, offset, top_n)
                            for offset, batch in slices
                        ]
                        for fut in futures:
                            batch_order, batch_tokens = fut.result()
                            orders.extend(batch_order)
                            tokens += batch_tokens
                else:
                    for offset, batch in slices:
                        batch_order, batch_tokens = self._post_batch(
                            query, batch, offset, top_n
                        )
                        orders.extend(batch_order)
                        tokens += batch_tokens
                orders.sort(key=lambda x: x[1], reverse=True)
                if top_n:
                    orders = orders[: int(top_n)]
                return RerankOutcome(
                    order=orders,
                    model=self.model,
                    latency_ms=(time.perf_counter() - started) * 1000,
                    tokens=tokens,
                )
            except Exception as exc:  # 含 requests 超时 / RerankError
                last_error = exc
                logger.warning(f"重排第 {attempt + 1} 次失败: {exc}")
        if last_error is not None and _is_connection_error(last_error):
            # 连接类异常串带 host/port/URL：对外只给脱敏文案，原始细节已进日志
            raise RerankError(_PUBLIC_CONNECTION_ERROR)
        raise RerankError(str(last_error) if last_error else "重排失败")

    @staticmethod
    def _parse(
        data: dict, n_docs: int, batch_offset: int = 0
    ) -> List[Tuple[int, float]]:
        results = data.get("results")
        if not isinstance(results, list) or not results:
            raise RerankError("重排返回缺少 results 字段")
        order: List[Tuple[int, float]] = []
        for item in results:
            if not isinstance(item, dict):
                raise RerankError("重排返回结构异常")
            idx = item.get("index")
            score = item.get("relevance_score", item.get("score"))
            if not isinstance(idx, int) or not isinstance(score, (int, float)):
                raise RerankError("重排返回缺少 index / relevance_score")
            if idx < 0 or idx >= n_docs:
                raise RerankError(f"重排返回的下标越界: {idx}")
            # 兼容不同服务的量纲：负数视为 0，非 0~1 时做 logits→sigmoid
            val = float(score)
            if val < 0.0 or val > 1.0:
                val = 1.0 / (1.0 + math.exp(-val))
            order.append((batch_offset + idx, round(val, 6)))
        order.sort(key=lambda x: x[1], reverse=True)
        return order


def _short(text: str, limit: int = 160) -> str:
    text = (text or "").replace("\n", " ")
    return text[:limit]


def _extract_tokens(data: dict) -> int:
    """从重排响应里取计费 token；兼容 ``tokens`` 为 dict / 数值 / 缺失三种形态"""
    raw = (data.get("meta") or {}).get("tokens")
    if isinstance(raw, dict):
        return int(raw.get("input_tokens", 0) or 0) + int(raw.get("output_tokens", 0) or 0)
    if isinstance(raw, (int, float)):
        return int(raw)
    return 0


def build_reranker() -> Optional[BaseReranker]:
    """按配置构建语义重排器；未启用或没有密钥时返回 None（上层直接降级）"""
    settings = get_settings()
    if not settings.rerank_enabled:
        logger.info("语义重排未启用（RERANK_ENABLED=false）")
        return None

    api_key = (settings.rerank_api_key or "").strip() or (
        settings.embedding_api_key or ""
    ).strip()
    if not api_key:
        logger.warning("没有可用的重排 API Key，语义重排将降级为关键词重排")
        return None

    return SiliconFlowReranker(
        api_key=api_key,
        base_url=settings.rerank_base_url,
        model=settings.rerank_model,
        timeout_seconds=settings.rerank_timeout_seconds,
        max_retries=settings.rerank_max_retries,
        # P7-rerank 工程优化：默认配置即线上现状；getattr 兼容旧测试桩配置
        max_chars_per_doc=getattr(settings, "rerank_max_chars_per_doc", 0),
        batch_size=getattr(settings, "rerank_batch_size", 0),
        concurrency=getattr(settings, "rerank_concurrency", 1),
    )