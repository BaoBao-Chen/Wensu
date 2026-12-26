"""维度对齐度计算（P-05）。

纯函数口径（契约 §5.2：分数一律后端算，前端只做 0~1 → 百分比映射）：

- 四分项：``method``（方法重合）/ ``terminology``（术语一致）/ ``metric``（指标可比）/
  ``conclusion``（结论互证）；权重 0.30 / 0.20 / 0.20 / 0.30；
- 语义分项复用 ``topic_cosine_score``（向量余弦），术语分项复用 ``term_overlap_score``
  （字符 2-gram Jaccard）；嵌入向量**一次批量**生成，不逐对调用 embed；
- 某分项在任一文档上没有文本信号 → 先用该文档**全文抽取文本**兜底再算；仍缺才置
  ``None``，参与加权的剩余分项权重重归一化；全部缺失时 ``overall=None``
  （前端显「—」，不允许显 0%）；
- 本模块不读配置、不触网，embedder 由上层注入；注入缺失或嵌入失败时语义分项降级为 None。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from app.services.feasibility_service import term_overlap_score, topic_cosine_score

# 分项权重（合计 1.0；缺失分项按剩余权重重归一化）
WEIGHTS: Dict[str, float] = {
    "method": 0.30,
    "terminology": 0.20,
    "metric": 0.20,
    "conclusion": 0.30,
}

# 维度名关键词 → 对齐度分项（阶段 2 产出的维度名是自由文本，按关键词归桶）
_DIM_KEYWORDS: Dict[str, Sequence[str]] = {
    "method": ("方法", "技术", "方案", "路线", "框架"),
    "metric": ("指标", "指标口径", "评价", "度量", "评测"),
    "conclusion": ("结论", "结果", "发现", "成效"),
}

# 术语一致不绑维度：汇总每篇全部单元格文本做术语重合
_TERMINOLOGY_KEY = "terminology"


def _match_dimension(dimension: str, keywords: Sequence[str]) -> bool:
    text = str(dimension or "")
    return any(k in text for k in keywords)


def _doc_text_pools(
    docs: List[str],
    matrix: List[Dict[str, Any]],
) -> Dict[str, Dict[str, List[str]]]:
    """按分项把矩阵单元格文本归到各文档名下。

    Returns:
        ``{component: {doc_id: [text, ...]}}``；``terminology`` 桶汇总全量单元格文本。
    """
    pools: Dict[str, Dict[str, List[str]]] = {
        comp: {doc: [] for doc in docs} for comp in WEIGHTS
    }
    for row in matrix or []:
        dimension = str(row.get("dimension") or "")
        matched = [
            comp for comp, kws in _DIM_KEYWORDS.items() if _match_dimension(dimension, kws)
        ]
        for cell in row.get("cells") or []:
            doc_id = str(cell.get("doc_id") or "")
            if doc_id not in pools[_TERMINOLOGY_KEY]:
                continue
            text = str(cell.get("text") or "").strip()
            if not text or cell.get("found") is False:
                continue
            pools[_TERMINOLOGY_KEY][doc_id].append(text)
            for comp in matched:
                pools[comp][doc_id].append(text)
    return pools


def _pairwise_average(values: List[Optional[float]]) -> Optional[float]:
    """逐对分值平均；全 None 返回 None。"""
    vals = [v for v in values if v is not None]
    if not vals:
        return None
    return round(sum(vals) / len(vals), 4)


def _embed_pools(
    pools: Dict[str, List[str]],
    embedder: Any,
) -> Dict[str, Optional[List[float]]]:
    """把各文档代表文本（拼接）批量嵌入；返回 doc_id → 向量（失败为 None）。"""
    rep: Dict[str, str] = {
        doc_id: " ".join(texts) for doc_id, texts in pools.items()
    }
    docs_with_text = [doc_id for doc_id, text in rep.items() if text]
    vectors: Dict[str, Optional[List[float]]] = {doc: None for doc in pools}
    if not docs_with_text or embedder is None:
        return vectors
    try:
        embeddings = embedder.embed([rep[d] for d in docs_with_text])
        for doc_id, vec in zip(docs_with_text, embeddings):
            vectors[doc_id] = list(vec) if vec else None
    except Exception:  # 嵌入失败：语义信号缺失，不抛 500
        return {doc: None for doc in pools}
    return vectors


def _cosine_component(
    docs: List[str],
    pools: Dict[str, List[str]],
    embedder: Any,
    fallback_pools: Optional[Dict[str, List[str]]] = None,
) -> Optional[float]:
    """语义分项：逐对余弦，再平均。

    任一文档在该分项上没有文本信号时（LLM 自动发现的维度名往往不落在四个分项
    关键词桶里，容易出现"整列无文本"），退回 ``fallback_pools``（该文档全部抽取
    文本）再算一次——仍缺才返回 None。

    Q-14 背景：此前只要某分项任一文档无文本就整项 None，四个分项里只剩"术语一致"
    （中文 2-gram Jaccard 天然很低）参与加权，总体对齐度被压成 2%，与"两篇同类
    论文"的直觉严重不符，且同一对文档两次结果不稳定。改用全文语义兜底后，
    总体对齐度回到"片段级语义相似度"本来的量级。
    """
    left_pools = pools
    if any(not left_pools.get(d) for d in docs):
        if fallback_pools is None or any(not fallback_pools.get(d) for d in docs):
            return None
        left_pools = fallback_pools
    vectors = _embed_pools(left_pools, embedder)
    if any(vectors.get(d) is None for d in docs):
        return None
    pairs: List[Optional[float]] = []
    for i, left in enumerate(docs):
        for right in docs[i + 1 :]:
            pairs.append(topic_cosine_score(vectors[left], vectors[right]))
    return _pairwise_average(pairs)


def _overlap_component(docs: List[str], pools: Dict[str, List[str]]) -> Optional[float]:
    """术语分项：逐对 2-gram Jaccard，再平均。任一文档无文本信号 → None。"""
    if any(not pools.get(d) for d in docs):
        return None
    pairs: List[Optional[float]] = []
    for i, left in enumerate(docs):
        for right in docs[i + 1 :]:
            pairs.append(term_overlap_score(pools[left], pools[right]))
    return _pairwise_average(pairs)


def compute_alignment(
    docs: List[str],
    matrix: List[Dict[str, Any]],
    embedder: Any = None,
) -> Dict[str, Any]:
    """计算维度对齐度。

    Args:
        docs: 参与对比的文档 id 列表（顺序即列序）。
        matrix: 对齐表 ``[{dimension, cells:[{doc_id, text, found, ...}]}]``。
        embedder: 嵌入器（需实现 ``embed(texts)``）；None 时语义分项为 None。

    Returns:
        ``{"overall": float|None, "components": {method, terminology, metric, conclusion},
        "weights": {实际参与加权的分项权重}}``。
    """
    doc_ids = [str(d) for d in (docs or []) if d]
    pools = _doc_text_pools(doc_ids, matrix)

    components: Dict[str, Optional[float]] = {
        "method": None,
        "terminology": None,
        "metric": None,
        "conclusion": None,
    }

    if len(doc_ids) >= 2:
        # 全文兜底池：该文档所有 found=True 单元格文本（terminology 桶即全量池）
        fallback = pools[_TERMINOLOGY_KEY]
        components["terminology"] = _overlap_component(doc_ids, fallback)
        components["method"] = _cosine_component(
            doc_ids, pools["method"], embedder, fallback
        )
        components["metric"] = _cosine_component(
            doc_ids, pools["metric"], embedder, fallback
        )
        components["conclusion"] = _cosine_component(
            doc_ids, pools["conclusion"], embedder, fallback
        )

    # 缺失分项剔除，剩余权重重归一化
    available = [comp for comp, score in components.items() if score is not None]
    effective_weights: Dict[str, float] = {}
    if not available:
        overall: Optional[float] = None
    else:
        raw_total = sum(WEIGHTS[comp] for comp in available)
        overall_score = 0.0
        for comp in available:
            w = WEIGHTS[comp] / raw_total
            effective_weights[comp] = round(w, 4)
            overall_score += w * (components[comp] or 0.0)
        overall = round(overall_score, 4)

    return {
        "overall": overall,
        "components": components,
        "weights": effective_weights,
    }
