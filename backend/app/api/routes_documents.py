"""文档管理接口"""
from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from sse_starlette.sse import EventSourceResponse

from app.config import get_settings
from app.core.rag_engine import RAGEngine
from app.models.document import (
    AsyncUploadResponse,
    DocumentPatchRequest,
    IngestResultModel,
    IngestTextRequest,
    PrefsRequest,
    ReparseResponse,
)
from app.services import async_jobs, registry_service, section_index
from app.services.engine_provider import get_rag_engine
from app.services.summary_service import SummaryService
from app.utils.logger import logger

router = APIRouter(prefix="/api/documents", tags=["documents"])

# 允许上传的扩展名（与解析器支持范围一致）
ALLOWED_SUFFIXES = {".pdf", ".docx", ".md", ".markdown", ".txt", ".html", ".htm"}

# 解析器口径（契约 §2.3：parser 字段）
_PARSER_BY_TYPE = {
    "pdf": "pdfplumber@0.11.4",
    "docx": "python-docx@1.1.2",
}

# 原始文件回传的媒体类型：给对正确的 Content-Type，浏览器才会内联渲染
# （PDF 阅读器、docx 交给 Office/预览器），而不是一律当附件下载。
_MEDIA_BY_SUFFIX = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".md": "text/markdown; charset=utf-8",
    ".markdown": "text/markdown; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
}


def _media_type_for(filename: str, file_type: Optional[str] = None) -> str:
    """按扩展名（优先）与注册表 file_type（回退）推断媒体类型"""
    suffix = Path(filename or "").suffix.lower()
    if suffix in _MEDIA_BY_SUFFIX:
        return _MEDIA_BY_SUFFIX[suffix]
    ft = (file_type or "").lower().lstrip(".")
    if ft:
        return _MEDIA_BY_SUFFIX.get(f".{ft}", "application/octet-stream")
    return "application/octet-stream"


def safe_upload_name(raw_name: Optional[str]) -> str:
    """把上传文件名收敛成"纯文件名"，挡住路径穿越

    浏览器/客户端可以把 ``filename`` 塞成 ``..\\..\\evil.txt``、
    ``/etc/passwd`` 或 ``C:\\Windows\\x.txt``。这里只取最后一段，
    去掉盘符、分隔符与 ``..``，并拒绝空名与非常规扩展名。
    调用方仍需再校验一次最终路径是否落在 upload_dir 内（双重保险）。
    """
    name = (raw_name or "").replace("\\", "/").split("/")[-1]
    name = name.replace("..", "_").strip().strip(".").strip()
    if not name:
        raise HTTPException(status_code=400, detail="文件名不合法")
    if Path(name).suffix.lower() not in ALLOWED_SUFFIXES:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的文件类型: {Path(name).suffix or '无扩展名'}",
        )
    return name


def _fallback_doc_id(source: str, filename: str) -> str:
    """注册表主键兜底：源路径哈希（与引擎 ``_resolve_doc_id`` 同口径）"""
    base = source or filename or ""
    return hashlib.md5(base.encode("utf-8")).hexdigest()[:12]


def _record_registry(
    result: Any,
    *,
    filename: str,
    size_bytes: Optional[int],
    collection: Optional[str],
) -> None:
    """入库结果落文档注册表；异常只记日志，不阻断上传主流程。"""
    try:
        doc_id = result.doc_id or _fallback_doc_id(result.source, filename)
        coll = result.collection or collection or ""
        needs_ocr = bool(getattr(result, "needs_ocr", False)) or getattr(
            result, "status", ""
        ) == registry_service.STATUS_NEEDS_OCR
        if needs_ocr:
            registry_service.upsert_document(
                doc_id=doc_id,
                filename=result.filename or filename,
                doc_name=result.filename or filename,
                size_bytes=size_bytes,
                pages=getattr(result, "pages", None),
                words=getattr(result, "words", 0) or 0,
                chapters=0,
                chunks=0,
                status=registry_service.STATUS_NEEDS_OCR,
                stage="ocr",
                progress=0,
                collection=coll,
                summary_one_line=getattr(result, "summary_one_line", None),
            )
        elif result.success:
            registry_service.upsert_document(
                doc_id=doc_id,
                filename=result.filename or filename,
                doc_name=result.filename or filename,
                size_bytes=size_bytes,
                pages=getattr(result, "pages", None),
                words=getattr(result, "words", None),
                chapters=getattr(result, "num_sections", 0),
                chunks=result.num_chunks,
                status=registry_service.STATUS_INDEXED,
                stage="index",
                progress=100,
                collection=coll,
                summary_one_line=getattr(result, "summary_one_line", None),
            )
        else:
            registry_service.upsert_document(
                doc_id=doc_id,
                filename=filename,
                doc_name=filename,
                size_bytes=size_bytes,
                chapters=0,
                chunks=0,
                status=registry_service.STATUS_FAILED,
                stage="index",
                progress=0,
                collection=coll,
                error=result.error,
            )
    except Exception as exc:  # pragma: no cover - 注册表不可用不影响主流程
        logger.warning(f"文档注册表写入失败（本轮忽略）: {exc}")


