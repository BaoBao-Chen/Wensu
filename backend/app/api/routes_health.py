"""健康检查接口"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter

from app import __version__
from app.config import get_settings
from app.core.sectionizer import CHUNK_STRATEGY, CHUNKER_VERSION

router = APIRouter(prefix="/api", tags=["health"])


@router.get("/health")
def health_check():
    settings = get_settings()
    return {
        "status": "ok",
        "version": __version__,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "llm_model": settings.llm_model,
        "embedding_provider": settings.embedding_provider,
        "embedding_model": settings.embedding_model,
        "embedding_dimension": settings.embedding_dimension,
        "embedding_base_url": settings.embedding_base_url,
        "default_collection": settings.default_collection,
        "chunk_strategy": CHUNK_STRATEGY,
        "chunker_version": CHUNKER_VERSION,
        "chunk_size": settings.chunk_size,
        "chunk_overlap": settings.chunk_overlap,
        # ---- 阶段2：编排 / 重排 / 抗幻觉口径 ----
        "langchain_enabled": settings.langchain_enabled,
        "retrieval_top_k": settings.retrieval_top_k,
        "rerank_top_k": settings.rerank_top_k,
        "rerank_enabled": settings.rerank_enabled,
        "rerank_model": settings.rerank_model if settings.rerank_enabled else "",
        "evidence_min_score": settings.evidence_min_score,
        "no_context_template_mode": settings.no_context_template_mode,
        "max_upload_size_mb": settings.max_upload_size_mb,
        # 注意:embedding_api_key 属于敏感信息,绝不通过健康检查接口返回
    }
