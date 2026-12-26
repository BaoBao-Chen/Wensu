"""统一导出服务：问答 / 对比 / 章节 / 文档 / 会话历史打包为 Markdown、JSON、PDF / ZIP

- Markdown / JSON 为纯文本落盘；
- PDF 使用 reportlab 排版，内嵌 Windows 自带中文字体（微软雅黑 msyh.ttc，
  回退宋体 simsun.ttc，再回退内置 CID 字体 STSong-Light），中文不出现方块乱码；
- 会话历史打包用标准库 ``zipfile`` 生成 ZIP（manifest.json / user.json /
  chat_session_index.json / chat_sessions/*），路径全部相对、无绝对路径；
- 返回 ``(bytes, filename, media_type)``，文件名带时间戳，由路由补
  ``Content-Disposition``。
"""
from __future__ import annotations

import io
import json
import re
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.config import get_settings
from app.db import session
from app.models.export import ExportInclude, ExportRequest
from app.utils.logger import logger

VALID_FORMATS = {"md", "json", "pdf"}
CONV_FORMATS = {"json", "markdown", "pdf"}

_UNSAFE_FILENAME_RE = re.compile(r'[\\/:*?"<>|\s]+')
# 路径穿越字符（id 落到 zip 路径段前再清一遍）
_UNSAFE_PATH_RE = re.compile(r'[^A-Za-z0-9_\-]')

# Windows 自带中文字体；优先微软雅黑，缺失时回退宋体
_FONT_CANDIDATES = [
    (r"C:\Windows\Fonts\msyh.ttc", 0),
    (r"C:\Windows\Fonts\simsun.ttc", 0),
]
_FONT_NAME = "WenSuCJK"
_FONT_REGISTERED = False


class ExportDataError(Exception):
    """导出缺少必要数据（无摘要 / 文档不存在）；路由层映射为 400 / 404"""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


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


# 检索过程（retrieval）已知字段 → 中文标签；未知字段按原 key 原样落盘
_RETRIEVAL_LABELS: Dict[str, str] = {
    "candidates": "召回候选数",
    "rerank_model": "重排模型",
    "rerank_degraded": "重排降级",
    "rerank_reason": "降级原因",
    "rerank_latency_ms": "重排耗时(ms)",
    "recall_latency_ms": "检索耗时(ms)",
    "intent_latency_ms": "意图识别耗时(ms)",
}

# 答案校验与无依据声明（verification）已知字段 → 中文标签
_VERIFICATION_LABELS: Dict[str, str] = {
    "passed": "校验通过",
    "citation_indices": "支撑引用序号",
    "invalid_indices": "无效引用序号",
    "stripped_citations": "剥离引用数",
    "support_score": "支撑度",
    "supported_claim_ratio": "陈述支撑率",
    "unsupported_claims": "无依据断言",
    "unsupported_sentences": "无依据语句",
    "refused_by": "拒答来源",
    "notes": "备注",
}


def _render_kv_items(
    data: Dict[str, Any], labels: Dict[str, str]
) -> List[Tuple[str, str]]:
    """把检索 / 校验元数据展平为 (中文标签, 文本) 条目；空值不落盘。"""
    items: List[Tuple[str, str]] = []
    for key, value in (data or {}).items():
        if value is None:
            continue
        if isinstance(value, (list, dict)):
            text = json.dumps(value, ensure_ascii=False)
        else:
            text = str(value)
        if text in ("", "[]", "{}"):
            continue
        items.append((labels.get(key, key), text))
    return items


def _safe_base(title: Optional[str], kind: str) -> str:
    base = _UNSAFE_FILENAME_RE.sub("_", (title or "").strip())[:60]
    if not base:
        if kind == "compare":
            base = "文溯对比报告"
        elif kind == "chapter":
            base = "文溯章节摘要"
        elif kind == "document":
            base = "文溯文档摘要"
        else:
            base = "文溯问答记录"
    return base


def _safe_path_id(conv_id: str) -> str:
    """会话 id 落到 zip 路径段：只留安全字符，杜绝路径穿越"""
    return _UNSAFE_PATH_RE.sub("_", (conv_id or "").strip()) or "conversation"


