"""LangChain LCEL 编排

链路：检索结果 → 证据块拼装 → ChatPromptTemplate → ChatOpenAI(DeepSeek) → 文本/流

约束：
- ``RAGEngine`` 的对外签名与 SSE 事件格式保持不变，前端零改动；
- LLM 走项目既有 DeepSeek 配置（``LLM_BASE_URL`` / ``LLM_API_KEY`` / ``LLM_MODEL``）；
- 不引入 ``langchain-chroma``，向量库仍是自研 ``ChromaVectorStore``。
"""
from __future__ import annotations

import re
from typing import Any, AsyncIterator, Dict, Iterator, List, Optional, Sequence

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder

from app.config import get_settings
from app.core.langchain_retriever import EvidenceChunk
from app.core.prompt_manager import PromptManager
from app.utils.logger import logger

# string.Template 的 $var 占位 → ChatPromptTemplate 的 {var}
_DOLLAR_VAR = re.compile(r"\$(\w+)")


def to_lc_template(text: str) -> str:
    """把 prompt 文件里的 ``$var`` 占位改写成 LCEL 的 ``{var}``"""
    return _DOLLAR_VAR.sub(lambda m: "{" + m.group(1) + "}", text)


def build_evidence_block(chunks: Sequence[EvidenceChunk]) -> str:
    """把证据片段拼成带锚点的上下文块（编号与 [来源 X] 对齐）"""
    parts: List[str] = []
    for chunk in chunks:
        anchor_bits = []
        if chunk.section_path:
            anchor_bits.append(f"章节: {chunk.section_path}")
        if chunk.page_start:
            page = (
                f"第 {chunk.page_start} 页"
                if chunk.page_end in (None, chunk.page_start)
                else f"第 {chunk.page_start}-{chunk.page_end} 页"
            )
            anchor_bits.append(page)
        if chunk.doc_id:
            anchor_bits.append(f"文档: {chunk.doc_id}")
        header = "｜".join(anchor_bits)
        parts.append(
            f"[资料 {chunk.index}]" + (f" {header}" if header else "") + f"\n{chunk.text}"
        )
    return "\n\n".join(parts)


class RagChain:
    """LCEL RAG 链的薄封装（同步 + 异步流式）"""

    def __init__(
        self,
        prompt_manager: Optional[PromptManager] = None,
        llm: Optional[BaseChatModel] = None,
    ):
        self.settings = get_settings()
        self.prompt_manager = prompt_manager or PromptManager(prompts_dir="prompts")
        self._llm = llm
        # LLM 调用记账：调用次数 / 输入 token / 输出 token（评测侧汇总费用用）
        self.usage: Dict[str, int] = {"calls": 0, "input_tokens": 0, "output_tokens": 0}

        system_text = self.prompt_manager.get("rag_qa_system")
        human_text = to_lc_template(self.prompt_manager.get("rag_qa"))
        self.prompt = ChatPromptTemplate.from_messages(
            [
                ("system", system_text),
                MessagesPlaceholder("history", optional=True),
                ("human", human_text),
            ]
        )
        self.parser = StrOutputParser()

    # ---- LLM ----
    @property
    def llm(self) -> BaseChatModel:
        if self._llm is None:
            self._llm = self._build_llm()
        return self._llm

    def _build_llm(self) -> BaseChatModel:
        from langchain_openai import ChatOpenAI

        settings = self.settings
        kwargs: Dict[str, Any] = dict(
            model=settings.llm_model,
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url,
            temperature=settings.llm_temperature,
            max_tokens=settings.llm_max_tokens,
            timeout=60.0,
            max_retries=2,
        )
        try:
            # DeepSeek 等兼容服务不返回 usage 分片，关掉可避免个别版本的告警
            return ChatOpenAI(stream_usage=False, **kwargs)
        except TypeError:  # pragma: no cover - 老版本不支持该参数
            return ChatOpenAI(**kwargs)

    def chain(self):
        """LCEL 链：prompt → llm → 文本"""
        return self.prompt | self.llm | self.parser

    def _llm_chain(self):
        """不带输出解析器的链：保留 AIMessage 以便读取 usage 记账"""
        return self.prompt | self.llm

    def _accumulate(self, message: Any) -> None:
        """累计一次 LLM 调用的次数与 token（无 usage 分片时记 0，不报错）"""
        meta = getattr(message, "usage_metadata", None) or {}
        self.usage["calls"] += 1
        self.usage["input_tokens"] += int(meta.get("input_tokens") or 0)
        self.usage["output_tokens"] += int(meta.get("output_tokens") or 0)

    def reset_usage(self) -> None:
        """清零记账（评测分批次时用）"""
        self.usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0}

    # ---- 消息组装 ----
    def _payload(
        self,
        evidence: str,
        question: str,
        history: Optional[Sequence[Any]] = None,
    ) -> Dict[str, Any]:
        return {
            "context": evidence,
            "question": question,
            "history": _to_messages(history),
        }

    # ---- 调用 ----
    def invoke(
        self,
        evidence: str,
        question: str,
        history: Optional[Sequence[Any]] = None,
    ) -> str:
        msg = self._llm_chain().invoke(self._payload(evidence, question, history))
        self._accumulate(msg)
        return self.parser.invoke(msg)

    def stream(
        self,
        evidence: str,
        question: str,
        history: Optional[Sequence[Any]] = None,
    ) -> Iterator[str]:
        for chunk in self._llm_chain().stream(
            self._payload(evidence, question, history)
        ):
            self._accumulate(chunk)
            text = self.parser.invoke(chunk)
            if text:
                yield text

    async def astream(
        self,
        evidence: str,
        question: str,
        history: Optional[Sequence[Any]] = None,
    ) -> AsyncIterator[str]:
        async for chunk in self._llm_chain().astream(
            self._payload(evidence, question, history)
        ):
            self._accumulate(chunk)
            text = await self.parser.ainvoke(chunk)
            if text:
                yield text


def _to_messages(history: Optional[Sequence[Any]]) -> List[BaseMessage]:
    """把项目里的 ChatMessage / dict 历史转成 LangChain 消息"""
    if not history:
        return []
    messages: List[BaseMessage] = []
    for item in history:
        role = getattr(item, "role", None) or (item.get("role") if isinstance(item, dict) else None)
        content = getattr(item, "content", None) or (
            item.get("content") if isinstance(item, dict) else None
        )
        if not content:
            continue
        if role == "assistant":
            messages.append(AIMessage(content=str(content)))
        elif role == "system":
            messages.append(HumanMessage(content=f"[系统提示] {content}"))
        else:
            messages.append(HumanMessage(content=str(content)))
    return messages


def build_rag_chain(llm: Optional[BaseChatModel] = None) -> RagChain:
    chain = RagChain(llm=llm)
    logger.info(
        f"LangChain 链就绪: model={chain.settings.llm_model}, "
        f"base_url={chain.settings.llm_base_url}"
    )
    return chain