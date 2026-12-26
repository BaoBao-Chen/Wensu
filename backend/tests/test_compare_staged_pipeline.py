"""P7 三阶段对比策略测试：逐篇抽取 / 冲突标注 / 降级回退 / 单篇失败隔离。

全部 mock，不打真实网络、不接真实 Chroma。
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from app.core import compare_pipeline
from app.core.vector_store import SearchResult
from app.services.compare_service import CompareService, NO_EVIDENCE_TEXT


# ============================================================
# 替身
# ============================================================


class ScriptedLLM:
    """按脚本返回内容；脚本项可为字符串、异常，或 dict（content/finish_reason/
    reasoning_tokens 模拟元数据）。"""

    def __init__(self, script: List[Any]):
        self.script = list(script)
        self.calls: List[List[Any]] = []
        self.kwargs: List[Dict[str, Any]] = []
        self._inner = FakeListChatModel(responses=[json.dumps({})])

    def invoke(self, input: Any, config: Any = None, **kwargs: Any) -> Any:
        self.calls.append(list(input))
        self.kwargs.append(kwargs)
        item = self.script.pop(0) if self.script else "{}"
        if isinstance(item, Exception):
            raise item
        if isinstance(item, dict):
            text = str(item.get("content", ""))
            finish = item.get("finish_reason")
            reasoning = item.get("reasoning_tokens", 0)

            class _Msg:
                content = text
                response_metadata = {"finish_reason": finish}
                usage_metadata = {"reasoning_tokens": reasoning}

            return _Msg()

        text = str(item)

        class _Msg:
            content = text
            response_metadata = {}
            usage_metadata = {}

        return _Msg()


class FakeEmbedder:
    def embed_query(self, text: str) -> List[float]:
        return [0.1] * 8

    def embed(self, texts: List[str]) -> List[List[float]]:
        return [[0.1] * 8 for _ in texts]


class FakeCollection:
    def __init__(self, doc_ids: List[str]):
        self._metadatas = [{"doc_id": d} for d in doc_ids]

    def get(self, include: Optional[List[str]] = None) -> Dict[str, Any]:
        return {"metadatas": self._metadatas}


class FakeStore:
    def __init__(self, results: Dict[str, List[SearchResult]],
                 known: Optional[List[str]] = None):
        self.results = results
        self.known = known or list(results.keys())

    def search(self, collection_name: str, query_embedding: List[float],
               top_k: int = 5, where: Optional[Dict[str, Any]] = None) -> List[SearchResult]:
        return list(self.results.get((where or {}).get("doc_id"), []))

    def get_or_create_collection(self, name: str) -> FakeCollection:
        return FakeCollection(self.known)


def _chunk() -> Any:
    return type("C", (), {
        "ref": 1, "section_title": "章节", "metadata": {"page_start": 3},
        "text": "片段甲",
    })()


def _res(chunk_id: str, text: str, score: float, doc_id: str) -> SearchResult:
    return SearchResult(
        chunk_id=chunk_id,
        text=text,
        score=score,
        metadata={
            "doc_id": doc_id,
            "section_title": "测试章节",
            "section_path": f"第1章 > 测试章节",
            "page_start": 3,
            "page_end": 3,
            "source": f"{doc_id}.pdf",
        },
        source=f"{doc_id}.pdf",
    )


def _service(store: FakeStore, llm: Any, tmp_path: Any) -> CompareService:
    return CompareService(
        embedder=FakeEmbedder(),
        vector_store=store,
        reranker=None,
        llm=llm,
        db_path=str(tmp_path / "cmp.db"),
    )


DOCS = ["doc_03", "doc_04"]


# ============================================================
# 阶段 1：逐篇抽取
# ============================================================


class TestStage1Extraction:
    def test_extract_called_per_doc_independently(self, tmp_path):
        """两篇文档各独立调用一次抽取；要点与引用序号落到本篇候选内。"""
        store = FakeStore(
            {
                "doc_03": [_res("c31", "化工仿真建模与功能模块", 0.9, "doc_03")],
                "doc_04": [_res("c41", "移动目标定位与监控", 0.85, "doc_04")],
            }
        )
        s1 = json.dumps(
            {"summary": "doc_03 摘要",
             "points": [{"dimension": "研究内容", "fact": "化工仿真建模",
                         "citations": [1]}]},
            ensure_ascii=False,
        )
        s2 = json.dumps(
            {"summary": "doc_04 摘要",
             "points": [{"dimension": "研究内容", "fact": "移动目标定位",
                         "citations": [2]}]},
            ensure_ascii=False,
        )
        stage2 = json.dumps(
            {"rows": [{"dimension": "研究内容",
                       "per_doc": {"doc_03": "化工仿真建模", "doc_04": "移动目标定位"},
                       "citations": {"doc_03": [1], "doc_04": [2]},
                       "conflict": False, "note": ""}],
             "conclusion": "互补", "differences": []},
            ensure_ascii=False,
        )
        stage3 = json.dumps(
            {"docs": [{"doc_id": "doc_03", "summary": "doc_03 摘要"},
                      {"doc_id": "doc_04", "summary": "doc_04 摘要"}],
             "conclusion": "互补", "differences": []},
            ensure_ascii=False,
        )
        llm = ScriptedLLM([s1, s2, stage2, stage3])
        service = _service(store, llm, tmp_path)

        result = service.compare_detail(doc_ids=DOCS, question="研究内容差异")

        # 阶段 1 两篇各一次 + 对齐 + 成稿
        assert len(llm.calls) == 4
        assert result["docs"][0]["summary"] == "doc_03 摘要"
        assert result["docs"][1]["summary"] == "doc_04 摘要"

    def test_extract_drops_foreign_citations(self):
        """抽取阶段：不属于本篇候选的引用序号被丢弃。"""
        cands = [
            type("C", (), {"ref": 1, "section_title": "章节", "metadata": {"page_start": 3},
                           "text": "片段甲"})(),
        ]
        llm = ScriptedLLM([
            json.dumps({"summary": "摘要",
                        "points": [{"dimension": "维度", "fact": "事实",
                                    "citations": [1, 999]}]})
        ])
        ex = compare_pipeline.extract_doc_points(llm, "doc_03", cands, "问题")
        assert ex.degraded is False
        assert ex.points[0].citations == [1]
        assert 999 not in ex.points[0].citations

    def test_extract_no_evidence_degrades(self):
        ex = compare_pipeline.extract_doc_points(ScriptedLLM([]), "doc_03", [], "问题")
        assert ex.degraded is True
        assert ex.note == "no_evidence"


# ============================================================
# 阶段 2：对齐合并 + 冲突标注
# ============================================================


class TestStage2Alignment:
    def test_conflict_flagged_explicitly(self):
        """两篇同一维度说法抵触 → conflict=true 并记入冲突清单，不被含糊合并。"""
        extractions = [
            compare_pipeline.DocExtraction(
                doc_id="doc_03", summary="doc_03 称样本为本科生",
                points=[compare_pipeline.ExtractedPoint(
                    "研究对象", "样本为在校本科生", [1])]),
            compare_pipeline.DocExtraction(
                doc_id="doc_04", summary="doc_04 称样本为女大学生",
                points=[compare_pipeline.ExtractedPoint(
                    "研究对象", "样本为在校女大学生", [2])]),
        ]
        stage2 = json.dumps(
            {"rows": [{"dimension": "研究对象",
                       "per_doc": {"doc_03": "在校本科生", "doc_04": "在校女大学生"},
                       "citations": {"doc_03": [1], "doc_04": [2]},
                       "conflict": True, "note": "调查对象群体不一致"}],
             "conclusion": "对象群体不同",
             "differences": ["【冲突】调查对象群体不一致"]},
            ensure_ascii=False,
        )
        llm = ScriptedLLM([stage2])
        aligned = compare_pipeline.align_points(llm, extractions, DOCS, "对象差异")

        assert len(aligned.rows) == 1
        row = aligned.rows[0]
        assert row.conflict is True
        assert row.note == "调查对象群体不一致"
        assert len(aligned.conflicts) == 1
        assert aligned.conflicts[0]["per_doc"]["doc_03"] == "在校本科生"
        assert aligned.differences == ["【冲突】调查对象群体不一致"]

    def test_single_doc_only_dimension_listed_separately(self):
        """只有一篇提及的维度：per_doc 只填该篇，不补另一篇。"""
        extractions = [
            compare_pipeline.DocExtraction(
                doc_id="doc_03", summary="甲",
                points=[compare_pipeline.ExtractedPoint("理论框架", "规范焦点理论", [1])]),
            compare_pipeline.DocExtraction(doc_id="doc_04", summary="乙", points=[]),
        ]
        stage2 = json.dumps(
            {"rows": [{"dimension": "理论框架",
                       "per_doc": {"doc_03": "规范焦点理论"},
                       "citations": {"doc_03": [1]},
                       "conflict": False, "note": "仅一篇提及"}],
             "conclusion": "", "differences": []},
            ensure_ascii=False,
        )
        aligned = compare_pipeline.align_points(ScriptedLLM([stage2]), extractions, DOCS, "框架")
        row = aligned.rows[0]
        assert "doc_04" not in row.per_doc
        assert row.per_doc["doc_03"] == "规范焦点理论"


# ============================================================
# 阶段 3：汇总成稿
# ============================================================


class TestStage3Compose:
    def test_compose_missing_doc_writes_empty_state(self):
        aligned = compare_pipeline.AlignedResult(
            rows=[compare_pipeline.AlignedRow(
                dimension="研究对象", per_doc={"doc_03": "本科生"},
                citations={"doc_03": [1]})],
            conclusion="", differences=[])
        extractions = [
            compare_pipeline.DocExtraction(doc_id="doc_03", summary="甲"),
            compare_pipeline.DocExtraction(doc_id="doc_04", summary=""),
        ]
        stage3 = json.dumps(
            {"docs": [{"doc_id": "doc_03", "summary": "甲"},
                      {"doc_id": "doc_04", "summary": NO_EVIDENCE_TEXT}],
             "conclusion": "", "differences": []},
            ensure_ascii=False,
        )
        out = compare_pipeline.compose_detail(
            ScriptedLLM([stage3]), aligned, extractions, DOCS, "问题")
        assert out["summaries"]["doc_03"] == "甲"
        assert out["summaries"]["doc_04"] == NO_EVIDENCE_TEXT

    def test_compose_prompt_carries_doc_names(self):
        """成稿阶段 prompt 必须带上各篇篇名，防止结论/差异句丢主语。"""
        aligned = compare_pipeline.AlignedResult(
            rows=[compare_pipeline.AlignedRow(
                dimension="研究对象", per_doc={"doc_03": "本科生", "doc_04": "女大学生"},
                citations={"doc_03": [1], "doc_04": [2]})],
            conclusion="", differences=[])
        extractions = [
            compare_pipeline.DocExtraction(doc_id="doc_03", summary="甲"),
            compare_pipeline.DocExtraction(doc_id="doc_04", summary="乙"),
        ]
        stage3 = json.dumps(
            {"docs": [{"doc_id": "doc_03", "summary": "甲"},
                      {"doc_id": "doc_04", "summary": "乙"}],
             "conclusion": "结论", "differences": ["差异"]},
            ensure_ascii=False,
        )
        llm = ScriptedLLM([stage3])
        compare_pipeline.compose_detail(
            llm, aligned, extractions, DOCS, "问题",
            doc_names={"doc_03": "张三论文.pdf", "doc_04": "李四论文.pdf"},
        )
        prompt_text = " ".join(str(m.content) for m in llm.calls[0])
        assert "张三论文.pdf" in prompt_text
        assert "李四论文.pdf" in prompt_text
        assert "id=doc_03" in prompt_text


# ============================================================
# 无效生成检测：空正文 / length 截断 → 重试一次并落 meta
# ============================================================


class TestInvalidGeneration:
    def test_empty_body_retries_once_and_records_meta(self):
        """首次正文为空（token 全被 reasoning 吃掉）→ 重试一次，meta 标记 invalid。"""
        good = json.dumps({"summary": "摘要",
                           "points": [{"dimension": "维度", "fact": "事实", "citations": [1]}]})
        llm = ScriptedLLM([
            {"content": "", "finish_reason": "stop", "reasoning_tokens": 2048},
            good,
        ])
        meta: Dict[str, Any] = {}
        ex = compare_pipeline.extract_doc_points(
            llm, "doc_03", [_chunk()], "问题", meta=meta)
        assert ex.degraded is False
        assert len(llm.calls) == 2  # 空正文重试一次
        assert meta["invalid_generation"] is True
        assert meta["retried"] is True
        assert meta["body_len"] > 0
        # 每次调用都显式带足 max_tokens
        assert all(kw.get("max_tokens") == compare_pipeline.STAGE_MAX_TOKENS
                   for kw in llm.kwargs)

    def test_length_truncation_marked_invalid(self):
        """finish_reason=length 视为截断无效，触发重试。"""
        good = {"content": json.dumps({"summary": "摘要", "points": []}),
                "finish_reason": "stop", "reasoning_tokens": 5}
        llm = ScriptedLLM([
            {"content": "半截正文", "finish_reason": "length", "reasoning_tokens": 10},
            good,
        ])
        meta: Dict[str, Any] = {}
        ex = compare_pipeline.extract_doc_points(
            llm, "doc_03", [_chunk()], "问题", meta=meta)
        assert ex.degraded is False
        assert meta["invalid_generation"] is True
        assert meta["finish_reason"] == "stop"

    def test_valid_response_not_marked_invalid(self):
        good = json.dumps({"summary": "摘要", "points": []})
        llm = ScriptedLLM([good])
        meta: Dict[str, Any] = {}
        compare_pipeline.extract_doc_points(
            llm, "doc_03", [_chunk()], "问题", meta=meta)
        assert meta["invalid_generation"] is False
        assert meta["retried"] is False


# ============================================================
# 编排层：降级回退 + 单篇失败隔离
# ============================================================


class TestServiceFallback:
    def test_stage_failure_falls_back_to_legacy(self, tmp_path):
        """阶段 2 对齐抛错 → 整体回退旧单 prompt 策略，不 500。"""
        store = FakeStore(
            {
                "doc_03": [_res("c31", "化工仿真建模", 0.9, "doc_03")],
                "doc_04": [_res("c41", "移动目标定位", 0.85, "doc_04")],
            }
        )
        legacy_payload = json.dumps(
            {"docs": [{"doc_id": "doc_03", "summary": "旧策略摘要甲"},
                      {"doc_id": "doc_04", "summary": "旧策略摘要乙"}],
             "conclusion": "旧策略结论", "differences": ["旧策略差异"]},
            ensure_ascii=False,
        )
        # 阶段 1 两篇成功；阶段 2 抛错；回退后旧策略一次性出结果
        llm = ScriptedLLM([
            json.dumps({"summary": "甲", "points": []}),
            json.dumps({"summary": "乙", "points": []}),
            RuntimeError("对齐阶段模拟超时"),
            legacy_payload,
        ])
        service = _service(store, llm, tmp_path)
        result = service.compare_detail(doc_ids=DOCS, question="差异")

        assert result["docs"][0]["summary"] == "旧策略摘要甲"
        assert result["docs"][1]["summary"] == "旧策略摘要乙"
        assert result["conclusion"] == "旧策略结论"
        assert result["differences"] == ["旧策略差异"]

    def test_provider_error_degrades_without_500(self, tmp_path):
        """模型侧错误（402 / 网络）：三阶段与旧策略均失败时，降级证据摘要，不抛 500。"""
        store = FakeStore(
            {
                "doc_03": [_res("c31", "化工仿真建模与功能模块", 0.9, "doc_03")],
                "doc_04": [_res("c41", "移动目标定位与监控", 0.85, "doc_04")],
            }
        )
        # 阶段 1 两篇成功；阶段 2 抛 402；旧策略再抛 402 → 兜底证据摘要
        llm = ScriptedLLM([
            json.dumps({"summary": "甲", "points": []}),
            json.dumps({"summary": "乙", "points": []}),
            RuntimeError("402 Insufficient Balance"),
            RuntimeError("402 Insufficient Balance"),
        ])
        service = _service(store, llm, tmp_path)
        result = service.compare_detail(doc_ids=DOCS, question="差异")

        # 未抛异常；结论/差异留空，摘要回退到首条证据
        assert result["conclusion"] == ""
        assert result["differences"] == []
        by_doc = {d["doc_id"]: d for d in result["docs"]}
        assert by_doc["doc_03"]["summary"]
        assert by_doc["doc_04"]["summary"]
        assert "化工仿真" in by_doc["doc_03"]["summary"]

    def test_one_doc_extract_failure_isolated(self, tmp_path):
        """单篇抽取失败不影响另一篇：失败篇走降级摘要，整体仍出结论。"""
        store = FakeStore(
            {
                "doc_03": [_res("c31", "化工仿真建模", 0.9, "doc_03")],
                "doc_04": [_res("c41", "移动目标定位", 0.85, "doc_04")],
            }
        )
        stage2 = json.dumps(
            {"rows": [{"dimension": "研究内容",
                       "per_doc": {"doc_03": "化工仿真建模", "doc_04": "移动目标定位"},
                       "citations": {"doc_03": [1], "doc_04": [2]},
                       "conflict": False, "note": ""}],
             "conclusion": "互补", "differences": []},
            ensure_ascii=False,
        )
        stage3 = json.dumps(
            {"docs": [{"doc_id": "doc_03", "summary": "降级摘要甲"},
                      {"doc_id": "doc_04", "summary": "doc_04 摘要"}],
             "conclusion": "互补", "differences": []},
            ensure_ascii=False,
        )
        # 第一篇抽取抛错（内部被捕获降级），第二篇正常；对齐 / 成稿正常
        llm = ScriptedLLM([
            RuntimeError("抽取模拟网络错误"),
            json.dumps({"summary": "doc_04 摘要", "points": []}),
            stage2,
            stage3,
        ])
        service = _service(store, llm, tmp_path)
        result = service.compare_detail(doc_ids=DOCS, question="差异")

        by_doc = {d["doc_id"]: d for d in result["docs"]}
        assert by_doc["doc_04"]["summary"] == "doc_04 摘要"
        assert by_doc["doc_03"]["summary"]  # 降级摘要非空
        assert service._last_detail_debug is not None
        assert "doc_03" in service._last_detail_debug["degraded_docs"]

    def test_all_no_evidence_skips_llm(self, tmp_path):
        store = FakeStore({"doc_03": [], "doc_04": []})
        llm = ScriptedLLM(["不该被调用"])
        service = _service(store, llm, tmp_path)
        result = service.compare_detail(doc_ids=DOCS)
        assert len(llm.calls) == 0
        for block in result["docs"]:
            assert block["found"] is False
            assert block["summary"] == NO_EVIDENCE_TEXT
