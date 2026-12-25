"""文档注册表服务（P0：文档库列表 / 详情 / 章节 / 首页统计）

注册表落 SQLite（``documents`` 表，见 ``app/db.py``），与章节摘要缓存、会话历史、
对比记录共用同一业务库。设计约定：

- 上传 / 入库成功后 upsert 一行；失败写 ``status=failed`` 与 ``error``；
- 历史库里已有向量但注册表为空时，首次读取时从 Chroma metadata 幂等回填；
- 章节数、片段数等以向量库 metadata 聚合为准；注册表只做缓存与展示补全，
  接口读取时若注册表缺行，先回填再返回。

本模块不引入 ORM，沿用 ``app.db`` 的 ``session()`` 上下文。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.config import get_settings
from app.db import session, utc_now
from app.utils.logger import logger

# status 枚举（与契约 §2.1 对齐）
STATUS_PENDING = "pending"
STATUS_PARSING = "parsing"
STATUS_CLEANING = "cleaning"
STATUS_CHUNKING = "chunking"
STATUS_EMBEDDING = "embedding"
STATUS_INDEXED = "indexed"
STATUS_FAILED = "failed"
# 纯图扫描件：无文本层，待 OCR 后再进主链路（不切块、不向量化）
STATUS_NEEDS_OCR = "needs_ocr"


def _row_to_summary(row: sqlite3.Row) -> Dict[str, Any]:
    """注册表行 → 契约 DocumentSummary 字典（字段名与契约一致）"""
    return {
        "doc_id": row["doc_id"],
        "doc_name": row["doc_name"] or row["filename"],
        "filename": row["filename"],
        "file_type": row["file_type"],
        "size_bytes": row["size_bytes"],
        "pages": row["pages"],
        "words": row["words"],
        "chapters": row["chapters"],
        "chunks": row["chunks"],
        "status": row["status"],
        "stage": row["stage"],
        "progress": row["progress"],
        "collection": row["collection"],
        "summary_one_line": row["summary_one_line"],
        "uploaded_at": row["uploaded_at"],
        "indexed_at": row["indexed_at"],
        "error": row["error"],
    }


def _suffix_type(filename: str) -> str:
    suf = Path(filename or "").suffix.lower()
    return suf.lstrip(".")


def upsert_document(
    *,
    doc_id: str,
    filename: str,
    doc_name: Optional[str] = None,
    file_type: Optional[str] = None,
    size_bytes: Optional[int] = None,
    pages: Optional[int] = None,
    words: Optional[int] = None,
    chapters: int = 0,
    chunks: int = 0,
    status: str = STATUS_INDEXED,
    stage: str = "index",
    progress: int = 100,
    collection: str = "",
    summary_one_line: Optional[str] = None,
    error: Optional[str] = None,
    indexed_at: Optional[str] = None,
) -> Dict[str, Any]:
    """upsert 一行文档注册表；已存在时保留首次 ``uploaded_at``。"""
    now = utc_now()
    doc_name = doc_name or filename
    file_type = file_type or _suffix_type(filename)
    with session() as conn:
        existing = conn.execute(
            "SELECT uploaded_at FROM documents WHERE doc_id = ?", (doc_id,)
        ).fetchone()
        uploaded_at = existing["uploaded_at"] if existing else now
        indexed_at = indexed_at or (now if status == STATUS_INDEXED else None)
        conn.execute(
            """
            INSERT INTO documents
                (doc_id, filename, doc_name, file_type, size_bytes, pages, words,
                 chapters, chunks, status, stage, progress, collection,
                 summary_one_line, uploaded_at, indexed_at, error)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(doc_id) DO UPDATE SET
                filename=excluded.filename,
                doc_name=excluded.doc_name,
                file_type=excluded.file_type,
                size_bytes=excluded.size_bytes,
                pages=excluded.pages,
                words=excluded.words,
                chapters=excluded.chapters,
                chunks=excluded.chunks,
                status=excluded.status,
                stage=excluded.stage,
                progress=excluded.progress,
                collection=excluded.collection,
                summary_one_line=COALESCE(excluded.summary_one_line, documents.summary_one_line),
                indexed_at=excluded.indexed_at,
                error=excluded.error
            """,
            (
                doc_id, filename, doc_name, file_type, size_bytes, pages, words,
                chapters, chunks, status, stage, progress, collection,
                summary_one_line, uploaded_at, indexed_at, error,
            ),
        )
        row = conn.execute(
            "SELECT * FROM documents WHERE doc_id = ?", (doc_id,)
        ).fetchone()
    return _row_to_summary(row)


def get_document(doc_id: str) -> Optional[Dict[str, Any]]:
    with session() as conn:
        row = conn.execute(
            "SELECT * FROM documents WHERE doc_id = ?", (doc_id,)
        ).fetchone()
    return _row_to_summary(row) if row else None


def list_documents(
    query: Optional[str] = None,
    file_type: Optional[str] = None,
    status: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
    collection: Optional[str] = None,
) -> Dict[str, Any]:
    """分页 + 模糊/类型/状态过滤；返回 ``{items, total, page, page_size}``。"""
    page = max(1, int(page or 1))
    page_size = max(1, min(int(page_size or 20), 100))
    where: List[str] = []
    params: List[Any] = []
    if collection:
        where.append("collection = ?")
        params.append(collection)
    if file_type:
        where.append("file_type = ?")
        params.append(file_type.lower())
    if status:
        where.append("status = ?")
        params.append(status)
    if query:
        where.append("(doc_name LIKE ? OR filename LIKE ?)")
        like = f"%{query}%"
        params.extend([like, like])
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""

    with session() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) FROM documents {where_sql}", params
        ).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM documents {where_sql} "
            "ORDER BY uploaded_at DESC, doc_id DESC LIMIT ? OFFSET ?",
            params + [page_size, (page - 1) * page_size],
        ).fetchall()
    return {
        "items": [_row_to_summary(r) for r in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


# --------------------------------------------------------------------------- #
# 向量库聚合（回填 + 章节树）
# --------------------------------------------------------------------------- #


def _iter_collection_metadatas(engine: Any) -> Dict[str, List[Dict[str, Any]]]:
    """按 collection 读出全部 chunk metadata（测试可 monkeypatch 向量库）。"""
    result: Dict[str, List[Dict[str, Any]]] = {}
    store = engine.vector_store
    try:
        names = store.list_collections()
    except Exception as exc:  # 向量库不可用 → 上游 502/空态，这里只记日志
        logger.warning(f"读取知识库列表失败（回填注册表）: {exc}")
        return result
    for name in names:
        try:
            col = store.get_or_create_collection(name)
            got = col.get(include=["metadatas"])
            result[name] = [m or {} for m in (got.get("metadatas") or [])]
        except Exception as exc:
            logger.warning(f"读取 collection={name} metadata 失败: {exc}")
            result[name] = []
    return result


def _doc_key(meta: Dict[str, Any]) -> str:
    return str(meta.get("doc_id") or meta.get("doc_code") or "").strip()


def aggregate_vector_docs(engine: Any) -> Dict[str, Dict[str, Any]]:
    """从 Chroma metadata 聚合每个文档的片段数 / 章节数 / 文件名 / 页数。

    返回 ``{doc_id: {filename, source, collection, chunks, chapters, pages}}``，
    doc_id 缺失时退化为 filename/source 作为键。
    """
    docs: Dict[str, Dict[str, Any]] = {}
    for collection, metas in _iter_collection_metadatas(engine).items():
        for meta in metas:
            doc_id = _doc_key(meta)
            filename = str(meta.get("filename") or "").strip()
            source = str(meta.get("source") or "").strip()
            key = doc_id or filename or source
            if not key:
                continue
            entry = docs.setdefault(
                key,
                {
                    "filename": filename,
                    "source": source,
                    "collection": collection,
                    "chunks": 0,
                    "sections": set(),
                    "pages": None,
                },
            )
            entry["chunks"] += 1
            section_id = str(meta.get("section_id") or "").strip()
            if section_id:
                entry["sections"].add(section_id)
            page_count = meta.get("page_count")
            if page_count not in (None, "", "None"):
                try:
                    entry["pages"] = int(page_count)
                except (TypeError, ValueError):
                    pass
    # 序列化 set
    out: Dict[str, Dict[str, Any]] = {}
    for key, entry in docs.items():
        out[key] = {
            "filename": entry["filename"],
            "source": entry["source"],
            "collection": entry["collection"],
            "chunks": entry["chunks"],
            "chapters": len(entry["sections"]),
            "pages": entry["pages"],
        }
    return out


def aggregate_doc_section_counts(engine: Any) -> Dict[str, int]:
    """从向量库 metadata 聚合每篇文档的章节数（distinct ``section_id``）。

    口径与 :func:`aggregate_sections` / ``GET /{doc_id}/chapters`` 严格一致：
    只统计落库 chunk 元数据中出现过的 ``section_id``；标题后无正文、未产生 chunk
    的空章节不计入。``/api/documents`` 列表与详情都以这份聚合为准，保证两个接口
    的章节数相等。
    """
    counts: Dict[str, set] = {}
    for _collection, metas in _iter_collection_metadatas(engine).items():
        for meta in metas:
            doc_id = _doc_key(meta)
            section_id = str(meta.get("section_id") or "").strip()
            if not doc_id or not section_id:
                continue
            counts.setdefault(doc_id, set()).add(section_id)
    return {doc_id: len(sids) for doc_id, sids in counts.items()}


def backfill_from_vector_store(engine: Any) -> int:
    """把向量库里已有、注册表缺失的文档幂等回填；返回本次新增行数。

    既有行也会用向量库 metadata 刷新 ``chapters / chunks``，保证注册表缓存与
    ``/chapters`` 聚合口径一致（历史遗留的旧章节数不会一直留在库里）。
    """
    aggregated = aggregate_vector_docs(engine)
    if not aggregated:
        return 0
    now = utc_now()
    inserted = 0
    with session() as conn:
        existing = {
            r["doc_id"]
            for r in conn.execute("SELECT doc_id FROM documents").fetchall()
        }
        for doc_id, info in aggregated.items():
            if doc_id in existing:
                # 既有行：按向量库真值刷新章节数 / 片段数
                conn.execute(
                    "UPDATE documents SET chapters = ?, chunks = ? WHERE doc_id = ?",
                    (info["chapters"], info["chunks"], doc_id),
                )
                continue
            filename = info["filename"] or Path(info["source"]).name or doc_id
            conn.execute(
                """
                INSERT INTO documents
                    (doc_id, filename, doc_name, file_type, size_bytes, pages, words,
                     chapters, chunks, status, stage, progress, collection,
                     summary_one_line, uploaded_at, indexed_at, error)
                VALUES (?, ?, ?, ?, NULL, ?, NULL, ?, ?, ?, ?, ?, ?, NULL, ?, ?, NULL)
                """,
                (
                    doc_id, filename, filename, _suffix_type(filename),
                    info["pages"], info["chapters"], info["chunks"],
                    STATUS_INDEXED, "index", 100, info["collection"], now, now,
                ),
            )
            inserted += 1
    if inserted:
        logger.info(f"注册表回填: 从向量库补录 {inserted} 篇文档")
    return inserted


def aggregate_sections(metadatas: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按 section_id 聚合 chunk metadata → 章节结构列表（章节树接口用）。"""
    sections: Dict[str, Dict[str, Any]] = {}
    for meta in metadatas:
        section_id = str(meta.get("section_id") or "").strip()
        if not section_id:
            continue
        entry = sections.setdefault(
            section_id,
            {
                "section_id": section_id,
                "title": str(meta.get("section_title") or ""),
                "level": _to_int(meta.get("section_level")),
                "page_start": None,
                "page_end": None,
                "char_count": 0,
                "chunk_count": 0,
            },
        )
        entry["chunk_count"] += 1
        char_len = _to_int(meta.get("char_length"))
        if char_len is not None:
            entry["char_count"] += char_len
        ps, pe = _to_int(meta.get("page_start")), _to_int(meta.get("page_end"))
        if ps is not None:
            entry["page_start"] = ps if entry["page_start"] is None else min(entry["page_start"], ps)
        if pe is not None:
            entry["page_end"] = pe if entry["page_end"] is None else max(entry["page_end"], pe)
    return sorted(sections.values(), key=lambda s: (s["page_start"] or 0, s["section_id"]))


