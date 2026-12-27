"""跨文档对比相关 Pydantic 模型"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator

# 对比题面最大字符数（超出由接口层 422 拦截，避免超长题面原样入库）
MAX_QUESTION_LENGTH = 2000


def _validate_question(value: Optional[str]) -> Optional[str]:
    """题面判空 + 长度上限。

    - 空串 / 纯空格 / 全角空格（``\\u3000``）视为空题面，拒绝；
    - 长度超过 :data:`MAX_QUESTION_LENGTH` 拒绝；
    - 非空题面保持字面字符串，不做 HTML 转义或额外清洗。
    """
    if value is None:
        return None
    text = str(value)
    if text.strip() == "":
        raise ValueError("对比题面不能为空（空串、纯空格、全角空格均不允许）")
    if len(text) > MAX_QUESTION_LENGTH:
        raise ValueError(
            f"对比题面不能超过 {MAX_QUESTION_LENGTH} 字符（当前 {len(text)}）"
        )
    return text


class CompareRequest(BaseModel):
    """POST /api/compare 请求体"""

    doc_ids: List[str] = Field(
        ..., min_length=1, description="参与对比的文档 id（2~compare_max_docs 篇）"
    )
    dimensions: Optional[List[str]] = Field(
        None, description="对比维度；缺省使用 settings.compare_default_dimensions"
    )
    collection: Optional[str] = Field(None, description="知识库名，留空使用默认")
    question: Optional[str] = Field(None, description="补充对比问题（可选）")

    @field_validator("question")
    @classmethod
    def _check_question(cls, value: Optional[str]) -> Optional[str]:
        return _validate_question(value)


class CompareDetailRequest(BaseModel):
    """POST /api/compare/detail 请求体：题面 + 多文档，逐文档返回证据与摘要"""

    doc_ids: List[str] = Field(
        ..., min_length=1, description="参与对比的文档 id（2~compare_max_docs 篇）"
    )
    question: Optional[str] = Field(None, description="对比题面（可选）")
    collection: Optional[str] = Field(None, description="知识库名，留空使用默认")
    dimensions: Optional[List[str]] = Field(
        None, description="对比维度；缺省回退 settings.compare_default_dimensions，未知维度剔除"
    )
    force: bool = Field(
        default=False,
        description=(
            "Q-14：默认复用「同文档集合 + 同维度 + 同题面」的最近一次结果，保证同一输入"
            "重复对比得到完全一致的对齐度与差异数；true 时强制重跑（会重新调模型）"
        ),
    )
    bypass_feasibility: bool = Field(
        default=False,
        description="用户点击「强制查看对比详情」时为 true：跳过可行性闸门生成参考对比",
    )

    @field_validator("question")
    @classmethod
    def _check_question(cls, value: Optional[str]) -> Optional[str]:
        return _validate_question(value)


class FeasibilityRequest(BaseModel):
    """POST /api/compare/feasibility 请求体：两篇文档可比性判断"""

    left_doc_id: str = Field(..., min_length=1, description="左侧文档 id")
    right_doc_id: str = Field(..., min_length=1, description="右侧文档 id")


class CompareCell(BaseModel):
    """矩阵中的一格：行=维度，列=文档"""

    doc_id: str
    dimension: str
    found: bool = False
    text: str = ""
    citations: List[Dict[str, Any]] = Field(default_factory=list)
    note: Optional[str] = None


class CompareMatrixRow(BaseModel):
    dimension: str
    cells: List[CompareCell]


class CompareResult(BaseModel):
    matrix: List[CompareMatrixRow]
    conclusion: str = ""
    differences: List[str] = Field(default_factory=list)


class CompareSummary(BaseModel):
    """历史对比列表的摘要字段（不含完整结果）"""

    id: str
    doc_ids: List[str]
    dimensions: List[str]
    question: Optional[str] = None
    created_at: str
    doc_names: List[str] = Field(default_factory=list)
    alignment_score: Optional[float] = None