def _stamp() -> str:
    # 命名约定（测试与前端文案都依赖）：`<base>_YYYYMMDD_HHMMSS.<ext>`
    # 同秒重复导出由浏览器自动加 (1) 后缀，服务端不再追加随机串
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def _iso_now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _to_dict_list(citations: List[Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for c in citations:
        if hasattr(c, "model_dump"):
            out.append(c.model_dump())
        else:
            out.append(dict(c or {}))
    return out


# ============================================================
# Markdown（问答 / 对比 既有实现）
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
        if comp.matrix:
            lines += ["## 维度对齐表", ""]
            name_map = {
                d.get("doc_id"): d.get("doc_name") or d.get("doc_id")
                for d in comp.docs
            }
            for row in comp.matrix:
                dim = row.get("dimension") or "未命名维度"
                lines.append(f"### {dim}")
                for cell in row.get("cells") or []:
                    doc_name = name_map.get(cell.get("doc_id")) or cell.get("doc_id") or "未命名文档"
                    text = (cell.get("text") or "").strip() or "未提及"
                    lines.append(f"- {doc_name}：{text}")
                lines.append("")
        if comp.alignment is not None:
            alignment = comp.alignment or {}
            overall = alignment.get("overall")
            lines += ["## 维度对齐度", ""]
            if overall is None:
                lines.append("- 总体对齐度：—（信号不足）")
            else:
                lines.append(f"- 总体对齐度：{round(float(overall) * 100, 1)}%")
            comps = alignment.get("components") or {}
            label_map = {
                "method": "方法重合",
                "terminology": "术语一致",
                "metric": "指标可比",
                "conclusion": "结论互证",
            }
            for key, label in label_map.items():
                val = comps.get(key)
                val_bit = f"{round(float(val) * 100, 1)}%" if val is not None else "—"
                lines.append(f"- {label}：{val_bit}")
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
# JSON（问答 / 对比 既有实现）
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
    """注册内嵌中文字体，返回字体名；字体文件都缺失时回退 CID 字体。"""
    global _FONT_REGISTERED, _FONT_NAME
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

    # 回退：reportlab 内置 CID 中文字体（无需随包分发字体文件）
    try:
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont

        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
        _FONT_NAME = "STSong-Light"
        _FONT_REGISTERED = True
        logger.info("导出 PDF 回退内置 CID 中文字体 STSong-Light")
        return _FONT_NAME
    except Exception as exc:
        logger.warning(f"CID 中文字体回退失败: {exc}")
    logger.warning("未找到可用中文字体，PDF 中文可能降级")
    return "Helvetica"


def _require_pdf_backend() -> None:
    """PDF 依赖探测：reportlab 缺失时抛 501（路由层映射为明确提示，而非裸 500）。"""
    try:
        import reportlab  # noqa: F401
    except ImportError as exc:
        raise ExportDataError("PDF 导出依赖缺失：reportlab 未安装", status=501) from exc


def _xml_escape(text: str) -> str:
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _build_pdf(payload: ExportRequest) -> bytes:
    from io import BytesIO

    _require_pdf_backend()

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle

    font_name = _register_cjk_font()

    title_style = ParagraphStyle(
        "wensu-title", fontName=font_name, fontSize=16, leading=22,
        textColor=colors.HexColor("#173F3E"), spaceAfter=10,
    )
    meta_style = ParagraphStyle(
        "wensu-meta", fontName=font_name, fontSize=9, leading=13,
        textColor=colors.HexColor("#7E8D89"), spaceAfter=8,
    )
    head_style = ParagraphStyle(
        "wensu-head", fontName=font_name, fontSize=11.5, leading=16,
        textColor=colors.HexColor("#215A59"), spaceBefore=10, spaceAfter=5,
    )
    body_style = ParagraphStyle(
        "wensu-body", fontName=font_name, fontSize=9.5, leading=15,
        wordWrap="CJK", textColor=colors.HexColor("#18211F"),
    )
    cite_style = ParagraphStyle(
        "wensu-cite", fontName=font_name, fontSize=9, leading=13.5,
        wordWrap="CJK", textColor=colors.HexColor("#4B5956"),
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
        buf, pagesize=A4, leftMargin=1.8 * cm, rightMargin=1.8 * cm,
        topMargin=1.8 * cm, bottomMargin=1.8 * cm, title=title,
    )
    doc.build(story)
    buf.seek(0)
    return buf.getvalue()


# ============================================================
# 通用区块模型（章节 / 文档 / 会话 PDF、MD 共用）
# ============================================================


def _blocks_to_md(title: str, meta: List[Tuple[str, str]], blocks: List[Dict[str, Any]]) -> bytes:
    lines: List[str] = [f"# {title}", ""]
    for label, value in meta:
        if value:
            lines.append(f"- {label}: {value}")
    lines.append("")
    for b in blocks:
        btype = b.get("type")
        if btype == "head":
            lines += [f"## {b['text']}", ""]
        elif btype == "paragraph":
            lines += [b["text"], ""]
        elif btype == "bullets":
            for item in b.get("items", []):
                lines.append(f"- {item}")
            lines.append("")
        elif btype == "citations":
            lines += ["## 引用来源", ""]
            for i, c in enumerate(b.get("items", []), 1):
                lines.append(f"{i}. {_citation_line(c)}")
            lines.append("")
        elif btype == "retrieval":
            lines += ["## 检索过程", ""]
            for label, text in _render_kv_items(b.get("data") or {}, _RETRIEVAL_LABELS):
                lines.append(f"- {label}: {text}")
            lines.append("")
        elif btype == "verification":
            lines += ["## 答案校验与无依据声明", ""]
            for label, text in _render_kv_items(b.get("data") or {}, _VERIFICATION_LABELS):
                lines.append(f"- {label}: {text}")
            lines.append("")
    return "\n".join(lines).encode("utf-8")


def _blocks_to_pdf(title: str, meta: List[Tuple[str, str]], blocks: List[Dict[str, Any]]) -> bytes:
    from io import BytesIO

    _require_pdf_backend()

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle

    font_name = _register_cjk_font()
    title_style = ParagraphStyle(
        "wensu-title", fontName=font_name, fontSize=16, leading=22,
        textColor=colors.HexColor("#173F3E"), spaceAfter=10,
    )
    meta_style = ParagraphStyle(
        "wensu-meta", fontName=font_name, fontSize=9, leading=13,
        textColor=colors.HexColor("#7E8D89"), spaceAfter=8,
    )
    head_style = ParagraphStyle(
        "wensu-head", fontName=font_name, fontSize=11.5, leading=16,
        textColor=colors.HexColor("#215A59"), spaceBefore=10, spaceAfter=5,
    )
    body_style = ParagraphStyle(
        "wensu-body", fontName=font_name, fontSize=9.5, leading=15,
        wordWrap="CJK", textColor=colors.HexColor("#18211F"),
    )
    cite_style = ParagraphStyle(
        "wensu-cite", fontName=font_name, fontSize=9, leading=13.5,
        wordWrap="CJK", textColor=colors.HexColor("#4B5956"),
    )

    story: List[Any] = [Paragraph(_xml_escape(title), title_style)]
    if meta:
        story.append(Paragraph(
            "　".join(f"{label}: {value}" for label, value in meta if value), meta_style
        ))

    for b in blocks:
        btype = b.get("type")
        if btype == "head":
            story.append(Paragraph(_xml_escape(b["text"]), head_style))
        elif btype == "paragraph":
            story.append(Paragraph(_xml_escape(b["text"]), body_style))
        elif btype == "bullets":
            for item in b.get("items", []):
                story.append(Paragraph(f"• {_xml_escape(item)}", body_style))
        elif btype == "citations":
            rows: List[List[Any]] = []
            for i, c in enumerate(b.get("items", []), 1):
                rows.append([
                    Paragraph(str(i), cite_style),
                    Paragraph(_xml_escape(_citation_line(c)), cite_style),
                ])
            if rows:
                table = Table(rows, colWidths=[0.9 * cm, 15.2 * cm])
                table.setStyle(TableStyle([
                    ("VALIGN", (0, 0), (-1, -1), "top"),
                    ("LINEBELOW", (0, 0), (-1, -1), 0.4, colors.HexColor("#E5E1D6")),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]))
                story.append(table)
        elif btype in ("retrieval", "verification"):
            label_map = _RETRIEVAL_LABELS if btype == "retrieval" else _VERIFICATION_LABELS
            head = "检索过程" if btype == "retrieval" else "答案校验与无依据声明"
            story.append(Paragraph(_xml_escape(head), head_style))
            for label, text in _render_kv_items(b.get("data") or {}, label_map):
                story.append(Paragraph(
                    f"• {_xml_escape(label)}: {_xml_escape(text)}", cite_style
                ))

    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4, leftMargin=1.8 * cm, rightMargin=1.8 * cm,
        topMargin=1.8 * cm, bottomMargin=1.8 * cm, title=title,
    )
    doc.build(story)
    buf.seek(0)
    return buf.getvalue()


# ============================================================
# 章节 / 文档摘要：读 SQLite 缓存
# ============================================================


def _load_doc_row(doc_id: str) -> Dict[str, Any]:
    with session() as conn:
        row = conn.execute(
            "SELECT doc_id, doc_name, filename, collection, words, chapters "
            "FROM documents WHERE doc_id = ?",
            (doc_id,),
        ).fetchone()
    if row is None:
        raise ExportDataError("文档不存在或已被删除", status=404)
    return dict(row)


def _load_summary(doc_id: str, section_id: str, summary_type: str) -> Optional[Dict[str, Any]]:
    with session() as conn:
        row = conn.execute(
            "SELECT * FROM chapter_summaries "
            "WHERE doc_id = ? AND section_id = ? AND summary_type = ? "
            "ORDER BY updated_at DESC LIMIT 1",
            (doc_id, section_id, summary_type),
        ).fetchone()
    return dict(row) if row else None


def _load_chapter_summary_map(doc_id: str) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    with session() as conn:
        rows = conn.execute(
            "SELECT * FROM chapter_summaries WHERE doc_id = ? AND summary_type = ? "
            "ORDER BY updated_at DESC",
            (doc_id, "chapter"),
        ).fetchall()
    for row in rows:
        d = dict(row)
        if d.get("section_id"):
            out.setdefault(d["section_id"], d)
    return out


def _summary_citations(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    try:
        return json.loads(row.get("citations_json") or "[]")
    except json.JSONDecodeError:
        return []


def _summary_key_points(row: Dict[str, Any]) -> List[str]:
    try:
        kps = json.loads(row.get("key_points_json") or "[]")
    except json.JSONDecodeError:
        return []
    return [kp.get("content", "") for kp in kps if kp.get("content")]


def _citations_page_label(citations: List[Dict[str, Any]]) -> str:
    pages = [
        p for c in citations for p in (c.get("page_start"), c.get("page_end"))
        if p is not None
    ]
    if not pages:
        return "页码不详"
    return f"第 {min(pages)}–{max(pages)} 页" if min(pages) != max(pages) else f"第 {min(pages)} 页"


def _chapter_blocks(doc: Dict[str, Any], row: Dict[str, Any]) -> Tuple[str, List[Tuple[str, str]], List[Dict[str, Any]]]:
    citations = _summary_citations(row)
    title = row.get("title") or "未命名章节"
    doc_name = doc.get("doc_name") or doc.get("filename") or doc.get("doc_id")
    meta = [
        ("文档", doc_name),
        ("章节", title),
        ("页码", _citations_page_label(citations)),
        ("导出时间", _iso_now()),
    ]
    blocks: List[Dict[str, Any]] = [
        {"type": "paragraph", "text": row.get("summary") or "（暂无摘要正文）"},
    ]
    points = _summary_key_points(row)
    if points:
        blocks.append({"type": "head", "text": "章节要点"})
        blocks.append({"type": "bullets", "items": points})
    if citations:
        blocks.append({"type": "citations", "items": citations})
    return f"{doc_name}-{title}", meta, blocks


def build_chapter_export(payload: ExportRequest) -> Tuple[bytes, str, str]:
    """kind=chapter：单章摘要 → md / json / pdf。无缓存摘要抛 400。"""
    if not payload.doc_id or not payload.section_id:
        raise ExportDataError("导出章节需要提供 doc_id 与 section_id", status=400)
    doc = _load_doc_row(payload.doc_id)
    row = _load_summary(payload.doc_id, payload.section_id, "chapter")
    if row is None:
        raise ExportDataError("该章节尚未生成摘要，请先在右栏生成", status=400)

    doc_name = doc.get("doc_name") or doc.get("filename") or doc.get("doc_id")
    file_title, meta, blocks = _chapter_blocks(doc, row)
    fmt = (payload.format or "md").lower()
    if fmt not in VALID_FORMATS:
        raise ValueError(f"不支持的导出格式: {fmt}")

    if fmt == "md":
        data = _blocks_to_md(file_title, meta, blocks)
        media = "text/markdown; charset=utf-8"
    elif fmt == "json":
        citations = _summary_citations(row)
        data = json.dumps({
            "kind": "chapter",
            "doc_id": doc["doc_id"],
            "doc_name": doc_name,
            "section_id": payload.section_id,
            "title": row.get("title"),
            "summary": row.get("summary"),
            "key_points": _summary_key_points(row),
            "citations": citations,
            "generated_at": _iso_now(),
        }, ensure_ascii=False, indent=2).encode("utf-8")
        media = "application/json; charset=utf-8"
    else:
        data = _blocks_to_pdf(file_title, meta, blocks)
        media = "application/pdf"

    filename = f"{_safe_base(file_title, 'chapter')}_{_stamp()}.{fmt}"
    return data, filename, media


def _flatten_chapters(tree: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []

    def walk(nodes: List[Dict[str, Any]]) -> None:
        for n in nodes:
            out.append({
                "section_id": n.get("section_id") or n.get("id"),
                "title": n.get("title") or "未命名章节",
                "page_start": n.get("page_start"),
                "page_end": n.get("page_end"),
                "char_count": n.get("char_count") or 0,
                "children": n.get("children") or [],
            })
            walk(n.get("children") or [])

    walk(tree)
    return out


def build_document_export(
    payload: ExportRequest,
    chapters: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[bytes, str, str]:
    """kind=document：全文摘要 + 章节清单（标题 / 页码 / 字数 / 是否有摘要）。

    全文摘要缓存可缺省；章节清单来自章节树（路由层从 section_index 取入）。
    文档不存在抛 404。
    """
    if not payload.doc_id:
        raise ExportDataError("导出文档需要提供 doc_id", status=400)
    doc = _load_doc_row(payload.doc_id)
    doc_name = doc.get("doc_name") or doc.get("filename") or doc.get("doc_id")
    doc_summary = _load_summary(payload.doc_id, "", "document")
    chapter_map = _load_chapter_summary_map(payload.doc_id)
    flat = _flatten_chapters(chapters or [])

    fmt = (payload.format or "md").lower()
    if fmt not in VALID_FORMATS:
        raise ValueError(f"不支持的导出格式: {fmt}")

    summary_text = (doc_summary or {}).get("summary") or "（该文档尚未生成全文摘要）"
    summary_points = _summary_key_points(doc_summary) if doc_summary else []
    meta = [
        ("文档", doc_name),
        ("章节数", str(len(flat))),
        ("导出时间", _iso_now()),
    ]

    if fmt == "json":
        items = [{
            "section_id": c["section_id"],
            "title": c["title"],
            "page_start": c["page_start"],
            "page_end": c["page_end"],
            "char_count": c["char_count"],
            "has_summary": c["section_id"] in chapter_map,
        } for c in flat]
        data = json.dumps({
            "kind": "document",
            "doc_id": doc["doc_id"],
            "doc_name": doc_name,
            "summary": summary_text,
            "key_points": summary_points,
            "chapters": items,
            "generated_at": _iso_now(),
        }, ensure_ascii=False, indent=2).encode("utf-8")
        media = "application/json; charset=utf-8"
    else:
        blocks: List[Dict[str, Any]] = [
            {"type": "head", "text": "全文摘要"},
            {"type": "paragraph", "text": summary_text},
        ]
        if summary_points:
            blocks.append({"type": "bullets", "items": summary_points})
        blocks.append({"type": "head", "text": f"章节清单（{len(flat)} 章）"})
        for c in flat:
            page = _page_label({"page_start": c["page_start"], "page_end": c["page_end"]})
            has = "有摘要" if c["section_id"] in chapter_map else "无摘要"
            words = c["char_count"] or 0
            blocks.append({
                "type": "bullets",
                "items": [f"{c['title']}｜{page}｜约 {words} 字｜{has}"],
            })
        if fmt == "md":
            data = _blocks_to_md(doc_name, meta, blocks)
            media = "text/markdown; charset=utf-8"
        else:
            data = _blocks_to_pdf(doc_name, meta, blocks)
            media = "application/pdf"

    filename = f"{_safe_base(doc_name, 'document')}_{_stamp()}.{fmt}"
    return data, filename, media


# ============================================================
# 会话历史打包（E-06）
# ============================================================


def _parse_json(raw: Optional[str]) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def _serialize_message(msg: Dict[str, Any], include: Any) -> Dict[str, Any]:
    """单条消息按 include 裁剪；segments 映射 REQUEST / THINK / RESPONSE /
    VERIFICATION / CITATION 片段，关闭对应开关即不出现在产物中。"""
    role = msg.get("role")
    content = msg.get("content") or ""
    out: Dict[str, Any] = {
        "turn_index": msg.get("turn_index"),
        "role": role,
        "content": content,
    }
    segments: List[Dict[str, Any]] = []

    meta_raw = _parse_json(msg.get("retrieval_meta_json")) or {}
    retrieval = meta_raw.get("retrieval")
    verification = meta_raw.get("verification")
    citations = _parse_json(msg.get("citations_json")) or []

    if role == "user":
        segments.append({"type": "REQUEST", "content": content})
    else:
        segments.append({"type": "RESPONSE", "content": content})
        if include.retrieval and retrieval:
            out["retrieval"] = retrieval
            segments.append({"type": "THINK", "retrieval": retrieval})
        if include.verification and verification:
            out["verification"] = verification
            segments.append({"type": "VERIFICATION", "verification": verification})
        if include.citations and citations:
            out["citations"] = citations
            segments.append({"type": "CITATION", "citations": citations})
        if include.metadata:
            # 只输出后端真实具备的字段；无 token usage 持久化列时不编造用量。
            # 若检索元数据里带真实 usage（provider 回传并落库），一并透传。
            meta: Dict[str, Any] = {}
            if msg.get("model") is not None:
                meta["model"] = msg.get("model")
            if msg.get("latency_ms") is not None:
                meta["latency_ms"] = msg.get("latency_ms")
            if msg.get("first_token_ms") is not None:
                meta["first_token_ms"] = msg.get("first_token_ms")
            usage = (meta_raw or {}).get("usage")
            if isinstance(usage, dict):
                clean_usage = {k: v for k, v in usage.items() if v is not None}
                if clean_usage:
                    meta["usage"] = clean_usage
            if meta:
                out["metadata"] = meta
    out["segments"] = segments
    return out


def _load_conversations(
    scope: str, ids: List[str], query: Optional[str]
) -> List[Dict[str, Any]]:
    # 空 id 清单直接返回，避免拼出 IN () 这类非法 SQL
    if scope in ("selected", "current") and not ids:
        return []
    where: List[str] = []
    params: List[Any] = []
    if scope == "selected":
        where.append(f"c.id IN ({','.join('?' for _ in ids)})")
        params.extend(ids)
    elif scope == "current":
        where.append("c.id = ?")
        params.append(ids[0])
    if query:
        where.append("(c.title LIKE ? OR EXISTS (SELECT 1 FROM messages m "
                     "WHERE m.conversation_id = c.id AND m.content LIKE ?))")
        params.extend([f"%{query}%", f"%{query}%"])
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""
    with session() as conn:
        rows = conn.execute(
            f"SELECT c.*, "
            f"(SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS message_count, "
            f"(SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id "
            f" AND m.citations_json IS NOT NULL AND m.citations_json != '[]') AS citation_count "
            f"FROM conversations c {where_sql} "
            f"ORDER BY c.pinned DESC, c.updated_at DESC",
            params,
        ).fetchall()
    return [dict(r) for r in rows]


def _load_messages(conv_id: str, include: Any) -> List[Dict[str, Any]]:
    with session() as conn:
        rows = conn.execute(
            "SELECT * FROM messages WHERE conversation_id = ? ORDER BY turn_index ASC",
            (conv_id,),
        ).fetchall()
    return [_serialize_message(dict(r), include) for r in rows]


def _session_payload(conv: Dict[str, Any], include: Any) -> Dict[str, Any]:
    messages = _load_messages(conv["id"], include)
    return {
        "conversation_id": conv["id"],
        "title": conv.get("title") or "新对话",
        "collection": conv.get("collection") or "",
        "created_at": conv.get("created_at"),
        "updated_at": conv.get("updated_at"),
        "message_count": conv.get("message_count") or 0,
        "citation_count": conv.get("citation_count") or 0,
        "messages": messages,
    }


def _session_md(session: Dict[str, Any], include: Any) -> str:
    lines: List[str] = [f"# {session['title']}", ""]
    lines += [
        f"- 会话: {session['conversation_id']}",
        f"- 知识库: {session['collection']}",
        f"- 更新时间: {session['updated_at']}",
        "",
    ]
    for msg in session["messages"]:
        if msg["role"] == "user":
            lines += ["## 【问】", msg["content"], ""]
        else:
            lines += ["## 【答】", msg["content"], ""]
            if include.retrieval and msg.get("retrieval"):
                lines.append("**检索过程:**")
                for label, text in _render_kv_items(msg["retrieval"], _RETRIEVAL_LABELS):
                    lines.append(f"- {label}: {text}")
                lines.append("")
            if include.verification and msg.get("verification"):
                lines.append("**答案校验与无依据声明:**")
                for label, text in _render_kv_items(msg["verification"], _VERIFICATION_LABELS):
                    lines.append(f"- {label}: {text}")
                lines.append("")
            if include.metadata and msg.get("metadata"):
                meta = msg["metadata"]
                bits = [f"{k}: {v}" for k, v in meta.items() if v is not None]
                if bits:
                    lines.append(f"- 运行信息：{', '.join(bits)}")
            if include.citations and msg.get("citations"):
                lines.append("**引用来源:**")
                for i, c in enumerate(msg["citations"], 1):
                    lines.append(f"{i}. {_citation_line(c)}")
                lines.append("")
    return "\n".join(lines)


def _session_pdf(session: Dict[str, Any], include: Any) -> bytes:
    meta = [
        ("会话", session["conversation_id"]),
        ("知识库", session["collection"]),
        ("更新时间", session["updated_at"]),
    ]
    blocks: List[Dict[str, Any]] = []
    for msg in session["messages"]:
        if msg["role"] == "user":
            blocks += [
                {"type": "head", "text": "【问】"},
                {"type": "paragraph", "text": msg["content"]},
            ]
        else:
            blocks += [
                {"type": "head", "text": "【答】"},
                {"type": "paragraph", "text": msg["content"]},
            ]
            if include.retrieval and msg.get("retrieval"):
                blocks.append({"type": "retrieval", "data": msg["retrieval"]})
            if include.verification and msg.get("verification"):
                blocks.append({"type": "verification", "data": msg["verification"]})
            if include.citations and msg.get("citations"):
                blocks.append({"type": "citations", "items": msg["citations"]})
    return _blocks_to_pdf(session["title"], meta, blocks)


def _zip_pack(
    entries: List[Tuple[str, bytes]],
    archive_name: str,
) -> Tuple[bytes, str, str]:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for arcname, data in entries:
            # 杜绝绝对路径 / 盘符 / 上级目录进入 zip
            arcname = arcname.replace("\\", "/").lstrip("/")
            parts = [p for p in arcname.split("/") if p not in ("", ".")]
            parts = [p for p in parts if p not in ("..",)]
            zf.writestr("/".join(parts), data)
    buf.seek(0)
    return buf.getvalue(), archive_name, "application/zip"


def _build_pack_entries(
    sessions: List[Dict[str, Any]],
    fmt: str,
    include: Any,
    scope: str,
) -> List[Tuple[str, bytes]]:
    """组装将打进 ZIP 的全部条目（manifest / user / index / 会话文件）。

    导出与预览估算共用同一拼装逻辑，保证预览字节口径与真实落盘一致。
    """
    total_messages = sum(s["message_count"] for s in sessions)
    index = [
        {
            "conversation_id": s["conversation_id"],
            "title": s["title"],
            "message_count": s["message_count"],
            "citation_count": s["citation_count"],
            "file": f"chat_sessions/{_safe_path_id(s['conversation_id'])}.{_conv_file_ext(fmt)}",
        }
        for s in sessions
    ]
    manifest = {
        "export_format_version": 3,
        "format_id": "wensu-conversation-archive/v1",
        "format_name": "文溯自定义会话归档",
        "format_description": (
            "文溯自定义归档结构：manifest.json + user.json + chat_session_index.json + "
            "chat_sessions/<id>.json|.md|.pdf；消息段为 REQUEST/THINK/RESPONSE/"
            "VERIFICATION/CITATION。该结构为文溯私有归档格式，不宣称与任何厂商"
            "聊天记录原生导出格式兼容，亦不能被其直接导入。"
        ),
        "compatibility": "custom",
        "kind": "conversations",
        "exported_at": _iso_now(),
        "scope": scope,
        "format": fmt,
        "include": include.model_dump(),
        "conversation_count": len(sessions),
        "total_messages": total_messages,
        "sessions": index,
    }
    user_json = {"user_id": "local", "exported_at": _iso_now()}
    entries: List[Tuple[str, bytes]] = [
        ("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")),
        ("user.json", json.dumps(user_json, ensure_ascii=False, indent=2).encode("utf-8")),
        ("chat_session_index.json", json.dumps(index, ensure_ascii=False, indent=2).encode("utf-8")),
    ]
    for s in sessions:
        safe = _safe_path_id(s["conversation_id"])
        if fmt == "json":
            entries.append((
                f"chat_sessions/{safe}.json",
                json.dumps(s, ensure_ascii=False, indent=2).encode("utf-8"),
            ))
        elif fmt == "markdown":
            entries.append((
                f"chat_sessions/{safe}.md",
                _session_md(s, include).encode("utf-8"),
            ))
        else:
            entries.append((
                f"chat_sessions/{safe}.pdf",
                _session_pdf(s, include),
            ))
    return entries


def build_conversation_export(
    req: Any,
) -> Tuple[bytes, str, str]:
    """会话历史打包导出。

    - json：始终打成 ZIP（manifest / user / index / chat_sessions/*.json）；
    - markdown：单会话直接回 .md，多会话打成 ZIP；
    - pdf：单会话直接回 .pdf，多会话打成 ZIP。
    """
    include = req.include
    fmt = req.format
    if fmt not in CONV_FORMATS:
        raise ValueError(f"不支持的导出格式: {fmt}")

    flt = req.filter
    query = flt.query if flt else None
    conversations = _load_conversations(req.scope, req.conversation_ids, query)
    if not conversations:
        raise ExportDataError("当前范围下没有可导出的会话记录", status=400)

    sessions = [_session_payload(c, include) for c in conversations]
    stamp = _stamp()

    single = len(sessions) == 1
    if fmt == "json" or not single:
        entries = _build_pack_entries(sessions, fmt, include, req.scope)
        archive = f"wensu_export_{stamp}.zip"
        return _zip_pack(entries, archive)

    # 单会话直接回原格式
    s = sessions[0]
    if fmt == "markdown":
        data = _session_md(s, include).encode("utf-8")
        return data, f"{_safe_base(s['title'], 'qa')}_{stamp}.md", "text/markdown; charset=utf-8"
    data = _session_pdf(s, include)
    return data, f"{_safe_base(s['title'], 'qa')}_{stamp}.pdf", "application/pdf"


def _conv_file_ext(fmt: str) -> str:
    return {"json": "json", "markdown": "md", "pdf": "pdf"}[fmt]


def _zip_archive_bytes(entries: List[Tuple[str, bytes]]) -> int:
    """把条目按真实 DEFLATE 打成内存 ZIP，返回压缩后字节数（预览口径实测用）。"""
    data, _, _ = _zip_pack(entries, "preview.zip")
    return len(data)


def preview_conversations(
    scope: str, current_id: Optional[str], ids: List[str]
) -> Dict[str, Any]:
    """弹窗预览：真实会话清单（消息数 / 引用数）+ 与真实打包同口径的体积估算。

    预览不下发格式参数，默认按 JSON 归档口径（与真实 JSON 导出同一条拼装逻辑）：
    统计将打包进 ZIP 的全部条目（manifest / user / index / 会话文件）未压缩字节，
    并真实走一次 DEFLATE 压缩得到 ZIP 压缩后字节。
    """
    conversations = _load_conversations(
        scope, ids if scope == "selected" else ([current_id] if scope == "current" else []), None
    )
    items = [
        {
            "conversation_id": c["id"],
            "title": c.get("title") or "新对话",
            "message_count": c.get("message_count") or 0,
            "citation_count": c.get("citation_count") or 0,
            "updated_at": c.get("updated_at"),
        }
        for c in conversations
    ]
    include = ExportInclude()
    sessions = [_session_payload(c, include) for c in conversations]
    # 与真实导出共用同一套条目拼装；默认 JSON 归档口径
    entries = _build_pack_entries(sessions, "json", include, scope)
    uncompressed_bytes = sum(len(data) for _, data in entries)
    zip_bytes = _zip_archive_bytes(entries)
    return {
        "items": items,
        "total": len(items),
        "estimated_kb": round(zip_bytes / 1024, 1),
        "estimated_uncompressed_kb": round(uncompressed_bytes / 1024, 1),
        "estimate_basis": "按实际将打包进 ZIP 的全部条目（manifest/user/index/会话文件）序列化统计未压缩字节，并按真实 DEFLATE 压缩生成估算 ZIP",
    }


# ============================================================
# 主入口（qa / compare 既有行为不变；chapter / document 走新分支）
# ============================================================


def build_export(payload: ExportRequest) -> Tuple[bytes, str, str]:
    """按格式打包导出，返回 ``(bytes, filename, media_type)``。

    格式非法抛 ``ValueError``；章节 / 文档缺数据抛 :class:`ExportDataError`。
    """
    if payload.kind in ("chapter", "document"):
        if payload.kind == "chapter":
            return build_chapter_export(payload)
        return build_document_export(payload)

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
