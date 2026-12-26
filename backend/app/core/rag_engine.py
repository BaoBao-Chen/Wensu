"""RAG 主引擎 - 串联 文档解析 → 结构化切片 → 嵌入 → 入库 → 检索 → 生成"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Dict, Iterator, List, Optional, Sequence

from app.config import get_settings
from app.core.answer_verifier import AnswerVerifier, VerificationResult
from app.core.chunker import RecursiveTextChunker, TextChunk
from app.core.document_loader import DocumentLoader, LoadedDocument, count_words
from app.core.embedder import BaseEmbedder, EmbeddingDimensionMismatchError, build_embedder
from app.core.evidence_rescue import RescueOutcome, attempt_rescue
from app.core.langchain_chain import RagChain, build_evidence_block
from app.core.langchain_retriever import (
    EvidenceChunk,
    RetrievalOutcome,
    build_langchain_retriever,
)
from app.core.llm_client import ChatMessage, LLMClient, build_llm_client
from app.core.prompt_manager import PromptManager
from app.core.claim_verifier import ClaimVerifyResult, ClaimVerifier
from app.core.entity_attr_gate import EvidenceView, check_cooccurrence
from app.core.section_index import SectionIndex
from app.core.refusal import (
    ENTITY_ATTR as REFUSAL_ENTITY_ATTR,
    GATE as REFUSAL_GATE,
    NONE as REFUSAL_NONE,
    classify_refusal,
    looks_refusal,
)
from app.core.reranker import BaseReranker, build_reranker
from app.core.retriever import Retriever
from app.core.sectionizer import CHUNK_STRATEGY, chunk_document
from app.core.vector_store import ChromaVectorStore, SearchResult
from app.utils.doc_label import doc_name_from_metadata
from app.utils.logger import logger


@dataclass
class IngestResult:
    """文档入库结果"""

    filename: str
    source: str
    num_chunks: int
    collection: str
    success: bool = True
    error: Optional[str] = None
    doc_id: str = ""
    num_sections: int = 0
    chunk_strategy: str = ""
    pages: Optional[int] = None
    words: Optional[int] = None
    status: str = "indexed"
    summary_one_line: Optional[str] = None
    needs_ocr: bool = False


@dataclass
class Citation:
    """答案引用来源"""

    index: int  # 引用编号 (1-based)
    source: str
    text_snippet: str
    score: float
    # 阶段2 起补充的锚点字段（新增字段，不影响老前端）
    doc_id: str = ""
    doc_name: str = ""
    section_id: str = ""
    section_title: str = ""
    section_path: str = ""
    page_start: Optional[int] = None
    page_end: Optional[int] = None
    chunk_id: str = ""
    vector_score: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "index": self.index,
            "source": self.source,
            "text_snippet": self.text_snippet,
            "score": self.score,
            "doc_id": self.doc_id,
            "doc_name": self.doc_name,
            "section_id": self.section_id,
            "section_title": self.section_title,
            "section_path": self.section_path,
            "page_start": self.page_start,
            "page_end": self.page_end,
            "chunk_id": self.chunk_id,
            "vector_score": self.vector_score,
        }


@dataclass
class RAGAnswer:
    """RAG 完整回答"""

    question: str
    answer: str
    citations: List[Citation] = field(default_factory=list)
    no_context: bool = False  # 是否未检索到有效上下文
    verification: Optional[Dict[str, Any]] = None  # 答案校验结果
    retrieval: Optional[Dict[str, Any]] = None  # 召回/重排过程指标
    # 阶段4.1：拒答来自哪道闸——gate（门槛挡掉证据）/ answer（模型文本拒答）/ none
    refused_by: str = REFUSAL_NONE


class RAGEngine:
    """RAG 引擎主类

    职责:
    - 文档导入: load → chunk → embed → upsert
    - 问答: retrieve → build prompt → LLM → 输出答案 + 引用
    """

    def __init__(
        self,
        loader: Optional[DocumentLoader] = None,
        chunker: Optional[RecursiveTextChunker] = None,
        embedder: Optional[BaseEmbedder] = None,
        vector_store: Optional[ChromaVectorStore] = None,
        retriever: Optional[Retriever] = None,
        llm_client: Optional[LLMClient] = None,
        prompt_manager: Optional[PromptManager] = None,
        chain: Optional[RagChain] = None,
        reranker: Optional[BaseReranker] = None,
        verifier: Optional[AnswerVerifier] = None,
    ):
        settings = get_settings()
        self.settings = settings

        self.loader = loader or DocumentLoader()
        self.chunker = chunker or RecursiveTextChunker(
            chunk_size=settings.chunk_size,
            chunk_overlap=settings.chunk_overlap,
        )
        self.embedder = embedder or build_embedder()
        self.vector_store = vector_store or ChromaVectorStore()
        # 旧检索器（关键词重排基线）保持可用，作为降级开关与论文对照基线
        self.retriever = retriever or Retriever(
            vector_store=self.vector_store,
            embedder=self.embedder,
            similarity_threshold=settings.similarity_threshold,
        )
        # llm_client 延迟构造 (允许在测试中跳过)
        self._llm_client = llm_client
        self.prompt_manager = prompt_manager or PromptManager(prompts_dir="prompts")
        self.verifier = verifier or AnswerVerifier()

        # ---- LangChain 编排（阶段2）----
        # 显式传入 llm_client 时视为"受控/测试"链路，默认不自动接管，避免测试打真实网络
        self._chain = chain
        self._langchain_enabled = chain is not None or (
            settings.langchain_enabled and llm_client is None
        )
        self._chain_build_error: Optional[str] = None
        if self._chain is None and self._langchain_enabled:
            try:
                self._chain = RagChain(prompt_manager=self.prompt_manager)
            except Exception as exc:  # pragma: no cover - 依赖缺失时回退旧链路
                logger.warning(f"LangChain 链构建失败，回退旧链路: {exc}")
                self._chain_build_error = str(exc)
                self._langchain_enabled = False

        self.reranker = reranker if reranker is not None else (
            build_reranker() if settings.rerank_enabled else None
        )
        # P7 章节聚合索引：构造本身不加载数据，首次检索时懒加载
        self.section_index = SectionIndex(
            vector_store=self.vector_store,
            include_summary=settings.p7_section_include_summary,
        )
        self.lc_retriever = None
        if self._langchain_enabled:
            self.lc_retriever = build_langchain_retriever(
                vector_store=self.vector_store,
                embedder=self.embedder,
                reranker=self.reranker,
                top_k=settings.retrieval_top_k,
                rerank_top_k=settings.rerank_top_k,
                evidence_min_score=settings.evidence_min_score,
                rerank_include_section_path=settings.rerank_include_section_path,
                evidence_min_score_by_branch=settings.evidence_min_score_by_branch,
                section_index=self.section_index,
                section_recall_enabled=settings.p7_section_recall_enabled,
                section_recall_top_n=settings.p7_section_recall_top_n,
                section_title_boost=settings.p7_section_title_boost,
            )

    @property
    def llm_client(self) -> LLMClient:
        if self._llm_client is None:
            self._llm_client = build_llm_client()
        return self._llm_client

    # 第 2 层 claim 核验器：懒构造，开关关闭时不实例化、不产生网络对象
    _claim_verifier: Optional[ClaimVerifier] = None

    @property
    def claim_verifier(self) -> ClaimVerifier:
        if self._claim_verifier is None:
            self._claim_verifier = ClaimVerifier()
        return self._claim_verifier

    # ============================================================
    # 文档导入
    # ============================================================

    def ingest_file(
        self,
        file_path: str | Path,
        collection: Optional[str] = None,
        metadata: Optional[Dict[str, str]] = None,
    ) -> IngestResult:
        """导入单个文件到知识库

        解析后走"章节树 + 章节内切片"的结构化切片；纯图扫描件标记 ``needs_ocr``，
        不切块、不向量化，也不伪造 chunk。重复导入同一文件时先清掉旧片段，保证幂等。
        """
        collection = collection or self.settings.default_collection
        path = Path(file_path)
        try:
            doc = self.loader.load(path)
            doc_id = self._resolve_doc_id(doc, metadata)
            extra = dict(metadata or {})
            extra.pop("doc_id", None)

            pages = int(doc.metadata.get("page_count") or doc.page_count or 0)
            words = int(doc.metadata.get("word_count") or count_words(doc.content))
            summary = doc.metadata.get("summary_one_line") or None
            needs_ocr = doc.metadata.get("needs_ocr") == "true"

            # 幂等：重跑前先删除该文档在本 collection 里的旧片段（按 source 命中）
            try:
                self.vector_store.delete_by_source(collection, doc.source)
            except Exception as exc:  # pragma: no cover - 向量库不可用时不阻断导入
                logger.warning(f"清理旧片段失败（doc_id={doc_id}）: {exc}")

            if needs_ocr:
                logger.warning(f"扫描件待 OCR，跳过切块与向量化: {doc.filename}")
                return IngestResult(
                    filename=doc.filename,
                    source=doc.source,
                    num_chunks=0,
                    collection=collection,
                    success=True,
                    doc_id=doc_id,
                    num_sections=0,
                    chunk_strategy="",
                    pages=pages,
                    words=0,
                    status="needs_ocr",
                    summary_one_line=None,
                    needs_ocr=True,
                )

            if doc.has_structure:
                chunks = chunk_document(
                    doc,
                    doc_id=doc_id,
                    window=self.settings.chunk_size,
                    overlap=self.settings.chunk_overlap,
                    extra_metadata=extra,
                )
                # 章节数口径与 /chapters 接口一致：落库 chunk 元数据中出现过的
                # distinct section_id（标题后无正文、未产生 chunk 的空章节不计入）
                num_sections = len({c.metadata["section_id"] for c in chunks})
                strategy = CHUNK_STRATEGY
            else:  # pragma: no cover - 解析器总能产出块
                chunks = self.chunker.split(
                    text=doc.content,
                    source=doc.source,
                    metadata={"filename": doc.filename, **doc.metadata, **extra},
                )
                num_sections = 0
                strategy = "recursive_text"

            if not chunks:
                return IngestResult(
                    filename=doc.filename,
                    source=doc.source,
                    num_chunks=0,
                    collection=collection,
                    success=False,
                    error="文档内容为空或切片失败",
                    doc_id=doc_id,
                    pages=pages,
                    words=words,
                    status="failed",
                    summary_one_line=summary,
                )

            embeddings = self.embedder.embed([c.text for c in chunks])
            n = self.vector_store.upsert(collection, chunks, embeddings)
            logger.info(
                f"入库完成 {doc.filename}: {n} chunks / {num_sections} sections "
                f"(doc_id={doc_id}, collection={collection})"
            )
            return IngestResult(
                filename=doc.filename,
                source=doc.source,
                num_chunks=n,
                collection=collection,
                success=True,
                doc_id=doc_id,
                num_sections=num_sections,
                chunk_strategy=strategy,
                pages=pages,
                words=words,
                status="indexed",
                summary_one_line=summary,
                needs_ocr=False,
            )
        except EmbeddingDimensionMismatchError:
            # 维度冲突属于知识库级配置问题，直接上抛由 API 层返回 409，
            # 不能降级成"这个文件导入失败"
            raise
        except Exception as exc:
            logger.exception(f"导入文件失败 {file_path}")
            return IngestResult(
                filename=path.name,
                source=str(path),
                num_chunks=0,
                collection=collection,
                success=False,
                error=str(exc),
                status="failed",
            )

    @staticmethod
    def _resolve_doc_id(doc: LoadedDocument, metadata: Optional[Dict[str, str]]) -> str:
        """文档标识：优先用外部指定（如 doc_code），否则用源路径哈希"""
        if metadata and metadata.get("doc_id"):
            return str(metadata["doc_id"])
        if metadata and metadata.get("doc_code"):
            return str(metadata["doc_code"])
        return hashlib.md5(doc.source.encode("utf-8")).hexdigest()[:12]

    def ingest_directory(
        self,
        directory: str | Path,
        collection: Optional[str] = None,
        recursive: bool = True,
        metadata: Optional[Dict[str, str]] = None,
    ) -> List[IngestResult]:
        """批量导入目录下的所有支持文件"""
        dir_path = Path(directory)
        if not dir_path.is_dir():
            raise ValueError(f"目录不存在: {directory}")

        pattern = "**/*" if recursive else "*"
        results: List[IngestResult] = []
        for fp in dir_path.glob(pattern):
            if fp.is_file() and fp.suffix.lower() in DocumentLoader.SUPPORTED_EXTENSIONS:
                results.append(self.ingest_file(fp, collection=collection, metadata=metadata))
        return results

    def ingest_text(
        self,
        text: str,
        source: str = "manual_input",
        collection: Optional[str] = None,
        metadata: Optional[dict] = None,
    ) -> IngestResult:
        """直接导入纯文本 (用于 API 接口)"""
        collection = collection or self.settings.default_collection
        try:
            extra = dict(metadata or {})
            doc_id = self._resolve_doc_id(
                type("D", (), {"source": source, "metadata": extra})(), extra
            )
            extra.setdefault("doc_id", doc_id)
            extra.setdefault("filename", source)
            chunks = self.chunker.split(text=text, source=source, metadata=extra)
            if not chunks:
                return IngestResult(
                    filename=source,
                    source=source,
                    num_chunks=0,
                    collection=collection,
                    success=False,
                    error="文本内容为空",
                )
            embeddings = self.embedder.embed([c.text for c in chunks])
            n = self.vector_store.upsert(collection, chunks, embeddings)
            return IngestResult(
                filename=source,
                source=source,
                num_chunks=n,
                collection=collection,
                success=True,
                doc_id=doc_id,
            )
        except EmbeddingDimensionMismatchError:
            raise
        except Exception as exc:
            logger.exception("导入文本失败")
            return IngestResult(
                filename=source,
                source=source,
                num_chunks=0,
                collection=collection,
                success=False,
                error=str(exc),
            )

    # ============================================================
    # 问答
    # ============================================================

    def _build_messages(
        self,
        question: str,
        retrieved: List[SearchResult],
        history: Optional[List[ChatMessage]] = None,
    ) -> tuple[List[ChatMessage], List[Citation]]:
        """构造发给 LLM 的 messages 与引用列表"""
        citations: List[Citation] = []
        if not retrieved:
            no_ctx = self.prompt_manager.get_no_context(
                question=question,
                mode=self.settings.no_context_template_mode,
                index=self.settings.no_context_template_index,
            )
            return [ChatMessage("user", no_ctx)], citations

        # 构造 context 片段并编号
        context_parts: List[str] = []
        for idx, r in enumerate(retrieved, start=1):
            source_label = Path(r.source).name if r.source else f"snippet_{idx}"
            context_parts.append(f"[资料 {idx}] (来源: {source_label})\n{r.text}")
            citations.append(
                Citation(
                    index=idx,
                    source=source_label,
                    text_snippet=r.text[:200] + ("..." if len(r.text) > 200 else ""),
                    score=round(r.score, 4),
                )
            )

        context = "\n\n".join(context_parts)
        prompt = self.prompt_manager.get("rag_qa", context=context, question=question)

        messages: List[ChatMessage] = []
        if history:
            messages.extend(history)
        messages.append(ChatMessage("user", prompt))
        return messages, citations

    def query(
        self,
        question: str,
        collection: Optional[str] = None,
        history: Optional[List[ChatMessage]] = None,
        doc_ids: Optional[Sequence[str]] = None,
        deep: bool = False,
        force_cite: bool = True,
    ) -> RAGAnswer:
        """执行 RAG 问答 (同步,非流式)"""
        collection = collection or self.settings.default_collection
        if self._langchain_enabled and self._chain is not None:
            return self._query_with_chain(
                question, collection, history,
                doc_ids=doc_ids, deep=deep, force_cite=force_cite,
            )

        retrieved = self.retriever.retrieve(
            query=question,
            collection_name=collection,
            top_k=self.settings.retrieval_top_k,
            rerank_top_k=self.settings.rerank_top_k,
            doc_ids=list(doc_ids) if doc_ids else None,
        )
        messages, citations = self._build_messages(question, retrieved, history)

        try:
            answer_text = self.llm_client.chat(messages)
        except Exception as exc:
            logger.exception("LLM 调用失败")
            return RAGAnswer(
                question=question,
                answer=f"⚠️ LLM 调用失败: {exc}",
                citations=citations,
                no_context=not retrieved,
                refused_by=classify_refusal(not retrieved, ""),
            )

        return RAGAnswer(
            question=question,
            answer=answer_text,
            citations=citations,
            no_context=not retrieved,
            refused_by=classify_refusal(not retrieved, answer_text),
        )

    # ---- LangChain 链路 ----
    def _retrieve(
        self,
        question: str,
        collection: str,
        doc_ids: Optional[Sequence[str]] = None,
        deep: bool = False,
    ) -> RetrievalOutcome:
        """检索入口：跨文档对比问法走分组通道，其余走原单文档路径

        判定器保守（问题里出现 ≥2 个文档标识才触发），因此单文档问答的检索结果
        ——也就是 E1/E4 那批指标——完全不受影响。分组通道若没捞到任何证据，
        回退到原路径，保证不会比改造前更差。
        ``doc_ids`` 给定时四层检索都限定在这些文档内；``deep`` 放宽召回 / 重排条数。
        """
        assert self.lc_retriever is not None
        scope = [str(d) for d in doc_ids] if doc_ids else None
        scope_set = set(scope) if scope else None
        intent_ms: Optional[float] = None
        if self.settings.cross_doc_channel_enabled and hasattr(
            self.lc_retriever, "retrieve_cross_doc"
        ):
            import time as _time

            from app.core.cross_doc import detect_cross_doc

            t_intent = _time.perf_counter()
            intent = detect_cross_doc(
                question, secondary=self.settings.cross_doc_secondary_detection
            )
            intent_ms = (_time.perf_counter() - t_intent) * 1000
            cross_doc_ids = list(intent.doc_ids)
            if scope_set is not None:
                cross_doc_ids = [d for d in cross_doc_ids if d in scope_set]
            if intent.is_cross_doc and cross_doc_ids:
                grouped = self.lc_retriever.retrieve_cross_doc(
                    question,
                    collection,
                    doc_ids=cross_doc_ids,
                    per_doc_k=self.settings.cross_doc_per_doc_k,
                    per_doc_candidates=self.settings.cross_doc_candidates_per_doc,
                    entry_min_score=self.settings.compare_vector_min_score,
                )
                grouped.intent_latency_ms = intent_ms
                if grouped.has_evidence:
                    logger.info(
                        f"[跨文档通道] {cross_doc_ids} → 分组 {grouped.cross_doc_groups}"
                    )
                    return grouped
                logger.info(
                    f"[跨文档通道] {cross_doc_ids} 无证据，回退单文档检索"
                )
        top_k, rerank_top_k = self._deep_params(deep)
        outcome = self.lc_retriever.retrieve_with_meta(
            question,
            collection,
            doc_ids=scope,
            top_k=top_k,
            rerank_top_k=rerank_top_k,
        )
        outcome.intent_latency_ms = intent_ms
        return outcome

    # ---- P7：多文档证据合并救援 ----
    def _detect_intent(self, question: str):
        from app.core.cross_doc import detect_cross_doc

        return detect_cross_doc(
            question, secondary=self.settings.cross_doc_secondary_detection
        )

    def _deep_params(self, deep: bool) -> tuple[int, int]:
        """深度检索放宽的召回 / 重排条数；false 时回落既有默认值"""
        if not deep:
            return self.settings.retrieval_top_k, self.settings.rerank_top_k
        return (
            round(self.settings.retrieval_top_k * 1.5),
            self.settings.rerank_top_k + 2,
        )

    def _run_rescue(
        self,
        question: str,
        collection: str,
        current_chunks: List[EvidenceChunk],
        intent_doc_ids: Optional[Sequence[str]],
        scope_doc_ids: Optional[Sequence[str]] = None,
    ) -> RescueOutcome:
        try:
            return attempt_rescue(
                question=question,
                collection=collection,
                vector_store=self.vector_store,
                embedder=self.embedder,
                reranker=self.reranker,
                settings=self.settings,
                current_chunks=current_chunks,
                intent_doc_ids=intent_doc_ids,
                include_section_path=self.settings.rerank_include_section_path,
                scope_doc_ids=scope_doc_ids,
            )
        except Exception as exc:  # pragma: no cover - 救援组件缺失/异常时按未触发处理
            logger.warning(f"[P7] 救援执行异常，按未触发处理: {exc}")
            return RescueOutcome(triggered=False, note=f"rescue_error: {exc}")

    def _merge_rescue_outcome(
        self, base: RetrievalOutcome, rescue: RescueOutcome
    ) -> RetrievalOutcome:
        """合并主路径证据与救援证据，产出新的检索结果

        口径与既有跨文档分组通道一致：救援证据在 ``grouped_search`` 内已按救援探针
        向量下限（``p7_rescue_entry_min_score``）准入，这里不再套用问答侧的重排门槛
        ``evidence_min_score``（冻结 0.30）；主路径证据仍只保留原本就过门槛的那些。
        合并后无证据时返回空结果，由上层保持原拒答。
        """
        assert self.lc_retriever is not None
        merged: List[EvidenceChunk] = list(base.chunks)
        seen = {c.chunk_id for c in merged}
        for chunk in rescue.chunks:
            if chunk.chunk_id not in seen:
                merged.append(chunk)
                seen.add(chunk.chunk_id)

        kept: List[EvidenceChunk] = []
        for chunk in merged:
            kept.append(chunk)
            if len(kept) >= self.settings.rerank_top_k:
                break
        for i, chunk in enumerate(kept, start=1):
            chunk.index = i

        outcome = RetrievalOutcome(
            chunks=kept,
            candidates=base.candidates,
            gate_threshold=self.lc_retriever.evidence_min_score,
            evidence_max_score=max((c.score for c in kept), default=0.0),
            evidence_passed=bool(kept),
            cross_doc=True,
            cross_doc_groups=dict(rescue.groups),
            cross_doc_docs_requested=list(rescue.docs_requested),
            cross_doc_docs_matched=list(rescue.docs_matched),
            rescue_reason=rescue.reason,
            rescue_note=rescue.note,
        )
        return outcome

    def _gate_rescue(
        self,
        question: str,
        collection: str,
        outcome: RetrievalOutcome,
        scope_doc_ids: Optional[Sequence[str]] = None,
    ) -> tuple[RetrievalOutcome, bool]:
        """闸口级救援：无证据时尝试多文档合并；返回 (新结果, 是否触发救援)"""
        if (
            outcome.has_evidence
            or not self.settings.p7_rescue_enabled
            or getattr(self, "lc_retriever", None) is None
            or not hasattr(self, "vector_store")
        ):
            return outcome, False
        intent = self._detect_intent(question)
        rescue = self._run_rescue(
            question, collection, [], intent.doc_ids, scope_doc_ids=scope_doc_ids,
        )
        if rescue.triggered and rescue.chunks:
            merged = self._merge_rescue_outcome(outcome, rescue)
            if merged.has_evidence:
                return merged, True
        return outcome, False

    def _refusal(self, question: str, outcome: Optional[RetrievalOutcome]) -> RAGAnswer:
        """无证据拒答（gate 闸）：话术按配置轮换/固定，且不含任何引用编号"""
        answer = self.prompt_manager.get_no_context(
            question=question,
            mode=self.settings.no_context_template_mode,
            index=self.settings.no_context_template_index,
        )
        return RAGAnswer(
            question=question,
            answer=answer,
            citations=[],
            no_context=True,
            verification={
                "passed": True,
                "citation_indices": [],
                "invalid_indices": [],
                "stripped_citations": 0,
                "support_score": 0.0,
                "unsupported_claims": [],
                "notes": ["no_evidence_refusal"],
                "refused_by": REFUSAL_GATE,
            },
            retrieval=outcome.metric() if outcome else None,
            refused_by=REFUSAL_GATE,
        )

    def _entity_attr_refusal(
        self,
        question: str,
        outcome: Optional[RetrievalOutcome],
        gate_result: Any,
    ) -> RAGAnswer:
        """第 1 层拒答（实体-属性共现缺失）：证据进了门槛，但问题索要的属性
        在 top-k 证据中没有近距离共现；不调用 LLM。"""
        reason = getattr(gate_result, "reason", "") or (
            "检索到的片段未覆盖问题索要的属性信息。"
        )
        verification = {
            "passed": True,
            "citation_indices": [],
            "invalid_indices": [],
            "stripped_citations": 0,
            "support_score": 0.0,
            "supported_claim_ratio": 0.0,
            "unsupported_claims": [],
            "unsupported_sentences": [],
            "notes": ["entity_attr_gate_refusal"],
            "entity_attr": gate_result.metric() if hasattr(gate_result, "metric") else {},
            "refused_by": REFUSAL_ENTITY_ATTR,
        }
        return RAGAnswer(
            question=question,
            answer=reason,
            citations=[],
            no_context=False,
            verification=verification,
            retrieval=outcome.metric() if outcome else None,
            refused_by=REFUSAL_ENTITY_ATTR,
        )

    def _entity_attr_check(
        self, question: str, chunks: List[EvidenceChunk]
    ) -> Optional[Any]:
        """跑第 1 层共现核验；开关关闭 / 无证据时返回 None（不触发）"""
        if not self.settings.entity_attr_gate_enabled or not chunks:
            return None
        views = [
            EvidenceView(
                text=c.text,
                doc_id=c.doc_id,
                section_title=c.section_title,
                section_path=c.section_path,
                score=c.score,
            )
            for c in chunks
        ]
        return check_cooccurrence(
            question,
            views,
            window_chars=self.settings.entity_attr_window_chars,
            require_value_token=self.settings.entity_attr_require_value_token,
            chunk_ids=[c.chunk_id for c in chunks],
        )

    @staticmethod
    def _to_citations(chunks: List[EvidenceChunk]) -> List[Citation]:
        return [
            Citation(
                index=c.index,
                source=str(c.metadata.get("source") or c.chunk_id),
                text_snippet=c.text[:200] + ("..." if len(c.text) > 200 else ""),
                score=round(c.score, 4),
                doc_id=c.doc_id,
                doc_name=doc_name_from_metadata(c.metadata, fallback=c.doc_id),
                section_id=str(c.metadata.get("section_id") or ""),
                section_title=c.section_title,
                section_path=c.section_path,
                page_start=c.page_start,
                page_end=c.page_end,
                chunk_id=c.chunk_id,
                vector_score=round(c.vector_score, 4),
            )
            for c in chunks
        ]

    def _verify(
        self, answer: str, chunks: List[EvidenceChunk], citations: List[Citation]
    ) -> VerificationResult:
        return self.verifier.verify(
            answer=answer,
            citations=[c.to_dict() for c in citations],
            evidence_texts=[c.text for c in chunks],
        )

    @staticmethod
    def _attach_refused_by(
        verification: Optional[Dict[str, Any]],
        gate_refused: bool,
        answer: str,
        support_refused: bool = False,
    ) -> Dict[str, Any]:
        """把 ``refused_by`` 写进 verification 载荷（流式/非流式共用一处判定）"""
        verdict = classify_refusal(gate_refused, answer, support_refused)
        payload: Dict[str, Any] = dict(verification or {})
        payload["refused_by"] = verdict
        return payload

    # 阶段2：答案级支撑闸话术（话题命中、答案实体缺失时使用）
    SUPPORT_REFUSAL_TEXT = (
        "检索到的片段只覆盖了相关话题，没有包含能回答这个问题的具体内容；"
        "为避免给出无依据的结论，我先不作答。你可以把问题指向具体章节或指标，我再查一遍。"
    )

    def _support_refused(
        self,
        verification: VerificationResult,
        claim_result: Optional[ClaimVerifyResult] = None,
    ) -> bool:
        """阶段2 判定：答案断言定位不到被引片段时改判支撑不足

        开关关闭时一律不触发。判定顺序：
        - 第 2 层原子 claim 核验可用且解析成功：按 ``claim_min_supported_ratio``
          与（可选）存在 unsupported claim 判定；
        - 否则回退旧版逐句字面支撑：``supported_claim_ratio`` 低于阈值，
          或配置允许时答案含无法溯源的具体数值。
        """
        if not self.settings.answer_support_gate_enabled:
            return False
        if claim_result is not None and claim_result.parsed:
            if claim_result.supported_ratio < self.settings.claim_min_supported_ratio:
                return True
            if (
                self.settings.claim_reject_on_unsupported
                and claim_result.has_unsupported
            ):
                return True
            return False
        if verification.supported_claim_ratio < self.settings.supported_claim_min_ratio:
            return True
        if (
            self.settings.support_reject_on_unsupported_numbers
            and verification.unsupported_claims
        ):
            return True
        return False

    @staticmethod
    def _post_gen_timings(
        compose_ms: Optional[float],
        crosscheck_ms: Optional[float],
        compose_started_at: Optional[float],
        compose_finished_at: Optional[float],
        crosscheck_finished_at: Optional[float] = None,
    ) -> Dict[str, Any]:
        """组装「生成后三步」实测耗时的内部事件载荷（``step_timings``）。

        - ``compose_ms``：LLM 流式生成墙钟；
        - ``crosscheck_ms``：答案校验（证据逐项比对）墙钟；
        - ``conflict_ms``：chat 链路没有独立的多文档冲突判定检测器，恒为 ``None``，
          对比结论一致性由 /compare 链路负责，这里不造假数字。

        ``*_at`` 字段为 ``time.perf_counter()`` 秒表读数，只供后端断言物理先后
        （校验完成不得早于生成完成），不进入对外 SSE 帧。
        """
        return {
            "compose_ms": round(compose_ms, 1) if compose_ms is not None else None,
            "crosscheck_ms": round(crosscheck_ms, 1) if crosscheck_ms is not None else None,
            "conflict_ms": None,
            "compose_started_at": compose_started_at,
            "compose_finished_at": compose_finished_at,
            "crosscheck_finished_at": crosscheck_finished_at,
        }

    def _run_claim_verify(
        self,
        question: str,
        answer: str,
        chunks: List[EvidenceChunk],
        force_cite: bool = True,
    ) -> Optional[ClaimVerifyResult]:
        """第 2 层 claim 核验：支撑闸总开关与 claim 开关都打开时才跑；否则 None。

        ``force_cite=False``（前端关闭强制溯源）时不做逐句 / claim 强制校验。
        """
        if not force_cite:
            return None
        if not (self.settings.answer_support_gate_enabled and self.settings.claim_verify_enabled):
            return None
        return self.claim_verifier.verify(
            question=question,
            answer=answer,
            evidence_texts=[c.text for c in chunks],
        )

    def _query_with_chain(
        self,
        question: str,
        collection: str,
        history: Optional[List[ChatMessage]],
        doc_ids: Optional[Sequence[str]] = None,
        deep: bool = False,
        force_cite: bool = True,
    ) -> RAGAnswer:
        outcome = self._retrieve(question, collection, doc_ids=doc_ids, deep=deep)

        # P7 闸口级救援：主路径无证据时，按跨文档意图 / 宽池多文档分组合并证据
        outcome, rescue_tried = self._gate_rescue(
            question, collection, outcome, scope_doc_ids=doc_ids,
        )

        if not outcome.has_evidence:
            return self._refusal(question, outcome)

        # 第 1 层：实体-属性共现核验（生成前，确定性），命中直接拒答
        gate1 = self._entity_attr_check(question, outcome.chunks)
        if gate1 is not None and gate1.refused:
            return self._entity_attr_refusal(question, outcome, gate1)

        citations = self._to_citations(outcome.chunks)
        context = build_evidence_block(outcome.chunks)
        try:
            raw, gen_meta = self._chain.invoke_with_meta(context, question, history)  # type: ignore[union-attr]
        except Exception as exc:
            logger.exception("LangChain 调用失败")
            return RAGAnswer(
                question=question,
                answer=f"⚠️ LLM 调用失败: {exc}",
                citations=citations,
                no_context=False,
                retrieval=outcome.metric(),
            )

        verification = self._verify(raw, outcome.chunks, citations)
        claim_result = self._run_claim_verify(
            question, verification.answer, outcome.chunks, force_cite=force_cite,
        )
        support_refused = self._support_refused(verification, claim_result)

        # P7 答案级救援：首答即文本拒答且尚未救援过，合并分组证据后只重试一次
        if (
            not rescue_tried
            and self.settings.p7_rescue_enabled
            and getattr(self, "lc_retriever", None) is not None
            and hasattr(self, "vector_store")
            and looks_refusal(verification.answer)
        ):
            rescue2 = self._run_rescue(
                question, collection, outcome.chunks,
                self._detect_intent(question).doc_ids,
                scope_doc_ids=doc_ids,
            )
            if rescue2.triggered and rescue2.chunks:
                try:
                    merged = self._merge_rescue_outcome(outcome, rescue2)
                except Exception as exc:  # pragma: no cover - 合并失败保持原判定
                    logger.warning(f"[P7] 救援合并失败，保持原判定: {exc}")
                    merged = None
                if merged is not None and merged.has_evidence:
                    outcome = merged
                    rescue_tried = True
                    citations = self._to_citations(outcome.chunks)
                    context = build_evidence_block(outcome.chunks)
                    try:
                        raw, gen_meta = self._chain.invoke_with_meta(context, question, history)  # type: ignore[union-attr]
                    except Exception as exc:
                        logger.exception("P7 救援重试失败")
                        return RAGAnswer(
                            question=question,
                            answer=f"⚠️ LLM 调用失败: {exc}",
                            citations=citations,
                            no_context=False,
                            retrieval=outcome.metric(),
                        )
                    verification = self._verify(raw, outcome.chunks, citations)
                    claim_result = self._run_claim_verify(
                        question, verification.answer, outcome.chunks,
                        force_cite=force_cite,
                    )
                    support_refused = self._support_refused(verification, claim_result)

        metric = self._attach_refused_by(
            verification.metric(), False, verification.answer, support_refused
        )
        if gen_meta:
            metric["generation"] = gen_meta
        if claim_result is not None:
            metric["claim_verify"] = claim_result.metric()
        answer_text = verification.answer
        if support_refused and not looks_refusal(verification.answer):
            # 模型已文本拒答时保留其原话；否则换成支撑闸可读话术
            metric["notes"].append("support_gate_refusal")
            answer_text = self.SUPPORT_REFUSAL_TEXT
        refused_by = classify_refusal(
            False, verification.answer, support_refused,
            entity_attr_refused=False,
        )
        return RAGAnswer(
            question=question,
            answer=answer_text,
            citations=citations,
            no_context=False,
            verification=metric,
            retrieval=outcome.metric(),
            refused_by=refused_by,
        )

    def query_stream(
        self,
        question: str,
        collection: Optional[str] = None,
        history: Optional[List[ChatMessage]] = None,
        doc_ids: Optional[Sequence[str]] = None,
        deep: bool = False,
        force_cite: bool = True,
    ) -> Iterator[dict]:
        """流式 RAG 问答 - 第一个事件返回 citations,后续逐 token 返回 delta"""
        collection = collection or self.settings.default_collection
        if self._langchain_enabled and self._chain is not None:
            yield from self._stream_with_chain(
                question, collection, history,
                doc_ids=doc_ids, deep=deep, force_cite=force_cite,
            )
            return

        retrieved = self.retriever.retrieve(
            query=question,
            collection_name=collection,
            top_k=self.settings.retrieval_top_k,
            rerank_top_k=self.settings.rerank_top_k,
            doc_ids=list(doc_ids) if doc_ids else None,
        )
        messages, citations = self._build_messages(question, retrieved, history)

        # 先发 citations 元事件
        yield {"type": "citations", "data": [c.to_dict() for c in citations]}

        t_compose = time.perf_counter()
        try:
            for token in self.llm_client.chat_stream(messages):
                yield {"type": "delta", "data": token}
            compose_finished = time.perf_counter()
            compose_ms = (compose_finished - t_compose) * 1000
            # 旧链路没有答案校验环节，crosscheck/conflict 耗时保持 null，不造假
            yield {
                "type": "step_timings",
                "data": self._post_gen_timings(
                    compose_ms, None, t_compose, compose_finished
                ),
            }
            yield {"type": "done", "data": None}
        except Exception as exc:
            logger.exception("LLM 流式调用失败")
            yield {"type": "error", "data": str(exc)}

    def _stream_with_chain(
        self,
        question: str,
        collection: str,
        history: Optional[List[ChatMessage]],
        doc_ids: Optional[Sequence[str]] = None,
        deep: bool = False,
        force_cite: bool = True,
    ) -> Iterator[dict]:
        outcome = self._retrieve(question, collection, doc_ids=doc_ids, deep=deep)
        outcome, _ = self._gate_rescue(
            question, collection, outcome, scope_doc_ids=doc_ids,
        )
        if not outcome.has_evidence:
            refusal = self._refusal(question, outcome)
            yield {"type": "citations", "data": []}
            yield {"type": "retrieval", "data": outcome.metric()}
            yield {"type": "delta", "data": refusal.answer}
            yield {"type": "verification", "data": refusal.verification or {}}
            yield {"type": "done", "data": None}
            return

        # 第 1 层：实体-属性共现核验（生成前，确定性）
        gate1 = self._entity_attr_check(question, outcome.chunks)
        if gate1 is not None and gate1.refused:
            refusal = self._entity_attr_refusal(question, outcome, gate1)
            yield {"type": "citations", "data": []}
            yield {"type": "retrieval", "data": outcome.metric()}
            yield {"type": "delta", "data": refusal.answer}
            yield {"type": "verification", "data": refusal.verification or {}}
            yield {"type": "done", "data": None}
            return

        citations = self._to_citations(outcome.chunks)
        context = build_evidence_block(outcome.chunks)
        yield {"type": "citations", "data": [c.to_dict() for c in citations]}
        yield {"type": "retrieval", "data": outcome.metric()}

        buffer: List[str] = []
        t_compose = time.perf_counter()
        try:
            for token in self._chain.stream(context, question, history):  # type: ignore[union-attr]
                buffer.append(token)
                yield {"type": "delta", "data": token}
        except Exception as exc:
            logger.exception("LangChain 流式调用失败")
            yield {"type": "error", "data": str(exc)}
            return

        compose_finished = time.perf_counter()
        compose_ms = (compose_finished - t_compose) * 1000

        t_cross = time.perf_counter()
        verification = self._verify("".join(buffer), outcome.chunks, citations)
        claim_result = self._run_claim_verify(
            question, verification.answer, outcome.chunks, force_cite=force_cite,
        )
        crosscheck_finished = time.perf_counter()
        crosscheck_ms = (crosscheck_finished - t_cross) * 1000
        support_refused = self._support_refused(verification, claim_result)
        stream_metric = self._attach_refused_by(
            verification.metric(), False, verification.answer, support_refused
        )
        if claim_result is not None:
            stream_metric["claim_verify"] = claim_result.metric()
        if support_refused:
            stream_metric["notes"].append("support_gate_refusal")
        yield {
            "type": "verification",
            "data": stream_metric,
        }
        # 生成后三步的实测耗时：校验完成后再补发，由路由层回填进第二段 steps 帧
        yield {
            "type": "step_timings",
            "data": self._post_gen_timings(
                compose_ms, crosscheck_ms, t_compose, compose_finished, crosscheck_finished
            ),
        }
        yield {"type": "done", "data": None}

    async def aquery_stream(
        self,
        question: str,
        collection: Optional[str] = None,
        history: Optional[List[ChatMessage]] = None,
        doc_ids: Optional[Sequence[str]] = None,
        deep: bool = False,
        force_cite: bool = True,
    ) -> AsyncIterator[dict]:
        """异步流式（不阻塞事件循环）；未启用 LangChain 时回退到同步实现"""
        collection = collection or self.settings.default_collection
        if not (self._langchain_enabled and self._chain is not None):
            for event in self.query_stream(
                question, collection, history,
                doc_ids=doc_ids, deep=deep, force_cite=force_cite,
            ):
                yield event
            return

        outcome = self._retrieve(question, collection, doc_ids=doc_ids, deep=deep)
        outcome, _ = self._gate_rescue(
            question, collection, outcome, scope_doc_ids=doc_ids,
        )
        if not outcome.has_evidence:
            refusal = self._refusal(question, outcome)
            yield {"type": "citations", "data": []}
            yield {"type": "retrieval", "data": outcome.metric()}
            yield {"type": "delta", "data": refusal.answer}
            yield {"type": "verification", "data": refusal.verification or {}}
            yield {"type": "done", "data": None}
            return

        # 第 1 层：实体-属性共现核验（生成前，确定性）
        gate1 = self._entity_attr_check(question, outcome.chunks)
        if gate1 is not None and gate1.refused:
            refusal = self._entity_attr_refusal(question, outcome, gate1)
            yield {"type": "citations", "data": []}
            yield {"type": "retrieval", "data": outcome.metric()}
            yield {"type": "delta", "data": refusal.answer}
            yield {"type": "verification", "data": refusal.verification or {}}
            yield {"type": "done", "data": None}
            return

        citations = self._to_citations(outcome.chunks)
        context = build_evidence_block(outcome.chunks)
        yield {"type": "citations", "data": [c.to_dict() for c in citations]}
        yield {"type": "retrieval", "data": outcome.metric()}

        buffer: List[str] = []
        t_compose = time.perf_counter()
        try:
            async for token in self._chain.astream(context, question, history):  # type: ignore[union-attr]
                buffer.append(token)
                yield {"type": "delta", "data": token}
        except Exception as exc:
            logger.exception("LangChain 异步流式失败")
            yield {"type": "error", "data": str(exc)}
            return

        compose_finished = time.perf_counter()
        compose_ms = (compose_finished - t_compose) * 1000

        t_cross = time.perf_counter()
        verification = self._verify("".join(buffer), outcome.chunks, citations)
        claim_result = self._run_claim_verify(
            question, verification.answer, outcome.chunks, force_cite=force_cite,
        )
        crosscheck_finished = time.perf_counter()
        crosscheck_ms = (crosscheck_finished - t_cross) * 1000
        support_refused = self._support_refused(verification, claim_result)
        async_metric = self._attach_refused_by(
            verification.metric(), False, verification.answer, support_refused
        )
        if claim_result is not None:
            async_metric["claim_verify"] = claim_result.metric()
        if support_refused:
            async_metric["notes"].append("support_gate_refusal")
        yield {
            "type": "verification",
            "data": async_metric,
        }
        yield {
            "type": "step_timings",
            "data": self._post_gen_timings(
                compose_ms, crosscheck_ms, t_compose, compose_finished, crosscheck_finished
            ),
        }
        yield {"type": "done", "data": None}
