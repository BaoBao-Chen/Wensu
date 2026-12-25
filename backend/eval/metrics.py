"""阶段4 评估指标（纯函数，可手算校验）

两套口径并行：
- **章节级**：把 chunk 序列按 (doc_id, section_id) 去重后计算，衡量"是否找到了正确的章节"
- **chunk 级**：直接在 chunk 序列上计算，衡量"是否找到了正确的证据片段"

指标：Recall@k / Hit@k / MRR / nDCG@k（k ∈ {1,3,5,6}）。

约定：
- ``ranked`` 为已排序的标识列表（相关度降序，index 0 是第一位）；
- ``gold`` 为 gold 标识集合；
- 二值增益（命中即 1），因此
  - ``hit@k``：前 k 位里是否至少有一个 gold；
  - ``recall@k``：前 k 位命中的 gold 数 / gold 总数（多 gold 题才有区别）；
  - ``mrr``：首个 gold 位次的倒数（1-based），无命中为 0；
  - ``ndcg@k``：DCG@k / IDCG@k，IDCG 取 min(|gold|, k) 个理想位次。
"""
from __future__ import annotations

import math
import re
from typing import Any, Dict, Iterable, List, Sequence, Set

DEFAULT_KS: Sequence[int] = (1, 3, 5, 6)


def _as_list(ranked: Iterable[str]) -> List[str]:
    return [str(x) for x in ranked]


def _gold_set(gold: Iterable[str]) -> Set[str]:
    return {str(x) for x in gold}


def dedup_keep_order(items: Iterable[str]) -> List[str]:
    """去重但保留首次出现顺序（章节级口径用）"""
    seen: Set[str] = set()
    out: List[str] = []
    for item in items:
        key = str(item)
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    return out


def hit_at_k(ranked: Sequence[str], gold: Set[str], k: int) -> float:
    if not gold or k <= 0:
        return 0.0
    return 1.0 if any(item in gold for item in _as_list(ranked)[:k]) else 0.0


def recall_at_k(ranked: Sequence[str], gold: Set[str], k: int) -> float:
    if not gold or k <= 0:
        return 0.0
    top = _as_list(ranked)[:k]
    return len({item for item in top if item in gold}) / len(gold)


def reciprocal_rank(ranked: Sequence[str], gold: Set[str]) -> float:
    if not gold:
        return 0.0
    for i, item in enumerate(_as_list(ranked), start=1):
        if item in gold:
            return 1.0 / i
    return 0.0


def first_relevant_rank(ranked: Sequence[str], gold: Set[str]) -> int:
    """首个 gold 的 1-based 位次；未命中返回 0"""
    for i, item in enumerate(_as_list(ranked), start=1):
        if item in gold:
            return i
    return 0


def dcg_at_k(gains: Sequence[float], k: int) -> float:
    return sum(g / math.log2(i + 2) for i, g in enumerate(gains[:k]))


def ndcg_at_k(ranked: Sequence[str], gold: Set[str], k: int) -> float:
    if not gold or k <= 0:
        return 0.0
    gains = [1.0 if item in gold else 0.0 for item in _as_list(ranked)[:k]]
    ideal = [1.0] * min(len(gold), k)
    idcg = dcg_at_k(ideal, k)
    if idcg == 0:
        return 0.0
    return dcg_at_k(gains, k) / idcg


def evaluate_ranking(
    ranked: Sequence[str],
    gold: Iterable[str],
    ks: Sequence[int] = DEFAULT_KS,
) -> Dict[str, float]:
    """单题检索指标（含首个命中位次，便于算"gold 平均位次"）"""
    gold_set = _gold_set(gold)
    out: Dict[str, float] = {
        "first_rank": float(first_relevant_rank(ranked, gold_set)),
        "mrr": round(reciprocal_rank(ranked, gold_set), 6),
    }
    for k in ks:
        out[f"hit@{k}"] = round(hit_at_k(ranked, gold_set, k), 6)
        out[f"recall@{k}"] = round(recall_at_k(ranked, gold_set, k), 6)
        out[f"ndcg@{k}"] = round(ndcg_at_k(ranked, gold_set, k), 6)
    return out


