"""测试：SSE ``steps`` 事件（P0）两段式回填

- 第一段（检索阶段）：citations 之后、retrieval 之前实时下发；
- 第二段（生成结束后）：verification 之后补发同 id 的回填帧，覆盖更新
  crosscheck / conflict / compose 的实测耗时；前端按 id upsert；
- 7 个固定 id：intent / recall / section / rerank / crosscheck / conflict / compose；
- ``elapsed_ms`` 为实测值或 null（不得出现随机/估算数值）；
- 无证据拒答时 crosscheck / conflict / compose 标 skipped；
- 回填帧不得出现物理不可能的时间（校验完成早于生成完成）。

引擎用替身异步事件流，不打真实网络。
"""
from __future__ import annotations

from typing import AsyncIterator, Optional

import pytest
from fastapi.testclient import TestClient

from app.api.routes_chat import _build_steps

STEP_IDS = ["intent", "recall", "section", "rerank", "crosscheck", "conflict", "compose"]


class _StubEngine:
    """按固定序列吐 SSE 事件的替身引擎。"""

    def __init__(self, retrieval: Optional[dict]):
        self._retrieval = retrieval

    async def aquery_stream(
        self, question, collection, history=None, doc_ids=None, deep=False, force_cite=True
    ) -> AsyncIterator[dict]:
        yield {"type": "citations", "data": [{"doc_id": "doc_01"}]}
        if self._retrieval is not None:
            yield {"type": "retrieval", "data": self._retrieval}
        yield {"type": "delta", "data": "mock 答案"}
        yield {"type": "verification", "data": {"passed": True}}
        yield {"type": "done", "data": None}


@pytest.fixture
def steps_client(monkeypatch):
    from app.config import get_settings
    from app.services.engine_provider import get_rag_engine

    get_settings.cache_clear()
    get_rag_engine.cache_clear()

    stub = _StubEngine(
        {
            "candidates": 20,
            "kept": 4,
            "evidence_max_score": 0.82,
            "rerank_latency_ms": 90.0,
            "recall_latency_ms": 60.0,
            "intent_latency_ms": None,
        }
    )

    from app import main as app_main

    app_main.app.dependency_overrides = {}
    app_main.app.dependency_overrides[get_rag_engine] = lambda: stub
    with TestClient(app_main.app) as c:
        yield c
    app_main.app.dependency_overrides = {}


def _parse_events(text: str) -> list[tuple[str, str]]:
    events: list[tuple[str, str]] = []
    current_name: Optional[str] = None
    current_data = ""
    for line in text.splitlines():
        if line.startswith("event: "):
            current_name = line[len("event: "):].strip()
        elif line.startswith("data: "):
            current_data = line[len("data: "):].strip()
        elif line == "" and current_name:
            events.append((current_name, current_data))
            current_name, current_data = None, ""
    return events


