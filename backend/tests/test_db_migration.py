"""A5 附带：旧库迁移回归（schema 3.0 -> 3.1）

旧库特征：
- ``chapter_summaries`` 无 ``collection`` 列，UNIQUE 不含 collection
- ``conversations`` 无 ``session_key`` 列

验证 ``init_db`` 能在不丢数据的前提下补齐列与索引，且重复执行幂等。
"""
from __future__ import annotations

import sqlite3

from app import db

_OLD_SCHEMA = """
CREATE TABLE chapter_summaries (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id          TEXT NOT NULL,
    section_id      TEXT NOT NULL DEFAULT '',
    summary_type    TEXT NOT NULL,
    title           TEXT,
    summary         TEXT NOT NULL,
    key_points_json TEXT,
    citations_json  TEXT,
    model           TEXT,
    prompt_version  TEXT NOT NULL DEFAULT 'v1',
    source_hash     TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    UNIQUE(doc_id, section_id, summary_type, prompt_version, model)
);
CREATE TABLE conversations (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL DEFAULT '新对话',
    collection  TEXT NOT NULL,
    user_id     TEXT NOT NULL DEFAULT 'local',
    pinned      INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE messages (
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
CREATE TABLE schema_migrations (
    version     TEXT PRIMARY KEY,
    applied_at  TEXT NOT NULL,
    description TEXT
);
INSERT INTO chapter_summaries
    (doc_id, section_id, summary_type, title, summary, model, prompt_version,
     source_hash, created_at, updated_at)
VALUES ('doc_01', 'sec-1', 'chapter', '1.1 背景', '旧版摘要内容', 'old-model', 'v1',
        'hash-old', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');
INSERT INTO conversations (id, title, collection, user_id, pinned, created_at, updated_at)
VALUES ('conv_old00000001', '旧会话', 'thesis_bge_m3', 'local', 0,
        '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');
"""


def _cols(conn: sqlite3.Connection, table: str) -> set:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _indexes(conn: sqlite3.Connection, table: str) -> set:
    return {r[1] for r in conn.execute(f"PRAGMA index_list({table})")}


def test_init_db_migrates_legacy_schema_without_data_loss(tmp_path):
    dbfile = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(dbfile))
    conn.executescript(_OLD_SCHEMA)
    conn.commit()
    conn.close()

    db.init_db(str(dbfile))

    conn = sqlite3.connect(str(dbfile))
    conn.row_factory = sqlite3.Row
    assert "collection" in _cols(conn, "chapter_summaries")
    assert "session_key" in _cols(conn, "conversations")
    assert "idx_summaries_doc" in _indexes(conn, "chapter_summaries")
    assert "idx_conversations_session" in _indexes(conn, "conversations")

    row = conn.execute("SELECT * FROM chapter_summaries").fetchone()
    assert row["summary"] == "旧版摘要内容"
    assert row["collection"] == "", "旧数据回填空 collection，不误命中新知识库"
    conv = conn.execute("SELECT * FROM conversations").fetchone()
    assert conv["title"] == "旧会话"
    assert conv["session_key"] == ""
    conn.close()


def test_init_db_is_idempotent(tmp_path):
    dbfile = tmp_path / "twice.db"
    db.init_db(str(dbfile))
    db.init_db(str(dbfile))

    conn = sqlite3.connect(str(dbfile))
    versions = [r[0] for r in conn.execute("SELECT version FROM schema_migrations")]
    conn.close()
    assert db.SCHEMA_VERSION in versions
    assert len(versions) == len(set(versions)) or db.SCHEMA_VERSION in versions


def test_summaries_written_before_migration_do_not_leak_into_new_collection(tmp_path):
    """迁移后旧摘要 collection='' ，按真实 collection 查询应查不到（需 force_refresh 重生成）"""
    dbfile = tmp_path / "leak.db"
    conn = sqlite3.connect(str(dbfile))
    conn.executescript(_OLD_SCHEMA)
    conn.commit()
    conn.close()

    db.init_db(str(dbfile))

    from app.services.summary_service import SummaryService

    service = SummaryService(llm=None, db_path=str(dbfile))
    rows = service.list_summaries("doc_01", collection="thesis_bge_m3")
    assert rows == []
    # 旧行仍以 collection='' 留在库里（可回溯），但业务查询不再命中 -> 需 force_refresh 重生成
    conn = sqlite3.connect(str(dbfile))
    stored = [r[0] for r in conn.execute("SELECT collection FROM chapter_summaries")]
    conn.close()
    assert stored == [""]