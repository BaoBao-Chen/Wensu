"""统一导出相关 Pydantic 模型"""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field


class ExportCitation(BaseModel):
    """导出文件中的一条引用（文档名 + 页码 + 章节路径 + 片段）"""

    doc_id: str = ""
    doc_name: str = ""
    section_title: str = ""
    section_path: str = ""
    page_start: Optional[int] = None
    page_end: Optional[int] = None
    text_snippet: str = ""
    score: Optional[float] = None


class ExportComparison(BaseModel):
    """对比类导出的附加结论信息"""

    conclusion: str = ""
    differences: List[str] = Field(default_factory=list)
    docs: List[Dict[str, Any]] = Field(
        default_factory=list, description="对比详情逐文档摘要 / 证据（可选原样落盘）"
    )
    matrix: List[Dict[str, Any]] = Field(
        default_factory=list, description="维度对齐表（P-03，可选原样落盘）"
    )
    alignment: Optional[Dict[str, Any]] = Field(
        None, description="维度对齐度（P-05，后端计算；缺信号分项为 null）"
    )
    dimensions: List[str] = Field(default_factory=list)


class ExportInclude(BaseModel):
    """会话打包时四个裁剪开关（对应前端「包含内容」四选项）"""

    citations: bool = True
    retrieval: bool = True
    verification: bool = True
    metadata: bool = True


class ExportFilter(BaseModel):
    """会话打包的可选时间 / 关键词过滤（当前默认不下发，保留契约位）"""

    from_: Optional[str] = Field(None, alias="from")
    to: Optional[str] = None
    query: Optional[str] = None

    model_config = {"populate_by_name": True}


class ExportRequest(BaseModel):
    """POST /api/export 请求体：问答 / 对比 / 章节 / 文档 统一打包导出"""

    kind: Literal["qa", "compare", "chapter", "document"] = Field(
        default="qa", description="问答记录 / 对比报告 / 章节摘要 / 文档摘要"
    )
    format: str = Field(default="md", description="导出格式: md / json / pdf")
    title: Optional[str] = Field(None, description="报告标题（可选，缺省按类型生成）")
    question: str = Field("", description="问题 / 题面")
    answer: str = Field("", description="答案 / 对比结论正文")
    citations: List[ExportCitation] = Field(default_factory=list)
    comparison: Optional[ExportComparison] = None
    # kind=chapter / document 时定位目标（文档库域调用）
    doc_id: Optional[str] = Field(None, description="文档 id（chapter/document 必填）")
    section_id: Optional[str] = Field(None, description="章节 id（chapter 必填）")
    scope: Optional[Literal["chapter", "document"]] = Field(
        None, description="章节 / 文档导出范围，缺省按 kind 推断"
    )


class ConversationExportRequest(BaseModel):
    """POST /api/export/conversations 请求体：会话历史打包导出"""

    scope: Literal["current", "selected", "all"] = Field(
        default="current", description="当前会话 / 历史勾选 / 全部会话"
    )
    conversation_ids: List[str] = Field(
        default_factory=list, description="scope=selected 时为勾选 id；current 为当前会话 id"
    )
    format: Literal["json", "markdown", "pdf"] = Field(default="json")
    include: ExportInclude = Field(default_factory=ExportInclude)
    filter: Optional[ExportFilter] = None
