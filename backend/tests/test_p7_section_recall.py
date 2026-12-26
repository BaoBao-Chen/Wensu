"""P7 章节级召回：章节聚合索引 + 标题命中加分（全部 mock，不打真实网络）

覆盖任务要求：章节级召回能召回指定章节；开关关闭时不并入章节候选。
"""
from __future__ import annotations

from typing import Any, Dict, List

from app.core.langchain_retriever import build_langchain_retriever
from app.core.reranker import RerankOutcome
from app.core.section_index import SectionIndex, title_overlap_ratio
from app.core.vector_store import SearchResult


class FakeCollection:
    def __init__(self, ids, embeddings, metadatas, documents):
        self.ids = ids
        self.embeddings = embeddings
        self.metadatas = metadatas
        self.documents = documents

    def get(self, include=None):
        return {
            "ids": self.ids,
            "embeddings": self.embeddings,
            "metadatas": self.metadatas,
            "documents": self.documents,
        }


class FakeStore:
    def __init__(self, collection: FakeCollection):
        self._collection = collection

    def get_or_create_collection(self, name: str) -> FakeCollection:
        return self._collection


def _meta(doc_id: str, sec_id: str, title: str) -> Dict[str, Any]:
    return {
        "doc_id": doc_id,
        "section_id": sec_id,
        "section_title": title,
        "section_path": f"第1章 > {title}",
        "chunk_index_in_section": "0",
        "source": f"{doc_id}.pdf",
    }


def _section_index() -> SectionIndex:
    collection = FakeCollection(
        ids=["a1", "a2", "b1"],
        embeddings=[[1.0, 0.0], [1.0, 0.0], [0.0, 1.0]],
        metadatas=[
            _meta("docA", "sec-a", "1.2.1 沙滩排球的发展"),
            _meta("docA", "sec-a", "1.2.1 沙滩排球的发展"),
            _meta("docB", "sec-b", "第一章 引言"),
        ],
        documents=["排球起源正文。", "排球发展补充。", "传染病模型引言。"],
    )
    return SectionIndex(FakeStore(collection), include_summary=True)


def test_section_search_recalls_target_section():
    index = _section_index()
    hits = index.search([1.0, 0.0], "kb", top_n=2)
    assert len(hits) == 2
    record, score = hits[0]
    assert record.section_id == "sec-a"
    assert record.doc_id == "docA"
    assert score > 0.99


def test_section_candidates_carry_representative_chunk():
    index = _section_index()
    candidates = index.section_candidates([1.0, 0.0], "kb", top_n=1, exclude_chunk_ids=set())
    assert len(candidates) == 1
    cand = candidates[0]
    assert cand.metadata["section_id"] == "sec-a"
    assert "排球" in cand.text
    assert cand.source == "section_index"


def test_section_candidates_dedup_by_chunk_id():
    index = _section_index()
    # 代表块已在 chunk 候选池里 → 不重复并入
    candidates = index.section_candidates(
        [1.0, 0.0], "kb", top_n=2, exclude_chunk_ids={"a1"}
    )
    ids = {c.chunk_id for c in candidates}
    assert "a1" not in ids


def test_title_overlap_ratio_matches_chars():
    hit = title_overlap_ratio(
        "沙滩排球的发展历史", "1.2.1 沙滩排球的发展", "第1章 > 1.2.1 沙滩排球的发展"
    )
    miss = title_overlap_ratio("传染病模型稳定性", "1.2.1 沙滩排球的发展", "")
    assert hit > 0.5
    assert miss == 0.0


# --------------------------------------------------------------------------- #
# 检索器并入章节候选
# --------------------------------------------------------------------------- #

class _Embedder:
    def embed_query(self, text):
        return [0.1] * 8

    def embed(self, texts):
        return [[0.1] * 8 for _ in texts]


class _Reranker:
    name = "fake"

    def rerank(self, query, documents, top_n=None):
        order = [(i, 0.5) for i in range(len(documents))]
        return RerankOutcome(order=order, model="fake")


class _ChunkStore:
    def __init__(self, chunk: SearchResult):
        self.chunk = chunk

    def search(self, collection_name, query_embedding, top_k=5, where=None):
        return [self.chunk]


def _chunk_result() -> SearchResult:
    return SearchResult(
        chunk_id="chunk-1",
        text="正文片段。",
        score=0.4,
        metadata=_meta("docA", "sec-a", "1.2.1 沙滩排球的发展"),
        source="docA.pdf",
    )


class _FakeSectionIndex:
    def __init__(self, candidate: SearchResult):
        self.candidate = candidate
        self.called = False

    def section_candidates(
        self, embedding, collection, top_n, exclude_chunk_ids=None, doc_ids=None
    ):
        self.called = True
        return [self.candidate]


def test_retriever_merges_section_candidates_when_enabled():
    sec_candidate = SearchResult(
        chunk_id="sec-rep",
        text="章节聚合代表正文。",
        score=0.3,
        metadata=_meta("docA", "sec-a", "1.2.1 沙滩排球的发展"),
        source="section_index",
    )
    sec_index = _FakeSectionIndex(sec_candidate)
    retriever = build_langchain_retriever(
        vector_store=_ChunkStore(_chunk_result()),
        embedder=_Embedder(),
        reranker=_Reranker(),
        evidence_min_score=0.2,
        section_index=sec_index,
        section_recall_enabled=True,
        section_recall_top_n=3,
        section_title_boost=0.05,
    )
    outcome = retriever.retrieve_with_meta("沙滩排球发展", "kb")
    assert sec_index.called is True
    # 1 个 chunk 候选 + 1 个章节候选并入排序池
    assert outcome.candidates == 2


def test_retriever_skips_section_candidates_when_disabled():
    sec_index = _FakeSectionIndex(
        SearchResult(
            chunk_id="sec-rep", text="x", score=0.3,
            metadata=_meta("docA", "sec-a", "标题"), source="section_index",
        )
    )
    retriever = build_langchain_retriever(
        vector_store=_ChunkStore(_chunk_result()),
        embedder=_Embedder(),
        reranker=_Reranker(),
        evidence_min_score=0.2,
        section_index=sec_index,
        section_recall_enabled=False,
    )
    outcome = retriever.retrieve_with_meta("沙滩排球发展", "kb")
    assert sec_index.called is False
    assert outcome.candidates == 1
