"""知识库管理接口"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app.core.rag_engine import RAGEngine
from app.models.document import CollectionInfo, CollectionListResponse
from app.services.engine_provider import get_rag_engine

router = APIRouter(prefix="/api/knowledge", tags=["knowledge"])


@router.get("/collections", response_model=CollectionListResponse)
def list_collections(engine: RAGEngine = Depends(get_rag_engine)):
    """列出所有知识库及其 chunk 数量"""
    names = engine.vector_store.list_collections()
    items = [
        CollectionInfo(
            name=n,
            chunk_count=engine.vector_store.collection_count(n),
        )
        for n in names
    ]
    return CollectionListResponse(collections=items)


@router.delete("/collections/{name}")
def delete_collection(name: str, engine: RAGEngine = Depends(get_rag_engine)):
    """删除整个知识库"""
    ok = engine.vector_store.delete_collection(name)
    if not ok:
        raise HTTPException(status_code=404, detail=f"删除失败或不存在: {name}")
    return {"status": "ok", "deleted": name}


@router.delete("/collections/{name}/source")
def delete_by_source(
    name: str, source: str, engine: RAGEngine = Depends(get_rag_engine)
):
    """删除知识库中来自指定 source 的所有 chunk"""
    n = engine.vector_store.delete_by_source(name, source)
    return {"status": "ok", "deleted_chunks": n, "collection": name, "source": source}
