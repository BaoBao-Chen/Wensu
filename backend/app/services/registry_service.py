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

import copy
import json
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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
    category = row["category"] if "category" in row.keys() else None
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
        "source_hash": row["source_hash"] if "source_hash" in row.keys() else None,
        "uploaded_at": row["uploaded_at"],
        "indexed_at": row["indexed_at"],
        "error": row["error"],
        "category": category,
    }


def _suffix_type(filename: str) -> str:
    suf = Path(filename or "").suffix.lower()
    return suf.lstrip(".")


def _like_escape(value: str) -> str:
    """转义 LIKE 通配符（% / _ / 反斜杠），配合 SQL 中的 ``ESCAPE '\\'`` 使用。"""
    return str(value).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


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
    source_hash: Optional[str] = None,
    error: Optional[str] = None,
    indexed_at: Optional[str] = None,
    category: Optional[str] = None,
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
                 summary_one_line, source_hash, uploaded_at, indexed_at, error, category)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                source_hash=COALESCE(excluded.source_hash, documents.source_hash),
                indexed_at=excluded.indexed_at,
                error=excluded.error,
                category=COALESCE(excluded.category, documents.category)
            """,
            (
                doc_id, filename, doc_name, file_type, size_bytes, pages, words,
                chapters, chunks, status, stage, progress, collection,
                summary_one_line, source_hash, uploaded_at, indexed_at, error, category,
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


# 排序字段白名单（SQL 拼接只允许白名单列名，杜绝注入）
_SORT_COLUMNS = {
    "uploaded_at": "uploaded_at",
    "doc_name": "doc_name",
    "chapters": "chapters",
    "chunks": "chunks",
}
_ORDER_DIRS = {"asc": "ASC", "desc": "DESC"}


def list_documents(
    query: Optional[str] = None,
    file_type: Optional[str] = None,
    status: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
    collection: Optional[str] = None,
    sort: Optional[str] = None,
    order: Optional[str] = None,
    section_doc_ids: Optional[set] = None,
) -> Dict[str, Any]:
    """分页 + 模糊/类型/状态过滤；返回 ``{items, total, page, page_size}``。

    ``section_doc_ids``：按章节标题命中的 doc_id 集合（由读侧索引快照算出）；
    与文件名模糊命中取并集。排序列名与方向走白名单，不直接拼接外部入参。
    """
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
        like = f"%{_like_escape(query)}%"
        name_clause = (
            "(doc_name LIKE ? ESCAPE '\\' OR filename LIKE ? ESCAPE '\\')"
        )
        params.extend([like, like])
        if section_doc_ids:
            placeholders = ",".join("?" for _ in section_doc_ids)
            where.append(f"({name_clause} OR doc_id IN ({placeholders}))")
            params.extend(list(section_doc_ids))
        else:
            where.append(name_clause)
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""

    sort_col = _SORT_COLUMNS.get(sort or "", "uploaded_at")
    order_dir = _ORDER_DIRS.get((order or "").lower(), "DESC")
    order_sql = f"ORDER BY {sort_col} {order_dir}, doc_id DESC"

    with session() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) FROM documents {where_sql}", params
        ).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM documents {where_sql} "
            f"{order_sql} LIMIT ? OFFSET ?",
            params + [page_size, (page - 1) * page_size],
        ).fetchall()
    return {
        "items": [_row_to_summary(r) for r in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


# 允许的文档分类（L-17）
VALID_CATEGORIES = {"primary", "compare", "reference"}


_UNSET = "__unset__"


def patch_document(
    doc_id: str,
    *,
    title: Optional[str] = None,
    category: Any = _UNSET,
) -> Optional[Dict[str, Any]]:
    """更新展示名 / 分类；返回更新后的注册表摘要，不存在返回 None。

    ``category`` 用哨兵区分"未传"与"显式清空"；``None`` 落库 NULL。
    """
    with session() as conn:
        row = conn.execute(
            "SELECT * FROM documents WHERE doc_id = ?", (doc_id,)
        ).fetchone()
        if not row:
            return None
        sets: List[str] = []
        params: List[Any] = []
        if title is not None:
            sets.append("doc_name = ?")
            params.append(title)
        if category != "__unset__":
            sets.append("category = ?")
            params.append(category if category in VALID_CATEGORIES else None)
        if sets:
            params.append(doc_id)
            conn.execute(
                f"UPDATE documents SET {', '.join(sets)} WHERE doc_id = ?",
                params,
            )
        row = conn.execute(
            "SELECT * FROM documents WHERE doc_id = ?", (doc_id,)
        ).fetchone()
    return _row_to_summary(row) if row else None


# --------------------------------------------------------------------------- #
# 用户偏好（视图模式等，轻量 KV；懒建表，不碰主迁移脚本）
# --------------------------------------------------------------------------- #

_PREFS_KEY = "library_view"


def _ensure_prefs_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS app_prefs (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL DEFAULT ''
        )
        """
    )


