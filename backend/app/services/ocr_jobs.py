"""半自动 OCR 异步任务服务（显式触发；上传主链路绝不自动调云端 OCR）。

状态机（文字版）::

    needs_ocr ──触发 POST /api/documents/{doc_id}/ocr──▶ ocr_running ──成功──▶ indexed
        ▲                                                    │
        └────────────── ocr_failed（可再次触发，重试不叠加） ◀──┘

设计要点：

- **显式动作**：上传 / 异步入库主链路只落盘 + 探测 + 标 ``needs_ocr``；本服务只在
  用户点击「开始解析 / 重试」后才提交云端任务。
- **离线兜底**：已有 ``<ocr_dir>/<doc_id>/page_*.md`` 离线缓存时直接复用本地产物，
  不调云端；现有 5 篇扫描件的离线缓存只读不删、不重跑、不覆盖。
- **任务落盘**：进程内事件镜像 + SQLite ``ocr_jobs`` 账本；进程重启后已结束任务
  仍可查到结果，事件历史一并持久化供 SSE 回放。
- **错误分类**：可重试网络错误（DNS / 超时 / 5xx / 429）与配置错误（缺密钥 /
  401 / 403 / 400）分开，前端据此决定「重试」还是「检查配置」。
- 进度帧复用既有帧结构：``stage`` → ``progress`` → ``done`` / ``error``，不新造事件名。
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.config import get_settings
from app.core.ocr_markdown import build_ocr_document, find_ocr_dir
from app.core.sectionizer import chunk_document
from app.db import session, utc_now
from app.services import registry_service
from app.utils.logger import logger

# ---- 状态枚举（与 documents.status 同一列；registry_service 已有的状态不重复定义）----
STATUS_OCR_RUNNING = "ocr_running"
STATUS_OCR_FAILED = "ocr_failed"

# 进行中（含 pending）：同 doc 已有这类任务时不重复起
_RUNNING_STATES = {"pending", STATUS_OCR_RUNNING}
# 终态：SSE 订阅结束、后台线程退出
TERMINAL_STATES = {registry_service.STATUS_INDEXED, STATUS_OCR_FAILED}

# 云端轮询兜底上限（秒）；单篇小样本远低于此，正式大篇由离线脚本走批量链路
_POLL_TIMEOUT_SEC = 300.0
_PROBE_TIMEOUT_SEC = 6.0

_lock = threading.RLock()
_jobs: Dict[str, Dict[str, Any]] = {}
_threads: List[threading.Thread] = []


# --------------------------------------------------------------------------- #
# 配置（只读 .env / 环境变量；密钥不进日志、不读 DASHSCOPE_API_KEY）
# --------------------------------------------------------------------------- #

def _read_env_file(path: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not path.is_file():
        return out
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def load_ocr_config() -> Dict[str, str]:
    """读取 PaddleOCR-VL Job API 配置；token 缺失时返回空 token（由调用方分类为配置错误）。"""
    env_file = Path(__file__).resolve().parents[2] / ".env"
    env = _read_env_file(env_file)
    token = os.environ.get("PADDLEOCR_TOKEN") or env.get("PADDLEOCR_TOKEN") or ""
    job_url = (
        os.environ.get("PADDLEOCR_JOB_URL")
        or env.get("PADDLEOCR_JOB_URL")
        or "https://paddleocr.aistudio-app.com/api/v2/ocr/jobs"
    )
    model = os.environ.get("PADDLEOCR_MODEL") or env.get("PADDLEOCR_MODEL") or "PaddleOCR-VL-1.8"
    return {"token": token, "job_url": job_url.rstrip("/"), "model": model}


# --------------------------------------------------------------------------- #
# 错误分类
# --------------------------------------------------------------------------- #

class OcrError(Exception):
    """OCR 基础错误；``retryable`` 标识是否可重试。"""

    retryable: bool = False

    def __init__(self, message: str, retryable: bool = False):
        super().__init__(message)
        self.message = message
        self.retryable = retryable


class OcrNetworkError(OcrError):
    """可重试：DNS / 超时 / 断连 / 429 / 5xx 等云端暂时不可用。"""

    def __init__(self, message: str):
        super().__init__(message, retryable=True)


class OcrConfigError(OcrError):
    """不可重试：缺密钥 / 鉴权失败 / 请求被拒等配置或文件问题。"""

    def __init__(self, message: str):
        super().__init__(message, retryable=False)


# --------------------------------------------------------------------------- #
# 云端 OCR 客户端（PaddleOCR-VL Job API；调用方式与 scripts/ocr_theses.py 一致）
# --------------------------------------------------------------------------- #

class PaddleOcrClient:
    """真实云端客户端；测试可传入假实现替换整个 :class:`PaddleOcrClient`。"""

    def __init__(self, config: Dict[str, str], session: Any = None, timeout: float = 180.0):
        self._cfg = config
        self._timeout = timeout
        self._session = session or self._new_session()

    def _new_session(self) -> Any:
        import requests

        s = requests.Session()
        # multipart 提交时不要在 session 上固定 Content-Type，否则 boundary 无法自动生成
        s.headers.update({"Authorization": f"Bearer {self._cfg['token']}"})
        return s

    def _request(self, method: str, url: str, **kwargs: Any):
        import requests

        kwargs.setdefault("timeout", self._timeout)
        try:
            resp = self._session.request(method, url, **kwargs)
        except requests.RequestException as exc:
            raise OcrNetworkError(
                f"云端 OCR 连接失败（{type(exc).__name__}），请检查网络后重试"
            ) from exc
        if resp.status_code in (401, 403):
            raise OcrConfigError("云端 OCR 鉴权失败（密钥无效或已过期），请检查配置")
        if resp.status_code in (400, 422):
            raise OcrConfigError(f"云端 OCR 拒绝请求（HTTP {resp.status_code}），请检查文件与配置")
        if resp.status_code == 429 or resp.status_code >= 500:
            raise OcrNetworkError(f"云端 OCR 服务暂不可用（HTTP {resp.status_code}），稍后重试")
        return resp

    def submit(self, pdf_path: Path) -> str:
        """提交 PDF 作业，返回云端 jobId。"""
        with open(pdf_path, "rb") as fh:
            files = {"file": (pdf_path.name, fh, "application/pdf")}
            data = {
                "model": self._cfg["model"],
                "optionalPayload": json.dumps(
                    {
                        "useDocOrientationClassify": False,
                        "useDocUnwarping": False,
                        "useChartRecognition": False,
                    },
                    ensure_ascii=False,
                ),
            }
            resp = self._request("POST", self._cfg["job_url"], data=data, files=files)
        body = resp.json()
        data = body.get("data") or body
        cloud_job_id = data.get("jobId") or data.get("id") or body.get("jobId")
        if not cloud_job_id:
            raise OcrConfigError("提交响应未包含 jobId，云端 OCR 接口返回异常")
        return str(cloud_job_id)

    def poll(self, cloud_job_id: str) -> Dict[str, Any]:
        """轮询直到 done / failed；返回云端 data 节点。"""
        url = f"{self._cfg['job_url']}/{cloud_job_id}"
        deadline = time.monotonic() + _POLL_TIMEOUT_SEC
        while True:
            resp = self._request("GET", url)
            body = resp.json()
            data = body.get("data") or body
            state = data.get("state")
            if state == "done":
                return data
            if state == "failed":
                raise OcrNetworkError(
                    f"云端 OCR 任务失败：{data.get('errorMsg') or 'unknown error'}"
                )
            if time.monotonic() > deadline:
                raise OcrNetworkError("云端 OCR 轮询超时，请稍后重试")
            time.sleep(3.0)

    def download_result(self, json_url: str) -> bytes:
        """下载预签名 jsonl；BOS 地址必须不带业务 Authorization 头。"""
        import requests

        plain = requests.Session()
        try:
            resp = plain.get(json_url, timeout=self._timeout)
            resp.raise_for_status()
        except requests.RequestException as exc:
            raise OcrNetworkError(f"OCR 结果下载失败（{type(exc).__name__}），请重试") from exc
        body = resp.content
        try:
            first_line = body.decode("utf-8").splitlines()[0]
            probe = json.loads(first_line)
            if isinstance(probe, dict) and "result" not in probe and (
                "code" in probe or "message" in probe
            ):
                raise OcrNetworkError(
                    f"OCR 结果下载返回错误：{probe.get('message') or probe.get('code')}"
                )
        except (UnicodeDecodeError, IndexError, json.JSONDecodeError):
            pass
        return body

    def probe_reachability(self) -> None:
        """轻量可达性探测：404/405/406 视为端点存在但不接受该方法，按可达处理。"""
        try:
            resp = self._request("GET", self._cfg["job_url"])
        except OcrConfigError:
            raise
        except OcrNetworkError:
            raise
        if resp.status_code in (404, 405, 406):
            return


# --------------------------------------------------------------------------- #
# 账本（内存镜像 + SQLite 落盘）
# --------------------------------------------------------------------------- #

def _now() -> str:
    return utc_now()


def _row_to_job(row: Any) -> Dict[str, Any]:
    events: List[Dict[str, Any]] = []
    try:
        events = json.loads(row["events_json"] or "[]")
    except (ValueError, TypeError):
        events = []
    result: Any = None
    try:
        result = json.loads(row["result_json"]) if row["result_json"] else None
    except (ValueError, TypeError):
        result = None
    return {
        "job_id": row["job_id"],
        "doc_id": row["doc_id"],
        "filename": row["filename"],
        "collection": row["collection"],
        "source": "",
        "status": row["status"],
        "stage": row["stage"],
        "progress": row["progress"],
        "retryable": bool(row["retryable"]),
        "error": row["error"],
        "result": result,
        "events": events,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _save_ledger(job: Dict[str, Any]) -> None:
    with session() as conn:
        conn.execute(
            """
            INSERT INTO ocr_jobs
                (job_id, doc_id, filename, collection, status, stage, progress,
                 retryable, error, result_json, events_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                doc_id=excluded.doc_id,
                filename=excluded.filename,
                collection=excluded.collection,
                status=excluded.status,
                stage=excluded.stage,
                progress=excluded.progress,
                retryable=excluded.retryable,
                error=excluded.error,
                result_json=excluded.result_json,
                events_json=excluded.events_json,
                updated_at=excluded.updated_at
            """,
            (
                job["job_id"],
                job["doc_id"],
                job["filename"],
                job["collection"],
                job["status"],
                job["stage"],
                job["progress"],
                1 if job.get("retryable") else 0,
                job.get("error"),
                json.dumps(job.get("result") or {}, ensure_ascii=False),
                json.dumps(job.get("events") or [], ensure_ascii=False),
                job["created_at"],
                job["updated_at"],
            ),
        )


def create_job(
    *,
    doc_id: str,
    filename: str,
    collection: str,
    source: str = "",
    size_bytes: Optional[int] = None,
) -> Dict[str, Any]:
    job_id = f"ocrjob_{uuid.uuid4().hex[:12]}"
    job: Dict[str, Any] = {
        "job_id": job_id,
        "doc_id": doc_id,
        "filename": filename,
        "collection": collection,
        "source": source,
        "size_bytes": size_bytes,
        "status": "pending",
        "stage": "pending",
        "progress": 0,
        "retryable": False,
        "error": None,
        "result": None,
        "events": [],
        "created_at": _now(),
        "updated_at": _now(),
    }
    with _lock:
        _jobs[job_id] = dict(job)
    _save_ledger(job)
    return snapshot(job_id)  # type: ignore[return-value]


def snapshot(job_id: str) -> Optional[Dict[str, Any]]:
    """取任务快照（深拷贝；事件一并拷贝）。内存优先，缺失时回落到账本。"""
    with _lock:
        job = _jobs.get(job_id)
    if job is not None:
        return {**job, "events": [dict(e) for e in job["events"]]}
    with session() as conn:
        row = conn.execute("SELECT * FROM ocr_jobs WHERE job_id = ?", (job_id,)).fetchone()
    if row is None:
        return None
    return _row_to_job(row)


def get_job(job_id: str) -> Optional[Dict[str, Any]]:
    return snapshot(job_id)


def latest_for_doc(doc_id: str) -> Optional[Dict[str, Any]]:
    """该文档最近一次 OCR 任务（按更新时间倒序）。"""
    with session() as conn:
        row = conn.execute(
            "SELECT * FROM ocr_jobs WHERE doc_id = ? ORDER BY updated_at DESC, job_id DESC LIMIT 1",
            (doc_id,),
        ).fetchone()
    if row is None:
        return None
    job = _row_to_job(row)
    with _lock:
        _jobs.setdefault(job["job_id"], dict(job))
    return job


def _record(job: Dict[str, Any], event: Dict[str, Any]) -> None:
    job["events"].append(event)
    job["updated_at"] = _now()


def _set_state(
    job_id: str,
    *,
    status: Optional[str] = None,
    stage: Optional[str] = None,
    progress: Optional[int] = None,
    retryable: Optional[bool] = None,
    error: Optional[str] = None,
    result: Optional[Dict[str, Any]] = None,
) -> None:
    # 先在本地副本上改完并落账（commit），再把终态/事件镜像进内存。
    # 反例：先改内存再落盘，订阅方可能在账本提交前就读到内存终态，误判流结束提前断流。
    with _lock:
        job = _jobs.get(job_id)
        if job is None:
            persisted = snapshot(job_id)
            if persisted is None:
                return
            job = persisted
        else:
            job = dict(job)
            job["events"] = [dict(e) for e in job["events"]]
    if status is not None:
        job["status"] = status
    if stage is not None:
        job["stage"] = stage
    if progress is not None:
        job["progress"] = max(0, min(100, int(progress)))
    if retryable is not None:
        job["retryable"] = retryable
    if error is not None:
        job["error"] = error
    if result is not None:
        job["result"] = result
    job["updated_at"] = _now()
    job["events"].append({"status": job["status"], "stage": job["stage"], "progress": job["progress"]})
    _save_ledger(job)
    with _lock:
        _jobs[job_id] = dict(job)


def emit(job_id: str, event: str, data: Dict[str, Any]) -> None:
    with _lock:
        job = _jobs.get(job_id)
        if job is None:
            persisted = snapshot(job_id)
            if persisted is None:
                return
            job = persisted
        else:
            job = dict(job)
            job["events"] = [dict(e) for e in job["events"]]
    job["updated_at"] = _now()
    job["events"].append({"event": event, "data": dict(data)})
    _save_ledger(job)
    with _lock:
        _jobs[job_id] = dict(job)


def _stage(job_id: str, status: str, stage: str, progress: int, message: str = "") -> None:
    _set_state(job_id, status=status, stage=stage, progress=progress)
    emit(job_id, "stage", {"stage": stage, "progress": progress, "message": message})
    emit(job_id, "progress", {"stage": stage, "progress": progress})


def start_thread(target, *args) -> threading.Thread:
    thread = threading.Thread(target=target, args=args, daemon=True)
    thread.start()
    with _lock:
        _threads.append(thread)
    return thread


def join_threads(timeout: float = 2.0) -> None:
    """等待后台任务线程退出（测试夹具收尾用），避免上一个用例的写库线程残留到下一个用例。"""
    with _lock:
        threads = list(_threads)
        _threads.clear()
    for thread in threads:
        thread.join(timeout=timeout)


# --------------------------------------------------------------------------- #
# 原件定位 / jsonl 拆分
# --------------------------------------------------------------------------- #

def _locate_source(filename: str, source: str) -> Optional[Path]:
    settings = get_settings()
    candidates: List[Path] = []
    if source:
        candidates.append(Path(source))
    for root in (settings.upload_path, settings.corpus_path):
        candidates.append(root / filename)
    for cand in candidates:
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


def _parse_jsonl(raw: bytes) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if line:
            records.append(json.loads(line))
    return records


def _iter_page_items(records: List[Dict[str, Any]]):
    """跨记录按顺序展平 layoutParsingResults；展平序号 k(0-based) → 物理页 k+1。"""
    for rec_index, rec in enumerate(records):
        lpr = (rec.get("result") or {}).get("layoutParsingResults") or []
        for item_index, item in enumerate(lpr):
            yield rec_index, item_index, item


def _split_records_to_pages(doc_id: str, records: List[Dict[str, Any]], work_dir: Path) -> int:
    work_dir.mkdir(parents=True, exist_ok=True)
    page_map: List[Dict[str, Any]] = []
    written = 0
    for flat_index, (rec_index, item_index, item) in enumerate(_iter_page_items(records)):
        page_no = flat_index + 1
        md = (item.get("markdown") or {}).get("text") or ""
        fname = f"page_{page_no:04d}.md"
        (work_dir / fname).write_text(md.strip() + "\n", encoding="utf-8")
        page_map.append({"page_no": page_no, "record_index": rec_index, "item_index": item_index, "chars": len(md)})
        written += 1
    audit = {"doc_id": doc_id, "total_records": len(records), "total_pages": written, "pages": page_map}
    (work_dir / "page_map.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return written


# --------------------------------------------------------------------------- #
# 后台主流程
# --------------------------------------------------------------------------- #

def execute_ocr_job(
    engine: Any,
    job_id: str,
    *,
    ocr_client: Optional[Any] = None,
    ocr_root: Optional[Path] = None,
) -> None:
    """后台线程：离线缓存复用 → 否则云端 OCR → Markdown 组装 → 切块 → 嵌入 → 入库。

    ``ocr_client`` 可注入假实现（测试打桩，不真调云端）；``ocr_root`` 可注入临时目录。
    """
    job = get_job(job_id)
    if job is None:
        return
    doc_id = job["doc_id"]
    filename = job["filename"]
    collection = job["collection"] or engine.settings.default_collection
    settings = get_settings()
    ocr_root = Path(ocr_root or settings.ocr_dir)

    try:
        # 1) 定位原件
        pdf_path = _locate_source(filename, job.get("source") or "")
        if pdf_path is None:
            raise OcrConfigError("原始文件不存在，无法进行 OCR")

        # 2) 离线缓存探测：命中则直接复用，不调云端
        cache_dir = find_ocr_dir(ocr_root, doc_id)
        if cache_dir is not None:
            _stage(job_id, STATUS_OCR_RUNNING, "ocr", 20, "命中离线解析缓存，直接复用本地产物")
        else:
            cfg = load_ocr_config()
            if not cfg["token"]:
                raise OcrConfigError("未配置云端 OCR 密钥，无法发起在线 OCR")
            client = ocr_client or PaddleOcrClient(cfg)
            _stage(job_id, STATUS_OCR_RUNNING, "ocr_submit", 10, "正在提交云端 OCR 任务")
            cloud_job_id = client.submit(pdf_path)
            logger.info(f"OCR 云端任务已提交 job={job_id} cloud={cloud_job_id} doc={doc_id}")
            data = client.poll(cloud_job_id)
            result_url = data.get("resultUrl") or {}
            json_url = result_url.get("jsonUrl")
            if not json_url:
                raise OcrNetworkError("云端 OCR 完成但未返回结果地址，请重试")
            raw = client.download_result(json_url)
            records = _parse_jsonl(raw)
            _split_records_to_pages(doc_id, records, ocr_root / doc_id)
            _stage(job_id, STATUS_OCR_RUNNING, "ocr_download", 60, "OCR 结果已下载，正在拆分页面")

        # 3) 组装 OCR Markdown → LoadedDocument
        _stage(job_id, STATUS_OCR_RUNNING, "parsing", 70, "正在解析 OCR Markdown")
        title_hint = Path(filename).stem.split("_")[0]
        doc = build_ocr_document(pdf_path, doc_id=doc_id, ocr_root=ocr_root, title_hint=title_hint)
        if doc is None:
            raise OcrNetworkError("OCR 产物为空，未能解析出正文，请重试")

        text_body = doc.content
        source_hash = hashlib.md5(text_body.encode("utf-8")).hexdigest()[:16]
        if not text_body.strip():
            raise OcrNetworkError("OCR 正文为空，请重试")

        # 4) 切块（复用章节树切块，与文本层分支同构）
        _stage(job_id, STATUS_OCR_RUNNING, "chunking", 78, "正在切片")
        extra = {"source_hash": source_hash}
        chunks = chunk_document(
            doc,
            doc_id=doc_id,
            window=settings.chunk_size,
            overlap=settings.chunk_overlap,
            extra_metadata=extra,
        )
        if not chunks:
            raise OcrNetworkError("OCR 文档切片为空，请重试")
        chapters = len(
            {str(c.metadata.get("section_id") or "") for c in chunks if c.metadata.get("section_id")}
        )

        # 5) 嵌入 + 入库
        _stage(job_id, STATUS_OCR_RUNNING, "embedding", 88, "正在生成向量并写入索引")
        embeddings = engine.embedder.embed([c.text for c in chunks])
        n = engine.vector_store.upsert(collection, chunks, embeddings)
        registry_service.invalidate_metadata_cache()
        registry_service.upsert_document(
            doc_id=doc_id,
            filename=filename,
            doc_name=filename,
            size_bytes=job.get("size_bytes"),
            pages=int(doc.metadata.get("page_count") or 0) or None,
            chapters=chapters,
            chunks=n,
            status=registry_service.STATUS_INDEXED,
            stage="index",
            progress=100,
            collection=collection,
            source_hash=source_hash,
            summary_one_line=None,
        )
        result = {"doc_id": doc_id, "chunks": n, "chapters": chapters, "source_hash": source_hash}
        # 先落终态事件，再写终态状态：避免订阅方在 done 帧落盘前读到 terminal 而提前断流
        emit(job_id, "done", result)
        _set_state(
            job_id,
            status=registry_service.STATUS_INDEXED,
            stage="index",
            progress=100,
            result=result,
        )
        logger.info(f"OCR 入库完成 job={job_id} doc={doc_id}: {n} chunks / {chapters} 章节")
    except OcrError as exc:
        _fail(job_id, exc)
    except Exception as exc:  # noqa: BLE001 - 兜底落 ocr_failed 并推 error 帧
        logger.exception(f"OCR 任务失败 job={job_id}")
        _fail(job_id, OcrNetworkError(f"OCR 处理失败：{exc}"))


def _fail(job_id: str, exc: OcrError) -> None:
    job = get_job(job_id)
    if job is None:
        return
    doc_id = job["doc_id"]
    collection = job["collection"]
    try:
        registry_service.upsert_document(
            doc_id=doc_id,
            filename=job["filename"],
            doc_name=job["filename"],
            size_bytes=job.get("size_bytes"),
            chapters=0,
            chunks=0,
            status=STATUS_OCR_FAILED,
            stage="ocr",
            progress=0,
            collection=collection,
            error=exc.message,
        )
    except Exception:  # pragma: no cover - 注册表不可用不阻断错误帧
        logger.warning("失败任务注册表写入忽略")
    emit(job_id, "error", {"message": exc.message, "retryable": exc.retryable})
    _set_state(job_id, status=STATUS_OCR_FAILED, stage="ocr", progress=0, retryable=exc.retryable, error=exc.message)


# --------------------------------------------------------------------------- #
# 云端可达性探测（供前端按钮置灰 + 原因侧注）
# --------------------------------------------------------------------------- #

def probe_cloud() -> Dict[str, Any]:
    """轻量探测云端 OCR 是否可用；不抛异常，统一返回结构化状态。"""
    cfg = load_ocr_config()
    if not cfg["token"]:
        return {
            "configured": False,
            "available": False,
            "retryable": False,
            "reason": "未配置云端 OCR 密钥",
            "provider": cfg["model"],
        }
    try:
        client = PaddleOcrClient(cfg, timeout=_PROBE_TIMEOUT_SEC)
        client.probe_reachability()
    except OcrConfigError as exc:
        return {"configured": True, "available": False, "retryable": False, "reason": exc.message, "provider": cfg["model"]}
    except OcrNetworkError as exc:
        return {"configured": True, "available": False, "retryable": True, "reason": exc.message, "provider": cfg["model"]}
    except Exception as exc:  # pragma: no cover - 探测本身异常按网络不可用处理
        return {
            "configured": True,
            "available": False,
            "retryable": True,
            "reason": f"云端 OCR 探测失败：{type(exc).__name__}",
            "provider": cfg["model"],
        }
    return {"configured": True, "available": True, "retryable": False, "reason": "云端 OCR 可用", "provider": cfg["model"]}


def has_offline_cache(doc_id: str) -> bool:
    """该文档是否已有离线 OCR 解析缓存（page_*.md 在位）。"""
    return find_ocr_dir(get_settings().ocr_dir, doc_id) is not None
