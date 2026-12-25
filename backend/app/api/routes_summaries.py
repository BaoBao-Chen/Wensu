"""章节 / 全文摘要接口（阶段3：章节总结线）

路由：
- ``POST /api/documents/{doc_id}/summaries``：生成（或命中缓存）章级 / 全文摘要
- ``POST /api/documents/{doc_id}/summaries/stream``：同上，但以 SSE 推送进度
  （``cache_hit`` / ``chapter_started`` / ``chapter_done`` / ``done``）
- ``GET  /api/documents/{doc_id}/summaries``：读取已缓存列表（按 collection 过滤）

注意：本文件只提供 APIRouter；在 ``app/main.py`` 中的注册由集成步骤统一完成。
"""
from __future__ import annotations

import json
import queue
import threading
from typing import Iterator, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse

from app.config import get_settings
from app.models.summary import SummaryOut, SummaryRequest
from app.services.summary_service import (
    SummaryBadRequest,
    SummaryNotFound,
    SummaryService,
)
from app.utils.logger import logger

router = APIRouter(prefix="/api/documents", tags=["summaries"])


def get_summary_service() -> SummaryService:
    """依赖注入入口（测试可 override 为注入 fake LLM 的服务实例）"""
    return SummaryService()


def _sse(event: str, data: object) -> str:
    payload = json.dumps(data if data is not None else {}, ensure_ascii=False)
    return f"event: {event}\ndata: {payload}\n\n"


@router.post("/{doc_id}/summaries", response_model=SummaryOut)
def create_summary(
    doc_id: str,
    payload: SummaryRequest,
    service: SummaryService = Depends(get_summary_service),
) -> SummaryOut:
    """生成章级 / 全文摘要；同内容二次调用命中缓存（cached=true）"""
    try:
        out = service.summarize(
            doc_id=doc_id,
            scope=payload.scope,
            section_id=payload.section_id,
            collection=payload.collection,
            force_refresh=payload.force_refresh,
        )
    except SummaryBadRequest as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except SummaryNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return SummaryOut(**out)


@router.post("/{doc_id}/summaries/stream")
def create_summary_stream(
    doc_id: str,
    payload: SummaryRequest,
    service: SummaryService = Depends(get_summary_service),
):
    """流式生成摘要（SSE）：全文模式按章推送 ``chapter_started`` / ``chapter_done``

    事件序列：
    - ``cache_hit``        -> 命中缓存，随后直接 ``done``
    - ``chapter_started``  -> 某一章开始（index/total/title）
    - ``chapter_done``     -> 某一章完成（index/total/title/elapsed_ms/key_points）
    - ``done``             -> 完整结果（与 POST 非流式接口的响应体一致）
    - ``error``            -> 失败（400/404 语义体现在 code 字段）
    """
    collection = payload.collection or get_settings().default_collection
    events: "queue.Queue[Optional[tuple[str, object]]]" = queue.Queue()

    def on_event(kind: str, info: dict) -> None:
        events.put((kind, info))

    def worker() -> None:
        try:
            result = service.summarize(
                doc_id=doc_id,
                scope=payload.scope,
                section_id=payload.section_id,
                collection=collection,
                force_refresh=payload.force_refresh,
                on_event=on_event,
            )
            events.put(("done", result))
        except SummaryBadRequest as exc:
            events.put(("error", {"code": 400, "message": str(exc)}))
        except SummaryNotFound as exc:
            events.put(("error", {"code": 404, "message": str(exc)}))
        except Exception as exc:  # pragma: no cover - 兜底
            logger.exception("流式摘要失败")
            events.put(("error", {"code": 500, "message": str(exc)}))
        finally:
            events.put(None)

    def gen() -> Iterator[str]:
        thread = threading.Thread(target=worker, name=f"summary-stream-{doc_id}", daemon=True)
        thread.start()
        yield _sse(
            "started",
            {"doc_id": doc_id, "scope": payload.scope, "collection": collection},
        )
        while True:
            item = events.get()
            if item is None:
                break
            kind, data = item
            yield _sse(kind, data)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/{doc_id}/summaries", response_model=List[SummaryOut])
def list_summaries(
    doc_id: str,
    scope: Optional[str] = None,
    collection: Optional[str] = None,
    service: SummaryService = Depends(get_summary_service),
) -> List[SummaryOut]:
    """返回该文档在指定知识库下已缓存的摘要；scope=chapter/document 可过滤"""
    if scope and scope not in ("chapter", "document"):
        raise HTTPException(status_code=400, detail="scope 必须是 chapter 或 document")
    rows = service.list_summaries(
        doc_id, scope=scope, collection=collection or get_settings().default_collection
    )
    return [SummaryOut(**row) for row in rows]