"""文档相关 Pydantic 模型"""
from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, Field

DocCategory = Literal["primary", "compare", "reference"]


class IngestTextRequest(BaseModel):
    text: str = Field(..., min_length=1, description="要导入的文本")
    source: str = Field(default="manual_input", description="来源标识")
    collection: Optional[str] = Field(None, description="知识库名")
    metadata: Optional[dict] = Field(default=None, description="附加元数据")


class IngestResultModel(BaseModel):
    filename: str
    source: str
    num_chunks: int
    collection: str
    success: bool
    error: Optional[str] = None
    doc_id: Optional[str] = None


class AsyncTaskItem(BaseModel):
    job_id: str
    doc_id: str
    filename: str
    status: str
    error: Optional[str] = None


class AsyncUploadResponse(BaseModel):
    """异步入库受理响应：首任务字段 + 逐任务列表（兼容批量上传）"""

    job_id: str
    doc_id: str
    status: str
    tasks: List[AsyncTaskItem] = Field(default_factory=list)


class ReparseResponse(BaseModel):
    job_id: str
    doc_id: str
    status: str


class CollectionInfo(BaseModel):
    name: str
    chunk_count: int


class CollectionListResponse(BaseModel):
    collections: List[CollectionInfo]


class DocumentPatchRequest(BaseModel):
    """L-18 重命名 / L-17 分类：PATCH /api/documents/{doc_id}"""

    title: Optional[str] = Field(None, description="展示名（非空，≤80 字）")
    category: Optional[DocCategory] = Field(
        None, description="primary=主文档 / compare=对比对象 / reference=参考文献"
    )


class PrefsRequest(BaseModel):
    """L-10 视图偏好：GET/PUT /api/prefs"""

    view: Literal["grid", "list"] = Field("list", description="grid=卡片多列 / list=单行紧凑")