@router.post("/upload", response_model=List[IngestResultModel])
async def upload_files(
    files: List[UploadFile] = File(...),
    collection: Optional[str] = Form(None),
    engine: RAGEngine = Depends(get_rag_engine),
):
    """批量上传文档到知识库

    支持: pdf / docx / md / txt / html
    """
    settings = get_settings()
    upload_dir = settings.upload_path

    results: List[IngestResultModel] = []
    for f in files:
        # 大小检查
        contents = await f.read()
        size_mb = len(contents) / (1024 * 1024)
        if size_mb > settings.max_upload_size_mb:
            results.append(
                IngestResultModel(
                    filename=f.filename or "unknown",
                    source=str(f.filename),
                    num_chunks=0,
                    collection=collection or settings.default_collection,
                    success=False,
                    error=f"文件超过 {settings.max_upload_size_mb}MB 限制",
                )
            )
            continue

        # 保存到本地（文件名先收敛，再校验落点是否在 upload_dir 内）
        try:
            safe_name = safe_upload_name(f.filename)
        except HTTPException as exc:
            results.append(
                IngestResultModel(
                    filename=f.filename or "unknown",
                    source=str(f.filename),
                    num_chunks=0,
                    collection=collection or settings.default_collection,
                    success=False,
                    error=str(exc.detail),
                )
            )
            continue
        target_path = (upload_dir / safe_name).resolve()
        upload_root = Path(upload_dir).resolve()
        if upload_root not in target_path.parents and target_path.parent != upload_root:
            results.append(
                IngestResultModel(
                    filename=safe_name,
                    source=str(f.filename),
                    num_chunks=0,
                    collection=collection or settings.default_collection,
                    success=False,
                    error="文件路径不合法",
                )
            )
            continue
        try:
            target_path.write_bytes(contents)
        except Exception as exc:
            logger.exception(f"保存文件失败: {f.filename}")
            results.append(
                IngestResultModel(
                    filename=f.filename or "unknown",
                    source=str(target_path),
                    num_chunks=0,
                    collection=collection or settings.default_collection,
                    success=False,
                    error=f"保存失败: {exc}",
                )
            )
            continue

        # 入库
        ingest_result = engine.ingest_file(target_path, collection=collection)
        _record_registry(
            ingest_result,
            filename=safe_name,
            size_bytes=len(contents),
            collection=collection,
        )
        results.append(
            IngestResultModel(
                filename=ingest_result.filename,
                source=ingest_result.source,
                num_chunks=ingest_result.num_chunks,
                collection=ingest_result.collection,
                success=ingest_result.success,
                error=ingest_result.error,
            )
        )
    return results


@router.post("/ingest-text", response_model=IngestResultModel)
def ingest_text(
    payload: IngestTextRequest,
    engine: RAGEngine = Depends(get_rag_engine),
):
    """直接导入纯文本到知识库"""
    result = engine.ingest_text(
        text=payload.text,
        source=payload.source,
        collection=payload.collection,
        metadata=payload.metadata,
    )
    try:
        meta = payload.metadata or {}
        doc_id = (
            meta.get("doc_id")
            or meta.get("doc_code")
            or _fallback_doc_id(payload.source, payload.source)
        )
        if result.success:
            registry_service.upsert_document(
                doc_id=doc_id,
                filename=payload.source,
                doc_name=payload.source,
                chapters=0,
                chunks=result.num_chunks,
                status=registry_service.STATUS_INDEXED,
                stage="index",
                progress=100,
                collection=result.collection,
            )
        else:
            registry_service.upsert_document(
                doc_id=doc_id,
                filename=payload.source,
                doc_name=payload.source,
                chapters=0,
                chunks=0,
                status=registry_service.STATUS_FAILED,
                stage="index",
                progress=0,
                collection=result.collection,
                error=result.error,
            )
    except Exception as exc:  # pragma: no cover
        logger.warning(f"文本入库注册表写入失败（本轮忽略）: {exc}")
    return IngestResultModel(
        filename=result.filename,
        source=result.source,
        num_chunks=result.num_chunks,
        collection=result.collection,
        success=result.success,
        error=result.error,
    )