def get_prefs() -> Dict[str, str]:
    """读取全部偏好（当前仅视图模式）。"""
    with session() as conn:
        _ensure_prefs_table(conn)
        rows = conn.execute("SELECT key, value FROM app_prefs").fetchall()
    return {r["key"]: r["value"] for r in rows}


def set_pref(key: str, value: str) -> Dict[str, str]:
    """写入单条偏好（upsert）。"""
    with session() as conn:
        _ensure_prefs_table(conn)
        conn.execute(
            """
            INSERT INTO app_prefs(key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value
            """,
            (key, value),
        )
        rows = conn.execute("SELECT key, value FROM app_prefs").fetchall()
    return {r["key"]: r["value"] for r in rows}


# --------------------------------------------------------------------------- #
# 向量库聚合（回填 + 章节树）
# --------------------------------------------------------------------------- #

# 进程内元数据缓存：一次全量拉取全部 collection 的 chunk metadata（3500+ 条），
# 章节树 / 列表章节数 / 首页统计 / 回填都复用这份只读快照。
#
# 失效策略（显式为主，TTL 兜底）：
# - 任何 Chroma 写操作（upsert / delete_by_doc_id / delete_by_source /
#   delete_collection / update_metadata）写完后由向量库层调用
#   :func:`invalidate_metadata_cache` 清掉；注册表删除、入库管线完成处
#   也显式清一次；
# - ``_META_CACHE_TTL`` 仅作兜底（跨进程误改、遗漏写路径时不至于永久脏读），
#   不是唯一失效手段。
_META_CACHE_TTL = 300.0
_meta_cache: Dict[Tuple[int, Tuple[str, ...]], Tuple[float, Dict[str, List[Dict[str, Any]]]]] = {}
_meta_cache_lock = threading.RLock()


def invalidate_metadata_cache() -> None:
    """清空元数据缓存（任何 Chroma 写操作完成后调用）。

    同步清空章节树预聚合索引：索引派生自 metadata 快照，快照失效后旧树即为脏读。
    """
    with _meta_cache_lock:
        _meta_cache.clear()
    try:
        from app.services import section_index

        section_index.invalidate()
    except Exception as exc:  # pragma: no cover - 索引不可用不阻断写路径
        logger.warning(f"清空章节树索引失败（忽略）: {exc}")


def _iter_collection_metadatas(engine: Any) -> Dict[str, List[Dict[str, Any]]]:
    """按 collection 读出全部 chunk metadata（进程内缓存，测试可 monkeypatch 向量库）。

    返回值为缓存内容的深拷贝，调用方就地修改不会污染缓存；缓存键包含
    collection 名单，新增 / 删除知识库后键变化自然 miss。
    """
    store = engine.vector_store
    try:
        names = store.list_collections()
    except Exception as exc:  # 向量库不可用 → 上游 502/空态，这里只记日志
        logger.warning(f"读取知识库列表失败（回填注册表）: {exc}")
        return {}  # 不可用结果不进缓存

    key = (id(store), tuple(sorted(names)))
    now = time.monotonic()
    with _meta_cache_lock:
        hit = _meta_cache.get(key)
        if hit is not None and now - hit[0] < _META_CACHE_TTL:
            return copy.deepcopy(hit[1])

    result: Dict[str, List[Dict[str, Any]]] = {}
    for name in names:
        try:
            col = store.get_or_create_collection(name)
            got = col.get(include=["metadatas"])
            result[name] = [m or {} for m in (got.get("metadatas") or [])]
        except Exception as exc:
            logger.warning(f"读取 collection={name} metadata 失败: {exc}")
            result[name] = []

    with _meta_cache_lock:
        _meta_cache[key] = (now, copy.deepcopy(result))
    return copy.deepcopy(result)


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


