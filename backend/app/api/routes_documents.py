"""文档管理接口"""
from __future__ import annotations

import hashlib
import urllib.parse
from pathlib import Path
from typing import Any, List, Optional, Tuple

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse

from app.config import get_settings
from app.core.rag_engine import RAGEngine
from app.models.document import IngestResultModel, IngestTextRequest
from app.services import registry_service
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
    query: Optional[str] = Query(None, description="文件名 / 文档名模糊搜索"),
    file_type: Optional[str] = Query(None, description="pdf / docx / md / txt / html"),
    status: Optional[str] = Query(None, description="pending / parsing / indexed / failed 等"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    collection: Optional[str] = Query(None),
    engine: RAGEngine = Depends(get_rag_engine),
):
    """文档库列表（分页 + 筛选），响应 ``{items, total, page, page_size}``。

    ``chapters`` 与 ``GET /{doc_id}/chapters`` 同源：按向量库 metadata 中
    distinct ``section_id`` 聚合得到，不用注册表缓存的旧章节数。
    """
    registry_service.backfill_from_vector_store(engine)
    result = registry_service.list_documents(
        query=query,
        file_type=file_type,
        status=status,
        page=page,
        page_size=page_size,
        collection=collection,
    )
    section_counts = registry_service.aggregate_doc_section_counts(engine)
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
    section_counts = registry_service.aggregate_doc_section_counts(engine)
    chapters = section_counts.get(doc_id, row["chapters"])
    return {
        **row,
        "chapters": chapters,
        "chapter_count": chapters,
        "chunk_strategy": strategy,
        "parser": parser,
    }


@router.get("/{doc_id}/chapters")
def get_document_chapters(
    doc_id: str,
    collection: Optional[str] = Query(None),
    engine: RAGEngine = Depends(get_rag_engine),
):
    """章节结构 + 一句话摘要（has_summary/summary 读摘要缓存）。"""
    row = _load_registry_doc(doc_id, engine)
    coll = row.get("collection") or collection
    metas = _doc_metadatas(engine, doc_id, coll)
    sections = registry_service.aggregate_sections(metas)

    # 摘要缓存（只读 SQLite，不触发 LLM）
    summaries: dict[str, dict] = {}
    try:
        svc = SummaryService()
        for item in svc.list_summaries(
            doc_id, scope="chapter", collection=coll or get_settings().default_collection
        ):
            if item.section_id:
                summaries[item.section_id] = item
    except Exception as exc:  # pragma: no cover - 摘要库不可用不阻断章节树
        logger.warning(f"读取章节摘要缓存失败: {exc}")

    for sec in sections:
        cached = summaries.get(sec["section_id"])
        sec["has_summary"] = cached is not None
        sec["summary"] = cached.summary if cached else None
    return {"doc_id": doc_id, "items": sections}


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
            media_type="application/octet-stream",
            headers=headers,
        )

    return FileResponse(
        target,
        media_type="application/octet-stream",
        headers=base_headers,
        content_disposition_type="inline",
    )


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