def _to_int(value: Any) -> Optional[int]:
    if value in (None, "", "None"):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------- #
# 首页统计
# --------------------------------------------------------------------------- #


def _history_stats() -> Dict[str, Any]:
    """从会话消息表统计无依据陈述数与引用覆盖率。

    - ``unsupported_claims``: assistant 消息中 ``verification.passed == false`` 的条数；
    - ``citation_coverage``: 有引用的 assistant 轮次 / 有答案的 assistant 轮次；
      无历史时返回 ``None``，前端显示 ``—``。
    """
    unsupported = 0
    answered = 0
    with_citation = 0
    with session() as conn:
        rows = conn.execute(
            "SELECT citations_json, retrieval_meta_json FROM messages WHERE role = 'assistant'"
        ).fetchall()
    for row in rows:
        content_nonempty = True  # assistant 消息即一轮有答案的对话
        meta: Dict[str, Any] = {}
        if row["retrieval_meta_json"]:
            try:
                meta = json.loads(row["retrieval_meta_json"])
            except json.JSONDecodeError:
                meta = {}
        verification = meta.get("verification") or {}
        citations = row["citations_json"]
        has_citation = bool(citations and citations != "[]")
        if content_nonempty:
            answered += 1
            if has_citation:
                with_citation += 1
        if verification.get("passed") is False:
            unsupported += 1
    coverage: Optional[float] = None
    if answered > 0:
        coverage = round(with_citation / answered, 4)
    return {"unsupported_claims": unsupported, "citation_coverage": coverage}


def overview(engine: Any) -> Dict[str, Any]:
    """首页四个统计块 + 最近解析列表。"""
    backfill_from_vector_store(engine)

    # chunks 取 Chroma 计数（向量库真值）；chapters/documents 取注册表
    store = engine.vector_store
    chunks = 0
    try:
        for name in store.list_collections():
            chunks += store.collection_count(name)
    except Exception as exc:
        logger.warning(f"统计向量片段数失败: {exc}")

    with session() as conn:
        documents = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        chapters = conn.execute(
            "SELECT COALESCE(SUM(chapters), 0) FROM documents"
        ).fetchone()[0]
        recent = conn.execute(
            "SELECT * FROM documents ORDER BY uploaded_at DESC, doc_id DESC LIMIT 5"
        ).fetchall()

    history = _history_stats()
    return {
        "documents": documents,
        "chapters": chapters,
        "chunks": chunks,
        "unsupported_claims": history["unsupported_claims"],
        "citation_coverage": history["citation_coverage"],
        "recent_documents": [_row_to_summary(r) for r in recent],
    }
