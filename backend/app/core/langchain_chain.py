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
        # LLM 调用记账：调用次数 / 输入 token / 输出 token / 推理 token（评测侧汇总费用用）
        self.usage: Dict[str, int] = {
            "calls": 0, "input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0,
        }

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

    @staticmethod
    def _meta_from_message(message: Any) -> Dict[str, Any]:
        """从 AIMessage 提取 token / finish_reason / 推理 token（无分片时记 0，不报错）"""
        meta = getattr(message, "usage_metadata", None) or {}
        details = meta.get("output_token_details") or {}
        response_meta = getattr(message, "response_metadata", None) or {}
        finish = response_meta.get("finish_reason")
        if isinstance(finish, list):
            finish = finish[0] if finish else None
        return {
            "input_tokens": int(meta.get("input_tokens") or 0),
            "output_tokens": int(meta.get("output_tokens") or 0),
            "reasoning_tokens": int(details.get("reasoning_tokens") or 0),
            "finish_reason": finish,
        }

    def _accumulate(self, message: Any) -> None:
        """累计一次 LLM 调用的次数与 token（无 usage 分片时记 0，不报错）"""
        meta = self._meta_from_message(message)
        self.usage["calls"] += 1
        self.usage["input_tokens"] += meta["input_tokens"]
        self.usage["output_tokens"] += meta["output_tokens"]
        self.usage["reasoning_tokens"] += meta["reasoning_tokens"]

    def reset_usage(self) -> None:
        """清零记账（评测分批次时用）"""
        self.usage = {
            "calls": 0, "input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0,
        }

    @staticmethod
    def _is_invalid_generation(text: str, finish_reason: Any) -> bool:
        """空正文，或被 max_tokens 截断（finish_reason=length），记为无效生成"""
        return bool(not (text or "").strip()) or finish_reason == "length"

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
        text, _ = self.invoke_with_meta(evidence, question, history)
        return text

    def invoke_with_meta(
        self,
        evidence: str,
        question: str,
        history: Optional[Sequence[Any]] = None,
    ) -> tuple[str, Dict[str, Any]]:
        """调用链并返回 (正文, 生成元数据)。

        无效生成（空正文 / finish_reason=length）自动重试一次；第二次仍失败记
        ``invalid_generation_failed``，不把模型侧截断当系统答错。元数据含
        ``finish_reason / reasoning_tokens / body_len / attempts / generation_flag``，
        token 为本次尝试累计。
        """
        payload = self._payload(evidence, question, history)
        msg = self._llm_chain().invoke(payload)
        self._accumulate(msg)
        text = self.parser.invoke(msg)
        meta = self._meta_from_message(msg)
        meta["body_len"] = len((text or "").strip())
        meta["attempts"] = 1
        meta["generation_flag"] = "ok"

        if self._is_invalid_generation(text, meta["finish_reason"]):
            msg2 = self._llm_chain().invoke(payload)
            self._accumulate(msg2)
            text2 = self.parser.invoke(msg2)
            meta2 = self._meta_from_message(msg2)
            meta2["body_len"] = len((text2 or "").strip())
            meta["attempts"] = 2
            # 累计两次尝试的 token / 推理 token
            for key in ("input_tokens", "output_tokens", "reasoning_tokens"):
                meta[key] += meta2[key]
            if self._is_invalid_generation(text2, meta2["finish_reason"]):
                meta["generation_flag"] = "invalid_generation_failed"
                text = text2
            else:
                meta["generation_flag"] = "invalid_generation_recovered"
                text = text2
            meta["finish_reason"] = meta2["finish_reason"]
            meta["body_len"] = meta2["body_len"]
        return text, meta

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