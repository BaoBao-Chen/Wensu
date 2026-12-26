"""半自动 OCR 触发接口（独立路由，避免改动既有 documents 路由）。

端点一览：

- ``GET  /api/ocr/status``                 云端 OCR 可达性探测（带短 TTL 缓存）；
- ``GET  /api/documents/ocr-status``       doc_id → {status, has_cache, ocr_job_id} 映射；
- ``POST /api/documents/{doc_id}/ocr``     显式触发 OCR 异步任务（幂等 / 可重试）；
- ``GET  /api/ocr/jobs/{job_id}``          任务快照（重启后从账本回拉）；
- ``GET  /api/ocr/jobs/{job_id}/stream``  SSE 进度流，帧结构与既有 jobs 流一致。

上传主链路不在本路由内；OCR 只在显式触发后发起。
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sse_starlette.sse import EventSourceResponse

from app.core.rag_engine import RAGEngine
from app.services import ocr_jobs, registry_service
from app.services.engine_provider import get_rag_engine
from app.utils.logger import logger

router = APIRouter(tags=["ocr"])

# 云端探测结果短 TTL 缓存：避免每次打开文档库都打一次网络；配置错误 / 不可用同样短缓存
_PROBE_TTL_SEC = 10.0
_probe_cache: Dict[str, Any] = {"at": 0.0, "value": None}
_probe_lock = threading.Lock()


def _probe_cloud_cached() -> Dict[str, Any]:
    now = time.monotonic()
    with _probe_lock:
        if _probe_cache["value"] is not None and now - _probe_cache["at"] < _PROBE_TTL_SEC:
            return _probe_cache["value"]
        value = ocr_jobs.probe_cloud()
        _probe_cache["at"] = now
        _probe_cache["value"] = value
        return value


@router.get("/api/ocr/status")
def get_ocr_status():
    """云端 OCR 可达性 + 配置状态；前端据此决定按钮置灰与原因侧注。"""
    return _probe_cloud_cached()


@router.get("/api/documents/ocr-status")
def list_ocr_status(
    collection: Optional[str] = None,
    engine: RAGEngine = Depends(get_rag_engine),
):
    """文档 OCR 状态映射：注册表状态 + 离线缓存命中标记 + 最近 OCR 任务句柄。"""
    result = registry_service.list_documents(
        page=1, page_size=100, collection=collection
    )
    items: Dict[str, Dict[str, Any]] = {}
    for row in result["items"]:
        doc_id = row["doc_id"]
        latest = ocr_jobs.latest_for_doc(doc_id)
        items[doc_id] = {
            "status": row["status"],
            "has_cache": ocr_jobs.has_offline_cache(doc_id),
            "ocr_job_id": latest["job_id"] if latest else None,
            "error": row.get("error"),
        }
    return {"items": items, "total": result["total"]}


@router.post("/api/documents/{doc_id}/ocr")
def trigger_ocr(
    doc_id: str,
    collection: Optional[str] = None,
    engine: RAGEngine = Depends(get_rag_engine),
):
    """显式触发 OCR：幂等（同一文档已有 running 任务不重复起），失败可再次触发。

    - 已有离线缓存：直接走本地缓存解析，不调云端；
    - 无缓存且云端不可用：503 + 中文原因；
    - 已 indexed：409，不重复 OCR。
    """
    row = registry_service.get_document(doc_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"文档不存在: {doc_id}")

    latest = ocr_jobs.latest_for_doc(doc_id)
    if latest and latest["status"] in ocr_jobs._RUNNING_STATES:
        # 幂等：已有进行中任务，直接复用句柄，不并排起第二个
        return {
            "job_id": latest["job_id"],
            "doc_id": doc_id,
            "status": latest["status"],
            "reused": True,
            "has_cache": ocr_jobs.has_offline_cache(doc_id),
        }

    if row["status"] == registry_service.STATUS_INDEXED:
        raise HTTPException(status_code=409, detail="文档已完成解析，无需重复 OCR")

    has_cache = ocr_jobs.has_offline_cache(doc_id)
    coll = row.get("collection") or collection or engine.settings.default_collection

    if not has_cache:
        cloud = _probe_cloud_cached()
        if not cloud["available"]:
            raise HTTPException(
                status_code=503,
                detail=cloud["reason"],
                headers={"X-Ocr-Retryable": "1" if cloud["retryable"] else "0"},
            )

    job = ocr_jobs.create_job(
        doc_id=doc_id,
        filename=row["filename"],
        collection=coll,
        source="",
        size_bytes=row.get("size_bytes"),
    )
    try:
        registry_service.upsert_document(
            doc_id=doc_id,
            filename=row["filename"],
            doc_name=row["doc_name"],
            size_bytes=row.get("size_bytes"),
            chapters=0,
            chunks=0,
            status=ocr_jobs.STATUS_OCR_RUNNING,
            stage="ocr",
            progress=0,
            collection=coll,
            source_hash=row.get("source_hash"),
            error=None,
        )
    except Exception as exc:  # pragma: no cover - 注册表写入失败不阻断任务受理
        logger.warning(f"OCR 启动注册表回写失败 doc={doc_id}: {exc}")

    def _run() -> None:
        ocr_jobs.execute_ocr_job(engine, job["job_id"])

    ocr_jobs.start_thread(_run)
    return {
        "job_id": job["job_id"],
        "doc_id": doc_id,
        "status": job["status"],
        "reused": False,
        "has_cache": has_cache,
    }


@router.get("/api/ocr/jobs/{job_id}")
def get_ocr_job(job_id: str):
    """任务快照（内存优先，缺失回落到 SQLite 账本）；不存在 404。"""
    job = ocr_jobs.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"OCR 任务不存在: {job_id}")
    return job


@router.get("/api/ocr/jobs/{job_id}/stream")
async def stream_ocr_job(job_id: str, request: Request):
    """OCR 进度 SSE 流；帧结构与既有 documents jobs 流一致：

    ``stage`` → ``progress`` → 终态 ``done`` / ``error``。订阅时先回放历史事件
    （含重启后从账本回拉的事件）；任务不存在直接 404，不挂住连接。
    """
    if ocr_jobs.get_job(job_id) is None:
        raise HTTPException(status_code=404, detail=f"OCR 任务不存在: {job_id}")

    async def event_generator():
        emitted = 0
        while True:
            job = ocr_jobs.get_job(job_id)
            if job is None:
                yield {
                    "event": "error",
                    "data": json.dumps({"message": "任务不存在"}, ensure_ascii=False),
                }
                return
            events = job["events"]
            while emitted < len(events):
                ev = events[emitted]
                emitted += 1
                if "event" not in ev:
                    continue
                yield {
                    "event": ev["event"],
                    "data": json.dumps(ev["data"], ensure_ascii=False),
                }
            if job["status"] in ocr_jobs.TERMINAL_STATES:
                return
            if await request.is_disconnected():
                logger.info(f"OCR SSE 客户端断开: job={job_id}")
                return
            await asyncio.sleep(0.1)

    return EventSourceResponse(event_generator())