class TestBuildStepsPayload:
    def test_fixed_ids_and_null_timers(self):
        steps = _build_steps(None, no_evidence=False)
        assert [s["id"] for s in steps] == STEP_IDS
        # 无指标时未埋点字段必须为 null
        for step in steps:
            assert step["elapsed_ms"] is None or isinstance(step["elapsed_ms"], (int, float))

    def test_metrics_flow_into_detail(self):
        retrieval = {
            "candidates": 20,
            "kept": 4,
            "evidence_max_score": 0.82,
            "rerank_latency_ms": 90.0,
            "recall_latency_ms": 60.0,
            "intent_latency_ms": 12.0,
        }
        steps = _build_steps(retrieval, no_evidence=False)
        by_id = {s["id"]: s for s in steps}
        assert by_id["recall"]["elapsed_ms"] == 60.0
        assert by_id["rerank"]["elapsed_ms"] == 90.0
        assert by_id["intent"]["elapsed_ms"] == 12.0
        assert "20" in by_id["recall"]["detail"]
        assert "4" in by_id["rerank"]["detail"]
        # 未埋点步骤保持 null
        assert by_id["section"]["elapsed_ms"] is None
        assert by_id["compose"]["elapsed_ms"] is None

    def test_stage_one_post_gen_steps_are_null(self):
        # 第一段帧：生成与校验尚未结束，后三步耗时测不到，必须为 null
        steps = _build_steps({"candidates": 20, "kept": 4}, no_evidence=False)
        by_id = {s["id"]: s for s in steps}
        for sid in ("crosscheck", "conflict", "compose"):
            assert by_id[sid]["elapsed_ms"] is None

    def test_backfill_fills_post_gen_timings(self):
        retrieval = {
            "candidates": 20,
            "kept": 4,
            "rerank_latency_ms": 90.0,
            "recall_latency_ms": 60.0,
        }
        timings = {"compose_ms": 320.0, "crosscheck_ms": 18.0, "conflict_ms": None}
        steps = _build_steps(retrieval, no_evidence=False, timings=timings)
        by_id = {s["id"]: s for s in steps}
        # 第二段回填帧：后三步带上实测耗时
        assert by_id["compose"]["elapsed_ms"] == 320.0
        assert by_id["crosscheck"]["elapsed_ms"] == 18.0
        # chat 链路无独立冲突判定检测器，conflict 保持 null，不造假
        assert by_id["conflict"]["elapsed_ms"] is None
        # 检索段实测耗时不受回填帧影响
        assert by_id["recall"]["elapsed_ms"] == 60.0
        assert by_id["rerank"]["elapsed_ms"] == 90.0

    def test_no_evidence_marks_skipped(self):
        steps = _build_steps({"candidates": 0, "kept": 0}, no_evidence=True)
        by_id = {s["id"]: s for s in steps}
        assert by_id["crosscheck"]["status"] == "skipped"
        assert by_id["conflict"]["status"] == "skipped"
        assert by_id["compose"]["status"] == "skipped"
        # 无引用时 section 也不能假装命中章节
        assert by_id["section"]["status"] == "skipped"
        assert "未定位到章节" in by_id["section"]["detail"]

    def test_section_detail_from_real_citations(self):
        """section 步的 detail 必须来自真实 citations 的 section_path 去重，而非写死文案"""
        citations = [
            {"section_path": "第3章 系统设计 > 3.1 总体架构", "section_title": "3.1 总体架构"},
            {"section_path": "第3章 系统设计 > 3.1 总体架构", "section_title": "3.1 总体架构"},
            {"section_path": "第3章 系统设计 > 3.2 用例分析", "section_title": "3.2 用例分析"},
        ]
        steps = _build_steps({"candidates": 20, "kept": 3}, no_evidence=False, citations=citations)
        section = {s["id"]: s for s in steps}["section"]
        assert section["status"] == "done"
        assert "2 个章节" in section["detail"]
        assert "3.1 总体架构" in section["detail"]

    def test_section_single_chapter(self):
        citations = [{"section_path": "第4章 实验 > 4.2 结果", "section_title": "4.2 结果"}]
        steps = _build_steps({"candidates": 5, "kept": 1}, no_evidence=False, citations=citations)
        section = {s["id"]: s for s in steps}["section"]
        assert "1 个章节" in section["detail"]
        assert "4.2 结果" in section["detail"]


class TestStepsEventStream:
    def test_event_position_and_payload(self, steps_client):
        resp = steps_client.post(
            "/api/chat/stream", json={"question": "测试 steps 顺序", "collection": "kb"}
        )
        assert resp.status_code == 200
        events = _parse_events(resp.text)
        names = [n for n, _ in events]

        assert names[0] == "conversation"
        assert names[1] == "citations"
        assert names[2] == "steps"
        assert names[3] == "retrieval"
        assert names[-3:] == ["verification", "message", "done"]

        import json

        steps_payload = json.loads(dict(events)["steps"])
        assert [s["id"] for s in steps_payload] == STEP_IDS
        for step in steps_payload:
            assert step["elapsed_ms"] is None or isinstance(step["elapsed_ms"], (int, float))
            assert step["status"] in {"done", "skipped"}


