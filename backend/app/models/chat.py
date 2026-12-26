"""对话相关 Pydantic 模型"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator

# C0 控制字符（保留 \t \n \r）；NUL 字节会在 SQLite C 层截断正文，必须剔除
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def sanitize_text(value: Optional[str]) -> str:
    """剔除 NUL 与其他危险 C0 控制字符（保留 \\t \\n \\r）；None 视为空串。"""
    if value is None:
        return ""
    return _CONTROL_CHAR_RE.sub("", str(value))


class ChatMessageModel(BaseModel):
    role: str = Field(..., description="角色: system | user | assistant")
    content: str = Field(..., description="消息内容")


class ChatRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=2000, description="用户问题")

    @field_validator("question")
    @classmethod
    def _reject_blank_question(cls, value: str) -> str:
        """剔除控制字符后，纯空白（空格 / Tab / 换行 / 全角空格 / 混合）判空 422。"""
        cleaned = sanitize_text(value)
        if not cleaned.strip():
            raise ValueError("问题不能为空")
        return cleaned
    collection: Optional[str] = Field(None, description="知识库名,留空使用默认")
    history: Optional[List[ChatMessageModel]] = Field(
        default=None, description="对话历史 (可选)"
    )
    stream: bool = Field(default=False, description="是否流式返回")
    conversation_id: Optional[str] = Field(
        default=None,
        description="阶段3：会话 ID；为空时复用/新建会话并回传 ID（不影响原有调用）",
    )
    session_key: Optional[str] = Field(
        default=None,
        description=(
            "阶段3.1：客户端稳定标识（如前端固定 UUID）。未传 conversation_id 时，"
            "同一 session_key 在 CONVERSATION_REUSE_WINDOW_MINUTES 内复用最近会话；"
            "留空则由 UA + 客户端 IP + collection 哈希生成"
        ),
    )
    doc_ids: Optional[List[str]] = Field(
        default=None,
        description=(
            "限定检索范围的文档 ID 列表；四层检索（向量召回 / 证据救援 / "
            "章节通道 / 跨文档分组）都按此集合过滤。空列表或 None 表示全库"
        ),
    )
    deep: bool = Field(
        default=False,
        description="深度检索：召回候选数与重排保留条数放宽，真实改变 top_k / rerank_top_k",
    )
    force_cite: bool = Field(
        default=True,
        description="强制溯源：false 时不做强制逐句角标 / claim 核验",
    )
    new_conversation: bool = Field(
        default=False,
        description=(
            "Q-01：显式声明'这是一次新对话'。true 时跳过 session_key 复用窗口与首问去重，"
            "一律新建会话（/chat/new 首问必须走这条，不能并进上一条会话）"
        ),
    )
    replace_message_id: Optional[str] = Field(
        default=None,
        description=(
            "Q-02：重新生成时传被替换的 assistant 消息 id。给定时原地覆盖该轮答案，"
            "不再追加一条重复的 user+assistant，会话内不产生重复 turn"
        ),
    )


class FeedbackRequest(BaseModel):
    """消息反馈（C-05）：1 赞同 / -1 反对 / 0 撤销评价"""

    feedback: int = Field(..., ge=-1, le=1, description="1 赞同 / -1 反对 / 0 撤销")


class CitationModel(BaseModel):
    index: int
    source: str
    text_snippet: str
    score: float
    # 锚点字段（阶段2 起提供；老前端只读前四个字段，不受影响）
    doc_id: str = ""
    doc_name: str = ""
    section_id: str = ""
    section_title: str = ""
    section_path: str = ""
    page_start: Optional[int] = None
    page_end: Optional[int] = None
    chunk_id: str = ""
    vector_score: Optional[float] = None


class ChatResponse(BaseModel):
    question: str
    answer: str
    citations: List[CitationModel]
    no_context: bool = False
    collection: str
    verification: Optional[Dict[str, Any]] = None
    retrieval: Optional[Dict[str, Any]] = None
    conversation_id: Optional[str] = Field(
        default=None, description="阶段3：本次问答写入的会话 ID（历史记录用）"
    )
    refused_by: str = Field(
        default="none",
        description="阶段4.1：拒答来自哪道闸——gate（证据门槛挡掉证据）/ answer（模型文本拒答）/ none",
    )