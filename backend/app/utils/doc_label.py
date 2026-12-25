"""文档名展示口径（单一来源）

阶段1 只把 ``source``（文件路径）写进了 chunk metadata 的对外字段，
``doc_name`` 一直依赖"文档注册表"填充，而注册表还没做，于是引用卡片上的
文件名是空的。为了不引入注册表这一层改造，这里统一退化为：

    filename（摄入时已写入，带扩展名）
    > doc_name / doc_title / title（历史数据或别处写入的口径）
    > basename(source)（PDF / DOCX / TXT 都成立）
    > doc_code / doc_id（最后一层，至少不会空）

任何引用展示（问答 citation、章节总结 citation、跨文档对比 matrix）都必须
走这个函数，保证同一个 chunk 在三处显示同一个文件名。
"""
from __future__ import annotations

from typing import Any, Mapping, Optional

_DOC_NAME_KEYS = ("filename", "doc_name", "doc_title", "title", "document_name")
_DOC_ID_KEYS = ("doc_code", "doc_id")


def _basename(path: str) -> str:
    """取最后一段文件名，同时兼容 Windows 反斜杠与 POSIX 正斜杠"""
    return path.replace("\\", "/").rstrip("/").split("/")[-1].strip()


def doc_name_from_metadata(
    metadata: Optional[Mapping[str, Any]] = None, fallback: str = ""
) -> str:
    """从 chunk metadata 推导可读文档名，保证非空（除非所有来源都空）"""
    md: Mapping[str, Any] = metadata or {}

    for key in _DOC_NAME_KEYS:
        value = str(md.get(key) or "").strip()
        if value:
            return value

    source = str(md.get("source") or "").strip()
    if source:
        name = _basename(source)
        if name and not name.startswith("."):
            return name

    for key in _DOC_ID_KEYS:
        value = str(md.get(key) or "").strip()
        if value:
            return value

    return fallback


__all__ = ["doc_name_from_metadata"]