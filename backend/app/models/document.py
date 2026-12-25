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


class CollectionInfo(BaseModel):
    name: str
    chunk_count: int


class CollectionListResponse(BaseModel):
    collections: List[CollectionInfo]
