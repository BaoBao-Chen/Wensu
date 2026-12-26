"""会话历史与导出接口（阶段3：历史会话线）

路由前缀 ``/api/conversations``；会话写入历史库的钩子由聊天链路集成时接上，
本模块只负责会话 CRUD 与导出文件流。
"""
from __future__ import annotations

from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Response

from app.models.history import (
    BatchConversationsRequest,
    ConversationCreateRequest,
    ConversationPatchRequest,
)
from app.services import history_service
from app.services.history_service import ConversationNotFound, InvalidTitleError

router = APIRouter(prefix="/api/conversations", tags=["conversations"])

# 会话标题长度上限（字符数）；与前端输入框保持一致
MAX_TITLE_LENGTH = history_service.MAX_TITLE_LENGTH


def _raise_not_found() -> None:
    raise HTTPException(status_code=404, detail="会话不存在")


def _validate_title(title: Optional[str]) -> str:
    """创建 / 改名共用同一套标题校验：空白 / 超长返回 400。"""
    try:
        return history_service.normalize_title(title)
    except InvalidTitleError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("", status_code=201)
def create_conversation(payload: ConversationCreateRequest):
    """新建会话（body: {"title": null, "collection": "thesis_bge_m3"}）

    显式传标题时与 PATCH 改名走同一套校验：纯空白 / 超长（>80 字）返回 400；
    标题不做 HTML 转义，字面内容由前端渲染侧转义。
    """
    title = _validate_title(payload.title) if payload.title is not None else None
    return history_service.create_conversation(
        title=title, collection=payload.collection
    )


@router.get("")
def list_conversations(
    query: str | None = Query(None, description="标题 / 消息正文模糊关键词"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1),
    collection: str | None = Query(None, description="按知识库过滤"),
    from_: str | None = Query(None, alias="from", description="updated_at 下界（UTC ISO8601）"),
    to_: str | None = Query(None, alias="to", description="updated_at 上界（UTC ISO8601）"),
    doc_id: str | None = Query(None, description="仅保留引用过该文档的会话"),
):
    """会话列表：置顶优先，其次最近更新在前；支持关键词 / 时间区间 / 文档筛选叠加"""
    return history_service.list_conversations(
        query=query,
        page=page,
        page_size=page_size,
        collection=collection,
        from_=from_,
        to_=to_,
        doc_id=doc_id,
    )


@router.post("/batch")
def batch_conversations(payload: BatchConversationsRequest):
    """批量操作会话：``delete`` 删除 / ``pin`` 置顶 / ``unpin`` 取消置顶。

    不存在的 id 容错跳过，返回实际生效条数；未知 action 返回 400。
    """
    try:
        return history_service.batch_conversations(action=payload.action, ids=payload.ids)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/{conversation_id}")
def get_conversation(conversation_id: str):
    """会话详情（含消息，按 turn_index 升序）"""
    conv = history_service.get_conversation(conversation_id)
    if conv is None:
        _raise_not_found()
    return conv


@router.patch("/{conversation_id}")
def patch_conversation(
    conversation_id: str, payload: ConversationPatchRequest
):
    """修改会话：title / pinned 均可选，只传需要更新的字段

    - ``title``：1~{MAX_TITLE_LENGTH} 字；空串 / 纯空白 / 超长返回 400；
    - 会话不存在返回 404。
    """
    if payload.title is not None:
        new_title = _validate_title(payload.title)
        conv = history_service.rename_conversation(conversation_id, new_title)
    else:
        conv = history_service.get_conversation(conversation_id)
    if conv is None:
        _raise_not_found()
    if payload.pinned is not None:
        conv = history_service.set_pinned(conversation_id, payload.pinned)
    if conv is None:
        _raise_not_found()
    return conv


@router.delete("/{conversation_id}", status_code=204)
def delete_conversation(conversation_id: str):
    """删除会话（连带删除消息）"""
    if not history_service.delete_conversation(conversation_id):
        _raise_not_found()
    return Response(status_code=204)


@router.get("/{conversation_id}/export")
def export_conversation(
    conversation_id: str,
    format: str = Query("md", description="导出格式: md | docx | json"),
):
    """导出会话为文件流；Content-Disposition 携带文件名"""
    try:
        data, filename, media_type = history_service.export_conversation(
            conversation_id, format
        )
    except ConversationNotFound:
        _raise_not_found()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    # filename 为 ISO-8859-1 回退项：中文文件名按 RFC 5987 走 filename*，
    # 回退项用百分号编码的 ASCII，避免 latin-1 编码失败
    content_disposition = (
        f"attachment; filename={quote(filename)}; "
        f"filename*=UTF-8''{quote(filename)}"
    )
    return Response(
        content=data,
        media_type=media_type,
        headers={"Content-Disposition": content_disposition},
    )
