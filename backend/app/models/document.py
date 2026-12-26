"""文档相关 Pydantic 模型"""
from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field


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
