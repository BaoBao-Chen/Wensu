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


class ExportRequest(BaseModel):
    """POST /api/export 请求体：问答或对比结果统一打包导出"""

    kind: Literal["qa", "compare"] = Field(default="qa", description="问答记录 / 对比报告")
    format: str = Field(default="md", description="导出格式: md / json / pdf")
    title: Optional[str] = Field(None, description="报告标题（可选，缺省按类型生成）")
    question: str = Field("", description="问题 / 题面")
    answer: str = Field("", description="答案 / 对比结论正文")
    citations: List[ExportCitation] = Field(default_factory=list)
    comparison: Optional[ExportComparison] = None
