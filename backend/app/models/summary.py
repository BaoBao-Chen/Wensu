"""章节 / 全文摘要相关 Pydantic 模型（阶段3：章节总结线）

响应字段与《04_数据模型与接口设计.md》§4.6 对齐：
``doc_id / scope / section_id / title / summary / key_points / citations /
model / prompt_version / cached / created_at``。
"""
from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, Field


class SummaryRequest(BaseModel):
    """生成摘要请求体"""

    scope: Literal["chapter", "document"] = Field(
        ..., description="chapter=章级；document=全文级（两级 map-reduce）"
    )
    section_id: Optional[str] = Field(
        None,
        description="章级总结必填：metadata.section_id，或章节标题前缀（如“第6章”）",
    )
    collection: Optional[str] = Field(None, description="知识库 collection，留空用默认")
    force_refresh: bool = Field(default=False, description="强制重算并 upsert 缓存")


class CitationOut(BaseModel):
    """chunk 级引用锚点"""

    index: int = Field(..., description="本次上下文内的资料编号（从 1 起）")
    chunk_id: str
    doc_id: str = ""
    doc_name: str = Field(default="", description="可读文档名（由 metadata 推导，必非空）")
    section_title: str = ""
    section_path: str = ""
    page_start: Optional[int] = None
    page_end: Optional[int] = None
    text_snippet: str = ""


class KeyPointOut(BaseModel):
    """单条要点：正文可带 [来源 X] 标注，citations 为该要点引用的 chunk"""

    content: str
    citations: List[CitationOut] = Field(default_factory=list)


class SummaryOut(BaseModel):
    """摘要响应（章级 / 全文级共用）"""

    doc_id: str
    scope: str
    section_id: Optional[str] = None
    title: str
    summary: str
    key_points: List[KeyPointOut]
    citations: List[CitationOut]
    model: str
    prompt_version: str
    cached: bool
    created_at: str
