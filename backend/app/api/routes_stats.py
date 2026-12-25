"""首页统计接口（P0：/api/stats/overview）"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from app.core.rag_engine import RAGEngine
from app.services import registry_service
from app.services.engine_provider import get_rag_engine

router = APIRouter(prefix="/api/stats", tags=["stats"])


@router.get("/overview")
def overview(engine: RAGEngine = Depends(get_rag_engine)):
    """首页四个统计块 + 最近解析列表。

    数据来源：
    - documents / chapters：SQLite 文档注册表；
    - chunks：Chroma 各 collection 计数之和；
    - unsupported_claims / citation_coverage：会话消息表 verification 字段统计；
    - recent_documents：注册表按 uploaded_at 倒序前 5 条。
    """
    return registry_service.overview(engine)
