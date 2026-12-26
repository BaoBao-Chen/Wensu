"""异步入库任务注册表（进程内，不引入 Celery / Redis / 消息队列）。

任务生命周期复用既有注册表状态机：``pending → parsing → cleaning → chunking →
embedding → indexed``（失败 ``failed``；纯图扫描件 ``needs_ocr``）。

- 任务表只保存在本进程内存（``_jobs``），进程重启后未完成任务随之丢失——
  与"纯接口与状态管理"的本期定位一致，不做跨进程持久化；
- 每个任务保留事件历史（``events``），SSE 订阅者重连时先回放历史事件，
  再跟随后续阶段帧；
- 后台线程只跑解析 → 清洗 → 切块 → 嵌入 → 入库，状态/阶段/进度写回任务表，
  同时同步更新 SQLite 文档注册表（复用既有 stage/progress 字段）。
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.core.document_loader import count_words
from app.core.sectionizer import chunk_document
from app.services import registry_service
from app.utils.logger import logger

# 终态：进入终态后 SSE 订阅结束、后台线程退出
STATUS_CANCELLED = "cancelled"
TERMINAL_STATUS = {
    registry_service.STATUS_INDEXED,
    registry_service.STATUS_FAILED,
    registry_service.STATUS_NEEDS_OCR,
    STATUS_CANCELLED,
}

# 单文档解析 / 嵌入阶段超时（秒）；测试可 monkeypatch 此常量调小
PARSE_TIMEOUT_SECONDS = 60.0
EMBED_TIMEOUT_SECONDS = 60.0

# 解析 / 嵌入阶段共用的守护线程池：卡死阶段由 future 超时收敛，不永久占用后台线程
_INGEST_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=4, thread_name_prefix="ingest-worker"
)

_lock = threading.RLock()
_jobs: Dict[str, Dict[str, Any]] = {}


def _friendly_error(exc: BaseException) -> str:
    """把异常收敛为非空、可读的中文原因；加密 / 损坏 PDF 给明确提示。"""
    msg = str(exc).strip()
    kind = type(exc).__name__
    blob = f"{kind} {msg}".lower()
    encrypted_hit = any(
        k in blob for k in ("password", "encrypted", "decrypt", "incorrect_password")
    )
    if not msg:
        if encrypted_hit:
            return "PDF 已加密，需要密码才能读取"
        return f"{kind}：PDF 已加密或文件损坏，无法解析"
    if encrypted_hit:
        return "PDF 已加密，需要密码才能读取"
    return msg


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def create_job(
    *,
    doc_id: str,
    filename: str,
    collection: str,
    kind: str = "upload",
    source: str = "",
    size_bytes: Optional[int] = None,
    metadata: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """登记一个新任务（状态 pending），返回任务快照（深拷贝）。"""
    job_id = f"job_{uuid.uuid4().hex[:12]}"
    job: Dict[str, Any] = {
        "job_id": job_id,
        "doc_id": doc_id,
        "filename": filename,
        "source": source,
        "collection": collection,
        "kind": kind,
        "size_bytes": size_bytes,
        "status": registry_service.STATUS_PENDING,
        "stage": "pending",
        "progress": 0,
        "error": None,
        "result": None,
        "events": [],
        "metadata": dict(metadata or {}),
        "cancel_requested": False,
        "created_at": _now(),
        "updated_at": _now(),
    }
    with _lock:
        _jobs[job_id] = job
    return snapshot(job_id)  # type: ignore[return-value]


def snapshot(job_id: str) -> Optional[Dict[str, Any]]:
    """取任务快照（深拷贝；事件列表一并拷贝，避免外部改动内部状态）。"""
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            return None
        return {
            **job,
            "events": [dict(e) for e in job["events"]],
            "metadata": dict(job.get("metadata") or {}),
        }


def get_job(job_id: str) -> Optional[Dict[str, Any]]:
    return snapshot(job_id)


def list_jobs(limit: int = 50) -> List[Dict[str, Any]]:
    with _lock:
        vals = sorted(_jobs.values(), key=lambda j: j["created_at"], reverse=True)
        return [snapshot(j["job_id"]) for j in vals[:limit]]  # type: ignore[list-item]


def request_cancel(job_id: str) -> bool:
    """请求取消任务：置取消标志；后台线程在阶段边界自检并终止。

    已进入终态的任务不可取消，返回 False。
    """
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            return False
        if job["status"] in TERMINAL_STATUS:
            return False
        job["cancel_requested"] = True
        return True


def is_cancelled(job_id: str) -> bool:
    job = snapshot(job_id)
    return bool(job and job.get("cancel_requested"))


def _is_terminal(job_id: str) -> bool:
    job = snapshot(job_id)
    return bool(job and job["status"] in TERMINAL_STATUS)


def _check_cancel(job_id: str) -> bool:
    """阶段边界自检：已请求取消则收尾（置终态 + 发 cancelled 帧），返回 True。"""
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            return True
        if job["status"] in TERMINAL_STATUS:
            return job["status"] == STATUS_CANCELLED
        if not job.get("cancel_requested"):
            return False
        job["status"] = STATUS_CANCELLED
        job["stage"] = "cancelled"
        job["error"] = "任务已被取消"
    emit(job_id, "cancelled", {"message": "任务已被用户取消"})
    return True


def _record(job: Dict[str, Any], event: Dict[str, Any]) -> None:
    job["events"].append(event)
    job["updated_at"] = _now()


def _set_state(
    job_id: str,
    *,
    status: Optional[str] = None,
    stage: Optional[str] = None,
    progress: Optional[int] = None,
    error: Optional[str] = None,
    result: Optional[Dict[str, Any]] = None,
) -> None:
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            return
        if status is not None:
            job["status"] = status
        if stage is not None:
            job["stage"] = stage
        if progress is not None:
            job["progress"] = max(0, min(100, int(progress)))
        if error is not None:
            job["error"] = error
        if result is not None:
            job["result"] = result
        _record(job, {"status": job["status"], "stage": job["stage"], "progress": job["progress"]})


def emit(job_id: str, event: str, data: Dict[str, Any]) -> None:
    """向任务事件历史追加一条 SSE 帧（事件名 + JSON 载荷）。"""
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            return
        _record(job, {"event": event, "data": dict(data)})


def _stage(job_id: str, status: str, stage: str, progress: int, message: str = "") -> None:
    _set_state(job_id, status=status, stage=stage, progress=progress)
    emit(job_id, "stage", {"stage": stage, "progress": progress, "message": message})
    emit(job_id, "progress", {"stage": stage, "progress": progress})


def start_thread(target, *args) -> threading.Thread:
    """后台线程启动任务；daemon=True，不阻塞进程退出。"""
    thread = threading.Thread(target=target, args=args, daemon=True)
    thread.start()
    return thread


def _source_hash_of(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()[:16]


def execute_ingest(
    engine: Any,
    job_id: str,
    *,
    file_path: Optional[Path],
    text: Optional[str],
    source: str,
) -> None:
    """后台线程主流程：解析 → 清洗 → 切块 → 嵌入 → 入库。

    ``file_path`` 与 ``text`` 二选一：文件走 loader，纯文本走递归切片器。
    阶段帧只在真实阶段边界下发；进度为阶段检查点（不使用定时器伪造百分比）。
    解析 / 嵌入阶段走线程池 future 超时保护，卡死阶段超时后收敛为 failed，
    迟到的执行结果不允许把已终态的任务覆盖回 indexed。
    """
    job = snapshot(job_id)
    if job is None:
        return
    collection = job["collection"] or engine.settings.default_collection
    doc_id = job["doc_id"]
    extra_meta = dict(job.get("metadata") or {})

    def _record_failed(message: str) -> None:
        try:
            registry_service.upsert_document(
                doc_id=doc_id,
                filename=job["filename"],
                doc_name=job["filename"],
                size_bytes=job["size_bytes"],
                chapters=0,
                chunks=0,
                status=registry_service.STATUS_FAILED,
                stage="index",
                progress=0,
                collection=collection,
                error=message,
            )
        except Exception:  # pragma: no cover - 注册表不可用不阻断错误帧
            logger.warning("失败任务注册表写入忽略")
        _set_state(job_id, status=registry_service.STATUS_FAILED, error=message)
        emit(job_id, "error", {"message": message})

    try:
        # 1) 解析（parsing），future 超时保护
        if _check_cancel(job_id):
            return
        _stage(job_id, registry_service.STATUS_PARSING, "parsing", 10, "正在解析文档")
        doc: Any = None
        if file_path is not None:
            try:
                parse_future = _INGEST_EXECUTOR.submit(engine.loader.load, file_path)
                doc = parse_future.result(timeout=PARSE_TIMEOUT_SECONDS)
            except concurrent.futures.TimeoutError:
                message = "文件解析超时，请稍后重试"
                logger.warning(f"文档解析超时 job={job_id} doc_id={doc_id}")
                _record_failed(message)
                return
            text_body = doc.content
            doc_source = doc.source
        else:
            text_body = text or ""
            doc_source = source

        if _check_cancel(job_id) or _is_terminal(job_id):
            return
        needs_ocr = bool(
            doc is not None and doc.metadata.get("needs_ocr") == "true"
        )
        source_hash = _source_hash_of(text_body)

        # 覆盖前先跨 collection 按 doc_id 清掉该文档历史片段，避免同名重传旧正文残留
        try:
            for name in engine.vector_store.list_collections():
                engine.vector_store.delete_by_doc_id(name, doc_id)
        except Exception as exc:  # pragma: no cover - 清理失败不阻断入库
            logger.warning(f"清理旧片段失败 doc_id={doc_id}: {exc}")

        if needs_ocr:
            # 纯图扫描件：无文本层且无离线 OCR 产物，先标 needs_ocr，不在此判空报错
            registry_service.upsert_document(
                doc_id=doc_id,
                filename=job["filename"],
                doc_name=job["filename"],
                size_bytes=job["size_bytes"],
                chapters=0,
                chunks=0,
                status=registry_service.STATUS_NEEDS_OCR,
                stage="ocr",
                progress=0,
                collection=collection,
                source_hash=source_hash,
            )
            result = {"doc_id": doc_id, "chunks": 0, "chapters": 0, "source_hash": source_hash}
            _set_state(job_id, status=registry_service.STATUS_NEEDS_OCR, result=result)
            emit(job_id, "done", result)
            return

        if not text_body.strip():
            raise ValueError("文档内容为空")

        if _check_cancel(job_id) or _is_terminal(job_id):
            return

        # 2) 清洗（cleaning）：解析器已完成页眉页脚/目录/噪声清洗，这里进入结构化前检查
        _stage(job_id, registry_service.STATUS_CLEANING, "cleaning", 25, "正在清洗正文")
        if _check_cancel(job_id) or _is_terminal(job_id):
            return

        # 3) 切块（chunking）
        _stage(job_id, registry_service.STATUS_CHUNKING, "chunking", 50, "正在切片")
        if _check_cancel(job_id) or _is_terminal(job_id):
            return
        extra = dict(extra_meta)
        extra["source_hash"] = source_hash
        if doc is not None and doc.has_structure:
            chunks = chunk_document(
                doc,
                doc_id=doc_id,
                window=engine.settings.chunk_size,
                overlap=engine.settings.chunk_overlap,
                extra_metadata=extra,
            )
        else:
            chunks = engine.chunker.split(
                text=text_body,
                source=doc_source,
                metadata={"filename": job["filename"], "doc_id": doc_id, **extra},
            )
        if not chunks:
            raise ValueError("文档内容为空或切片失败")
        chapters = len({str(c.metadata.get("section_id") or "") for c in chunks if c.metadata.get("section_id")})

        # 4) 嵌入（embedding），future 超时保护
        _stage(job_id, registry_service.STATUS_EMBEDDING, "embedding", 75, "正在生成向量")
        if _check_cancel(job_id) or _is_terminal(job_id):
            return
        try:
            emb_future = _INGEST_EXECUTOR.submit(
                engine.embedder.embed, [c.text for c in chunks]
            )
            embeddings = emb_future.result(timeout=EMBED_TIMEOUT_SECONDS)
        except concurrent.futures.TimeoutError:
            message = "向量生成超时，请稍后重试"
            logger.warning(f"嵌入超时 job={job_id} doc_id={doc_id}")
            _record_failed(message)
            return
        n = engine.vector_store.upsert(collection, chunks, embeddings)
        # 入库写 Chroma 完成后显式清元数据缓存（向量库层也会清，这里双保险）
        registry_service.invalidate_metadata_cache()

        # 终态守卫：迟到的执行结果不得覆盖已收敛的 failed / cancelled
        if _is_terminal(job_id):
            return

        # 5) 入库完成：注册表落 indexed
        registry_service.upsert_document(
            doc_id=doc_id,
            filename=job["filename"],
            doc_name=job["filename"],
            size_bytes=job["size_bytes"],
            pages=getattr(doc, "page_count", None),
            words=count_words(text_body),
            chapters=chapters,
            chunks=n,
            status=registry_service.STATUS_INDEXED,
            stage="index",
            progress=100,
            collection=collection,
            source_hash=source_hash,
            summary_one_line=(doc.metadata.get("summary_one_line") if doc is not None else None),
        )
        result = {
            "doc_id": doc_id,
            "chunks": n,
            "chapters": chapters,
            "source_hash": source_hash,
        }
        _set_state(
            job_id,
            status=registry_service.STATUS_INDEXED,
            stage="index",
            progress=100,
            result=result,
        )
        emit(job_id, "done", result)
        logger.info(f"异步入库完成 job={job_id} doc_id={doc_id}: {n} chunks / {chapters} 章节")
    except Exception as exc:  # noqa: BLE001 - 任务失败落 failed 并推 error 帧
        logger.exception(f"异步入库失败 job={job_id}")
        message = _friendly_error(exc)
        _record_failed(message)
