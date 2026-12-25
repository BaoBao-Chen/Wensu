"""LLM 客户端 - 兼容 OpenAI 协议 (DeepSeek / 通义千问 / 智谱 / Ollama)"""
from __future__ import annotations

from typing import AsyncIterator, Iterator, List, Optional

from tenacity import retry, stop_after_attempt, wait_exponential

from app.config import get_settings
from app.utils.logger import logger


class ChatMessage:
    """简易聊天消息封装"""

    def __init__(self, role: str, content: str):
        if role not in {"system", "user", "assistant"}:
            raise ValueError(f"非法角色: {role}")
        self.role = role
        self.content = content

    def to_dict(self) -> dict:
        return {"role": self.role, "content": self.content}


class LLMClient:
    """统一 LLM 调用入口

    支持任何兼容 OpenAI Chat Completions 协议的服务:
    - DeepSeek: https://api.deepseek.com/v1
    - 通义千问 DashScope: https://dashscope.aliyuncs.com/compatible-mode/v1
    - 智谱 GLM: https://open.bigmodel.cn/api/paas/v4
    - 本地 Ollama: http://localhost:11434/v1
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ):
        from openai import OpenAI

        settings = get_settings()
        self.api_key = api_key or settings.llm_api_key
        self.base_url = base_url or settings.llm_base_url
        self.model = model or settings.llm_model
        self.temperature = (
            temperature if temperature is not None else settings.llm_temperature
        )
        self.max_tokens = max_tokens or settings.llm_max_tokens

        self.client = OpenAI(api_key=self.api_key, base_url=self.base_url, timeout=60.0)
        logger.info(
            f"LLMClient 初始化: model={self.model}, base_url={self.base_url}"
        )

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        reraise=True,
    )
    def chat(self, messages: List[ChatMessage], **kwargs) -> str:
        """同步对话,返回完整文本"""
        resp = self.client.chat.completions.create(
            model=self.model,
            messages=[m.to_dict() for m in messages],
            temperature=kwargs.get("temperature", self.temperature),
            max_tokens=kwargs.get("max_tokens", self.max_tokens),
            stream=False,
        )
        return resp.choices[0].message.content or ""

    def chat_stream(self, messages: List[ChatMessage], **kwargs) -> Iterator[str]:
        """流式对话,逐 token 返回"""
        stream = self.client.chat.completions.create(
            model=self.model,
            messages=[m.to_dict() for m in messages],
            temperature=kwargs.get("temperature", self.temperature),
            max_tokens=kwargs.get("max_tokens", self.max_tokens),
            stream=True,
        )
        for chunk in stream:
            delta = chunk.choices[0].delta
            content = getattr(delta, "content", None)
            if content:
                yield content


def build_llm_client() -> LLMClient:
    """根据全局配置构建 LLM 客户端"""
    return LLMClient()
