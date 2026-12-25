"""RAGEngine 单例提供者 - FastAPI 依赖注入用"""
from __future__ import annotations

from functools import lru_cache

from app.core.rag_engine import RAGEngine


@lru_cache(maxsize=1)
def get_rag_engine() -> RAGEngine:
    """全局唯一的 RAGEngine 实例"""
    return RAGEngine()
