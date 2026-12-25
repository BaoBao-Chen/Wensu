"""阶段4.1 / A2：跨文档通道的单元测试（不打真实网络）

覆盖：
1. 判定器只对"≥2 个文档标识"触发，单文档问法一律不触发（保证 E1/E4 指标不受影响）
2. 分组检索：每篇文档都有席位、组内按重排分取前 k、组间按请求顺序合并
3. 组内门槛用向量相似度（compare_vector_min_score），不用问答门槛
4. 某篇文档无命中时，不影响另一篇的席位
"""
from __future__ import annotations

from typing import Any, Dict, List

from app.core.cross_doc import detect_cross_doc, grouped_search


class _Cand:
    def __init__(self, chunk_id: str, doc_id: str, section_id: str, text: str, score: float):
        self.chunk_id = chunk_id
        self.text = text
        self.score = score
        self.source = f"{doc_id}.docx"
        self.metadata = {
            "doc_id": doc_id,
            "doc_code": doc_id,
            "section_id": section_id,
            "section_title": f"{section_id} 标题",
            "section_path": f"第1章 > {section_id}",
            "page_start": 3,
            "page_end": 4,
        }


class _Store:
    """按 doc_id 过滤的假向量库"""

    def __init__(self, table: Dict[str, List[_Cand]]):
        self.table = table
        self.calls: List[Dict[str, Any]] = []

    def search(self, collection_name, query_embedding, top_k, where=None):
        self.calls.append({"top_k": top_k, "where": where})
        doc = (where or {}).get("doc_id")
        if doc is None:
            out = [c for cands in self.table.values() for c in cands]
        else:
            out = list(self.table.get(doc, []))
        return out[:top_k]


class _Embedder:
    def embed_query(self, query: str):
        return [0.1, 0.2, 0.3]


class _Reranker:
    """按"文本里是否含关键词"给分的假重排器"""

    def rerank(self, query: str, texts: List[str], top_n: int = 0):
        class _Res:
            model = "fake-rerank"
            degraded = False
            reason = ""
            latency_ms = 5.0

        scored = [(i, 0.9 if "关键词" in t else 0.2) for i, t in enumerate(texts)]
        scored.sort(key=lambda x: x[1], reverse=True)
        _Res.order = scored
        return _Res()


def test_detect_requires_two_doc_ids():
    assert detect_cross_doc("doc_01 与 doc_03 的准确率分别是多少？").is_cross_doc
    assert detect_cross_doc("doc_02 和 doc_04 的元数据分别存在哪里？").is_cross_doc
    # 单文档问法：即便有"分别"，也不该触发（否则会改动 E1/E4 指标）
    one = detect_cross_doc("doc_01 里 RAG 系统的最终答案准确率是多少？")
    assert one.is_cross_doc is False and one.doc_ids == ["doc_01"]
    # 完全没有文档标识
    assert detect_cross_doc("这篇论文用了什么嵌入模型？").is_cross_doc is False
    assert detect_cross_doc("").reason == "empty"


def test_doc_id_normalisation():
    intent = detect_cross_doc("对比 doc1 与 doc-3 的差异")
    assert intent.doc_ids == ["doc_01", "doc_03"]


def test_grouped_search_keeps_one_slot_per_doc():
    table = {
        "doc_01": [
            _Cand("c1", "doc_01", "1.1", "关键词 A 的证据", 0.62),
            _Cand("c2", "doc_01", "1.2", "无关内容", 0.55),
        ],
        "doc_03": [
            _Cand("c3", "doc_03", "2.1", "无关内容", 0.58),
            _Cand("c4", "doc_03", "2.2", "关键词 B 的证据", 0.60),
        ],
    }
    store = _Store(table)
    out = grouped_search(
        vector_store=store,
        embedder=_Embedder(),
        reranker=_Reranker(),
        query="关键词",
        collection="c",
        doc_ids=["doc_01", "doc_03"],
        per_doc_candidates=10,
        per_doc_k=1,
        entry_min_score=0.30,
    )
    assert out.docs_matched == ["doc_01", "doc_03"]
    assert out.groups == {"doc_01": 1, "doc_03": 1}
    assert [h.chunk_id for h in out.hits] == ["c1", "c4"]
    # 每篇文档一次过滤查询
    assert store.calls == [
        {"top_k": 10, "where": {"doc_id": "doc_01"}},
        {"top_k": 10, "where": {"doc_id": "doc_03"}},
    ]


def test_grouped_search_uses_vector_gate_not_rerank_gate():
    """组内门槛作用在向量分上：向量分低于门槛的候选直接不进池"""
    table = {
        "doc_01": [_Cand("c1", "doc_01", "1.1", "关键词 A", 0.20)],
        "doc_03": [_Cand("c2", "doc_03", "2.1", "关键词 B", 0.50)],
    }
    out = grouped_search(
        vector_store=_Store(table),
        embedder=_Embedder(),
        reranker=_Reranker(),
        query="关键词",
        collection="c",
        doc_ids=["doc_01", "doc_03"],
        per_doc_k=2,
        entry_min_score=0.35,
    )
    # doc_01 的候选向量分 0.20 < 0.35 → 整组被挡掉
    assert "doc_01" not in out.groups
    assert out.docs_matched == ["doc_03"]
    assert [h.chunk_id for h in out.hits] == ["c2"]


def test_grouped_search_falls_back_when_doc_missing():
    table = {"doc_03": [_Cand("c2", "doc_03", "2.1", "关键词 B", 0.50)]}
    out = grouped_search(
        vector_store=_Store(table),
        embedder=_Embedder(),
        reranker=_Reranker(),
        query="关键词",
        collection="c",
        doc_ids=["doc_99", "doc_03"],
        per_doc_k=2,
        entry_min_score=0.35,
    )
    assert out.docs_matched == ["doc_03"]
    assert out.docs_requested == ["doc_99", "doc_03"]
    assert len(out.hits) == 1


def test_grouped_search_no_reranker_keeps_vector_order():
    table = {"doc_01": [_Cand("c1", "doc_01", "1.1", "x", 0.40), _Cand("c2", "doc_01", "1.2", "y", 0.61)]}
    out = grouped_search(
        vector_store=_Store(table),
        embedder=_Embedder(),
        reranker=None,
        query="q",
        collection="c",
        doc_ids=["doc_01"],
        per_doc_k=1,
        entry_min_score=0.30,
    )
    assert [h.chunk_id for h in out.hits] == ["c1"]  # 保持召回顺序，不重排