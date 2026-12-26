"""会话历史与导出服务（阶段3：历史会话线）

对外提供：
- 会话 CRUD：建会话 / 列表（标题 + 消息正文模糊搜索、分页、置顶排序）/
  详情 / 重命名 / 置顶 / 删除（级联删消息）
- 消息写入：``append_message`` 追加单条；``record_turn`` 一次写入 user +
  assistant 两条消息（供聊天链路在集成时调用）
- 导出：``md`` / ``docx`` / ``json`` 三种格式，返回 ``(bytes, filename, media_type)``

存储约定：
- 引用统一规范化成 dict 列表后写入 ``citations_json``；
- 检索指标与校验结果合并存入 ``retrieval_meta_json``（``{"retrieval":..., "verification":...}``）；
- 时间字段为 ``app.db.utc_now()`` 产生的 UTC ISO8601 字符串。
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from io import BytesIO
from typing import Any, Optional

from app.config import get_settings
from app.db import new_id, session, utc_now

VALID_FORMATS = {"md", "docx", "json"}

# 文件名非法字符（Windows / 通用）
_UNSAFE_FILENAME_RE = re.compile(r'[\\/:*?"<>|\s]+')


class ConversationNotFound(Exception):
    """会话不存在（服务层抛出；路由层映射为 404）"""


# --------------------------------------------------------------------------- #
# 序列化辅助
# --------------------------------------------------------------------------- #

def _normalize_citations(citations: Any) -> list[dict]:
    """把 Citation 对象列表 / dict 列表统一成 dict 列表。"""
    if not citations:
        return []
    normalized: list[dict] = []
    for c in citations:
        if hasattr(c, "to_dict"):
            normalized.append(c.to_dict())
        elif isinstance(c, dict):
            normalized.append(dict(c))
        else:
            normalized.append({"value": str(c)})
    return normalized


def _conv_row_to_dict(row: Any) -> dict:
    data = {
        "id": row["id"],
        "title": row["title"],
        "collection": row["collection"],
        "user_id": row["user_id"],
        "pinned": bool(row["pinned"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
    # 旧库可能没有 session_key 列（迁移前写入的行）
    try:
        data["session_key"] = row["session_key"] or ""
    except (IndexError, KeyError):
        data["session_key"] = ""
    return data


def _message_row_to_dict(row: Any) -> dict:
    citations: list[dict] = []
    if row["citations_json"]:
        try:
            citations = json.loads(row["citations_json"])
        except json.JSONDecodeError:
            citations = []
    retrieval: Optional[dict] = None
    if row["retrieval_meta_json"]:
        try:
            retrieval = json.loads(row["retrieval_meta_json"])
        except json.JSONDecodeError:
            retrieval = None
    return {
        "id": row["id"],
        "conversation_id": row["conversation_id"],
        "turn_index": row["turn_index"],
        "role": row["role"],
        "content": row["content"],
        "citations": citations,
        "retrieval": retrieval,
        "model": row["model"],
        "no_context": bool(row["no_context"]),
        "latency_ms": row["latency_ms"],
        "first_token_ms": row["first_token_ms"],
        "feedback": row["feedback"],
        "created_at": row["created_at"],
    }


def _safe_filename(title: str, ext: str) -> str:
    base = _UNSAFE_FILENAME_RE.sub("_", (title or "").strip())[:60]
    if not base:
        base = "conversation"
    return f"{base}.{ext}"


# --------------------------------------------------------------------------- #
# 会话 CRUD
# --------------------------------------------------------------------------- #

def create_conversation(
    title: Optional[str] = None,
    collection: Optional[str] = None,
    session_key: Optional[str] = None,
) -> dict:
    """新建会话；空标题写"新对话"；``session_key`` 用于"未传 conversation_id 时复用最近会话"。"""
    settings = get_settings()
    collection = collection or settings.default_collection
    title = (title or "").strip() or "新对话"
    session_key = (session_key or "").strip()
    now = utc_now()
    conv_id = new_id("conv")
    with session() as conn:
        conn.execute(
            "INSERT INTO conversations "
            "(id, title, collection, user_id, session_key, pinned, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 0, ?, ?)",
            (conv_id, title, collection, "local", session_key, now, now),
        )
        row = conn.execute(
            "SELECT * FROM conversations WHERE id = ?", (conv_id,)
        ).fetchone()
    return _conv_row_to_dict(row)


def find_recent_conversation(
    session_key: str,
    collection: Optional[str] = None,
    within_minutes: int = 30,
) -> Optional[dict]:
    """按 session_key 找"最近一次活跃会话"（窗口内、同 collection），供未传 id 时复用。

    Args:
        session_key: 客户端会话键（前端固定标识，或 UA+IP+collection 的哈希）
        collection: 知识库名；给定时只在该库内复用
        within_minutes: 复用窗口（分钟），<=0 表示不复用
    """
    key = (session_key or "").strip()
    if not key or within_minutes is None or int(within_minutes) <= 0:
        return None

    settings = get_settings()
    collection = collection or settings.default_collection
    cutoff = (
        datetime.now(timezone.utc) - timedelta(minutes=int(within_minutes))
    ).replace(microsecond=0).isoformat()

    with session() as conn:
        row = conn.execute(
            "SELECT * FROM conversations "
            "WHERE session_key = ? AND collection = ? AND updated_at >= ? "
            "ORDER BY updated_at DESC LIMIT 1",
            (key, collection, cutoff),
        ).fetchone()
    return _conv_row_to_dict(row) if row else None


# 首问去重窗口（小时）：同一 collection 下"首轮提问完全相同"的单轮会话，
# 在窗口内视为同一次提问的重复提交，直接复用而不是并排建两条（侧栏不出现并列重复项）。
FIRST_QUESTION_DEDUPE_HOURS = 24
# 参与去重的会话最多允许的消息条数（一轮问答 = user + assistant 两条）
FIRST_QUESTION_DEDUPE_MAX_MESSAGES = 2


def find_conversation_by_first_question(
    question: str,
    collection: Optional[str] = None,
    session_key: str = "",
    within_hours: int = FIRST_QUESTION_DEDUPE_HOURS,
) -> Optional[dict]:
    """找"首轮提问与本次完全相同"的既有会话，用于避免重复提问并排生成多条会话。

    两条命中路径（任一满足即复用）：
    1. 同一 ``session_key`` 且首问文本完全一致 —— 不看时间窗口（同一客户端重复问同一句，
       本就该落在同一条会话里，而不是侧栏里并排出两条一样的标题）；
    2. 首问文本一致、且该会话仍只有一轮问答（≤2 条消息）、在 ``within_hours`` 窗口内
       —— 覆盖"换了个 session_key 又问了同一句"的重复提交（例如脚本/多标签页）。
       已经聊过多的会话不参与这条，避免把用户的新对话并回旧会话。

    Args:
        question: 本轮问题原文
        collection: 知识库名（不同库不混）
        session_key: 客户端会话键；为空时只走路径 2
        within_hours: 路径 2 的时间窗口（小时），<=0 表示关闭路径 2
    """
    text = (question or "").strip()
    if not text:
        return None
    settings = get_settings()
    collection = collection or settings.default_collection
    key = (session_key or "").strip()

    cutoff = ""
    if within_hours and int(within_hours) > 0:
        cutoff = (
            datetime.now(timezone.utc) - timedelta(hours=int(within_hours))
        ).replace(microsecond=0).isoformat()

    with session() as conn:
        # 路径 1：同 session_key + 首问一致
        if key:
            row = conn.execute(
                "SELECT c.* FROM conversations c "
                "JOIN messages m ON m.conversation_id = c.id "
                "WHERE c.session_key = ? AND c.collection = ? "
                "AND m.role = 'user' AND m.turn_index = 0 AND m.content = ? "
                "ORDER BY c.updated_at DESC LIMIT 1",
                (key, collection, text),
            ).fetchone()
            if row:
                return _conv_row_to_dict(row)
        # 路径 2：首问一致 + 单轮会话 + 时间窗口内
        if cutoff:
            row = conn.execute(
                "SELECT c.* FROM conversations c "
                "JOIN messages m ON m.conversation_id = c.id "
                "WHERE c.collection = ? AND m.role = 'user' AND m.turn_index = 0 "
                "AND m.content = ? AND c.updated_at >= ? "
                "AND (SELECT COUNT(*) FROM messages x WHERE x.conversation_id = c.id) <= ? "
                "ORDER BY c.updated_at DESC LIMIT 1",
                (collection, text, cutoff, FIRST_QUESTION_DEDUPE_MAX_MESSAGES),
            ).fetchone()
            if row:
                return _conv_row_to_dict(row)
    return None


def list_conversations(
    query: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
    collection: Optional[str] = None,
) -> dict:
    """会话列表。

    - ``query`` 同时模糊匹配会话标题与消息正文（LIKE，大小写不敏感）；
    - 排序：置顶优先（pinned DESC），其次最近更新在前（updated_at DESC）；
    - ``page_size`` 默认 ``settings.history_page_size``，上限
      ``settings.history_max_page_size``。
    """
    settings = get_settings()
    page = max(1, int(page or 1))
    if not page_size:
        page_size = settings.history_page_size
    page_size = max(1, min(int(page_size), settings.history_max_page_size))

    where: list[str] = []
    params: list[Any] = []
    if collection:
        where.append("collection = ?")
        params.append(collection)
    if query:
        like = f"%{query}%"
        where.append(
            "(title LIKE ? OR EXISTS ("
            "SELECT 1 FROM messages m WHERE m.conversation_id = conversations.id "
            "AND m.content LIKE ?))"
        )
        params.extend([like, like])
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""

    with session() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) FROM conversations {where_sql}", params
        ).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM conversations {where_sql} "
            "ORDER BY pinned DESC, updated_at DESC LIMIT ? OFFSET ?",
            params + [page_size, (page - 1) * page_size],
        ).fetchall()
    return {
        "items": [_conv_row_to_dict(r) for r in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def get_conversation(conversation_id: str, with_messages: bool = True) -> Optional[dict]:
    """会话详情；消息按 turn_index 升序，citations 从 JSON 反序列化为 list。"""
    with session() as conn:
        row = conn.execute(
            "SELECT * FROM conversations WHERE id = ?", (conversation_id,)
        ).fetchone()
        if not row:
            return None
        conv = _conv_row_to_dict(row)
        if with_messages:
            mrows = conn.execute(
                "SELECT * FROM messages WHERE conversation_id = ? "
                "ORDER BY turn_index ASC",
                (conversation_id,),
            ).fetchall()
            conv["messages"] = [_message_row_to_dict(r) for r in mrows]
        else:
            conv["messages"] = []
    return conv


def rename_conversation(conversation_id: str, title: str) -> Optional[dict]:
    """重命名会话；不存在返回 None。"""
    title = (title or "").strip() or "新对话"
    with session() as conn:
        cur = conn.execute(
            "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
            (title, utc_now(), conversation_id),
        )
        if cur.rowcount == 0:
            return None
        row = conn.execute(
            "SELECT * FROM conversations WHERE id = ?", (conversation_id,)
        ).fetchone()
    return _conv_row_to_dict(row)


def set_pinned(conversation_id: str, pinned: bool) -> Optional[dict]:
    """置顶 / 取消置顶；不存在返回 None。"""
    with session() as conn:
        cur = conn.execute(
            "UPDATE conversations SET pinned = ?, updated_at = ? WHERE id = ?",
            (1 if pinned else 0, utc_now(), conversation_id),
        )
        if cur.rowcount == 0:
            return None
        row = conn.execute(
            "SELECT * FROM conversations WHERE id = ?", (conversation_id,)
        ).fetchone()
    return _conv_row_to_dict(row)


def delete_conversation(conversation_id: str) -> bool:
    """删除会话（外键 ON DELETE CASCADE 连带删消息）；是否删除成功。"""
    with session() as conn:
        cur = conn.execute(
            "DELETE FROM conversations WHERE id = ?", (conversation_id,)
        )
        return cur.rowcount > 0


# --------------------------------------------------------------------------- #
# 消息写入
# --------------------------------------------------------------------------- #

def append_message(
    conversation_id: str,
    role: str,
    content: str,
    citations: Any = None,
    retrieval: Optional[dict] = None,
    model: Optional[str] = None,
    no_context: bool = False,
    latency_ms: Optional[int] = None,
    first_token_ms: Optional[int] = None,
) -> dict:
    """追加一条消息；turn_index 在会话内自增，并刷新会话 updated_at。

    会话不存在抛 :class:`ConversationNotFound`。
    """
    citations_json = (
        json.dumps(_normalize_citations(citations), ensure_ascii=False)
        if citations
        else None
    )
    retrieval_json = (
        json.dumps(retrieval, ensure_ascii=False) if retrieval is not None else None
    )
    now = utc_now()
    with session() as conn:
        exists = conn.execute(
            "SELECT 1 FROM conversations WHERE id = ?", (conversation_id,)
        ).fetchone()
        if not exists:
            raise ConversationNotFound(conversation_id)
        max_turn = conn.execute(
            "SELECT COALESCE(MAX(turn_index), -1) FROM messages "
            "WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()[0]
        turn_index = max_turn + 1
        msg_id = new_id("msg")
        conn.execute(
            "INSERT INTO messages "
            "(id, conversation_id, turn_index, role, content, citations_json, "
            "retrieval_meta_json, model, no_context, latency_ms, first_token_ms, "
            "feedback, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)",
            (
                msg_id,
                conversation_id,
                turn_index,
                role,
                content,
                citations_json,
                retrieval_json,
                model,
                1 if no_context else 0,
                latency_ms,
                first_token_ms,
                now,
            ),
        )
        conn.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ?",
            (now, conversation_id),
        )
        row = conn.execute(
            "SELECT * FROM messages WHERE id = ?", (msg_id,)
        ).fetchone()
    return _message_row_to_dict(row)


def record_turn(
    question: str,
    answer: str,
    *,
    conversation_id: Optional[str] = None,
    collection: Optional[str] = None,
    session_key: Optional[str] = None,
    citations: Any = None,
    retrieval: Optional[dict] = None,
    verification: Optional[dict] = None,
    model: Optional[str] = None,
    no_context: bool = False,
    latency_ms: Optional[int] = None,
    first_token_ms: Optional[int] = None,
) -> str:
    """记录一轮问答：user 消息 + assistant 消息，返回 conversation_id。

    - ``conversation_id=None`` 时自动新建会话，标题取问题前 20 字，空标题写"新对话"；
    - ``session_key`` 落到新会话上，便于"未传 conversation_id 时复用最近会话"；
    - ``citations`` 可以是 Citation 对象列表（有 ``to_dict()``）或 dict 列表；
    - ``retrieval`` 与 ``verification`` 合并存入 assistant 消息的检索元数据。
    """
    if conversation_id is None:
        title = (question or "").strip()[:20] or "新对话"
        conv = create_conversation(
            title=title, collection=collection, session_key=session_key
        )
        conversation_id = conv["id"]
    else:
        with session() as conn:
            row = conn.execute(
                "SELECT 1 FROM conversations WHERE id = ?", (conversation_id,)
            ).fetchone()
        if not row:
            raise ConversationNotFound(conversation_id)

    retrieval_meta: Optional[dict] = None
    if retrieval is not None or verification is not None:
        retrieval_meta = {"retrieval": retrieval, "verification": verification}

    append_message(
        conversation_id,
        "user",
        question,
        citations=None,
        retrieval=None,
        model=model,
        no_context=no_context,
        latency_ms=latency_ms,
        first_token_ms=first_token_ms,
    )
    append_message(
        conversation_id,
        "assistant",
        answer,
        citations=citations,
        retrieval=retrieval_meta,
        model=model,
        no_context=no_context,
        latency_ms=latency_ms,
        first_token_ms=first_token_ms,
    )
    return conversation_id


# --------------------------------------------------------------------------- #
# 导出：引用展示辅助
# --------------------------------------------------------------------------- #

def _section_name(c: dict) -> str:
    return c.get("section_title") or c.get("section_path") or "章节不详"


def _page_label(c: dict) -> str:
    ps, pe = c.get("page_start"), c.get("page_end")
    if ps is None and pe is None:
        return "页码不详"
    if pe is None:
        return f"第 {ps} 页"
    if ps is None:
        return f"第 {pe} 页"
    if ps == pe:
        return f"第 {ps} 页"
    return f"第 {ps}-{pe} 页"


def _citation_text(c: dict) -> str:
    doc_id = c.get("doc_id") or "文档不详"
    section = _section_name(c)
    page = _page_label(c)
    snippet = (c.get("text_snippet") or "").strip().replace("\n", " ")
    return f"{doc_id} · {section} · {page} · 片段: {snippet}"


# --------------------------------------------------------------------------- #
# 导出：三种格式
# --------------------------------------------------------------------------- #

def _export_md(conv: dict) -> tuple[bytes, str, str]:
    lines: list[str] = [f"# {conv['title']}", ""]
    lines += [
        f"- 知识库: {conv['collection']}",
        f"- 创建时间: {conv['created_at']}",
        f"- 消息数: {len(conv['messages'])}",
        "",
    ]
    for msg in conv["messages"]:
        if msg["role"] == "user":
            lines += ["## 【问】", msg["content"], ""]
        elif msg["role"] == "assistant":
            lines += ["## 【答】", msg["content"], ""]
            if msg["citations"]:
                lines.append("**引用来源:**")
                for i, c in enumerate(msg["citations"], 1):
                    lines.append(f"{i}. {_citation_text(c)}")
                lines.append("")
    text = "\n".join(lines)
    return (
        text.encode("utf-8"),
        _safe_filename(conv["title"], "md"),
        "text/markdown; charset=utf-8",
    )


def _export_docx(conv: dict) -> tuple[bytes, str, str]:
    from docx import Document

    doc = Document()
    doc.add_heading(conv["title"], level=1)
    doc.add_paragraph(f"知识库: {conv['collection']}")
    doc.add_paragraph(f"创建时间: {conv['created_at']}")
    doc.add_paragraph(f"消息数: {len(conv['messages'])}")

    for msg in conv["messages"]:
        if msg["role"] == "user":
            doc.add_heading("【问】", level=2)
            doc.add_paragraph(msg["content"])
        elif msg["role"] == "assistant":
            doc.add_heading("【答】", level=2)
            doc.add_paragraph(msg["content"])
            if msg["citations"]:
                doc.add_paragraph("引用来源:")
                for i, c in enumerate(msg["citations"], 1):
                    doc.add_paragraph(f"{i}. {_citation_text(c)}", style="List Number")

    buf = BytesIO()
    doc.save(buf)
    buf.seek(0)
    return (
        buf.getvalue(),
        _safe_filename(conv["title"], "docx"),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )


def _export_json(conv: dict) -> tuple[bytes, str, str]:
    payload = {
        "conversation": {k: v for k, v in conv.items() if k != "messages"},
        "messages": conv["messages"],
    }
    data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    return (
        data,
        _safe_filename(conv["title"], "json"),
        "application/json; charset=utf-8",
    )


def export_conversation(
    conversation_id: str, fmt: str
) -> tuple[bytes, str, str]:
    """导出会话为 md / docx / json。

    返回 ``(bytes, filename, media_type)``；格式非法抛 ``ValueError``，
    会话不存在抛 :class:`ConversationNotFound`。
    """
    fmt = (fmt or "").lower()
    if fmt not in VALID_FORMATS:
        raise ValueError(f"不支持的导出格式: {fmt}")
    conv = get_conversation(conversation_id, with_messages=True)
    if conv is None:
        raise ConversationNotFound(conversation_id)
    if fmt == "md":
        return _export_md(conv)
    if fmt == "docx":
        return _export_docx(conv)
    return _export_json(conv)
