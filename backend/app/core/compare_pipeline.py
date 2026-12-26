"""三阶段跨文档对比生成策略（P7）。

旧策略把多篇文档的证据混在一个 prompt 里，让模型自行挑选与并列，实测容易
"只答到一篇"（双评 21 题共识正确率 0.1905）。本模块把生成链路拆成三个互不
干扰的阶段：

1. **逐篇要点抽取**：每篇文档独立一次 LLM 调用，只看本篇证据，输出结构化要点
   （维度 / 事实 / 数值 / 引用序号 / 章节页码）；任一篇失败不影响其他篇。
2. **对齐合并**：把各篇要点按维度对齐——相同维度并列对照、仅一篇有的维度单列、
   两篇说法不一致的维度显式标注 ``conflict=true``，禁止含糊合并成一句。
3. **汇总成稿**：基于对齐结果生成各篇摘要、总体结论与差异点，保留 ``[来源 N]``
   引用口径。

降级口径：任一步抛错 / JSON 解析耗尽，由上层（``compare_service``）回退到旧的
单 prompt 策略；本模块不直接触网配置、不读环境变量，模型对象由上层注入。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from app.utils.logger import logger

# ---- 模块级常量（不进 app/config.py；新配置只写在这里做常量）----

# 各阶段结构化输出解析失败后的重试次数（含首次调用）
STAGE1_MAX_RETRIES = 1
STAGE2_MAX_RETRIES = 1
STAGE3_MAX_RETRIES = 1

# 三阶段每次生成的输出 token 上限：deepseek-flash 带推理，上限过小会把 token
# 全吃进 reasoning、正文为空，因此各阶段显式给足（≥2048）。
STAGE_MAX_TOKENS = 2048

# 单篇要点抽取最多保留的要点条数（控制上下文与输出长度）
MAX_POINTS_PER_DOC = 6

_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)


# ============================================================
# 数据结构
# ============================================================


@dataclass
class ExtractedPoint:
    """单篇文档抽取出的一条要点"""

    dimension: str
    fact: str
    citations: List[int] = field(default_factory=list)
    note: str = ""


@dataclass
class DocExtraction:
    """单篇文档的阶段 1 抽取结果"""

    doc_id: str
    points: List[ExtractedPoint] = field(default_factory=list)
    summary: str = ""
    # 抽取失败 / 无证据时置 True，供上层走降级文案
    degraded: bool = False
    note: str = ""


@dataclass
class AlignedRow:
    """阶段 2 对齐后的一个维度行：各篇事实并列，冲突显式标注"""

    dimension: str
    per_doc: Dict[str, str] = field(default_factory=dict)
    citations: Dict[str, List[int]] = field(default_factory=dict)
    conflict: bool = False
    note: str = ""


@dataclass
class AlignedResult:
    """阶段 2 对齐合并结果"""

    rows: List[AlignedRow] = field(default_factory=list)
    conclusion: str = ""
    differences: List[str] = field(default_factory=list)
    conflicts: List[Dict[str, Any]] = field(default_factory=list)


# ============================================================
# JSON 解析（与 compare_service 同一套口径，独立一份避免循环导入）
# ============================================================


def _parse_json_object(raw: str) -> Dict[str, Any]:
    if not raw or not str(raw).strip():
        raise ValueError("模型返回为空")
    text = str(raw).strip()
    fence = _FENCE_RE.match(text)
    if fence:
        text = fence.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("返回内容中未找到 JSON 对象")
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON 解析失败: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("顶层 JSON 不是对象")
    return data


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _scrub(text: str) -> str:
    """清掉展示文案里的裸十六进制哈希与残留标点（沿用旧口径）"""
    if not text:
        return text
    out = re.sub(r"[0-9a-f]{8,}", "", str(text))
    out = re.sub(r"[（(]\s*[、，,;；\s]*\s*[)）]", "", out)
    out = re.sub(r"[，、；]\s*(?=[）)])", "", out)
    out = re.sub(r"\s{2,}", " ", out)
    return out.strip()


# ============================================================
# LLM 调用（带结构化重试）
# ============================================================


def _inspect_response(raw: Any) -> Dict[str, Any]:
    """从 AIMessage 抽取正文、finish_reason、reasoning_tokens 与正文长度。"""
    content = str(getattr(raw, "content", raw) or "")
    resp_meta = getattr(raw, "response_metadata", None) or {}
    usage_meta = getattr(raw, "usage_metadata", None) or {}
    finish = resp_meta.get("finish_reason") or resp_meta.get("finish_reason") or ""
    reasoning = int(
        usage_meta.get("reasoning_tokens") or resp_meta.get("reasoning_tokens") or 0
    )
    return {
        "content": content,
        "finish_reason": finish,
        "reasoning_tokens": reasoning,
        "body_len": len(content.strip()),
    }


def _is_invalid_generation(ins: Dict[str, Any]) -> bool:
    """正文为空，或被 max_tokens 截断（finish_reason=length），视为无效生成。"""
    return ins["body_len"] == 0 or ins["finish_reason"] == "length"


def _invoke_json(
    llm: Any,
    messages: List[Any],
    max_retries: int,
    stage: str,
    meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """调 LLM 并解析 JSON；空正文 / 截断标记 invalid 并重试；耗尽抛 ValueError。"""
    from langchain_core.messages import AIMessage, HumanMessage  # noqa: WPS433

    parsed: Optional[Dict[str, Any]] = None
    raw_text = ""
    history = list(messages)
    attempts: List[Dict[str, Any]] = []
    invalid = False

    for attempt in range(max_retries + 1):
        try:
            raw = llm.invoke(history, max_tokens=STAGE_MAX_TOKENS)
        except TypeError:
            # 个别模型实现不接受逐次 max_tokens 覆盖，退回默认调用
            raw = llm.invoke(history)
        ins = _inspect_response(raw)
        raw_text = ins["content"]
        attempts.append({
            "finish_reason": ins["finish_reason"],
            "reasoning_tokens": ins["reasoning_tokens"],
            "body_len": ins["body_len"],
            "invalid_generation": _is_invalid_generation(ins),
        })

        if _is_invalid_generation(ins):
            invalid = True
            logger.warning(
                f"[对比策略] {stage} 第 {attempt + 1} 次生成无效"
                f"（finish={ins['finish_reason']}, reasoning={ins['reasoning_tokens']}, "
                f"body_len={ins['body_len']}），重试一次"
            )
            history.append(AIMessage(content=raw_text))
            history.append(
                HumanMessage("上次没有返回正文。请直接输出合法 JSON 对象，"
                             "不要只输出思考过程。")
            )
            continue

        try:
            parsed = _parse_json_object(raw_text)
            break
        except ValueError as exc:
            logger.warning(f"[对比策略] {stage} JSON 解析失败（第 {attempt + 1} 次）: {exc}")
            history.append(AIMessage(content=raw_text))
            history.append(
                HumanMessage(
                    f"上次输出解析失败：{exc}。请严格只输出合法 JSON 对象，"
                    "不要解释文字，也不要用 markdown 代码块包裹。"
                )
            )

    if parsed is None:
        raise ValueError(f"{stage} 结构化结果解析失败，已达最大重试次数：{raw_text[:200]}")

    if meta is not None:
        meta["attempts"] = attempts
        meta["invalid_generation"] = invalid
        meta["retried"] = len(attempts) > 1
        meta["finish_reason"] = attempts[-1]["finish_reason"]
        meta["reasoning_tokens"] = attempts[-1]["reasoning_tokens"]
        meta["body_len"] = attempts[-1]["body_len"]
    return parsed


# ============================================================
# 阶段 1：逐篇要点抽取
# ============================================================


def _evidence_block(cands: List[Any]) -> str:
    """把单篇候选片段拼成带「[来源 N]」锚点的证据块"""
    parts: List[str] = []
    for c in cands:
        anchor = "｜".join(
            bit
            for bit in [
                f"章节: {c.section_title}" if c.section_title else "",
                f"页码: {c.metadata.get('page_start')}"
                if c.metadata.get("page_start")
                else "",
            ]
            if bit
        )
        parts.append(f"[来源 {c.ref}] {anchor}\n{c.text}".strip())
    return "\n\n".join(parts)


def _doc_label(doc_id: str, doc_names: Optional[Dict[str, str]]) -> str:
    """文档展示名：优先用篇名，缺省回退 doc_id。"""
    name = (doc_names or {}).get(doc_id)
    return name or doc_id


def extract_doc_points(
    llm: Any,
    doc_id: str,
    cands: List[Any],
    question: Optional[str],
    doc_name: str = "",
    meta: Optional[Dict[str, Any]] = None,
) -> DocExtraction:
    """对单篇文档独立抽取要点；失败返回 degraded 结果，不抛错给上层编排。"""
    if not cands:
        return DocExtraction(doc_id=doc_id, degraded=True, note="no_evidence")

    context = _evidence_block(cands)
    name_line = f"【本篇文档】{doc_name or doc_id}\n" if doc_name else ""
    prompt = (
        "你是严谨的单文档要点抽取助手，只能依据下面给出的本篇文档证据作答，"
        "严禁使用证据之外的常识补全。\n\n"
        f"{name_line}"
        f"【补充问题】{question or '（无）'}\n\n"
        f"【本篇证据资料】\n{context}\n\n"
        "请从证据中抽取与补充问题相关的要点，严格只输出下面 JSON 对象，"
        "不要解释文字、不要 markdown 代码块：\n"
        "{\n"
        '  "summary": "本篇文档在本题下的结论摘要（一句话，含必要的 [来源 N]）",\n'
        '  "points": [\n'
        '    {"dimension": "要点所属维度，如 研究方法/研究对象/样本/结论/理论框架等",\n'
        '     "fact": "该维度下的事实陈述（含数值时保留数值，必要处写 [来源 N]）",\n'
        '     "citations": [来源编号整数]}\n'
        "  ]\n"
        "}\n"
        "要求：citations 只能取本篇证据中出现过的来源编号；要点不超过 "
        f"{MAX_POINTS_PER_DOC} 条；证据未提及的维度不要编造。"
    )
    from langchain_core.messages import HumanMessage, SystemMessage  # noqa: WPS433

    messages = [
        SystemMessage("你是严谨的单文档要点抽取助手，只依据给定证据作答。"),
        HumanMessage(prompt),
    ]

    try:
        parsed = _invoke_json(
            llm, messages, STAGE1_MAX_RETRIES, "阶段1-逐篇抽取", meta=meta,
        )
    except Exception as exc:  # noqa: BLE001 - 单篇失败降级，不拖垮整轮
        logger.warning(f"[对比策略] 文档 {doc_id} 要点抽取失败，降级为证据摘要: {exc}")
        if meta is not None:
            meta["extract_error"] = type(exc).__name__
        return DocExtraction(
            doc_id=doc_id,
            summary=cands[0].text[:120],
            degraded=True,
            note=f"extract_failed: {type(exc).__name__}",
        )

    valid_refs = {c.ref for c in cands}
    points: List[ExtractedPoint] = []
    for item in _as_list(parsed.get("points")):
        if not isinstance(item, dict):
            continue
        fact = _scrub(str(item.get("fact") or "").strip())
        if not fact:
            continue
        refs = []
        for ref in _as_list(item.get("citations")):
            try:
                ref_no = int(ref)
            except (TypeError, ValueError):
                continue
            if ref_no in valid_refs and ref_no not in refs:
                refs.append(ref_no)
        points.append(
            ExtractedPoint(
                dimension=_scrub(str(item.get("dimension") or "其他")),
                fact=fact,
                citations=refs,
            )
        )

    summary = _scrub(str(parsed.get("summary") or "").strip())
    return DocExtraction(
        doc_id=doc_id,
        points=points[:MAX_POINTS_PER_DOC],
        summary=summary or cands[0].text[:120],
    )


# ============================================================
# 阶段 2：对齐合并（含冲突标注）
# ============================================================


def _serialize_extractions(
    extractions: List[DocExtraction],
    doc_names: Optional[Dict[str, str]] = None,
) -> str:
    blocks: List[str] = []
    for ex in extractions:
        label = _doc_label(ex.doc_id, doc_names)
        lines = [f"【文档 {label}（id={ex.doc_id}）】摘要：{ex.summary or '（无）'}"]
        for p in ex.points:
            refs = ",".join(f"[来源 {r}]" for r in p.citations)
            lines.append(f"- 维度：{p.dimension}｜事实：{p.fact} {refs}".strip())
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def align_points(
    llm: Any,
    extractions: List[DocExtraction],
    docs: List[str],
    question: Optional[str],
    doc_names: Optional[Dict[str, str]] = None,
    meta: Optional[Dict[str, Any]] = None,
) -> AlignedResult:
    """把各篇要点按维度对齐合并；冲突显式标注，禁止含糊合并。"""
    context = _serialize_extractions(extractions, doc_names)
    name_map = "；".join(f"{_doc_label(d, doc_names)}（id={d}）" for d in docs)
    prompt = (
        "你是严谨的跨文档对比分析助手，只能依据下面各篇已经抽取好的要点作答。\n\n"
        f"【补充问题】{question or '（无）'}\n"
        f"【文档清单】{name_map}\n\n"
        f"【各篇要点】\n{context}\n\n"
        "请把各篇要点按维度对齐，严格只输出下面 JSON 对象，不要解释文字、"
        "不要 markdown 代码块：\n"
        "{\n"
        '  "rows": [\n'
        '    {"dimension": "维度名",\n'
        '     "per_doc": {"文档id": "该篇在该维度的事实陈述（保留 [来源 N]）", ...},\n'
        '     "citations": {"文档id": [来源编号整数]},\n'
        '     "conflict": false,\n'
        '     "note": "一致/仅一篇提及/冲突点说明"}\n'
        "  ],\n"
        '  "conclusion": "跨文档总体结论（提到证据时写 [来源 N]）",\n'
        '  "differences": ["差异点1 [来源 N]", "差异点2 [来源 M]"]\n'
        "}\n"
        "硬性要求：\n"
        "1. 相同维度的事实并列对照；只有一篇提及的维度也要单列，per_doc 只填该篇。\n"
        "2. 两篇在同一维度的说法不一致（事实、数值、对象、结论相抵触）时，"
        "conflict 必须置 true，并在 note 里写明分歧；严禁把两篇不同说法含糊合并成一句。\n"
        "3. citations 沿用各篇要点里的来源编号，不得编造新编号。"
    )
    from langchain_core.messages import HumanMessage, SystemMessage  # noqa: WPS433

    messages = [
        SystemMessage("你是严谨的跨文档对比分析助手，只依据给定要点作答。"),
        HumanMessage(prompt),
    ]

    parsed = _invoke_json(llm, messages, STAGE2_MAX_RETRIES, "阶段2-对齐合并", meta=meta)

    rows: List[AlignedRow] = []
    conflicts: List[Dict[str, Any]] = []
    for item in _as_list(parsed.get("rows")):
        if not isinstance(item, dict):
            continue
        per_doc_raw = item.get("per_doc") if isinstance(item.get("per_doc"), dict) else {}
        per_doc: Dict[str, str] = {}
        citations: Dict[str, List[int]] = {}
        for doc in docs:
            fact = _scrub(str(per_doc_raw.get(doc) or "").strip())
            if fact:
                per_doc[doc] = fact
        cite_raw = item.get("citations") if isinstance(item.get("citations"), dict) else {}
        for doc, refs in cite_raw.items():
            refs = [int(r) for r in _as_list(refs) if str(r).isdigit()]
            if refs:
                citations[str(doc)] = refs
        conflict = bool(item.get("conflict"))
        row = AlignedRow(
            dimension=_scrub(str(item.get("dimension") or "其他")),
            per_doc=per_doc,
            citations=citations,
            conflict=conflict,
            note=_scrub(str(item.get("note") or "").strip()),
        )
        rows.append(row)
        if conflict:
            conflicts.append(
                {
                    "dimension": row.dimension,
                    "per_doc": row.per_doc,
                    "note": row.note,
                }
            )

    conclusion = _scrub(str(parsed.get("conclusion") or "").strip())
    differences = [
        _scrub(str(x).strip())
        for x in _as_list(parsed.get("differences"))
        if str(x).strip()
    ]
    differences = [d for d in differences if d]
    return AlignedResult(rows=rows, conclusion=conclusion, differences=differences,
                         conflicts=conflicts)


# ============================================================
# 阶段 3：基于对齐结果汇总成稿
# ============================================================


def compose_detail(
    llm: Any,
    aligned: AlignedResult,
    extractions: List[DocExtraction],
    docs: List[str],
    question: Optional[str],
    doc_names: Optional[Dict[str, str]] = None,
    meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """基于对齐结果生成各篇摘要、总体结论与差异点（阶段 3）。"""
    aligned_blocks: List[str] = []
    for row in aligned.rows:
        facts = "；".join(
            f"{_doc_label(doc, doc_names)}：{fact}" for doc, fact in row.per_doc.items()
        )
        flag = "【冲突】" if row.conflict else ""
        aligned_blocks.append(f"- {flag}{row.dimension}：{facts}（{row.note}）".strip())
    aligned_text = "\n".join(aligned_blocks) or "（无对齐要点）"

    summary_by_doc = {ex.doc_id: ex.summary for ex in extractions}
    name_map = "；".join(f"{_doc_label(d, doc_names)}（id={d}）" for d in docs)
    prompt = (
        "你是严谨的跨文档对比成稿助手，只能依据下面已经对齐好的各篇事实作答。\n\n"
        f"【补充问题】{question or '（无）'}\n"
        f"【文档清单】{name_map}\n\n"
        f"【对齐后的事实】\n{aligned_text}\n\n"
        "请生成各篇文档在本题下的结论摘要、跨文档总体结论与差异点，"
        "严格只输出下面 JSON 对象，不要解释文字、不要 markdown 代码块：\n"
        "{\n"
        '  "docs": [{"doc_id": "文档id", "summary": "该篇结论摘要（含必要 [来源 N]）"}],\n'
        '  "conclusion": "跨文档总体结论",\n'
        '  "differences": ["差异点1", "差异点2"],\n'
        '  "difference_cards": [\n'
        '    {"category": "method|metric|reusable", "title": "一句话标题",\n'
        '     "detail": "展开说明", "doc_ids": ["文档id"], "citations": [来源编号整数]}\n'
        "  ]\n"
        "}\n"
        "要求：\n"
        "1. 每篇都要给出摘要；对齐结果中无事实的篇目写“该文档未提及相关内容”。\n"
        "2. 结论与差异点中凡涉及某一篇，必须写出该篇文档名（见【文档清单】），"
        "单篇事实句以篇名开头，禁止省略主语、禁止只写“一篇/另一篇”。\n"
        "3. 标注为【冲突】的维度，差异点里必须保留分歧表述，不得把两篇抵触说法合并。\n"
        "4. 引用编号沿用对齐事实中的编号，不得编造。\n"
        "5. difference_cards 按三类聚合：method=方法/思路差异，metric=指标口径/评价方式不可直接比较，"
        "reusable=对方可借鉴复用的内容；没有对应内容就给空数组。"
    )
    from langchain_core.messages import HumanMessage, SystemMessage  # noqa: WPS433

    messages = [
        SystemMessage("你是严谨的跨文档对比成稿助手，只依据给定事实作答。"),
        HumanMessage(prompt),
    ]

    parsed = _invoke_json(llm, messages, STAGE3_MAX_RETRIES, "阶段3-汇总成稿", meta=meta)

    parsed_docs = {
        str(item.get("doc_id")): item
        for item in _as_list(parsed.get("docs"))
        if isinstance(item, dict)
    }
    summaries: Dict[str, str] = {}
    for doc in docs:
        item = parsed_docs.get(doc) or {}
        summary = _scrub(str(item.get("summary") or "").strip())
        summaries[doc] = summary or summary_by_doc.get(doc) or ""

    conclusion = _scrub(str(parsed.get("conclusion") or "").strip())
    differences = [
        _scrub(str(x).strip())
        for x in _as_list(parsed.get("differences"))
        if str(x).strip()
    ]
    difference_cards = _parse_difference_cards(parsed.get("difference_cards"), docs)
    return {
        "summaries": summaries,
        "conclusion": conclusion,
        "differences": [d for d in differences if d],
        "difference_cards": difference_cards,
        "aligned": aligned,
    }


_VALID_CARD_CATEGORIES = {"method", "metric", "reusable"}


def _parse_difference_cards(raw: Any, docs: List[str]) -> List[Dict[str, Any]]:
    """解析阶段 3 输出的差异卡；分类非法回退 method，引用编号由服务层按 ref_index 归位。"""
    cards: List[Dict[str, Any]] = []
    valid_docs = set(docs)
    for item in _as_list(raw):
        if not isinstance(item, dict):
            continue
        title = _scrub(str(item.get("title") or "").strip())
        detail = _scrub(str(item.get("detail") or "").strip())
        if not title or not detail:
            continue
        category = str(item.get("category") or "").strip()
        if category not in _VALID_CARD_CATEGORIES:
            category = "method"
        doc_ids = [
            str(d) for d in _as_list(item.get("doc_ids")) if str(d) in valid_docs
        ]
        refs: List[int] = []
        for ref in _as_list(item.get("citations")):
            try:
                refs.append(int(ref))
            except (TypeError, ValueError):
                continue
        cards.append(
            {
                "category": category,
                "title": title,
                "detail": detail,
                "doc_ids": doc_ids,
                "citations": refs,
            }
        )
    return cards
