"""跨文档对比的独立检索通道（阶段4.1 / A2）

单文档问答与跨文档对比的证据需求根本不同：

- 单文档提问：一条最佳证据就够，重复证据是浪费；
- 跨文档对比：必须让**每篇文档都有席位**，否则单文档 top-k 会把弱一点的文档整篇挤掉
  （阶段4 实测 q031：doc_02 的片段被 top-6 挤掉，答案退化成"只能答 doc_04 → 直接拒答"）。

因此这里提供一条独立通道：**按文档分组召回 → 组内重排 → 组内门槛 → 组间合并**。
分组门槛用 ``compare_vector_min_score``（向量相似度标定，天然适配"单维度探针"），
不使用问答侧那条 `EVIDENCE_MIN_SCORE`（它是为"是否有可答证据"标定的）。

判定器刻意保守：**只有问题里明确出现 ≥2 个文档标识（doc_01/doc-3 等）才走这条通道**，
其余一律走原单文档路径，保证单文档问答（E1/E4 指标）完全不受影响。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.utils.logger import logger

DOC_ID_RE = re.compile(r"doc[\s_-]?0*(\d+)", re.IGNORECASE)

# 对比类问法（用于解释判定原因，不单独作为触发条件）
COMPARE_MARKERS: Tuple[str, ...] = (
    "对比",
    "比较",
    "相比",
    "区别",
    "异同",
    "差异",
    "分别",
    "各自",
    "两者",
    "二者",
    "不同",
    "哪个更",
    "vs",
)


@dataclass
class CrossDocIntent:
    """跨文档意图判定结果"""

    is_cross_doc: bool
    doc_ids: List[str] = field(default_factory=list)
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "is_cross_doc": self.is_cross_doc,
            "doc_ids": list(self.doc_ids),
            "reason": self.reason,
        }


def detect_cross_doc(question: str, secondary: bool = False) -> CrossDocIntent:
    """判定是否为跨文档对比问法

    Args:
        question: 用户问题
        secondary: 是否启用"次级判定"（无显式文档 id 时，靠对比词 + 引号实体兜底）；
            默认关闭——它对单文档问答有误触发风险，需人工确认后再开。
    """
    text = str(question or "")
    if not text.strip():
        return CrossDocIntent(False, [], "empty")

    seen: List[str] = []
    for match in DOC_ID_RE.finditer(text):
        doc_id = f"doc_{int(match.group(1)):02d}"
        if doc_id not in seen:
            seen.append(doc_id)

    if len(seen) >= 2:
        return CrossDocIntent(True, seen, "explicit_multi_doc_ids")

    markers = [m for m in COMPARE_MARKERS if m in text.lower()]
    if secondary and markers:
        quoted = re.findall(r"《[^》]{1,40}》|“[^”]{1,40}”|\"[^\"]{1,40}\"", text)
        if len(quoted) >= 2:
            return CrossDocIntent(True, seen, "quoted_entities_with_compare_marker")
        if len(seen) == 1:
            return CrossDocIntent(True, seen, "single_doc_id_with_compare_marker")

    # 单文档 / 无文档标识 → 走原路径（关键：不误伤单文档问答）
    reason = "single_doc_id" if len(seen) == 1 else ("compare_marker_only" if markers else "no_marker")
    return CrossDocIntent(False, seen, reason)


@dataclass
class GroupHit:
    """分组检索命中的一个片段"""

    chunk_id: str
    doc_id: str
    section_id: str
    section_title: str
    section_path: str
    text: str
    score: float  # 组内重排分
    vector_score: float
    page_start: Optional[int] = None
    page_end: Optional[int] = None
    source: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class GroupedOutcome:
    hits: List[GroupHit] = field(default_factory=list)
    groups: Dict[str, int] = field(default_factory=dict)
    docs_requested: List[str] = field(default_factory=list)
    docs_matched: List[str] = field(default_factory=list)
    candidates: int = 0
    rerank_model: str = ""
    rerank_degraded: bool = False
    rerank_reason: str = ""
    rerank_latency_ms: float = 0.0
    recall_latency_ms: float = 0.0
    gate_threshold: float = 0.35

    def metric(self) -> Dict[str, Any]:
        return {
            "cross_doc": True,
            "cross_doc_groups": dict(self.groups),
            "cross_doc_docs_requested": list(self.docs_requested),
            "cross_doc_docs_matched": list(self.docs_matched),
            "candidates": self.candidates,
            "kept": len(self.hits),
            "rerank_model": self.rerank_model,
            "rerank_degraded": self.rerank_degraded,
            "rerank_reason": self.rerank_reason,
            "rerank_latency_ms": round(self.rerank_latency_ms, 1),
            "recall_latency_ms": round(self.recall_latency_ms, 1),
            "gate_threshold": self.gate_threshold,
            "evidence_max_score": round(max((h.score for h in self.hits), default=0.0), 4),
            "evidence_passed": bool(self.hits),
        }


def _meta(cand: Any) -> Dict[str, Any]:
    return dict(getattr(cand, "metadata", None) or {})


def _rerank_text(meta: Dict[str, Any], text: str, include_path: bool) -> str:
    if not include_path:
        return text
    path = meta.get("section_path") or meta.get("section_title")
    return f"章节：{path}\n{text}" if path else text


def grouped_search(
    *,
    vector_store: Any,
    embedder: Any,
    reranker: Any,
    query: str,
    collection: str,
    doc_ids: Sequence[str],
    per_doc_candidates: int = 10,
    per_doc_k: int = 3,
    entry_min_score: float = 0.35,
    include_section_path: bool = True,
) -> GroupedOutcome:
    """按文档分组检索：组内向量召回 → 组内重排 → 组内门槛 → 组间合并

    ``entry_min_score`` 用**向量相似度**过滤（对应 ``compare_vector_min_score``），
    因为它是按"单维度探针"标定的门槛；组间合并保持请求里的文档顺序，
    让 prompt 里的证据天然按文档聚簇，便于模型逐篇对比。
    """
    outcome = GroupedOutcome(
        docs_requested=list(doc_ids), gate_threshold=entry_min_score
    )
    if not query.strip() or not doc_ids:
        return outcome

    t0 = time.perf_counter()
    embedding = embedder.embed_query(query)
    total_candidates = 0

    for doc_id in doc_ids:
        try:
            cands = vector_store.search(
                collection_name=collection,
                query_embedding=embedding,
                top_k=per_doc_candidates,
                where={"doc_id": doc_id},
            )
        except Exception as exc:  # pragma: no cover - 过滤不支持时不该让整条链挂掉
            logger.warning(f"分组召回失败（doc_id={doc_id}）: {exc}")
            cands = []
        total_candidates += len(cands)
        if not cands:
            continue

        # 组内门槛：按向量相似度筛，低于 compare_vector_min_score 的不进候选池
        cands = [c for c in cands if float(getattr(c, "score", 0.0)) >= entry_min_score]
        if not cands:
            continue

        texts = [
            _rerank_text(_meta(c), str(getattr(c, "text", "")), include_section_path)
            for c in cands
        ]
        order: List[Tuple[int, float]] = [
            (i, float(getattr(c, "score", 0.0))) for i, c in enumerate(cands)
        ]
        if reranker is not None:
            try:
                res = reranker.rerank(query, texts, top_n=len(texts))
                order = res.order
                outcome.rerank_model = res.model
                outcome.rerank_degraded = bool(res.degraded)
                outcome.rerank_reason = res.reason
                outcome.rerank_latency_ms += float(res.latency_ms or 0.0)
            except Exception as exc:  # pragma: no cover - 降级到向量分排序
                logger.warning(f"组内重排失败，降级为向量分排序: {exc}")
                outcome.rerank_degraded = True
                outcome.rerank_reason = f"rerank_error: {exc}"
                outcome.rerank_model = "vector_score"

        hits: List[GroupHit] = []
        for idx, score in order:
            if len(hits) >= per_doc_k:
                break
            cand = cands[idx]
            meta = _meta(cand)
            hits.append(
                GroupHit(
                    chunk_id=str(getattr(cand, "chunk_id", "")),
                    doc_id=str(meta.get("doc_id") or meta.get("doc_code") or doc_id),
                    section_id=str(meta.get("section_id") or ""),
                    section_title=str(meta.get("section_title") or ""),
                    section_path=str(meta.get("section_path") or ""),
                    text=str(getattr(cand, "text", "") or ""),
                    score=float(score),
                    vector_score=float(getattr(cand, "score", 0.0)),
                    page_start=int(meta["page_start"]) if str(meta.get("page_start", "")).isdigit() else None,
                    page_end=int(meta["page_end"]) if str(meta.get("page_end", "")).isdigit() else None,
                    source=str(getattr(cand, "source", "") or meta.get("source") or ""),
                    metadata=dict(meta, source=getattr(cand, "source", "") or meta.get("source") or ""),
                )
            )
        if hits:
            outcome.groups[doc_id] = len(hits)
            outcome.docs_matched.append(doc_id)
            outcome.hits.extend(hits)

    outcome.candidates = total_candidates
    outcome.recall_latency_ms = (time.perf_counter() - t0) * 1000
    logger.info(
        f"[跨文档通道] 请求 {list(doc_ids)} → 命中 {outcome.docs_matched}"
        f"（每组 {outcome.groups}，共 {len(outcome.hits)} 条证据）"
    )
    return outcome