@router.post("/upload-async", response_model=AsyncUploadResponse, status_code=202)
async def upload_files_async(
    files: List[UploadFile] = File(...),
    collection: Optional[str] = Form(None),
    engine: RAGEngine = Depends(get_rag_engine),
):
    """异步入库：立刻受理返回 job_id，后台线程跑 解析→清洗→切块→嵌入→入库。

    不引入 Celery/Redis；任务表为进程内注册表（见 ``app.services.async_jobs``），
    阶段/进度同时写回 SQLite 文档注册表。
    """
    settings = get_settings()
    upload_dir = settings.upload_path
    coll = collection or settings.default_collection
    tasks: List[dict] = []

    for f in files:
        contents = await f.read()
        size_mb = len(contents) / (1024 * 1024)
        if size_mb > settings.max_upload_size_mb:
            tasks.append(
                {
                    "job_id": "",
                    "doc_id": "",
                    "filename": f.filename or "unknown",
                    "status": "failed",
                    "error": f"文件超过 {settings.max_upload_size_mb}MB 限制",
                }
            )
            continue
        try:
            safe_name = safe_upload_name(f.filename)
        except HTTPException as exc:
            tasks.append(
                {
                    "job_id": "",
                    "doc_id": "",
                    "filename": f.filename or "unknown",
                    "status": "failed",
                    "error": str(exc.detail),
                }
            )
            continue
        target = (upload_dir / safe_name).resolve()
        upload_root = Path(upload_dir).resolve()
        if upload_root not in target.parents and target.parent != upload_root:
            tasks.append(
                {"job_id": "", "doc_id": "", "filename": safe_name, "status": "failed", "error": "文件路径不合法"}
            )
            continue
        try:
            target.write_bytes(contents)
        except Exception as exc:
            logger.exception(f"保存文件失败: {f.filename}")
            tasks.append(
                {"job_id": "", "doc_id": "", "filename": safe_name, "status": "failed", "error": f"保存失败: {exc}"}
            )
            continue

        source = str(target)
        doc_id = hashlib.md5(source.encode("utf-8")).hexdigest()[:12]
        job = async_jobs.create_job(
            doc_id=doc_id,
            filename=safe_name,
            collection=coll,
            source=source,
            size_bytes=len(contents),
        )

        def _run(_job_id: str, _target: Path, _source: str) -> None:
            async_jobs.execute_ingest(
                engine, _job_id, file_path=_target, text=None, source=_source
            )

        async_jobs.start_thread(_run, job["job_id"], target, source)
        tasks.append(
            {
                "job_id": job["job_id"],
                "doc_id": doc_id,
                "filename": safe_name,
                "status": job["status"],
            }
        )

    first = tasks[0] if tasks else {"job_id": "", "doc_id": "", "status": "failed"}
    return AsyncUploadResponse(
        job_id=first["job_id"],
        doc_id=first["doc_id"],
        status=first["status"],
        tasks=tasks,
    )


@router.get("/jobs/{job_id}")
def get_async_job(job_id: str):
    """任务状态轮询兜底：返回任务快照（含 events 历史）；不存在 404。"""
    job = async_jobs.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"任务不存在: {job_id}")
    return job


