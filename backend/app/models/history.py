"""会话历史相关 Pydantic 请求模型"""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class ConversationCreateRequest(BaseModel):
    """新建会话请求体"""

    title: Optional[str] = Field(default=None, description="会话标题,留空写'新对话'")
    collection: Optional[str] = Field(default=None, description="知识库名")


class ConversationPatchRequest(BaseModel):
    """修改会话请求体:title / pinned 均可选,只传需要更新的字段"""

    title: Optional[str] = Field(default=None, description="新标题")
    pinned: Optional[bool] = Field(default=None, description="是否置顶")


class BatchConversationsRequest(BaseModel):
    """批量操作会话请求体（Y-06）

    - ``action``：``delete`` 删除 / ``pin`` 置顶 / ``unpin`` 取消置顶；
    - ``ids``：目标会话 id 列表；不存在的 id 容错跳过，不计入 affected。
    """

    action: str = Field(..., description="delete | pin | unpin")
    ids: list[str] = Field(default_factory=list, description="会话 id 列表")