def mean(values: Iterable[float]) -> float:
    vals = [float(v) for v in values]
    return sum(vals) / len(vals) if vals else 0.0


def average_metrics(
    per_question: Sequence[Dict[str, float]],
    ks: Sequence[int] = DEFAULT_KS,
    only_answerable: bool = True,
) -> Dict[str, float]:
    """把逐题指标聚合成 run 级指标（未命中题的 first_rank=0 计入平均位次）"""
    rows = [r for r in per_question if (r.get("answerable", 1) if only_answerable else True)]
    out: Dict[str, float] = {}
    if not rows:
        return out
    out["n"] = float(len(rows))
    rrs = [float(r.get("mrr", 0.0)) for r in rows]
    out["mrr"] = round(mean(rrs), 4)
    ranks = [float(r.get("first_rank", 0.0)) for r in rows]
    hit_ranks = [r for r in ranks if r > 0]
    out["gold_avg_rank"] = round(mean(hit_ranks), 2) if hit_ranks else 0.0
    out["gold_miss"] = float(sum(1 for r in ranks if r <= 0))
    for k in ks:
        for name in ("hit", "recall", "ndcg"):
            key = f"{name}@{k}"
            out[key] = round(mean(float(r.get(key, 0.0)) for r in rows), 4)
    return out


# --------------------------------------------------------------------------- #
# 答案侧指标
# --------------------------------------------------------------------------- #


def keyword_coverage(answer: str, keywords: Sequence[str]) -> float:
    """答案覆盖 gold 关键词的比例（大小写/空白归一，中文按子串匹配）"""
    if not keywords:
        return 1.0
    text = "".join((answer or "").lower().split())
    hit = 0
    for kw in keywords:
        norm = "".join(str(kw).lower().split())
        if norm and norm in text:
            hit += 1
    return hit / len(keywords)


def is_keyword_correct(answer: str, keywords: Sequence[str], threshold: float = 0.67) -> bool:
    return keyword_coverage(answer, keywords) >= threshold


def citation_accuracy(
    citations: Sequence[Dict[str, object]],
    gold_doc_ids: Sequence[str],
    gold_sections: Sequence[str] = (),
) -> Dict[str, float]:
    """引用准确率：引用全部落在 gold 文档（且至少一条落在 gold 章节）为 1

    章节匹配对 gold 串做两种归一：原样、去掉「第X章 」前缀（因为
    ``section_title`` 通常不带章前缀，而评测集里偶尔带）。

    返回 ``{"doc_ok": 0/1, "section_ok": 0/1}``；无引用记 0。
    """
    docs = {str(d) for d in gold_doc_ids}
    cites = list(citations or [])
    if not cites:
        return {"doc_ok": 0.0, "section_ok": 0.0}
    cited_docs = {str(c.get("doc_id") or "") for c in cites}
    doc_ok = 1.0 if cited_docs and cited_docs <= docs else 0.0
    if not gold_sections:
        return {"doc_ok": doc_ok, "section_ok": doc_ok}
    needles: List[str] = []
    for s in gold_sections:
        raw = _norm(s)
        if not raw:
            continue
        needles.append(raw)
        bare = _norm(_strip_chapter_prefix(str(s)))
        if bare and bare != raw:
            needles.append(bare)
    section_ok = 0.0
    for c in cites:
        hay = _norm(f"{c.get('section_title') or ''} {c.get('section_path') or ''}")
        if any(n and n in hay for n in needles):
            section_ok = 1.0
            break
    return {"doc_ok": doc_ok, "section_ok": section_ok}


_CHAPTER_PREFIX_RE = re.compile(r"^第\s*[0-9一二三四五六七八九十]+\s*章\s*")


def _strip_chapter_prefix(text: str) -> str:
    return _CHAPTER_PREFIX_RE.sub("", str(text or "")).strip()


def _norm(value: object) -> str:
    return "".join(str(value or "").lower().split())


def looks_refusal(answer: str) -> bool:
    """答案文本是否在开头就声明"答不了"（answer 闸的判定器）

    实现单一来源在 ``app.core.refusal``，评测侧直接复用，避免两处口径漂移。
    """
    from app.core.refusal import looks_refusal as _impl

    return _impl(answer)