@router.get("/jobs/{job_id}/stream")
async def stream_async_job(job_id: str, request: Request):
    """解析进度 SSE 流（``text/event-stream``，非 WebSocket / 非轮询冒充）。

    事件序列：``stage``（parsing/cleaning/chunking/embedding）→ ``progress``（0–100）
    → 终态 ``done``（带 doc_id/chunks/chapters/source_hash）或 ``error``（带 message）。
    订阅时先回放任务历史事件；客户端断开时生成器安全退出，后台任务继续跑完。
    任务不存在直接 404，不挂住连接。
    """
    if async_jobs.get_job(job_id) is None:
        raise HTTPException(status_code=404, detail=f"任务不存在: {job_id}")

    async def event_generator():
        emitted = 0
        while True:
            job = async_jobs.get_job(job_id)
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
                    # 状态快照（非 SSE 帧）不对外下发
                    continue
                yield {
                    "event": ev["event"],
                    "data": json.dumps(ev["data"], ensure_ascii=False),
                }
            if job["status"] in async_jobs.TERMINAL_STATUS:
                return
            if await request.is_disconnected():
                logger.info(f"SSE 客户端断开，结束推送: job={job_id}")
                return
            await asyncio.sleep(0.1)

    return EventSourceResponse(event_generator())


@router.get("/list")
def list_uploaded_files():
    """列出已上传的文件"""
    settings = get_settings()
    upload_dir = settings.upload_path
    files = []
    for fp in upload_dir.glob("*"):
        # 跳过 .gitkeep 等隐藏占位文件：它们不是用户上传的文档
        if fp.is_file() and not fp.name.startswith("."):
            files.append(
                {
                    "filename": fp.name,
                    "size_kb": round(fp.stat().st_size / 1024, 2),
                    "path": str(fp),
                }
            )
    return {"files": files, "count": len(files)}


@router.get("/indices")
def list_document_indices(
    collection: Optional[str] = Query(None, description="知识库名，留空用默认"),
    engine: RAGEngine = Depends(get_rag_engine),
):
    """列出知识库内已入库的文档（doc_id / 文件名 / 来源 / 片段数）

    供「章节总结」「跨文档对比」页面选择文档；doc_id 是摘要、对比接口
    按文档过滤的主键，文件名仅用于展示。读取向量库元数据聚合得到。
    """
    settings = get_settings()
    coll = collection or settings.default_collection
    try:
        col = engine.vector_store.get_or_create_collection(coll)
        got = col.get(include=["metadatas"])
    except Exception as exc:  # 向量库不可用 → 502，前端可降级为空列表
        logger.warning(f"读取文档索引失败（collection={coll}）: {exc}")
        raise HTTPException(status_code=502, detail=f"读取向量库失败: {exc}")

    metas = got.get("metadatas") or []
    docs: dict[str, dict] = {}
    for meta in metas:
        meta = meta or {}
        doc_id = str(meta.get("doc_id") or meta.get("doc_code") or "").strip()
        filename = str(meta.get("filename") or "").strip()
        source = str(meta.get("source") or "").strip()
        key = doc_id or filename or source
        if not key:
            continue
        entry = docs.setdefault(
            key,
            {
                "doc_id": doc_id or key,
                "doc_name": filename or doc_id or source,
                "filename": filename,
                "source": source,
                "num_chunks": 0,
            },
        )
        entry["num_chunks"] += 1

    items = sorted(docs.values(), key=lambda d: str(d["doc_name"]))
    return {"documents": items, "count": len(items)}


# --------------------------------------------------------------------------- #
# L-10 视图偏好（grid / list，服务端持久化）
# --------------------------------------------------------------------------- #


@router.get("/prefs")
def get_preferences():
    """读取界面偏好（当前仅文档库视图模式）。"""
    prefs = registry_service.get_prefs()
    return {"view": prefs.get("library_view") or "list"}


@router.put("/prefs")
def put_preferences(payload: PrefsRequest):
    """持久化界面偏好；view ∈ grid / list。"""
    registry_service.set_pref("library_view", payload.view)
    return {"view": payload.view}


# --------------------------------------------------------------------------- #
# L-14 任务取消 / L-08 重建索引
# --------------------------------------------------------------------------- #


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    """取消一个在跑的入库 / 重解析任务；终态任务不可取消（409）。"""
    job = async_jobs.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"任务不存在: {job_id}")
    if job["status"] in async_jobs.TERMINAL_STATUS:
        raise HTTPException(status_code=409, detail="任务已结束，无法取消")
    ok = async_jobs.request_cancel(job_id)
    if not ok:
        raise HTTPException(status_code=409, detail="任务已结束，无法取消")
    return {"job_id": job_id, "status": "cancelling"}


