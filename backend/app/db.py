"""SQLite 持久化基座（阶段3 起）

三块功能（章节总结 / 跨文档对比 / 会话历史与导出）共用同一份 SQLite 库，
表结构与《04_数据模型与接口设计.md》一致：

- ``chapter_summaries``：章级 / 全文摘要缓存（按内容哈希失效）
- ``conversations`` / ``messages``：会话与消息
- ``comparisons``：跨文档对比结果
- ``schema_migrations``：轻量版本表

约定：
- 连接按需创建（``check_same_thread=False``），开启 WAL 与 ``foreign_keys``；
- 所有时间字段为 UTC ISO8601 字符串；
- 表结构用 ``CREATE TABLE IF NOT EXISTS``，重复初始化幂等。
"""
from __future__ import annotations

import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, List, Optional

from app.config import get_settings
from app.utils.logger import logger

SCHEMA_VERSION = "3.4"

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS documents (
    doc_id            TEXT PRIMARY KEY,
    filename          TEXT NOT NULL DEFAULT '',
    doc_name          TEXT NOT NULL DEFAULT '',
    file_type         TEXT NOT NULL DEFAULT '',
    size_bytes        INTEGER,
    pages             INTEGER,
    words             INTEGER,
    chapters          INTEGER NOT NULL DEFAULT 0,
    chunks            INTEGER NOT NULL DEFAULT 0,
    status            TEXT NOT NULL DEFAULT 'pending',
    stage             TEXT NOT NULL DEFAULT '',
    progress          INTEGER NOT NULL DEFAULT 0,
    collection        TEXT NOT NULL DEFAULT '',
    summary_one_line  TEXT,
    source_hash       TEXT,
    uploaded_at       TEXT,
    indexed_at        TEXT,
    error             TEXT
);

CREATE TABLE IF NOT EXISTS chapter_summaries (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id          TEXT NOT NULL,
    section_id      TEXT NOT NULL DEFAULT '',
    summary_type    TEXT NOT NULL,
    collection      TEXT NOT NULL DEFAULT '',
    title           TEXT,
    summary         TEXT NOT NULL,
    key_points_json TEXT,
    citations_json  TEXT,
    model           TEXT,
    prompt_version  TEXT NOT NULL DEFAULT 'v1',
    source_hash     TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    UNIQUE(doc_id, section_id, summary_type, prompt_version, model, collection)
);

