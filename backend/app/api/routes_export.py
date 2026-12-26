"""统一导出接口

- ``POST /api/export`` — 问答 / 对比 / 章节 / 文档 打包为 Markdown / JSON / PDF 文件流
- ``POST /api/export/conversations`` — 会话历史打包 ZIP / Markdown / PDF
- ``GET  /api/export/conversations/preview`` — 弹窗预览：真实会话清单 + 粗估体积
"""
from __future__ import annotations

from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Response

from app.models.export import ConversationExportRequest, ExportRequest
from app.services import section_index
from app.services.engine_provider import get_rag_engine
from app.services.export_service import (
    ExportDataError,
    build_chapter_export,
    build_conversation_export,
    build_document_export,
    build_export,
    preview_conversations,
)

router = APIRouter(prefix="/api/export", tags=["export"])


def _attachment_headers(filename: str) -> dict:
    content_disposition = (
        f"attachment; filename={quote(filename)}; "
        f"filename*=UTF-8''{quote(filename)}"
    )
    return {"Content-Disposition": content_disposition}


@router.post("")
def export(payload: ExportRequest, engine=Depends(get_rag_engine)):
    """按请求体格式导出文件；文件名带时间戳，Content-Disposition 走 RFC 5987"""
    try:
        if payload.kind == "chapter":
            data, filename, media_type = build_chapter_export(payload)
        elif payload.kind == "document":
            tree: list = []
            if payload.doc_id:
                try:
                    tree = section_index.get_tree(payload.doc_id, engine) or []
                except Exception as exc:  # 章节树不可用时仍导出章节清单外的内容
                    from app.utils.logger import logger

                    logger.warning(f"读取章节树失败，文档导出降级: {exc}")
                    tree = []
            data, filename, media_type = build_document_export(payload, chapters=tree)
        else:
            data, filename, media_type = build_export(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except ExportDataError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))

    return Response(
        content=data,
        media_type=media_type,
        headers=_attachment_headers(filename),
    )


@router.post("/conversations")
def export_conversations(payload: ConversationExportRequest):
    """会话历史打包导出：JSON→ZIP，Markdown/PDF 单会话直出、多会话 ZIP"""
    try:
        data, filename, media_type = build_conversation_export(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except ExportDataError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))

    return Response(
        content=data,
        media_type=media_type,
        headers=_attachment_headers(filename),
    )


@router.get("/conversations/preview")
def conversation_preview(
    scope: str = "all",
    current_id: Optional[str] = None,
    ids: Optional[str] = None,
):
    """弹窗预览：返回真实会话清单（消息数 / 引用数）与粗估体积（KB）"""
    id_list = [x for x in (ids or "").split(",") if x]
    if scope not in ("current", "selected", "all"):
        raise HTTPException(status_code=400, detail="scope 必须是 current / selected / all")
    return preview_conversations(scope, current_id, id_list)