@router.post("/rebuild-index")
def rebuild_index(engine: RAGEngine = Depends(get_rag_engine)):
    """重建索引：扫描 uploads 目录与注册表比对，未变文档跳过，缺失/变化的重新入库。

    返回任务句柄；进度通过 ``GET /jobs/{job_id}/stream`` 推送（stage/progress/done）。
    """
    settings = get_settings()
    scan_dirs = [settings.upload_path, settings.corpus_path]
    files: List[Path] = []
    for d in scan_dirs:
        if d.is_dir():
            files.extend(p for p in d.glob("*") if p.is_file() and not p.name.startswith("."))
    total = len(files)

    job = async_jobs.create_job(
        doc_id="",
        filename="重建索引",
        collection=settings.default_collection,
        kind="rebuild",
        source=str(scan_dirs),
    )

    def _run() -> None:
        added = skipped = failed = 0
        # 注册表文件名 → 行，用于跳过已入库且未变的文档（按文件名比对，避免 doc_id 哈希口径漂移）
        existing_by_name: Dict[str, Dict[str, Any]] = {}
        for row in registry_service.list_documents(page_size=100)["items"]:
            existing_by_name[row["filename"]] = row
        async_jobs.emit(job["job_id"], "stage", {"stage": "rebuild", "progress": 5,
                                                 "message": f"开始重建索引，共 {total} 个文件"})
        for idx, target in enumerate(files, 1):
            if async_jobs.is_cancelled(job["job_id"]):
                async_jobs.emit(job["job_id"], "cancelled", {"message": "重建索引已被取消"})
                return
            existing = existing_by_name.get(target.name)
            if existing and existing["status"] == registry_service.STATUS_INDEXED:
                skipped += 1
                async_jobs.emit(job["job_id"], "progress", {
                    "stage": "rebuild", "progress": int(idx / max(1, total) * 100),
                    "message": f"跳过未变文档 {target.name}", "index": idx, "total": total,
                })
                continue
            try:
                result = engine.ingest_file(target, collection=settings.default_collection)
                _record_registry(result, filename=target.name,
                                 size_bytes=target.stat().st_size, collection=None)
                if result.success:
                    added += 1
                else:
                    failed += 1
            except Exception as exc:  # 单篇失败不阻断整轮重建
                logger.warning(f"重建索引入库失败 {target.name}: {exc}")
                failed += 1
            async_jobs.emit(job["job_id"], "progress", {
                "stage": "rebuild", "progress": int(idx / max(1, total) * 100),
                "message": f"已处理 {target.name}", "index": idx, "total": total,
            })
        registry_service.invalidate_metadata_cache()
        result = {"documents": total, "added": added, "skipped": skipped, "failed": failed}
        async_jobs._set_state(job["job_id"], status=registry_service.STATUS_INDEXED,
                              stage="index", progress=100, result=result)
        async_jobs.emit(job["job_id"], "done", result)

    async_jobs.start_thread(_run)
    return {"job_id": job["job_id"], "status": job["status"], "documents": total}


# --------------------------------------------------------------------------- #
# P0：文档库列表 / 详情 / 章节结构 / 原文文件
# --------------------------------------------------------------------------- #


def _doc_metadatas(
    engine: RAGEngine, doc_id: str, collection: Optional[str]
) -> List[dict]:
    """按 doc_id 从向量库取 chunk metadata（跨 collection 兜底）。"""
    store = engine.vector_store
    names = [collection] if collection else store.list_collections()
    metas: List[dict] = []
    for name in names:
        try:
            col = store.get_or_create_collection(name)
            got = col.get(where={"doc_id": doc_id}, include=["metadatas"])
            metas.extend(m or {} for m in (got.get("metadatas") or []))
        except Exception as exc:
            logger.warning(f"读取 collection={name} metadata 失败: {exc}")
    return metas


def _load_registry_doc(doc_id: str, engine: RAGEngine) -> dict:
    """取注册表文档；缺失时先从向量库回填一次再查，仍缺则 404。"""
    registry_service.backfill_from_vector_store(engine)
    row = registry_service.get_document(doc_id)
    if not row:
        raise HTTPException(status_code=404, detail=f"文档不存在: {doc_id}")
    return row