CREATE TABLE IF NOT EXISTS conversations (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL DEFAULT '新对话',
    collection  TEXT NOT NULL,
    user_id     TEXT NOT NULL DEFAULT 'local',
    session_key TEXT NOT NULL DEFAULT '',
    pinned      INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id                  TEXT PRIMARY KEY,
    conversation_id     TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    turn_index          INTEGER NOT NULL DEFAULT 0,
    role                TEXT NOT NULL,
    content             TEXT NOT NULL,
    citations_json      TEXT,
    retrieval_meta_json TEXT,
    model               TEXT,
    no_context          INTEGER NOT NULL DEFAULT 0,
    latency_ms          INTEGER,
    first_token_ms      INTEGER,
    feedback            INTEGER NOT NULL DEFAULT 0,
    created_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_conv_turn ON messages(conversation_id, turn_index);

CREATE TABLE IF NOT EXISTS comparisons (
    id              TEXT PRIMARY KEY,
    collection      TEXT NOT NULL,
    doc_ids_json    TEXT NOT NULL,
    dimensions_json TEXT NOT NULL,
    question        TEXT,
    result_json     TEXT NOT NULL,
    model           TEXT,
    created_at      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS schema_migrations (
    version     TEXT PRIMARY KEY,
    applied_at  TEXT NOT NULL,
    description TEXT
);

-- OCR 半自动触发：云端 OCR 异步任务账本（进程内事件镜像 + SQLite 落盘，
-- 进程重启后仍能查到已结束任务的结果；事件历史 JSON 一并持久化，供 SSE 回放）。
CREATE TABLE IF NOT EXISTS ocr_jobs (
    job_id       TEXT PRIMARY KEY,
    doc_id       TEXT NOT NULL,
    filename     TEXT NOT NULL DEFAULT '',
    collection   TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'pending',
    stage        TEXT NOT NULL DEFAULT '',
    progress     INTEGER NOT NULL DEFAULT 0,
    retryable    INTEGER NOT NULL DEFAULT 0,
    error        TEXT,
    result_json  TEXT,
    events_json  TEXT NOT NULL DEFAULT '[]',
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ocr_jobs_doc ON ocr_jobs(doc_id, updated_at DESC);
"""

# 索引单独一段：必须在迁移之后建，否则旧库缺新列时会报 "no such column"
_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_summaries_doc
    ON chapter_summaries(collection, doc_id, summary_type);
CREATE INDEX IF NOT EXISTS idx_conversations_updated ON conversations(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_conversations_session
    ON conversations(session_key, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_messages_conv_turn ON messages(conversation_id, turn_index);
CREATE INDEX IF NOT EXISTS idx_comparisons_created ON comparisons(created_at DESC);
"""


def utc_now() -> str:
    """当前 UTC 时间（ISO8601，秒级）"""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def new_id(prefix: str) -> str:
    """生成带前缀的短 ID，如 ``conv_3f2a9c1b7d4e``"""
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def get_db_path() -> Path:
    """当前配置下的 SQLite 文件路径（父目录自动创建）"""
    path = Path(get_settings().app_db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def connect(db_path: Optional[str | Path] = None) -> sqlite3.Connection:
    """创建连接（测试可直接传临时路径）"""
    target = Path(db_path) if db_path else get_db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), check_same_thread=False, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    # Windows 上新库文件可能被杀软/索引器瞬态占用，WAL 切换重试一次
    for _attempt in range(3):
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            break
        except sqlite3.OperationalError as exc:
            if _attempt == 2:
                raise
            time.sleep(0.1)
    return conn


@contextmanager
def session(db_path: Optional[str | Path] = None) -> Iterator[sqlite3.Connection]:
    """事务上下文：正常退出提交，异常回滚后抛出"""
    conn = connect(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _migrate(conn: sqlite3.Connection) -> List[str]:
    """把旧库升级到当前 schema；返回本次执行的迁移说明（幂等）"""
    applied: List[str] = []

    # 3.1：chapter_summaries 增加 collection（多知识库摘要不串台）
    summary_cols = _columns(conn, "chapter_summaries")
    if summary_cols and "collection" not in summary_cols:
        conn.executescript(
            """
            ALTER TABLE chapter_summaries RENAME TO chapter_summaries_legacy;
            CREATE TABLE chapter_summaries (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id          TEXT NOT NULL,
                section_id      TEXT NOT NULL DEFAULT '',
                summary_type    TEXT NOT NULL,
                collection      TEXT NOT NULL DEFAULT '',
                title           TEXT,
                summary         TEXT NOT NULL,
                key_points_json TEXT,
                citations_json  TEXT,
                model           TEXT,
                prompt_version  TEXT NOT NULL DEFAULT 'v1',
                source_hash     TEXT,
                created_at      TEXT NOT NULL,
                updated_at      TEXT NOT NULL,
                UNIQUE(doc_id, section_id, summary_type, prompt_version, model, collection)
            );
            INSERT INTO chapter_summaries
                (id, doc_id, section_id, summary_type, collection, title, summary,
                 key_points_json, citations_json, model, prompt_version, source_hash,
                 created_at, updated_at)
            SELECT id, doc_id, section_id, summary_type, '', title, summary,
                   key_points_json, citations_json, model, prompt_version, source_hash,
                   created_at, updated_at
            FROM chapter_summaries_legacy;
            DROP TABLE chapter_summaries_legacy;
            CREATE INDEX IF NOT EXISTS idx_summaries_doc
                ON chapter_summaries(collection, doc_id, summary_type);
            """
        )
        applied.append("chapter_summaries.collection")

    # 3.3：documents 增加 source_hash（入库内容哈希；reparse 后必须更新）
    doc_cols = _columns(conn, "documents")
    if doc_cols and "source_hash" not in doc_cols:
        conn.execute("ALTER TABLE documents ADD COLUMN source_hash TEXT")
        applied.append("documents.source_hash")

    # P7-ocr：documents 记录最近一次 OCR 任务 job_id（幂等触发 / 状态回写用）
    if doc_cols and "ocr_job_id" not in doc_cols:
        conn.execute("ALTER TABLE documents ADD COLUMN ocr_job_id TEXT")
        applied.append("documents.ocr_job_id")

    # 3.1：conversations 增加 session_key（未传 conversation_id 时按会话键复用）
    conv_cols = _columns(conn, "conversations")
    if conv_cols and "session_key" not in conv_cols:
        conn.execute(
            "ALTER TABLE conversations ADD COLUMN session_key TEXT NOT NULL DEFAULT ''"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_conversations_session "
            "ON conversations(session_key, updated_at DESC)"
        )
        applied.append("conversations.session_key")

    # 3.4：documents 增加 category（主文档 / 对比对象 / 参考文献）
    doc_cols = _columns(conn, "documents")
    if doc_cols and "category" not in doc_cols:
        conn.execute("ALTER TABLE documents ADD COLUMN category TEXT")
        applied.append("documents.category")

    # 3.4：messages 增加 feedback_at（赞同/反对的最近操作时间，撤销时清空）
    msg_cols = _columns(conn, "messages")
    if msg_cols and "feedback_at" not in msg_cols:
        conn.execute("ALTER TABLE messages ADD COLUMN feedback_at TEXT")
        applied.append("messages.feedback_at")

    return applied


def init_db(db_path: Optional[str | Path] = None) -> Path:
    """建表 + 迁移（幂等）；返回实际使用的库文件路径"""
    target = Path(db_path) if db_path else get_db_path()
    with session(target) as conn:
        conn.executescript(_SCHEMA_SQL)
        applied = _migrate(conn)
        conn.executescript(_INDEX_SQL)
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at, description) "
            "VALUES (?, ?, ?)",
            (SCHEMA_VERSION, utc_now(), "阶段3：章节总结 / 跨文档对比 / 会话历史"),
        )
        if applied:
            conn.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at, description) "
                "VALUES (?, ?, ?)",
                (SCHEMA_VERSION, utc_now(), "迁移：" + ", ".join(applied)),
            )
    if applied:
        logger.info(f"SQLite 已迁移: {', '.join(applied)} -> {target}")
    logger.info(f"SQLite 就绪: {target}")
    return target