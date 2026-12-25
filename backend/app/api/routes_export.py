"""统一导出接口

- POST /api/export — 问答 / 对比结果打包为 Markdown / JSON / PDF 文件流
"""
from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Response

from app.models.export import ExportRequest
from app.services.export_service import build_export

router = APIRouter(prefix="/api/export", tags=["export"])


@router.post("")
def export(payload: ExportRequest):
    """按请求体格式导出文件；文件名带时间戳，Content-Disposition 走 RFC 5987"""
    try:
        data, filename, media_type = build_export(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    content_disposition = (
        f"attachment; filename={quote(filename)}; "
        f"filename*=UTF-8''{quote(filename)}"
    )
    return Response(
        content=data,
        media_type=media_type,
        headers={"Content-Disposition": content_disposition},
    )