def _locate_original_file(filename: str) -> Optional[Path]:
    """按文件名在上传目录 / 语料目录定位原件；逐根做路径穿越校验。"""
    settings = get_settings()
    roots = [Path(settings.upload_path).resolve(), Path(settings.corpus_path).resolve()]
    for root in roots:
        candidate = (root / filename).resolve()
        if root not in candidate.parents and candidate.parent != root:
            continue
        if candidate.is_file():
            return candidate
    return None


def _chunk_strategy_and_parser(row: dict, engine: RAGEngine) -> Tuple[str, str]:
    """从向量库 collection metadata 读切片策略；解析器按文件类型给口径。"""
    strategy = ""
    coll = row.get("collection") or ""
    try:
        if coll:
            info = engine.vector_store.collection_info(coll)
            strategy = info.get("chunk_strategy") or ""
    except Exception as exc:  # pragma: no cover
        logger.warning(f"读取 collection 元数据失败: {exc}")
    parser = _PARSER_BY_TYPE.get(row.get("file_type") or "", "plain-text-parser")
    return strategy, parser


@router.get("")
def list_documents(
    query: Optional[str] = Query(None, description="文件名 / 章节标题模糊搜索"),
    file_type: Optional[str] = Query(None, description="pdf / docx / md / txt / html"),
    status: Optional[str] = Query(None, description="pending / parsing / indexed / failed 等"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    collection: Optional[str] = Query(None),
    sort: Optional[str] = Query(None, description="排序字段（白名单：uploaded_at）"),
    order: Optional[str] = Query(None, description="asc / desc"),
    engine: RAGEngine = Depends(get_rag_engine),
):
    """文档库列表（分页 + 筛选 + 排序 + 章节标题搜索），响应 ``{items, total, page, page_size}``。

    ``chapters`` 与 ``GET /{doc_id}/chapters`` 同源：按向量库 metadata 中
    distinct ``section_id`` 聚合得到，不用注册表缓存的旧章节数。
    """
    registry_service.backfill_from_vector_store(engine)
    section_hits = section_index.search_doc_ids_by_title(engine, query) if query else None
    result = registry_service.list_documents(
        query=query,
        file_type=file_type,
        status=status,
        page=page,
        page_size=page_size,
        collection=collection,
        sort=sort,
        order=order,
        section_doc_ids=section_hits,
    )
    section_counts = section_index.get_section_counts(engine)
    for item in result["items"]:
        if item["doc_id"] in section_counts:
            item["chapters"] = section_counts[item["doc_id"]]
    return result


@router.get("/{doc_id}")
def get_document(
    doc_id: str,
    engine: RAGEngine = Depends(get_rag_engine),
):
    """文档详情：DocumentSummary + chapter_count + chunk_strategy + parser。

    ``chapter_count`` 与 ``GET /{doc_id}/chapters`` 的 items 长度同源同算。
    """
    row = _load_registry_doc(doc_id, engine)
    strategy, parser = _chunk_strategy_and_parser(row, engine)
    section_counts = section_index.get_section_counts(engine)
    chapters = section_counts.get(doc_id, row["chapters"])
    return {
        **row,
        "chapters": chapters,
        "chapter_count": chapters,
        "chunk_strategy": strategy,
        "parser": parser,
    }


@router.patch("/{doc_id}")
def patch_document(
    doc_id: str,
    payload: DocumentPatchRequest,
    engine: RAGEngine = Depends(get_rag_engine),
):
    """L-18 重命名 / L-17 分类：只改注册表展示名与分类，不动原件与向量库。"""
    registry_service.backfill_from_vector_store(engine)
    title: Optional[str] = None
    if payload.title is not None:
        title = payload.title.strip()
        if not title:
            raise HTTPException(status_code=400, detail="文档名不能为空")
        if len(title) > 100:
            raise HTTPException(status_code=400, detail="文档名不能超过 100 字")
    # 未传 category 时保留原值；显式传 null 才清空（哨兵区分「未传」与「清空」）
    if "category" not in payload.model_fields_set:
        category: Any = registry_service._UNSET
    else:
        category = payload.category
        if category is not None and category not in registry_service.VALID_CATEGORIES:
            raise HTTPException(status_code=400, detail="分类必须是 primary / compare / reference")
    row = registry_service.patch_document(
        doc_id, title=title, category=category
    )
    if row is None:
        raise HTTPException(status_code=404, detail=f"文档不存在: {doc_id}")
    return row


def _flatten_tree(nodes: List[dict]) -> List[dict]:
    """把章节树拍平成节点列表（摘要挂载用）。"""
    out: List[dict] = []
    for node in nodes:
        out.append(node)
        out.extend(_flatten_tree(node.get("children") or []))
    return out


@router.get("/{doc_id}/chapters")
def get_document_chapters(
    doc_id: str,
    collection: Optional[str] = Query(None),
    engine: RAGEngine = Depends(get_rag_engine),
):
    """章节结构 + 一句话摘要（has_summary/summary 读摘要缓存）。

    章节树取自进程内预聚合索引（:mod:`section_index`），读侧不再现场跑父子推断；
    摘要缓存仍只读 SQLite，不触发 LLM。
    """
    row = _load_registry_doc(doc_id, engine)
    coll = row.get("collection") or collection
    tree = section_index.get_tree(doc_id, engine) or []

    # 摘要缓存（只读 SQLite，不触发 LLM）
    summaries: dict[str, dict] = {}
    try:
        svc = SummaryService()
        for item in svc.list_summaries(
            doc_id, scope="chapter", collection=coll or get_settings().default_collection
        ):
            if item.get("section_id"):
                summaries[item["section_id"]] = item
    except Exception as exc:  # pragma: no cover - 摘要库不可用不阻断章节树
        logger.warning(f"读取章节摘要缓存失败: {exc}")

    for node in _flatten_tree(tree):
        cached = summaries.get(node["id"])
        node["has_summary"] = cached is not None
        node["summary"] = cached["summary"] if cached else None
    return {"doc_id": doc_id, "items": tree}


@router.get("/{doc_id}/file")
def get_document_file(
    doc_id: str,
    request: Request,
    engine: RAGEngine = Depends(get_rag_engine),
):
    """返回原始文件（inline，RFC 5987 中文名；支持 Range 分片）。

    原始文件可能来自两条入库路径：
    - 用户上传 → `settings.upload_path`；
    - 真实语料批量导入（`scripts/import_theses.py`）→ `settings.corpus_path`，不复制 63MB 文件。
    两侧都按「文件名」解析，并对**每个**候选根目录做路径穿越校验，命中第一个存在的文件即返回。
    """
    row = _load_registry_doc(doc_id, engine)
    settings = get_settings()
    filename = row["filename"]
    roots = [Path(settings.upload_path).resolve(), Path(settings.corpus_path).resolve()]
    target = None
    for root in roots:
        candidate = (root / filename).resolve()
        # 路径穿越双重校验（逐根校验，避免用 A 根算出的路径去拼 B 根）
        if root not in candidate.parents and candidate.parent != root:
            raise HTTPException(status_code=400, detail="文件路径不合法")
        if candidate.is_file():
            target = candidate
            break
    if target is None:
        raise HTTPException(status_code=404, detail="原始文件不存在")

    filename_star = urllib.parse.quote(row["filename"], safe="")
    base_headers = {
        "Content-Disposition": f"inline; filename*=UTF-8''{filename_star}",
    }

    # Range 分片（PDF 阅读器按需取片）；无 Range 则整文件返回
    range_header = request.headers.get("range")
    if range_header:
        size = target.stat().st_size
        try:
            start, end = _parse_range(range_header, size)
        except ValueError:
            raise HTTPException(status_code=416, detail="Range 无法解析")
        length = end - start + 1
        headers = {
            **base_headers,
            "Content-Range": f"bytes {start}-{end}/{size}",
            "Content-Length": str(length),
            "Accept-Ranges": "bytes",
        }

        def _iter_file():
            with open(target, "rb") as fh:
                fh.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fh.read(min(64 * 1024, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk

        return StreamingResponse(
            _iter_file(),
            status_code=206,
            media_type=_media_type_for(target.name, row["file_type"]),
            headers=headers,
        )

    return FileResponse(
        target,
        media_type=_media_type_for(target.name, row["file_type"]),
        headers=base_headers,
        content_disposition_type="inline",
    )


@router.post("/{doc_id}/reparse", response_model=ReparseResponse)
def reparse_document(
    doc_id: str,
    collection: Optional[str] = Query(None),
    engine: RAGEngine = Depends(get_rag_engine),
):
    """重新解析入库：覆盖同 doc_id 的旧 chunk 与章节，更新 source_hash。

    后台任务先跨 collection 清掉旧 chunk，再走 解析→清洗→切块→嵌入→入库；
    进度通过 ``GET /jobs/{job_id}/stream`` 推送。
    """
    row = _load_registry_doc(doc_id, engine)
    settings = get_settings()
    target = _locate_original_file(row["filename"])
    if target is None:
        raise HTTPException(status_code=404, detail="原始文件不存在，无法重新解析")
    coll = row.get("collection") or collection or settings.default_collection
    job = async_jobs.create_job(
        doc_id=doc_id,
        filename=row["filename"],
        collection=coll,
        kind="reparse",
        source=str(target),
    )

    def _run() -> None:
        # 覆盖前先清旧片段（跨 collection，按 doc_id）
        try:
            for name in engine.vector_store.list_collections():
                engine.vector_store.delete_by_doc_id(name, doc_id)
        except Exception as exc:  # pragma: no cover - 清理失败不阻断重解析
            logger.warning(f"重解析清理旧片段失败 doc_id={doc_id}: {exc}")
        async_jobs.execute_ingest(
            engine, job["job_id"], file_path=target, text=None, source=str(target)
        )

    async_jobs.start_thread(_run)
    return ReparseResponse(job_id=job["job_id"], doc_id=doc_id, status=job["status"])


@router.delete("/{doc_id}", status_code=204)
def delete_document(doc_id: str, engine: RAGEngine = Depends(get_rag_engine)):
    """删除文档：Chroma 片段 + 注册表行 + 摘要缓存 + 上传原件 / OCR 快照，一并清除。

    正式语料目录（``corpus_dir``）下的原件不删除；验收以 Chroma 按
    ``doc_id`` 查询计数为 0 为准。
    """
    row = _load_registry_doc(doc_id, engine)
    settings = get_settings()

    # 1) 向量片段：跨 collection 按 doc_id 删干净
    deleted_chunks = 0
    for name in engine.vector_store.list_collections():
        try:
            deleted_chunks += engine.vector_store.delete_by_doc_id(name, doc_id)
        except Exception as exc:  # pragma: no cover - 单库失败不阻断其余清理
            logger.warning(f"删除 collection={name} chunk 失败 doc_id={doc_id}: {exc}")

    # 2) SQLite：注册表行 + 章节摘要缓存
    registry_service.delete_document(doc_id)

    # 2.1) 可比性持久化缓存：清 profile / 质心文件 / 相关 pair / 孤儿质心
    try:
        from app.services.comparability_cache import get_cache

        get_cache().delete_doc(doc_id)
    except Exception as exc:  # pragma: no cover - 缓存清理失败不阻断文档删除
        logger.warning(f"可比性缓存清理失败 doc_id={doc_id}: {exc}")

    # 3) 上传原件（仅 upload_dir；corpus_dir 正式语料不碰）
    filename = row["filename"]
    upload_root = Path(settings.upload_path).resolve()
    candidate = (upload_root / filename).resolve()
    if upload_root in candidate.parents and candidate.is_file():
        try:
            candidate.unlink()
        except Exception as exc:  # pragma: no cover
            logger.warning(f"删除上传原件失败 doc_id={doc_id}: {exc}")

    # 4) OCR 快照目录 data/ocr/<doc_id>/
    ocr_snapshot = Path(settings.ocr_dir) / doc_id
    if ocr_snapshot.is_dir():
        shutil.rmtree(ocr_snapshot, ignore_errors=True)

    logger.info(f"文档已删除 doc_id={doc_id}: 清除 {deleted_chunks} 个向量片段")
    return Response(status_code=204)


def _parse_range(header: str, size: int) -> Tuple[int, int]:
    """解析 ``bytes=start-end``；闭区间，越界收敛到文件末尾。"""
    unit, _, rhs = header.partition("=")
    if unit.strip() != "bytes":
        raise ValueError("unsupported range unit")
    start_str, _, end_str = rhs.partition("-")
    start = int(start_str) if start_str.strip() else 0
    end = int(end_str) if end_str.strip() else size - 1
    end = min(end, size - 1)
    if start > end or start < 0:
        raise ValueError("invalid range")
    return start, end