def _level_from_path(path: str) -> Optional[int]:
    """从 ``section_path``（按 `>` / `＞` 分段）推断层级；无路径返回 None。"""
    if not path:
        return None
    segs = [s for s in re.split(r"[>＞]", path) if s.strip()]
    return len(segs) if segs else None


def aggregate_sections(metadatas: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按 section_id 聚合 chunk metadata → 章节结构列表（章节树接口用）。

    节点保留既有字段（``section_id/section_title/section_path/char_count/...``），
    并补 ``parent_id``（显式元数据）、``level``、``order``（第一次出现的 chunk 顺序），
    供 :func:`build_section_tree` 拼出父子树。历史 chunk 未带父章节元数据时，
    这里不强行定父，交给树侧按 level + 出现顺序推断（读侧兼容，不落库）。
    """
    sections: Dict[str, Dict[str, Any]] = {}
    for idx, meta in enumerate(metadatas):
        section_id = str(meta.get("section_id") or "").strip()
        if not section_id:
            continue
        entry = sections.setdefault(
            section_id,
            {
                "section_id": section_id,
                "title": str(meta.get("section_title") or ""),
                "section_path": str(meta.get("section_path") or ""),
                "level": _to_int(meta.get("section_level")),
                "parent_id": None,
                "order": idx,
                "chunk_index": None,
                "page_start": None,
                "page_end": None,
                "char_count": 0,
                "chunk_count": 0,
            },
        )
        entry["chunk_count"] += 1
        if entry["parent_id"] is None:
            parent = str(meta.get("section_parent_id") or "").strip()
            if parent and parent != section_id:
                entry["parent_id"] = parent
        char_len = _to_int(meta.get("char_length"))
        if char_len is not None:
            entry["char_count"] += char_len
        ci = _to_int(meta.get("chunk_index"))
        if ci is not None:
            entry["chunk_index"] = ci if entry["chunk_index"] is None else min(entry["chunk_index"], ci)
        ps, pe = _to_int(meta.get("page_start")), _to_int(meta.get("page_end"))
        if ps is not None:
            entry["page_start"] = ps if entry["page_start"] is None else min(entry["page_start"], ps)
        if pe is not None:
            entry["page_end"] = pe if entry["page_end"] is None else max(entry["page_end"], pe)
    return sorted(
        sections.values(),
        key=lambda s: (s["page_start"] or 0, s["chunk_index"] if s["chunk_index"] is not None else s["order"], s["section_id"]),
    )


def build_section_tree(sections: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把扁平章节列表拼成父子树。

    节点契约字段：``id / parent_id / title / level / page_start / page_end /
    chunk_count / children``（字段名不变）；既有聚合字段原样保留。

    父节点解析顺序（读侧推断，不改库、不改 chunk 元数据）：
    1. 显式 ``section_parent_id``（新入库 chunk 元数据）且能在本集合内解析 → 直接挂载；
    2. 否则按 ``level`` + 文档顺序做栈式推断：遇到 level=L 的节点，弹出栈里
       level ≥ L 的节点，栈顶（level < L）即父节点；栈空则顶层（``parent_id=null``）。
    3. ``level`` 缺失时用 ``section_path`` 段数推断；两者都没有时退化为顶层 level=1，
       并在节点上标 ``level_inferred=true``（仅展示用，不影响契约字段）。

    ``parent_id`` 指向的父章节不在本集合内时，退化为顶层节点，避免悬空引用。
    """
    nodes: Dict[str, Dict[str, Any]] = {}
    for sec in sections:
        explicit_level = _to_int(sec.get("level"))
        inferred_level = _level_from_path(sec.get("section_path") or "")
        if explicit_level is not None:
            level, level_inferred = explicit_level, False
        elif inferred_level is not None:
            level, level_inferred = inferred_level, True
        else:
            level, level_inferred = 1, True

        node: Dict[str, Any] = {
            "id": sec["section_id"],
            "parent_id": sec.get("parent_id"),
            "title": sec.get("title") or "",
            "level": level,
            "page_start": sec.get("page_start"),
            "page_end": sec.get("page_end"),
            "chunk_count": sec.get("chunk_count", 0),
            "children": [],
            "level_inferred": level_inferred,
            "order": sec.get("order", 0),
            "chunk_index": sec.get("chunk_index"),
            # 向后兼容：既有字段原样带出
            "section_id": sec["section_id"],
            "section_title": sec.get("title") or "",
            "section_path": sec.get("section_path") or "",
            "char_count": sec.get("char_count", 0),
            "has_summary": sec.get("has_summary"),
            "summary": sec.get("summary"),
        }
        nodes[node["id"]] = node

    ordered = sorted(
        nodes.values(),
        key=lambda n: (
            n["page_start"] or 0,
            n.get("chunk_index") if n.get("chunk_index") is not None else n.get("order", 0),
            n["id"],
        ),
    )

    stack: List[Dict[str, Any]] = []
    roots: List[Dict[str, Any]] = []
    for node in ordered:
        explicit_pid = node["parent_id"]
        if explicit_pid and explicit_pid in nodes and explicit_pid != node["id"]:
            parent = nodes[explicit_pid]
            # 栈对齐到显式父节点的祖先路径，保证后续推断基准一致
            stack = [n for n in stack if n["level"] < parent["level"]] + [parent]
        else:
            while stack and stack[-1]["level"] >= node["level"]:
                stack.pop()
            parent = stack[-1] if stack else None
            node["parent_id"] = parent["id"] if parent else None

        if parent is not None:
            parent["children"].append(node)
        else:
            roots.append(node)
        stack.append(node)

    def _sort(ns: List[Dict[str, Any]]) -> None:
        ns.sort(
            key=lambda n: (
                n["page_start"] or 0,
                n.get("chunk_index") if n.get("chunk_index") is not None else n.get("order", 0),
                n["id"],
            )
        )
        for n in ns:
            _sort(n["children"])

    _sort(roots)
    return roots


def delete_document(doc_id: str) -> bool:
    """删除注册表行与该文档的章节摘要缓存；返回是否存在过记录。

    向量片段由路由层按 doc_id 清 Chroma；本函数只负责 SQLite 侧（注册表 + 摘要缓存）。
    删除后显式清空元数据缓存，避免后续聚合读到已删文档的旧 metadata。
    """
    with session() as conn:
        row = conn.execute(
            "SELECT doc_id FROM documents WHERE doc_id = ?", (doc_id,)
        ).fetchone()
        if not row:
            return False
        conn.execute("DELETE FROM documents WHERE doc_id = ?", (doc_id,))
        conn.execute("DELETE FROM chapter_summaries WHERE doc_id = ?", (doc_id,))
    invalidate_metadata_cache()
    return True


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
    return {
        "unsupported_claims": unsupported,
        "citation_coverage": coverage,
        "citation_stats": {"answered": answered, "with_citation": with_citation},
    }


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
    coverage = history["citation_coverage"]
    return {
        "documents": documents,
        "chapters": chapters,
        "chunks": chunks,
        "unsupported_claims": history["unsupported_claims"],
        "citation_coverage": coverage,
        # Q-13：同一口径的百分比与分子分母一起下发，前端各处直接展示这个数，
        # 不再各自 Math.round 造成「96% / 95%」两种读法
        "citation_coverage_percent": (
            round(coverage * 100, 1) if coverage is not None else None
        ),
        "citation_stats": history["citation_stats"],
        "recent_documents": [_row_to_summary(r) for r in recent],
    }
