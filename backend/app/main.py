"""FastAPI 应用入口"""
from __future__ import annotations

import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from app import __version__
from app.api import (
    routes_chat,
    routes_compare,
    routes_conversations,
    routes_documents,
    routes_export,
    routes_feasibility,
    routes_health,
    routes_knowledge,
    routes_ocr,
    routes_search,
    routes_stats,
    routes_summaries,
)
from app.api.static_frontend import mount_frontend, resolve_dist_index
from app.config import get_settings
from app.core.embedder import EmbeddingDimensionMismatchError
from app.db import init_db
from app.utils.logger import logger


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期"""
    settings = get_settings()
    logger.info(f"SmartKB v{__version__} 启动中...")
    logger.info(f"  - LLM: {settings.llm_model} @ {settings.llm_base_url}")
    logger.info(f"  - Embedding: {settings.embedding_provider} / {settings.embedding_model}")
    logger.info(f"  - 向量库路径: {settings.vector_db_path}")
    # 阶段3：SQLite 业务库（总结缓存 / 会话历史 / 对比记录）建表，幂等
    try:
        init_db()
    except Exception as exc:  # pragma: no cover - 库不可写时不影响主服务启动
        logger.warning(f"SQLite 初始化失败，历史/总结/对比功能将不可用: {exc}")

    # 可比性矩阵后台预热（不阻塞请求）；已算完的对立即可用，不等全量完成
    def _warm_up() -> None:
        try:
            from app.services.comparability_orchestrator import warm_up

            warm_up()
        except Exception as exc:  # pragma: no cover
            logger.warning(f"可比性矩阵预热失败: {exc}")

    threading.Thread(target=_warm_up, daemon=True).start()
    yield
    logger.info("SmartKB 已关闭")


app = FastAPI(
    title="SmartKB - 企业级智能知识库助手",
    description=(
        "基于 RAG 架构的对话式知识库系统。"
        "支持多格式文档导入、向量化检索、引用溯源、流式问答。"
    ),
    version=__version__,
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
)

# CORS
settings = get_settings()
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 路由
app.include_router(routes_health.router)
app.include_router(routes_chat.router)
app.include_router(routes_chat.messages_router)
# 注意：routes_ocr 必须先于 documents 注册，否则 `/api/documents/ocr-status`
# 会被 documents 路由的 `/{doc_id}` 通配吞掉。
app.include_router(routes_ocr.router)
app.include_router(routes_documents.router)
app.include_router(routes_knowledge.router)
# 阶段3：章节总结 / 跨文档对比 / 会话历史与导出
app.include_router(routes_summaries.router)
app.include_router(routes_compare.router)
app.include_router(routes_feasibility.router)
app.include_router(routes_conversations.router)
app.include_router(routes_export.router)
app.include_router(routes_stats.router)
app.include_router(routes_search.router)


@app.exception_handler(EmbeddingDimensionMismatchError)
async def embedding_dimension_mismatch_handler(request, exc: EmbeddingDimensionMismatchError):
    """嵌入维度冲突时返回 409,给出可读的中文错误说明"""
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.get("/")
def root():
    """根路径：单端口托管时直接返回 SPA 首页，否则返回服务信息 JSON"""
    index = resolve_dist_index(get_settings().frontend_dist_dir)
    if index is not None:
        return FileResponse(index)
    return {
        "name": "SmartKB",
        "version": __version__,
        "docs": "/docs",
        "health": "/api/health",
    }


# 单端口托管前端产物：dist 存在才挂（开发期走 Vite 时此调用直接返回 False，行为不变）
if mount_frontend(app, get_settings().frontend_dist_dir):
    logger.info(f"前端产物已托管（单端口模式）: {get_settings().frontend_dist_dir}")
else:
    logger.info(f"未发现前端产物，跳过单端口托管: {get_settings().frontend_dist_dir}")