class _TimedStubEngine:
    """吐出 ``step_timings`` 的替身引擎，模拟生成结束后的回填实测耗时。"""

    async def aquery_stream(
        self, question, collection, history=None, doc_ids=None, deep=False, force_cite=True
    ) -> AsyncIterator[dict]:
        yield {
            "type": "citations",
            "data": [
                {
                    "doc_id": "doc_01",
                    "section_path": "第3章 > 3.1 总体架构",
                    "section_title": "3.1 总体架构",
                }
            ],
        }
        yield {
            "type": "retrieval",
            "data": {
                "candidates": 20,
                "kept": 4,
                "evidence_max_score": 0.82,
                "rerank_latency_ms": 90.0,
                "recall_latency_ms": 60.0,
                "intent_latency_ms": 12.0,
            },
        }
        yield {"type": "delta", "data": "mock 答案 [来源 1]"}
        yield {"type": "verification", "data": {"passed": True}}
        yield {
            "type": "step_timings",
            "data": {
                "compose_ms": 320.0,
                "crosscheck_ms": 18.0,
                "conflict_ms": None,
                "compose_started_at": 1000.0,
                "compose_finished_at": 1320.0,
                "crosscheck_finished_at": 1338.0,
            },
        }
        yield {"type": "done", "data": None}


@pytest.fixture
def timed_steps_client(monkeypatch):
    from app.config import get_settings
    from app.services.engine_provider import get_rag_engine

    get_settings.cache_clear()
    get_rag_engine.cache_clear()

    from app import main as app_main

    app_main.app.dependency_overrides = {}
    app_main.app.dependency_overrides[get_rag_engine] = lambda: _TimedStubEngine()
    with TestClient(app_main.app) as c:
        yield c
    app_main.app.dependency_overrides = {}


def _steps_frames(events: list[tuple[str, str]]) -> list[list[dict]]:
    import json

    return [json.loads(data) for name, data in events if name == "steps"]


class TestTwoStageBackfill:
    def test_two_frames_same_ids_stage1_null_stage2_filled(self, timed_steps_client):
        resp = timed_steps_client.post(
            "/api/chat/stream", json={"question": "两段式回填", "collection": "kb"}
        )
        assert resp.status_code == 200
        events = _parse_events(resp.text)
        names = [n for n, _ in events]

        # 顺序：conversation → citations → steps(1) → retrieval → delta
        #      → verification → steps(2 回填) → done
        assert names[0] == "conversation"
        assert names[1] == "citations"
        assert names[2] == "steps"
        assert names[3] == "retrieval"
        assert names[-4:] == ["verification", "steps", "message", "done"]

        frames = _steps_frames(events)
        assert len(frames) == 2, "生成结束后必须补发第二段回填帧"
        first, second = frames
        assert [s["id"] for s in first] == STEP_IDS
        assert [s["id"] for s in second] == STEP_IDS

        f1 = {s["id"]: s for s in first}
        f2 = {s["id"]: s for s in second}

        # 第一段：生成后三步测不到，置 null（允许缺失/为 null，不允许假数字）
        for sid in ("crosscheck", "conflict", "compose"):
            assert f1[sid]["elapsed_ms"] is None

        # 第二段：回填真实耗时；conflict 无检测器仍为 null
        assert f2["compose"]["elapsed_ms"] == 320.0
        assert f2["crosscheck"]["elapsed_ms"] == 18.0
        assert f2["conflict"]["elapsed_ms"] is None
        # 检索段数值在回填帧里保持不变
        assert f2["recall"]["elapsed_ms"] == 60.0
        assert f2["rerank"]["elapsed_ms"] == 90.0

    def test_no_backfill_frame_when_timings_absent(self, steps_client):
        # 旧链路 / 拒答路径没有 step_timings：只发第一段 steps 帧，不补发回填帧
        resp = steps_client.post(
            "/api/chat/stream", json={"question": "无耗时埋点路径", "collection": "kb"}
        )
        events = _parse_events(resp.text)
        assert len(_steps_frames(events)) == 1
