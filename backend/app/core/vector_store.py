"""向量存储 - 基于 ChromaDB 持久化向量库"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from app.config import get_settings
from app.core.chunker import TextChunk
from app.core.embedder import EmbeddingDimensionMismatchError
from app.utils.logger import logger

# collection 元数据键名
META_PROVIDER = "embedding_provider"
META_MODEL = "embedding_model"
META_DIMENSION = "embedding_dimension"
META_STRATEGY = "chunk_strategy"
META_CHUNKER_VERSION = "chunker_version"


@dataclass
class SearchResult:
    """检索结果"""

    chunk_id: str
    text: str
    score: float  # 相似度得分,越大越相似
    metadata: Dict[str, Any]
    source: str = ""


class ChromaVectorStore:
    """基于 ChromaDB 的向量存储

    支持多个 collection (即多个独立知识库)。
    创建 collection 时会记录嵌入服务商 / 模型 / 向量维度元数据,
    写入与检索时校验维度一致性,冲突时抛出
    :class:`EmbeddingDimensionMismatchError`。
    """

    def __init__(self, persist_path: Optional[str] = None):
        import chromadb
        from chromadb.config import Settings as ChromaSettings

        settings = get_settings()
        self.persist_path = persist_path or settings.vector_db_path

        self.client = chromadb.PersistentClient(
            path=self.persist_path,
            settings=ChromaSettings(anonymized_telemetry=False, allow_reset=True),
        )
        logger.info(f"ChromaDB 已加载,持久化路径: {self.persist_path}")

    # ---- Collection 管理 ----

    def _collection_metadata(self) -> Dict[str, Any]:
        """新建 collection 时写入的元数据(嵌入来源、维度与切片策略)"""
        from app.core.sectionizer import CHUNKER_VERSION, CHUNK_STRATEGY

        settings = get_settings()
        return {
            "hnsw:space": "cosine",
            META_PROVIDER: settings.embedding_provider,
            META_MODEL: settings.embedding_model,
            META_DIMENSION: settings.embedding_dimension,
            META_STRATEGY: CHUNK_STRATEGY,
            META_CHUNKER_VERSION: CHUNKER_VERSION,
        }

    def collection_info(self, name: str) -> Dict[str, Any]:
        """返回 collection 的统计与元数据（嵌入模型/维度/切片策略/文档数）"""
        col = self.get_or_create_collection(name)
        meta = dict(col.metadata or {})
        count = col.count()
        sources: List[str] = []
        if count:
            try:
                sample = col.get(include=["metadatas"])
                sources = sorted(
                    {
                        str((m or {}).get("filename", ""))
                        for m in (sample.get("metadatas") or [])
                        if (m or {}).get("filename")
                    }
                )
            except Exception as exc:  # pragma: no cover
                logger.warning(f"读取 collection 元数据失败 {name}: {exc}")
        return {
            "name": name,
            "count": count,
            "document_count": len(sources),
            "documents": sources,
            "embedding_provider": meta.get(META_PROVIDER),
            "embedding_model": meta.get(META_MODEL),
            "embedding_dimension": meta.get(META_DIMENSION),
            "chunk_strategy": meta.get(META_STRATEGY),
            "chunker_version": meta.get(META_CHUNKER_VERSION),
        }

    def get_or_create_collection(self, name: str):
        """获取或创建 collection (即一个独立的知识库)

        使用 cosine 距离 (chroma 默认是 l2,但归一化向量后等价于 cosine)。
        """
        return self.client.get_or_create_collection(
            name=name,
            metadata=self._collection_metadata(),
        )

    def list_collections(self) -> List[str]:
        return [c.name for c in self.client.list_collections()]

    @staticmethod
    def _invalidate_meta_cache() -> None:
        """写操作完成后清空 registry 侧的 chunk metadata 进程内缓存。

        懒加载避免模块级循环导入；清缓存失败只记日志，不阻断写操作。
        """
        try:
            from app.services import registry_service

            registry_service.invalidate_metadata_cache()
        except Exception as exc:  # pragma: no cover - 缓存不可用不阻断写入
            logger.warning(f"清空元数据缓存失败（忽略）: {exc}")

    def delete_collection(self, name: str) -> bool:
        try:
            self.client.delete_collection(name=name)
            logger.info(f"删除 collection: {name}")
            self._invalidate_meta_cache()
            return True
        except Exception as exc:
            logger.warning(f"删除 collection 失败 {name}: {exc}")
            return False

    def collection_count(self, name: str) -> int:
        col = self.get_or_create_collection(name)
        return col.count()

    # ---- 维度校验 ----

    @staticmethod
    def _validate_incoming_embeddings(embeddings: List[List[float]]) -> int:
        """校验待写入向量:非空、彼此维度一致,返回维度"""
        if not embeddings:
            raise ValueError("嵌入向量列表不能为空")
        dimension = len(embeddings[0])
        if dimension == 0:
            raise ValueError("嵌入向量不能为空向量")
        for vec in embeddings:
            if len(vec) != dimension:
                raise EmbeddingDimensionMismatchError(
                    expected=dimension,
                    actual=len(vec),
                    message="待写入的一批向量维度彼此不一致,已拒绝写入。",
                )
        return dimension

    def _resolve_collection_dimension(self, col) -> Optional[int]:
        """解析 collection 的预期向量维度

        - 空 collection:返回元数据记录的维度(可能为 None)
        - 非空且元数据存在维度:以元数据为准,并与样本向量交叉校验
        - 非空但元数据缺失:从已有样本向量推断维度
        """
        meta = col.metadata or {}
        meta_dim = meta.get(META_DIMENSION)

        if col.count() == 0:
            return int(meta_dim) if meta_dim is not None else None

        # 只取一个样本向量推断维度,避免大 collection 全量拉取
        sample = col.get(include=["embeddings"], limit=1)
        raw_embeddings = sample.get("embeddings")
        existing_dim: Optional[int] = None
        if raw_embeddings is not None and len(raw_embeddings) > 0:
            first = raw_embeddings[0]
            # 显式 None / 长度判断,避免对 numpy ndarray 做布尔真值判断
            if first is not None and len(first) > 0:
                existing_dim = len(first)

        if meta_dim is not None:
            meta_dim_int = int(meta_dim)
            if existing_dim is not None and existing_dim != meta_dim_int:
                raise EmbeddingDimensionMismatchError(
                    expected=meta_dim_int,
                    actual=existing_dim,
                    message=(
                        f"collection 元数据记录的维度({meta_dim_int} 维)与已有向量维度"
                        f"({existing_dim} 维)不一致;请确认是否混用了不同嵌入模型产生的向量,"
                        "并重建该知识库。"
                    ),
                )
            return meta_dim_int

        # 元数据缺失但 collection 非空:从样本向量推断维度
        return existing_dim

    # ---- 写入 ----

    def upsert(
        self,
        collection_name: str,
        chunks: List[TextChunk],
        embeddings: List[List[float]],
    ) -> int:
        """批量插入/更新"""
        if not chunks:
            return 0
        if len(chunks) != len(embeddings):
            raise ValueError("chunks 和 embeddings 长度不一致")

        incoming_dim = self._validate_incoming_embeddings(embeddings)

        col = self.get_or_create_collection(collection_name)
        expected_dim = self._resolve_collection_dimension(col)
        if expected_dim is not None and incoming_dim != expected_dim:
            raise EmbeddingDimensionMismatchError(
                expected=expected_dim,
                actual=incoming_dim,
                message=(
                    f"写入 collection '{collection_name}' 的向量维度({incoming_dim} 维)"
                    f"与已有 collection 维度({expected_dim} 维)不一致,已拒绝写入。"
                    "处理建议:确认嵌入模型与配置一致;若更换过模型,请清空旧向量后重新入库。"
                ),
            )

        ids = [c.chunk_id for c in chunks]
        documents = [c.text for c in chunks]
        metadatas = [
            {
                "source": c.source,
                "chunk_index": c.chunk_index,
                **{k: str(v) for k, v in c.metadata.items()},
            }
            for c in chunks
        ]
        col.upsert(
            ids=ids,
            documents=documents,
            embeddings=embeddings,
            metadatas=metadatas,
        )
        self._invalidate_meta_cache()
        logger.info(f"upsert 完成: {collection_name} +{len(chunks)} chunks")
        return len(chunks)

    def update_metadata(
        self,
        collection_name: str,
        ids: List[str],
        metadatas: List[Dict[str, Any]],
    ) -> int:
        """只更新已有 chunk 的元数据（重算锚点，不重新嵌入）

        用于"解析/切片口径升级但正文未变"的场景：页码、章节路径等元数据回填，
        避免为元数据变更重新调用嵌入接口。
        """
        if not ids:
            return 0
        if len(ids) != len(metadatas):
            raise ValueError("ids 和 metadatas 长度不一致")

        col = self.get_or_create_collection(collection_name)
        got = col.get(ids=ids, include=["documents", "embeddings"])
        existing = set(got["ids"])
        missing = [i for i in ids if i not in existing]
        if missing:
            raise ValueError(
                f"{len(missing)} 个 chunk_id 不在 collection '{collection_name}' 中，"
                f"示例: {missing[:3]}"
            )
        # Chroma 的 update/upsert 会把新元数据与旧元数据**合并**，无法删除过期键
        # （如 PDF 误带的 page_count_estimated）；这里先删后加实现整体替换，
        # 向量与正文复用已有记录，不重新调用嵌入接口
        by_id = {
            cid: (doc, emb)
            for cid, doc, emb in zip(got["ids"], got["documents"], got["embeddings"])
        }
        ordered = [by_id[i] for i in ids]
        col.delete(ids=ids)
        col.add(
            ids=ids,
            documents=[doc for doc, _ in ordered],
            embeddings=[emb for _, emb in ordered],
            metadatas=[{k: str(v) for k, v in m.items()} for m in metadatas],
        )
        self._invalidate_meta_cache()
        logger.info(f"元数据更新完成: {collection_name} ~{len(ids)} chunks")
        return len(ids)

    # ---- 检索 ----

    def search(
        self,
        collection_name: str,
        query_embedding: List[float],
        top_k: int = 5,
        where: Optional[Dict[str, Any]] = None,
    ) -> List[SearchResult]:
        """向量检索"""
        col = self.get_or_create_collection(collection_name)

        # 防止 top_k 超过 collection 实际大小
        actual_count = col.count()
        if actual_count == 0:
            return []

        if not query_embedding:
            raise ValueError("查询向量不能为空")

        expected_dim = self._resolve_collection_dimension(col)
        query_dim = len(query_embedding)
        if expected_dim is not None and query_dim != expected_dim:
            raise EmbeddingDimensionMismatchError(
                expected=expected_dim,
                actual=query_dim,
                message=(
                    f"查询向量维度({query_dim} 维)与 collection "
                    f"'{collection_name}' 维度({expected_dim} 维)不一致,无法检索。"
                    "处理建议:确认查询使用的嵌入模型与入库时一致;若更换过模型,请重新入库。"
                ),
            )

        result = col.query(
            query_embeddings=[query_embedding],
            n_results=min(top_k, actual_count),
            where=where,
        )

        # ChromaDB 返回的是距离 (cosine distance: 0 = 完全相同, 2 = 完全相反)
        # 转换为相似度: similarity = 1 - distance
        ids = result.get("ids", [[]])[0]
        documents = result.get("documents", [[]])[0]
        distances = result.get("distances", [[]])[0]
        metadatas = result.get("metadatas", [[]])[0]

        results: List[SearchResult] = []
        for cid, doc, dist, meta in zip(ids, documents, distances, metadatas):
            score = max(0.0, 1.0 - float(dist))
            meta = meta or {}
            results.append(
                SearchResult(
                    chunk_id=cid,
                    text=doc,
                    score=score,
                    metadata=dict(meta),
                    source=str(meta.get("source", "")),
                )
            )
        return results

    def delete_by_source(self, collection_name: str, source: str) -> int:
        """按 source (文件路径) 删除该文件相关的所有 chunk"""
        col = self.get_or_create_collection(collection_name)
        existing = col.get(where={"source": source})
        ids = existing.get("ids", [])
        if ids:
            col.delete(ids=ids)
            self._invalidate_meta_cache()
            logger.info(f"删除 {collection_name} 中 source={source} 的 {len(ids)} chunks")
        return len(ids)

    def delete_by_doc_id(self, collection_name: str, doc_id: str) -> int:
        """按 doc_id 删除该文档相关的所有 chunk（DELETE / 重解析 用）"""
        col = self.get_or_create_collection(collection_name)
        existing = col.get(where={"doc_id": doc_id})
        ids = existing.get("ids", [])
        if ids:
            col.delete(ids=ids)
            self._invalidate_meta_cache()
            logger.info(f"删除 {collection_name} 中 doc_id={doc_id} 的 {len(ids)} chunks")
        return len(ids)

    def count_by_doc_id(self, collection_name: str, doc_id: str) -> int:
        """统计某 collection 中 doc_id 对应的 chunk 数（验收核对用）"""
        col = self.get_or_create_collection(collection_name)
        return len(col.get(where={"doc_id": doc_id}).get("ids", []))
