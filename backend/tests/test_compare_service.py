"""测试: 跨文档对比服务（全部 mock，不打真实网络 / 不接真实 Chroma）

覆盖：
- 正常两文档矩阵与独立检索（where=doc_id 强制隔离）
- 每列引用 doc_id 强制校验；跨文档引用被丢弃并降级
- 无 chunk 直接 no_evidence 且不调模型；低于门槛不算证据
- JSON 解析失败重试成功 / 重试耗尽抛错
- 维度缺省填充；doc_ids 越界 400；未知文档 404
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from app.api.routes_compare import router as compare_router
from app.config import get_settings
from app.core.vector_store import SearchResult
from app.services.compare_service import (
    CompareLLMOutputError,
    CompareService,
    CompareValidationError,
    DocumentNotFoundError,
    NO_EVIDENCE_TEXT,
    get_compare_service,
)


# ============================================================
# 替身
# ============================================================


class FakeEmbedder:
    """记录收到的探针 query，便于断言问句式 query 口径"""

    def __init__(self):
        self.queries: List[str] = []

    def embed_query(self, text: str) -> List[float]:
        self.queries.append(str(text))
        return [0.1] * 8

    def embed(self, texts: List[str]) -> List[List[float]]:
        return [[0.1] * 8 for _ in texts]


class LowScoreReranker:
    """重排分整体极低的替身：模拟真实 Qwen3-Reranker 对关键词探针的保守打分"""

    name = "low_score"

    def __init__(self, scores: List[float]):
        self.scores = scores
        self.queries: List[str] = []

    def rerank(self, query: str, documents: List[str], top_n: Optional[int] = None):
        from app.core.reranker import RerankOutcome

        self.queries.append(str(query))
        order = [
            (i, float(score))
            for i, score in enumerate(self.scores[: len(documents)])
        ]
        return RerankOutcome(order=order, model="low_score")


class FakeCollection:
    def __init__(self, doc_ids: List[str]):
        self._metadatas = [{"doc_id": d} for d in doc_ids]

    def get(self, include: Optional[List[str]] = None) -> Dict[str, Any]:
        return {"metadatas": self._metadatas}


class FakeStore:
    """按 doc_id 键控的向量库替身；记录每次检索的 where 过滤条件"""

    def __init__(
        self,
        results: Dict[str, List[SearchResult]],
        known_doc_ids: Optional[List[str]] = None,
    ):
        self.results = results
        self.known_doc_ids = known_doc_ids or list(results.keys())
        self.searches: List[Dict[str, Any]] = []

    def search(
        self,
        collection_name: str,
        query_embedding: List[float],
        top_k: int = 5,
        where: Optional[Dict[str, Any]] = None,
    ) -> List[SearchResult]:
        self.searches.append(
            {"collection": collection_name, "where": where, "top_k": top_k}
        )
        doc_id = (where or {}).get("doc_id")
        return list(self.results.get(doc_id, []))

    def get_or_create_collection(self, name: str) -> FakeCollection:
        return FakeCollection(self.known_doc_ids)


class CountingFakeLLM:
    """记录调用次数的假 LLM（包装 FakeListChatModel，避免 pydantic 字段限制）"""

    def __init__(self, responses: List[str]):
        self._inner = FakeListChatModel(responses=list(responses))
        self.calls = 0

    def invoke(self, input: Any, config: Any = None, **kwargs: Any) -> Any:
        self.calls += 1
        return self._inner.invoke(input, config, **kwargs)

    @property
    def model_name(self) -> str:
        return getattr(self._inner, "model_name", "fake-llm")


def _res(
    chunk_id: str,
    text: str,
    score: float,
    doc_id: str,
    section_title: str = "测试章节",
) -> SearchResult:
    return SearchResult(
        chunk_id=chunk_id,
        text=text,
        score=score,
        metadata={
            "doc_id": doc_id,
            "section_title": section_title,
            "section_path": f"第1章 > {section_title}",
            "page_start": 3,
            "page_end": 3,
            "source": f"{doc_id}.pdf",
        },
        source=f"{doc_id}.pdf",
    )


def _valid_payload(
    docs: List[str],
    dims: List[str],
    cites: Dict[tuple, List[str]],
) -> str:
    matrix = []
    for dim in dims:
        cells = []
        for doc in docs:
            cells.append(
                {
                    "doc_id": doc,
                    "text": f"{doc} 在 {dim} 的结论",
                    "citations": cites.get((doc, dim), []),
                    "note": "",
                }
            )
        matrix.append({"dimension": dim, "cells": cells})
    return json.dumps(
        {"matrix": matrix, "conclusion": "总体结论", "differences": ["差异一"]},
        ensure_ascii=False,
    )


def _make_service(
    store: FakeStore,
    responses: List[str],
    tmp_path: Any,
    db_path: Optional[str] = None,
    reranker: Any = None,
) -> tuple[CompareService, CountingFakeLLM]:
    llm = CountingFakeLLM(responses)
    embedder = FakeEmbedder()
    service = CompareService(
        embedder=embedder,
        vector_store=store,
        reranker=reranker,
        llm=llm,
        db_path=db_path or str(tmp_path / "compare.db"),
    )
    return service, llm


DOCS = ["doc_03", "doc_04"]
DIMS = ["研究目标", "关键技术"]


# ============================================================
# 服务层测试
# ============================================================


class TestCompareService:
    def test_happy_path_two_docs_matrix(self, tmp_path):
        """正常两文档：矩阵成行成列，引用归属本列，检索按 doc_id 独立过滤"""
        store = FakeStore(
            {
                "doc_03": [
                    _res("c31", "化工仿真系统的建模与功能模块", 0.9, "doc_03"),
                    _res("c32", "仿真流程与参数配置方法", 0.8, "doc_03"),
                ],
                "doc_04": [
                    _res("c41", "移动目标定位与监控方案设计", 0.9, "doc_04"),
                    _res("c42", "DSP/GPS/GSM/GIS 模块集成", 0.8, "doc_04"),
                ],
            }
        )
        cites = {
            ("doc_03", "研究目标"): ["c31"],
            ("doc_03", "关键技术"): ["c32"],
            ("doc_04", "研究目标"): ["c41"],
            ("doc_04", "关键技术"): ["c42"],
        }
        service, llm = _make_service(store, [_valid_payload(DOCS, DIMS, cites)], tmp_path)

        result = service.compare(doc_ids=DOCS, dimensions=DIMS)

        assert result["comparison_id"].startswith("cmp_")
        assert len(result["matrix"]) == 2
        for row in result["matrix"]:
            assert row["dimension"] in DIMS
            assert len(row["cells"]) == 2
            for cell in row["cells"]:
                assert cell["found"] is True
                assert cell["citations"], "有效证据格应带引用"
                assert cell["citations"][0]["doc_id"] == cell["doc_id"]
                assert cell["note"] is None

        # N×M = 4 次独立检索，where 强制 doc_id 过滤，严禁跨文档混检
        assert len(store.searches) == 4
        for search in store.searches:
            assert search["where"] == {"doc_id": search["where"]["doc_id"]}
            assert search["top_k"] == get_settings().compare_top_k_per_doc

        # 结果已落库，历史列表可查到摘要
        summary = service.list_recent(limit=10)
        assert len(summary) == 1
        assert summary[0]["doc_ids"] == DOCS
        assert summary[0]["dimensions"] == DIMS
        assert llm.calls == 1

    def test_citations_validated_to_column_doc(self, tmp_path):
        """模型引用混入他文档 chunk_id：非法引用被丢弃，本列合法引用保留"""
        store = FakeStore(
            {
                "doc_03": [_res("c31", "化工仿真系统的实现", 0.9, "doc_03")],
                "doc_04": [_res("c41", "定位监控系统的实现", 0.9, "doc_04")],
            }
        )
        # doc_03 格同时引用 c31（本列）与 c41（他列，应丢弃）
        cites = {
            ("doc_03", "研究目标"): ["c31", "c41"],
            ("doc_03", "关键技术"): ["c31"],
            ("doc_04", "研究目标"): ["c41"],
            ("doc_04", "关键技术"): ["c41"],
        }
        service, _ = _make_service(store, [_valid_payload(DOCS, DIMS, cites)], tmp_path)
        result = service.compare(doc_ids=DOCS, dimensions=DIMS)

        cell = next(
            c for row in result["matrix"] for c in row["cells"]
            if c["doc_id"] == "doc_03" and c["dimension"] == "研究目标"
        )
        assert cell["found"] is True
        assert [c["chunk_id"] for c in cell["citations"]] == ["c31"]
        assert all(c["doc_id"] == "doc_03" for c in cell["citations"])

    def test_cross_doc_citation_drops_cell_to_mismatch(self, tmp_path):
        """全部引用均为跨文档 → 该格降级 found=false，note=citation_doc_mismatch"""
        store = FakeStore(
            {
                "doc_03": [_res("c31", "化工仿真系统的实现", 0.9, "doc_03")],
                "doc_04": [_res("c41", "定位监控系统的实现", 0.9, "doc_04")],
            }
        )
        # doc_03 格只引用 doc_04 的 c41（跨文档），全部非法
        cites = {
            ("doc_03", "研究目标"): ["c41"],
            ("doc_03", "关键技术"): ["c41"],
            ("doc_04", "研究目标"): ["c41"],
            ("doc_04", "关键技术"): ["c41"],
        }
        service, _ = _make_service(store, [_valid_payload(DOCS, DIMS, cites)], tmp_path)
        result = service.compare(doc_ids=DOCS, dimensions=DIMS)

        bad = next(
            c for row in result["matrix"] for c in row["cells"]
            if c["doc_id"] == "doc_03" and c["dimension"] == "研究目标"
        )
        assert bad["found"] is False
        assert bad["text"] == NO_EVIDENCE_TEXT
        assert bad["citations"] == []
        assert bad["note"] == "citation_doc_mismatch"

        good = next(
            c for row in result["matrix"] for c in row["cells"]
            if c["doc_id"] == "doc_04" and c["dimension"] == "研究目标"
        )
        assert good["found"] is True
        assert good["citations"][0]["chunk_id"] == "c41"

    def test_no_evidence_cell_skips_llm(self, tmp_path):
        """某文档无候选 chunk → 该格 no_evidence；全部无证据时不调模型"""
        store = FakeStore(
            {
                "doc_03": [_res("c31", "化工仿真系统的实现", 0.9, "doc_03")],
                "doc_04": [],
            }
        )
        cites = {
            ("doc_03", "研究目标"): ["c31"],
            ("doc_03", "关键技术"): ["c31"],
            ("doc_04", "研究目标"): [],
            ("doc_04", "关键技术"): [],
        }
        service, llm = _make_service(
            store, [_valid_payload(DOCS, DIMS, cites)], tmp_path
        )
        result = service.compare(doc_ids=DOCS, dimensions=DIMS)

        doc04_cells = [
            c for row in result["matrix"] for c in row["cells"] if c["doc_id"] == "doc_04"
        ]
        assert all(c["found"] is False for c in doc04_cells)
        assert all(c["note"] == "no_evidence" for c in doc04_cells)
        assert all(c["text"] == NO_EVIDENCE_TEXT for c in doc04_cells)
        # doc_03 有证据，模型仍会被调用一次；doc_04 格子未被模型补全
        assert llm.calls == 1

    def test_all_no_evidence_does_not_call_llm(self, tmp_path):
        """两篇文档都没有候选 chunk → 不调模型，直接全部 no_evidence"""
        store = FakeStore({"doc_03": [], "doc_04": []})
        service, llm = _make_service(store, ["不该被调用"], tmp_path)

        result = service.compare(doc_ids=DOCS, dimensions=DIMS)

        assert llm.calls == 0
        for row in result["matrix"]:
            for cell in row["cells"]:
                assert cell["found"] is False
                assert cell["note"] == "no_evidence"
                assert cell["text"] == NO_EVIDENCE_TEXT
        assert result["conclusion"] == ""
        assert result["differences"] == []

    def test_below_vector_gate_not_evidence(self, tmp_path, monkeypatch):
        """向量相似度低于 compare_vector_min_score → 视为无证据，不调模型"""
        monkeypatch.setattr(get_settings(), "compare_vector_min_score", 0.3)
        store = FakeStore(
            {
                "doc_03": [_res("c31", "低分片段", 0.2, "doc_03")],
                "doc_04": [_res("c41", "低分片段", 0.1, "doc_04")],
            }
        )
        service, llm = _make_service(store, ["不该被调用"], tmp_path)

        result = service.compare(doc_ids=DOCS, dimensions=DIMS)

        assert llm.calls == 0
        for row in result["matrix"]:
            for cell in row["cells"]:
                assert cell["found"] is False
                assert cell["note"] == "no_evidence"

    def test_low_rerank_score_kept_when_vector_passes(self, tmp_path):
        """重排分极低但向量分过门槛 → 仍算证据（重排只排序、不卡门槛）"""
        store = FakeStore(
            {
                "doc_03": [
                    _res("c31", "化工仿真系统的实现", 0.519, "doc_03"),
                    _res("c32", "仿真参数与模块联动", 0.502, "doc_03"),
                ],
                "doc_04": [
                    _res("c41", "定位监控系统方案", 0.560, "doc_04"),
                    _res("c42", "多传感器信息融合", 0.481, "doc_04"),
                ],
            }
        )
        # 模拟真实场景：重排分整体接近 0，但向量分已过门槛
        reranker = LowScoreReranker([0.0238, 0.0043, 0.0042, 0.0026])
        cites = {
            ("doc_03", "研究目标"): ["c31"],
            ("doc_03", "关键技术"): ["c32"],
            ("doc_04", "研究目标"): ["c41"],
            ("doc_04", "关键技术"): ["c42"],
        }
        service, _ = _make_service(
            store, [_valid_payload(DOCS, DIMS, cites)], tmp_path, reranker=reranker
        )

        result = service.compare(doc_ids=DOCS, dimensions=DIMS)

        for row in result["matrix"]:
            for cell in row["cells"]:
                assert cell["found"] is True
                assert len(cell["citations"]) >= 1
                assert cell["citations"][0]["doc_id"] == cell["doc_id"]

    def test_probe_query_is_interrogative(self, tmp_path):
        """探针 query 为问句式并携带维度词；带补充问题时拼接后缀"""
        store = FakeStore(
            {
                "doc_03": [_res("c31", "化工仿真系统的实现", 0.9, "doc_03")],
                "doc_04": [_res("c41", "定位监控系统的实现", 0.9, "doc_04")],
            }
        )
        cites = {(d, dim): [f"c{d[-1]}1"] for d in DOCS for dim in DIMS}
        service, _ = _make_service(
            store, [_valid_payload(DOCS, DIMS, cites)], tmp_path
        )

        service.compare(
            doc_ids=DOCS, dimensions=DIMS, question="对比方法差异"
        )

        queries = service._embedder.queries
        assert len(queries) == len(DOCS) * len(DIMS)
        for dim in DIMS:
            expected = (
                f"这篇文档在「{dim}」方面的内容是什么？补充问题：对比方法差异"
            )
            assert expected in queries

    def test_json_parse_retry_succeeds(self, tmp_path):
        """首次输出解析失败，重试后返回合法 JSON，解析错误被反馈给模型"""
        store = FakeStore(
            {
                "doc_03": [_res("c31", "化工仿真系统的实现", 0.9, "doc_03")],
                "doc_04": [_res("c41", "定位监控系统的实现", 0.9, "doc_04")],
            }
        )
        cites = {
            ("doc_03", "研究目标"): ["c31"],
            ("doc_03", "关键技术"): ["c31"],
            ("doc_04", "研究目标"): ["c41"],
            ("doc_04", "关键技术"): ["c41"],
        }
        good = _valid_payload(DOCS, DIMS, cites)
        service, llm = _make_service(store, ["这不是 JSON，只是一段解释", good], tmp_path)

        result = service.compare(doc_ids=DOCS, dimensions=DIMS)

        assert llm.calls == 2
        assert len(result["matrix"]) == 2
        assert result["conclusion"] == "总体结论"

    def test_retry_exhausted_raises_diagnostic_error(self, tmp_path):
        """重试耗尽仍解析失败 → 抛 CompareLLMOutputError，携带原始片段"""
        store = FakeStore(
            {
                "doc_03": [_res("c31", "化工仿真系统的实现", 0.9, "doc_03")],
                "doc_04": [_res("c41", "定位监控系统的实现", 0.9, "doc_04")],
            }
        )
        service, llm = _make_service(
            store, ["坏输出一：没有 JSON", "坏输出二：仍然没有 JSON"], tmp_path
        )

        with pytest.raises(CompareLLMOutputError) as exc:
            service.compare(doc_ids=DOCS, dimensions=DIMS)

        assert llm.calls == get_settings().compare_max_retries + 1
        assert exc.value.raw_snippet  # 可诊断：携带原始片段前 200 字

    def test_default_dimensions_when_missing(self, tmp_path):
        """dimensions 缺省 → 按配置 compare_default_dimensions 逗号切分填充"""
        store = FakeStore(
            {
                "doc_03": [_res("c31", "化工仿真系统的实现", 0.9, "doc_03")],
                "doc_04": [_res("c41", "定位监控系统的实现", 0.9, "doc_04")],
            }
        )
        default_dims = [
            x.strip()
            for x in get_settings().compare_default_dimensions.split(",")
            if x.strip()
        ]
        cites = {(d, dim): [f"c{d[-1]}1"] for d in DOCS for dim in default_dims}
        service, _ = _make_service(
            store, [_valid_payload(DOCS, default_dims, cites)], tmp_path
        )

        result = service.compare(doc_ids=DOCS)
        assert [row["dimension"] for row in result["matrix"]] == default_dims

    def test_doc_ids_out_of_range_raises_validation(self, tmp_path):
        store = FakeStore({"doc_03": [], "doc_04": [], "doc_05": [], "doc_06": []})
        service, _ = _make_service(store, [], tmp_path)

        with pytest.raises(CompareValidationError):
            service.compare(doc_ids=["doc_03"])  # 少于 2 篇

        with pytest.raises(CompareValidationError):
            service.compare(
                doc_ids=["doc_03", "doc_04", "doc_05", "doc_06", "doc_07"]
            )  # 超出上限

    def test_unknown_doc_raises_404(self, tmp_path):
        store = FakeStore(
            {"doc_03": [_res("c31", "化工仿真", 0.9, "doc_03")], "doc_04": []},
            known_doc_ids=["doc_03", "doc_04"],
        )
        service, _ = _make_service(store, [], tmp_path)

        with pytest.raises(DocumentNotFoundError):
            service.compare(doc_ids=["doc_03", "doc_99"], dimensions=DIMS)


# ============================================================
# 路由层测试（独立挂载路由，不触碰 main.py）
# ============================================================


class TestCompareRoutes:
    def _client(self, service: CompareService) -> TestClient:
        app = FastAPI()
        app.include_router(compare_router)
        app.dependency_overrides[get_compare_service] = lambda: service
        return TestClient(app)

    def test_post_returns_400_when_doc_ids_out_of_range(self, tmp_path):
        store = FakeStore({"doc_03": []})
        service, _ = _make_service(store, [], tmp_path)
        client = self._client(service)

        r = client.post("/api/compare", json={"doc_ids": ["doc_03"]})
        assert r.status_code == 400

        r = client.post(
            "/api/compare",
            json={"doc_ids": ["doc_03", "doc_04", "doc_05", "doc_06", "doc_07"]},
        )
        assert r.status_code == 400

    def test_post_returns_404_for_unknown_doc(self, tmp_path):
        store = FakeStore(
            {"doc_03": [], "doc_04": []}, known_doc_ids=["doc_03", "doc_04"]
        )
        service, _ = _make_service(store, [], tmp_path)
        client = self._client(service)

        r = client.post(
            "/api/compare", json={"doc_ids": ["doc_03", "doc_99"], "dimensions": DIMS}
        )
        assert r.status_code == 404

    # ============================================================
    # 对比详情（逐文档证据 + 摘要 + 差异点）
    # ============================================================

    def test_detail_returns_per_doc_evidences(self, tmp_path):
        """详情接口：三阶段策略逐篇抽取 → 对齐 → 成稿；逐篇调用，证据与摘要齐备"""
        store = FakeStore(
            {
                "doc_03": [_res("c31", "化工仿真系统的建模与功能模块", 0.9, "doc_03")],
                "doc_04": [_res("c41", "移动目标定位与监控方案设计", 0.85, "doc_04")],
            }
        )
        # 阶段 1：两篇各自独立抽取要点；阶段 2：对齐；阶段 3：成稿
        stage1_03 = json.dumps(
            {"summary": "doc_03 围绕化工仿真建模展开",
             "points": [{"dimension": "研究内容", "fact": "化工仿真系统建模",
                         "citations": [1]}]},
            ensure_ascii=False,
        )
        stage1_04 = json.dumps(
            {"summary": "doc_04 围绕移动目标定位展开",
             "points": [{"dimension": "研究内容", "fact": "移动目标定位监控",
                         "citations": [2]}]},
            ensure_ascii=False,
        )
        stage2 = json.dumps(
            {"rows": [{"dimension": "研究内容",
                       "per_doc": {"doc_03": "化工仿真系统建模", "doc_04": "移动目标定位监控"},
                       "citations": {"doc_03": [1], "doc_04": [2]},
                       "conflict": False, "note": "研究对象不同"}],
             "conclusion": "两篇方向互补",
             "differences": ["研究对象不同"]},
            ensure_ascii=False,
        )
        stage3 = json.dumps(
            {
                "docs": [
                    {"doc_id": "doc_03", "summary": "doc_03 围绕化工仿真建模展开"},
                    {"doc_id": "doc_04", "summary": "doc_04 围绕移动目标定位展开"},
                ],
                "conclusion": "两篇方向互补",
                "differences": ["研究对象不同"],
            },
            ensure_ascii=False,
        )
        service, llm = _make_service(
            store, [stage1_03, stage1_04, stage2, stage3], tmp_path
        )

        result = service.compare_detail(
            doc_ids=DOCS, question="两篇的研究内容与方法有何差异"
        )

        assert result["question"] == "两篇的研究内容与方法有何差异"
        assert len(result["docs"]) == 2
        by_doc = {d["doc_id"]: d for d in result["docs"]}

        for doc in DOCS:
            block = by_doc[doc]
            assert block["found"] is True
            assert block["evidence_count"] == 1
            ev = block["evidences"][0]
            assert ev["text"]  # 正文非空
            assert ev["page_start"] == 3 and ev["page_end"] == 3
            assert ev["section_path"].startswith("第1章")
            assert ev["score"] >= 0
            assert ev["doc_id"] == doc

        assert by_doc["doc_03"]["summary"] == "doc_03 围绕化工仿真建模展开"
        assert result["conclusion"] == "两篇方向互补"
        assert result["differences"] == ["研究对象不同"]
        # 阶段 1 逐篇调用一次 + 对齐一次 + 成稿一次
        assert llm.calls == 4
        # 三阶段调试信息落盘在服务实例上（不进 HTTP 响应契约）
        assert service._last_detail_debug is not None
        assert set(service._last_detail_debug["stages"]) >= {
            "extract_ms", "align_ms", "compose_ms"
        }

    def test_detail_missing_doc_has_explicit_empty_state(self, tmp_path):
        """无证据文档：found=false、evidences 为空、摘要为明确空态文案"""
        store = FakeStore(
            {
                "doc_03": [_res("c31", "化工仿真系统的实现", 0.9, "doc_03")],
                "doc_04": [],
            }
        )
        llm_payload = json.dumps(
            {
                "docs": [
                    {"doc_id": "doc_03", "summary": "有证据的摘要"},
                    {"doc_id": "doc_04", "summary": NO_EVIDENCE_TEXT},
                ],
                "conclusion": "",
                "differences": [],
            },
            ensure_ascii=False,
        )
        service, _ = _make_service(store, [llm_payload], tmp_path)
        result = service.compare_detail(doc_ids=DOCS)

        empty = next(d for d in result["docs"] if d["doc_id"] == "doc_04")
        assert empty["found"] is False
        assert empty["evidence_count"] == 0
        assert empty["evidences"] == []
        assert empty["summary"] == NO_EVIDENCE_TEXT

    def test_detail_all_no_evidence_skips_llm(self, tmp_path):
        """两篇都无证据 → 不调模型，全部空态"""
        store = FakeStore({"doc_03": [], "doc_04": []})
        service, llm = _make_service(store, ["不该被调用"], tmp_path)

        result = service.compare_detail(doc_ids=DOCS)

        assert llm.calls == 0
        for block in result["docs"]:
            assert block["found"] is False
            assert block["evidences"] == []
            assert block["summary"] == NO_EVIDENCE_TEXT
        assert result["conclusion"] == ""
        assert result["differences"] == []

    def test_detail_llm_parse_failure_degrades_gracefully(self, tmp_path):
        """摘要模型解析失败降级：证据仍返回，摘要取首片段，不抛错"""
        store = FakeStore(
            {
                "doc_03": [_res("c31", "化工仿真系统的建模与功能模块", 0.9, "doc_03")],
                "doc_04": [_res("c41", "移动目标定位与监控方案设计", 0.85, "doc_04")],
            }
        )
        service, _ = _make_service(store, ["坏输出：没有 JSON"], tmp_path)

        result = service.compare_detail(doc_ids=DOCS)

        assert all(d["found"] is True for d in result["docs"])
        assert all(len(d["evidences"]) == 1 for d in result["docs"])
        assert result["conclusion"] == ""
        assert result["differences"] == []

    def test_detail_unknown_doc_raises_404(self, tmp_path):
        store = FakeStore(
            {"doc_03": [], "doc_04": []}, known_doc_ids=["doc_03", "doc_04"]
        )
        service, _ = _make_service(store, [], tmp_path)

        with pytest.raises(DocumentNotFoundError):
            service.compare_detail(doc_ids=["doc_03", "doc_99"])

    def test_post_detail_returns_200_with_evidences(self, tmp_path):
        store = FakeStore(
            {
                "doc_03": [_res("c31", "化工仿真系统的建模与功能模块", 0.9, "doc_03")],
                "doc_04": [_res("c41", "移动目标定位与监控方案设计", 0.85, "doc_04")],
            }
        )
        llm_payload = json.dumps(
            {
                "docs": [
                    {"doc_id": "doc_03", "summary": "摘要三"},
                    {"doc_id": "doc_04", "summary": "摘要四"},
                ],
                "conclusion": "互补",
                "differences": ["差异一"],
            },
            ensure_ascii=False,
        )
        service, _ = _make_service(store, [llm_payload], tmp_path)
        client = self._client(service)

        r = client.post(
            "/api/compare/detail",
            json={"doc_ids": DOCS, "question": "研究方法差异"},
        )
        assert r.status_code == 200
        body = r.json()
        assert len(body["docs"]) == 2
        ev = body["docs"][0]["evidences"][0]
        assert {"text", "page_start", "page_end", "section_path", "score"} <= set(ev)
        assert body["conclusion"] == "互补"
        assert body["differences"] == ["差异一"]

    def test_post_detail_returns_404_for_unknown_doc(self, tmp_path):
        store = FakeStore(
            {"doc_03": [], "doc_04": []}, known_doc_ids=["doc_03", "doc_04"]
        )
        service, _ = _make_service(store, [], tmp_path)
        client = self._client(service)

        r = client.post("/api/compare/detail", json={"doc_ids": ["doc_03", "doc_99"]})
        assert r.status_code == 404

    def test_get_history_returns_summary_list(self, tmp_path):
        store = FakeStore(
            {
                "doc_03": [_res("c31", "化工仿真系统的实现", 0.9, "doc_03")],
                "doc_04": [_res("c41", "定位监控系统的实现", 0.9, "doc_04")],
            }
        )
        cites = {
            ("doc_03", "研究目标"): ["c31"],
            ("doc_03", "关键技术"): ["c31"],
            ("doc_04", "研究目标"): ["c41"],
            ("doc_04", "关键技术"): ["c41"],
        }
        service, _ = _make_service(
            store, [_valid_payload(DOCS, DIMS, cites)], tmp_path
        )
        client = self._client(service)

        created = client.post(
            "/api/compare", json={"doc_ids": DOCS, "dimensions": DIMS}
        ).json()
        comparison_id = created["comparison_id"]

        r = client.get("/api/compare", params={"limit": 20})
        assert r.status_code == 200
        items = r.json()["items"]
        assert len(items) == 1
        assert items[0]["id"] == comparison_id
        assert items[0]["doc_ids"] == DOCS
        assert "result" not in items[0]  # 列表只返回摘要字段

        r = client.get(f"/api/compare/{comparison_id}")
        assert r.status_code == 200
        detail = r.json()
        assert detail["id"] == comparison_id
        assert len(detail["result"]["matrix"]) == 2

        r = client.get("/api/compare/cmp_not_exist")
        assert r.status_code == 404
