"""章节树进程内预聚合索引（第二层读侧优化）。

背景：
- 第一层是 :func:`registry_service._iter_collection_metadatas`（chunk metadata 全量快照缓存）；
- 本模块在它之上把"每篇文档的章节树 + 节点数"提前算好放进程内，读侧直取，
  不再每次请求现场跑 ``aggregate_sections`` + ``build_section_tree`` 父子推断。

一致性约定：
- 索引内容完全派生自 metadata 快照，不另存真值；metadata 缓存失效时本索引一并失效；
- 读侧返回深拷贝，调用方就地改 ``children`` / 节点字段 / 计数字典不会污染缓存；
- 进程内缓存，多进程部署时各进程各自 warm（本服务为单进程）。

失效点（与写路径对齐）：
- 入库完成 / 重解析 / 元数据更新 / 按 source 或 doc_id 删除 / 清集合：
  ``registry_service.invalidate_metadata_cache`` 内部会调用本模块 :func:`invalidate`；
- 注册表删除单篇：:func:`registry_service.delete_document` 除清元数据缓存外，
  再按 doc_id 精准失效本索引对应条目。
"""
from __future__ import annotations

import copy
import threading
from typing import Any, Dict, List, Optional

from app.services import registry_service

_lock = threading.RLock()
_trees: Dict[str, List[Dict[str, Any]]] = {}
_counts: Dict[str, int] = {}


def _group_by_doc(engine: Any) -> Dict[str, List[Dict[str, Any]]]:
    """从 metadata 快照按 doc_id 分组（复用第一层缓存，不直接打 Chroma）。"""
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for _collection, metas in registry_service._iter_collection_metadatas(engine).items():
        for meta in metas:
            doc_id = registry_service._doc_key(meta)
            if doc_id:
                grouped.setdefault(doc_id, []).append(meta)
    return grouped


def _build_tree(metas: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    sections = registry_service.aggregate_sections(metas)
    return registry_service.build_section_tree(sections)


def _count_nodes(nodes: List[Dict[str, Any]]) -> int:
    if not nodes:
        return 0
    return sum(1 + _count_nodes(n.get("children") or []) for n in nodes)


def _populate(engine: Any) -> None:
    """依据当前快照补全缺失的树与计数；清掉快照里已不存在的残留条目。"""
    grouped = _group_by_doc(engine)
    with _lock:
        for doc_id, metas in grouped.items():
            tree = _trees.get(doc_id)
            if tree is None:
                tree = _build_tree(metas)
                _trees[doc_id] = tree
            _counts[doc_id] = _count_nodes(tree)
        stale = [did for did in _trees if did not in grouped]
        for did in stale:
            _trees.pop(did, None)
            _counts.pop(did, None)


def warm(engine: Any) -> int:
    """预聚合全部文档的章节树；返回缓存内总篇数。"""
    _populate(engine)
    with _lock:
        return len(_trees)


def get_tree(doc_id: str, engine: Any) -> Optional[List[Dict[str, Any]]]:
    """取某篇章节树（深拷贝）；未命中则现算一篇并回填索引。

    文档在快照里不存在（已删）时返回 ``None``，由路由层走 404。
    """
    doc_id = (doc_id or "").strip()
    if not doc_id:
        return None
    with _lock:
        cached = _trees.get(doc_id)
        if cached is not None:
            return copy.deepcopy(cached)

    grouped = _group_by_doc(engine)
    metas = grouped.get(doc_id)
    if not metas:
        return None
    tree = _build_tree(metas)
    with _lock:
        _trees[doc_id] = tree
        _counts[doc_id] = _count_nodes(tree)
    return copy.deepcopy(tree)


def get_section_counts(engine: Any) -> Dict[str, int]:
    """每篇章节节点数（与章节树同源同算）。热态直接返回缓存计数的深拷贝。"""
    if not _counts:
        _populate(engine)
    with _lock:
        return copy.deepcopy(_counts)


def search_doc_ids_by_title(engine: Any, keyword: str) -> set:
    """按章节标题 / 路径关键词命中，返回命中的 doc_id 集合（参数化由调用方拼 IN）。

    读的是第一层 metadata 快照（registry_service 缓存），不打 Chroma；
    关键词为空时返回空集合。
    """
    kw = (keyword or "").strip().lower()
    if not kw:
        return set()
    hits: set = set()
    for _collection, metas in registry_service._iter_collection_metadatas(engine).items():
        for meta in metas:
            doc_id = registry_service._doc_key(meta)
            if not doc_id:
                continue
            title = str(meta.get("section_title") or "").lower()
            path = str(meta.get("section_path") or "").lower()
            if kw in title or kw in path:
                hits.add(doc_id)
    return hits


def invalidate(doc_id: Optional[str] = None) -> None:
    """失效索引：传 doc_id 精准清一篇；不传清空全部。"""
    with _lock:
        if doc_id is None:
            _trees.clear()
            _counts.clear()
        else:
            _trees.pop(doc_id, None)
            _counts.pop(doc_id, None)
