"""统一导出服务：问答 / 对比结果打包为 Markdown、JSON、PDF 文件流

- Markdown / JSON 为纯文本落盘；
- PDF 使用 reportlab 排版，内嵌 Windows 自带中文字体（微软雅黑 msyh.ttc，
  回退宋体 simsun.ttc），中文不依赖系统临时字体，不出现方块乱码；
- 返回 ``(bytes, filename, media_type)``，文件名带时间戳，由路由补
  ``Content-Disposition``。
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.models.export import ExportRequest
from app.utils.logger import logger

VALID_FORMATS = {"md", "json", "pdf"}

_UNSAFE_FILENAME_RE = re.compile(r'[\\/:*?"<>|\s]+')

# Windows 自带中文字体；优先微软雅黑，缺失时回退宋体
_FONT_CANDIDATES = [
    (r"C:\Windows\Fonts\msyh.ttc", 0),
    (r"C:\Windows\Fonts\simsun.ttc", 0),
]
_FONT_NAME = "WenSuCJK"
_FONT_REGISTERED = False


# ============================================================
# 规范化与文案
# ============================================================


def _page_label(c: Dict[str, Any]) -> str:
    ps, pe = c.get("page_start"), c.get("page_end")
    if ps is None and pe is None:
        return "页码不详"
    if pe is None:
        return f"第 {ps} 页"
    if ps is None:
        return f"第 {pe} 页"
    if ps == pe:
        return f"第 {ps} 页"
    return f"第 {ps}–{pe} 页"


def _citation_meta(c: Dict[str, Any]) -> str:
    doc = c.get("doc_name") or c.get("doc_id") or "未命名文档"
    section = c.get("section_path") or c.get("section_title") or "章节不详"
    return f"{doc} · {section} · {_page_label(c)}"


def _citation_line(c: Dict[str, Any]) -> str:
    snippet = (c.get("text_snippet") or "").strip().replace("\n", " ")
    score = c.get("score")
    score_bit = f" · 相似度 {float(score):.2f}" if score is not None else ""
    return f"{_citation_meta(c)}{score_bit} · 片段：{snippet}"


def _safe_base(title: Optional[str], kind: str) -> str:
    base = _UNSAFE_FILENAME_RE.sub("_", (title or "").strip())[:60]
    if not base:
        base = "文溯对比报告" if kind == "compare" else "文溯问答记录"
    return base


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def _to_dict_list(citations: List[Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for c in citations:
        if hasattr(c, "model_dump"):
            out.append(c.model_dump())
        else:
            out.append(dict(c or {}))
    return out


# ============================================================
# Markdown
# ============================================================


def _build_md(payload: ExportRequest) -> bytes:
    lines: List[str] = []
    title = payload.title or (
        "跨文档对比报告" if payload.kind == "compare" else "问答记录"
    )
    lines += [f"# {title}", ""]
    lines += [f"- 导出时间: {datetime.now().isoformat(timespec='seconds')}"]
    lines += [f"- 类型: {'对比报告' if payload.kind == 'compare' else '问答记录'}", ""]

    if payload.question:
        lines += ["## 问题 / 题面", payload.question, ""]
    if payload.answer:
        lines += ["## 答案 / 结论", payload.answer, ""]

    citations = _to_dict_list(payload.citations)
    if citations:
        lines += ["## 引用来源", ""]
        for i, c in enumerate(citations, 1):
            lines.append(f"{i}. {_citation_line(c)}")
        lines.append("")

    if payload.comparison is not None:
        comp = payload.comparison
        if comp.conclusion:
            lines += ["## 对比结论", comp.conclusion, ""]
        if comp.differences:
            lines += ["## 差异点", ""]
            for d in comp.differences:
                lines.append(f"- {d}")
            lines.append("")
        if comp.docs:
            lines += ["## 逐文档摘要", ""]
            for doc in comp.docs:
                name = doc.get("doc_name") or doc.get("doc_id") or "未命名文档"
                summary = doc.get("summary") or ""
                lines.append(f"### {name}")
                if summary:
                    lines.append(summary)
                evs = doc.get("evidences") or []
                for ev in evs:
                    lines.append(f"- {_citation_line(ev)}")
                lines.append("")

    return "\n".join(lines).encode("utf-8")


# ============================================================
# JSON
# ============================================================


def _build_json(payload: ExportRequest) -> bytes:
    comp = None
    if payload.comparison is not None:
        comp = payload.comparison.model_dump()
    data = {
        "export_format_version": 1,
        "kind": payload.kind,
        "title": payload.title,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "question": payload.question,
        "answer": payload.answer,
        "citations": [c.model_dump() for c in payload.citations],
        "comparison": comp,
    }
    return json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")


# ============================================================
# PDF（内嵌中文字体）
# ============================================================


def _register_cjk_font() -> str:
    """注册内嵌中文字体，返回字体名；字体文件都缺失时返回内置字体名。"""
    global _FONT_REGISTERED
    if _FONT_REGISTERED:
        return _FONT_NAME

    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    for path, sub_index in _FONT_CANDIDATES:
        if Path(path).is_file():
            try:
                pdfmetrics.registerFont(TTFont(_FONT_NAME, path, subfontIndex=sub_index))
                _FONT_REGISTERED = True
                logger.info(f"导出 PDF 内嵌中文字体: {path}")
                return _FONT_NAME
            except Exception as exc:  # 该字体注册失败，尝试下一个
                logger.warning(f"中文字体注册失败 {path}: {exc}")
    logger.warning("未找到可用中文字体，PDF 中文可能降级")
    return "Helvetica"


def _xml_escape(text: str) -> str:
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _build_pdf(payload: ExportRequest) -> bytes:
    from io import BytesIO

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    font_name = _register_cjk_font()

    title_style = ParagraphStyle(
        "wensu-title",
        fontName=font_name,
        fontSize=16,
        leading=22,
        textColor=colors.HexColor("#173F3E"),
        spaceAfter=10,
    )
    meta_style = ParagraphStyle(
        "wensu-meta",
        fontName=font_name,
        fontSize=9,
        leading=13,
        textColor=colors.HexColor("#7E8D89"),
        spaceAfter=8,
    )
    head_style = ParagraphStyle(
        "wensu-head",
        fontName=font_name,
        fontSize=11.5,
        leading=16,
        textColor=colors.HexColor("#215A59"),
        spaceBefore=10,
        spaceAfter=5,
    )
    body_style = ParagraphStyle(
        "wensu-body",
        fontName=font_name,
        fontSize=9.5,
        leading=15,
        wordWrap="CJK",
        textColor=colors.HexColor("#18211F"),
    )
    cite_style = ParagraphStyle(
        "wensu-cite",
        fontName=font_name,
        fontSize=9,
        leading=13.5,
        wordWrap="CJK",
        textColor=colors.HexColor("#4B5956"),
    )

    story: List[Any] = []
    title = payload.title or (
        "跨文档对比报告" if payload.kind == "compare" else "问答记录"
    )
    story.append(Paragraph(_xml_escape(title), title_style))
    story.append(
        Paragraph(
            f"导出时间：{datetime.now().isoformat(timespec='seconds')}　|　"
            f"类型：{'对比报告' if payload.kind == 'compare' else '问答记录'}",
            meta_style,
        )
    )

    if payload.question:
        story.append(Paragraph("问题 / 题面", head_style))
        story.append(Paragraph(_xml_escape(payload.question), body_style))
    if payload.answer:
        story.append(Paragraph("答案 / 结论", head_style))
        story.append(Paragraph(_xml_escape(payload.answer), body_style))

    citations = _to_dict_list(payload.citations)
    if citations:
        story.append(Paragraph("引用来源", head_style))
        rows: List[List[Any]] = []
        for i, c in enumerate(citations, 1):
            rows.append(
                [
                    Paragraph(str(i), cite_style),
                    Paragraph(_xml_escape(_citation_line(c)), cite_style),
                ]
            )
        table = Table(rows, colWidths=[0.9 * cm, 15.2 * cm])
        table.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "top"),
                    ("LINEBELOW", (0, 0), (-1, -1), 0.4, colors.HexColor("#E5E1D6")),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            )
        )
        story.append(table)

    if payload.comparison is not None:
        comp = payload.comparison
        if comp.conclusion:
            story.append(Paragraph("对比结论", head_style))
            story.append(Paragraph(_xml_escape(comp.conclusion), body_style))
        if comp.differences:
            story.append(Paragraph("差异点", head_style))
            for d in comp.differences:
                story.append(Paragraph(f"• {_xml_escape(d)}", body_style))
        if comp.docs:
            story.append(Paragraph("逐文档摘要", head_style))
            for doc in comp.docs:
                name = doc.get("doc_name") or doc.get("doc_id") or "未命名文档"
                story.append(Paragraph(_xml_escape(name), head_style))
                summary = doc.get("summary") or ""
                if summary:
                    story.append(Paragraph(_xml_escape(summary), body_style))
                for ev in doc.get("evidences") or []:
                    story.append(Paragraph(f"• {_xml_escape(_citation_line(ev))}", cite_style))

    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=1.8 * cm,
        rightMargin=1.8 * cm,
        topMargin=1.8 * cm,
        bottomMargin=1.8 * cm,
        title=title,
    )
    doc.build(story)
    buf.seek(0)
    return buf.getvalue()


# ============================================================
# 主入口
# ============================================================


def build_export(payload: ExportRequest) -> Tuple[bytes, str, str]:
    """按格式打包导出，返回 ``(bytes, filename, media_type)``。

    格式非法抛 ``ValueError``；文件名带时间戳。
    """
    fmt = (payload.format or "").lower()
    if fmt not in VALID_FORMATS:
        raise ValueError(f"不支持的导出格式: {fmt}")

    if fmt == "md":
        data = _build_md(payload)
        media_type = "text/markdown; charset=utf-8"
    elif fmt == "json":
        data = _build_json(payload)
        media_type = "application/json; charset=utf-8"
    else:
        data = _build_pdf(payload)
        media_type = "application/pdf"

    filename = f"{_safe_base(payload.title, payload.kind)}_{_stamp()}.{fmt}"
    return data, filename, media_type
