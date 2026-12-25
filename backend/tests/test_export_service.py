"""测试: 统一导出服务（MD / JSON / PDF）与 /api/export 路由

- 三种格式内容与页面数据一致（问题、答案、引用、对比结论）；
- PDF 为合法 PDF 且内嵌中文字体；非法格式 400；
- 不触网、不依赖真实 Chroma / LLM。
"""
from __future__ import annotations

import json
import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.models.export import ExportCitation, ExportComparison, ExportRequest
from app.services import export_service
from app.services.export_service import build_export
from app.api.routes_export import router as export_router


def _payload(**overrides) -> ExportRequest:
    citations = [
        ExportCitation(
            doc_id="doc_03",
            doc_name="化工仿真系统的研究_郭艳军.pdf",
            section_title="系统设计",
            section_path="第2章 > 系统设计",
            page_start=12,
            page_end=12,
            text_snippet="化工仿真系统由建模、参数配置与结果输出三个模块组成。",
            score=0.82,
        ),
        ExportCitation(
            doc_id="doc_04",
            doc_name="移动目标监控系统_张樨.pdf",
            section_title="总体方案",
            section_path="第3章 > 总体方案",
            page_start=21,
            page_end=22,
            text_snippet="系统采用 DSP/GPS/GSM/GIS 多模块集成定位。",
            score=0.76,
        ),
    ]
    comparison = ExportComparison(
        conclusion="两篇工作互补：一篇面向化工过程仿真，一篇面向移动目标定位。",
        differences=["研究对象不同", "技术路线不同"],
        docs=[
            {
                "doc_id": "doc_03",
                "doc_name": "化工仿真系统的研究_郭艳军.pdf",
                "summary": "围绕化工仿真建模与功能模块展开。",
                "evidences": [citations[0].model_dump()],
            }
        ],
    )
    data = dict(
        kind="compare",
        format="md",
        title="跨文档对比报告",
        question="两篇文档的研究内容与方法有何差异",
        answer="两篇方向互补，研究对象与技术路线均不同。",
        citations=citations,
        comparison=comparison,
    )
    data.update(overrides)
    return ExportRequest(**data)


class TestExportService:
    def test_markdown_contains_all_sections(self):
        data, filename, media_type = build_export(_payload(format="md"))
        text = data.decode("utf-8")

        assert filename.endswith(".md")
        assert "text/markdown" in media_type
        assert "跨文档对比报告" in text
        assert "两篇文档的研究内容与方法有何差异" in text
        assert "两篇方向互补，研究对象与技术路线均不同。" in text
        # 引用：文档名 + 章节路径 + 页码 + 片段
        assert "化工仿真系统的研究_郭艳军.pdf" in text
        assert "第2章 > 系统设计" in text
        assert "第 12 页" in text
        assert "化工仿真系统由建模" in text
        # 对比结论 / 差异点 / 逐文档摘要
        assert "对比结论" in text
        assert "研究对象不同" in text
        assert "围绕化工仿真建模与功能模块展开。" in text
        # 文件名带时间戳（YYYYMMDD_HHMMSS）
        assert re.search(r"_20\d{6}_\d{6}\.md$", filename)

    def test_json_round_trips_payload(self):
        data, filename, media_type = build_export(_payload(format="json"))
        payload = json.loads(data.decode("utf-8"))

        assert filename.endswith(".json")
        assert "application/json" in media_type
        assert payload["question"] == "两篇文档的研究内容与方法有何差异"
        assert payload["answer"] == "两篇方向互补，研究对象与技术路线均不同。"
        assert len(payload["citations"]) == 2
        assert payload["citations"][0]["doc_name"] == "化工仿真系统的研究_郭艳军.pdf"
        assert payload["comparison"]["conclusion"].startswith("两篇工作互补")
        assert payload["comparison"]["differences"] == ["研究对象不同", "技术路线不同"]
        assert payload["export_format_version"] == 1
        assert re.search(r"_20\d{6}_\d{6}\.json$", filename)

    def test_pdf_is_valid_and_embeds_cjk_font(self):
        data, filename, media_type = build_export(_payload(format="pdf"))

        assert filename.endswith(".pdf")
        assert "application/pdf" in media_type
        assert data[:5] == b"%PDF-"
        # 内嵌字体（FontFile2 / FontFile3）存在，避免依赖系统临时字体
        assert b"/FontFile2" in data or b"/FontFile3" in data
        # 内容体量合理（单页报告不应过小）
        assert len(data) > 4000

    def test_invalid_format_raises_value_error(self):
        with pytest.raises(ValueError):
            build_export(_payload(format="docx"))

    def test_qa_kind_defaults_title(self):
        payload = ExportRequest(kind="qa", format="md", question="什么是RAG", answer="检索增强生成。")
        data, filename, _ = build_export(payload)
        text = data.decode("utf-8")
        assert "问答记录" in filename
        assert "什么是RAG" in text
        assert "检索增强生成。" in text


class TestExportRoute:
    def _client(self) -> TestClient:
        app = FastAPI()
        app.include_router(export_router)
        return TestClient(app)

    @pytest.mark.parametrize("fmt", ["md", "json", "pdf"])
    def test_export_returns_file_stream(self, fmt):
        client = self._client()
        r = client.post("/api/export", json=_payload(format=fmt).model_dump())

        assert r.status_code == 200
        disposition = r.headers["content-disposition"]
        assert "attachment" in disposition
        assert f".{fmt}" in disposition
        # RFC 5987 中文名
        assert "filename*=UTF-8''" in disposition
        assert len(r.content) > 0

    def test_export_400_on_bad_format(self):
        client = self._client()
        body = _payload(format="md").model_dump()
        body["format"] = "zip"
        r = client.post("/api/export", json=body)
        assert r.status_code == 400
