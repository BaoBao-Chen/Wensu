"""快速搜索（G-02 ⌘K 命令面板 / Y-05 按文档筛选的公共入口）

只读聚合查询，直接走 SQLite，不触碰 registry_service / history_service，
避免和文档域、历史域的改造互相踩。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Query

from app.db import session

router = APIRouter(prefix="/api/search", tags=["search"])

# LIKE 通配符转义映射：反斜杠先转义，再处理 % / _（顺序不可调换）
_LIKE_ESCAPE_MAP = {"\\": "\\\\", "%": "\\%", "_": "\\_"}


def _escape_like(keyword: str) -> str:
    """把关键词中的 LIKE 通配符（\\ % _）按字面转义，避免 ``%`` / ``_`` 放大匹配。"""
    return "".join(_LIKE_ESCAPE_MAP.get(ch, ch) for ch in str(keyword))


_PAGE_ITEMS = [
    {"type": "page", "id": "/", "title": "首页 · 提问", "subtitle": "输入问题开始检索", "section_id": None},
    {"type": "page", "id": "/library", "title": "文档库", "subtitle": "上传 / 章节 / 摘要", "section_id": None},
    {"type": "page", "id": "/compare", "title": "跨文档对比", "subtitle": "2–4 篇对齐", "section_id": None},
    {"type": "page", "id": "/history", "title": "问答历史", "subtitle": "回看与批量管理", "section_id": None},
]

# 状态中文映射：命令面板不暴露内部英文枚举（indexed / parsing / failed …）
_STATUS_LABEL = {
    "indexed": "已解析",
    "parsing": "解析中",
    "pending": "排队中",
    "failed": "解析失败",
    "ocr_needed": "待 OCR",
    "cancelled": "已取消",
}


@router.get("/quick")
def quick_search(
    q: str = Query("", description="关键词；空串只返回页内导航"),
    limit: int = Query(12, ge=1, le=30),
) -> Dict[str, Any]:
    keyword = (q or "").strip()
    items: List[Dict[str, Any]] = []

    for page in _PAGE_ITEMS:
        if not keyword or keyword in page["title"] or keyword in page["subtitle"]:
            items.append(dict(page))

    if keyword:
        like = f"%{_escape_like(keyword)}%"
        with session() as conn:
            docs = conn.execute(
                "SELECT doc_id, doc_name, filename, status FROM documents "
                "WHERE doc_name LIKE ? ESCAPE '\\' OR filename LIKE ? ESCAPE '\\' "
                "ORDER BY uploaded_at DESC LIMIT ?",
                (like, like, limit),
            ).fetchall()
            for row in docs:
                items.append(
                    {
                        "type": "document",
                        "id": row["doc_id"],
                        "title": row["doc_name"] or row["filename"],
                        "subtitle": f"文档 · {_STATUS_LABEL.get(row['status'], row['status'] or '未知')}",
                        "section_id": None,
                    }
                )

            convs = conn.execute(
                "SELECT id, title, updated_at FROM conversations "
                "WHERE title LIKE ? ESCAPE '\\' ORDER BY updated_at DESC LIMIT ?",
                (like, limit),
            ).fetchall()
            for row in convs:
                items.append(
                    {
                        "type": "conversation",
                        "id": row["id"],
                        "title": row["title"] or "未命名会话",
                        "subtitle": f"会话 · {row['updated_at'][:16].replace('T', ' ')}",
                        "section_id": None,
                    }
                )

    # 会话/文档各占一部分，最后统一截断
    return {"items": items[:limit], "total": len(items)}