def answer_side_metrics(rows: Sequence[Dict[str, object]]) -> Dict[str, float]:
    """把逐题结果聚合成答案侧指标（阶段4.1 A5：拒答按"哪道闸"分列）

    必需字段：``answerable`` / ``refused_by``（gate|answer|none）/ ``keyword_correct`` /
    ``cite_doc_ok`` / ``cite_section_ok`` / ``latency_ms``。``refused_by`` 缺失时退回
    ``refused`` / ``no_context``，兼容阶段4 的老记录。

    拒答三列（替代原来无区分度的 ``abstention_accuracy``）：

    - ``gate_refusal_rate``：**不可答题**中被证据门槛（gate）挡掉的比例
    - ``answer_refusal_rate``：**不可答题**中由模型文本拒答（answer）兜住的比例
    - ``false_refusal_rate``：**可答题**被误拒的比例（任一闸合计）
    - ``gate_false_refusal_rate`` / ``answer_false_refusal_rate``：可答题被哪道闸误挡（门槛敏感性分析用）
    """
    answerable = [r for r in rows if r.get("answerable")]
    unanswerable = [r for r in rows if not r.get("answerable")]

    def _verdict(row: Dict[str, object]) -> str:
        value = str(row.get("refused_by") or "")
        if value in ("gate", "answer", "none"):
            return value
        if row.get("no_context"):
            return "gate"
        if row.get("refused"):
            return "answer"
        return "none"

    out: Dict[str, float] = {
        "n_answerable": float(len(answerable)),
        "n_unanswerable": float(len(unanswerable)),
    }
    if answerable:
        out["answer_accuracy"] = round(
            mean(1.0 if r.get("keyword_correct") else 0.0 for r in answerable), 4
        )
        out["false_refusal_rate"] = round(
            mean(0.0 if _verdict(r) == "none" else 1.0 for r in answerable), 4
        )
        out["gate_false_refusal_rate"] = round(
            mean(1.0 if _verdict(r) == "gate" else 0.0 for r in answerable), 4
        )
        out["answer_false_refusal_rate"] = round(
            mean(1.0 if _verdict(r) == "answer" else 0.0 for r in answerable), 4
        )
        out["citation_doc_accuracy"] = round(
            mean(float(r.get("cite_doc_ok") or 0.0) for r in answerable), 4
        )
        out["citation_section_accuracy"] = round(
            mean(float(r.get("cite_section_ok") or 0.0) for r in answerable), 4
        )
    if unanswerable:
        out["gate_refusal_rate"] = round(
            mean(1.0 if _verdict(r) == "gate" else 0.0 for r in unanswerable), 4
        )
        out["answer_refusal_rate"] = round(
            mean(1.0 if _verdict(r) == "answer" else 0.0 for r in unanswerable), 4
        )
        out["unanswerable_refusal_accuracy"] = round(
            mean(0.0 if _verdict(r) == "none" else 1.0 for r in unanswerable), 4
        )
    latencies = [float(r.get("latency_ms") or 0.0) for r in rows if r.get("latency_ms")]
    if latencies:
        out["latency_avg_ms"] = round(mean(latencies), 1)
        out["latency_p50_ms"] = round(sorted(latencies)[len(latencies) // 2], 1)
    first_tokens = [
        float(r.get("first_token_ms") or 0.0) for r in rows if r.get("first_token_ms")
    ]
    if first_tokens:
        out["first_token_avg_ms"] = round(mean(first_tokens), 1)
    retrieve_lat = [
        float(r.get("retrieval_latency_ms") or 0.0)
        for r in rows
        if r.get("retrieval_latency_ms")
    ]
    if retrieve_lat:
        out["retrieval_latency_avg_ms"] = round(mean(retrieve_lat), 1)
    rerank_lat = [
        float(r.get("rerank_latency_ms") or 0.0) for r in rows if r.get("rerank_latency_ms")
    ]
    if rerank_lat:
        out["rerank_latency_avg_ms"] = round(mean(rerank_lat), 1)
    return out