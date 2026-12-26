# -*- coding: utf-8 -*-
"""P7 重排模型 A/B + 工程优化评测（可复跑，一条命令）。

对照口径（与线上 ``eval/run_real_eval.py`` 一致）：
- 同一批题、同一批向量召回候选、``rerank_top_k=6``、``top_k=20``，只换重排模型/优化开关；
- 检索指标在**完整排序**上计算（不过门槛、不截断），章节 hit@6 / MRR；
- 答案侧指标（引用文档/章节准确率）需要真实生成答案，小样本先行。

阶段：
- ``retrieval``：两模型 + 工程优化矩阵的章节/chunk hit@6、MRR、重排时延 p50/p95、计费 token；
- ``answer``：小样本（默认 40 题可答）两模型各跑一遍答案，算配对引用准确率；
- ``overhead``：基于既有 ``latency.json`` 与本次实测重排时延，拆分固定/生成开销。

用法（在 ``backend/`` 目录下）::

    python -m eval.p7_rerank_ab --stage retrieval --limit 0
    python -m eval.p7_rerank_ab --stage answer --sample 40
    python -m eval.p7_rerank_ab --stage overhead

产物：``eval/results/p7_rerank_ab/``
- ``retrieval_per_q.jsonl`` / ``retrieval_ab.json``
- ``answer_ab.json``
- ``overhead_split.json``

约束：不重建索引、不动嵌入模型、不调 ``evidence_min_score``；不读
``os.environ["DASHSCOPE_API_KEY"]``；密钥只从配置对象取。
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.langchain_chain import RagChain
from eval.gold import load_dataset
from eval.metrics import (
    citation_accuracy,
    dedup_keep_order,
    evaluate_ranking,
    is_keyword_correct,
    keyword_coverage,
    looks_refusal,
)

# --------------------------------------------------------------------------- #
# 常量与口径
# --------------------------------------------------------------------------- #

DATASET = ROOT / "eval" / "datasets" / "eval_qa_all.jsonl"
GOLD = ROOT / "eval" / "datasets" / "gold_chunks_all.jsonl"
LATENCY_BASELINE = ROOT / "eval" / "results" / "latency" / "latency.json"
OUT_DIR = ROOT / "eval" / "results" / "p7_rerank_ab"
COLLECTION = "thesis_v2_bge_m3"

MODEL_A = "Qwen/Qwen3-Reranker-8B"  # 线上现状
MODEL_B = "BAAI/bge-reranker-v2-m3"  # 备选轻量（SiliconFlow 实测可用）

TOP_K = 20
RERANK_TOP_K = 6
GATE = 0.30
SEED = 42
# 答案侧硬上限：LLM 生成次数（小样本 40 题 × 两模型 = 80），超顶即停
MAX_ANSWER_GENERATIONS = 80

# 工程优化矩阵：key → 重排器参数。A_baseline 为线上现状；其余逐项/组合对照。
VARIANTS: Dict[str, Dict[str, Any]] = {
    "A_baseline": {
        "model": MODEL_A, "max_chars_per_doc": 0, "batch_size": 0, "concurrency": 1,
        "note": "线上现状：单批全量、不截断、串行",
    },
    "B_baseline": {
        "model": MODEL_B, "max_chars_per_doc": 0, "batch_size": 0, "concurrency": 1,
        "note": "备选模型 bge-reranker-v2-m3，其余同现状",
    },
    "A_trunc512": {
        "model": MODEL_A, "max_chars_per_doc": 512, "batch_size": 0, "concurrency": 1,
        "note": "单项：单条文档截断到 512 字",
    },
    "A_batch_seq": {
        "model": MODEL_A, "max_chars_per_doc": 0, "batch_size": 10, "concurrency": 1,
        "note": "单项：拆 2 批 ×10，串行（隔离分批本身的影响）",
    },
    "A_batch_conc": {
        "model": MODEL_A, "max_chars_per_doc": 0, "batch_size": 10, "concurrency": 2,
        "note": "单项：拆 2 批 ×10，并发 2 线程",
    },
    "A_combined": {
        "model": MODEL_A, "max_chars_per_doc": 512, "batch_size": 10, "concurrency": 2,
        "note": "组合：截断 512 + 分批 ×10 + 并发 2",
    },
}

# 答案侧成本估算口径（元/百万 token，保守；实际以服务商控制台为准）。
# 取 deepseek-flash 公开价量级：输入 2.0 / 输出 8.0 元每百万。
ANSWER_INPUT_PRICE_PER_M = 2.0
ANSWER_OUTPUT_PRICE_PER_M = 8.0


# --------------------------------------------------------------------------- #
# 工具
# --------------------------------------------------------------------------- #


def _pct(xs: List[float], p: float) -> Optional[float]:
    if not xs:
        return None
    s = sorted(xs)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def _summary(xs: List[float]) -> Dict[str, Any]:
    if not xs:
        return {"n": 0}
    return {
        "n": len(xs),
        "mean_ms": round(statistics.fmean(xs), 1),
        "min_ms": round(min(xs), 1),
        "p50_ms": round(_pct(xs, 0.5) or 0, 1),
        "p95_ms": round(_pct(xs, 0.95) or 0, 1),
        "max_ms": round(max(xs), 1),
    }


def _load_gold(path: Path) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            out[str(row["id"])] = row
    return out


def _settings():
    from app.config import get_settings

    return get_settings()


def make_reranker(variant: str):
    from app.core.reranker import SiliconFlowReranker

    s = _settings()
    api_key = (s.rerank_api_key or "").strip() or (s.embedding_api_key or "").strip()
    v = VARIANTS[variant]
    return SiliconFlowReranker(
        api_key=api_key,
        base_url=s.rerank_base_url,
        model=v["model"],
        max_chars_per_doc=v["max_chars_per_doc"],
        batch_size=v["batch_size"],
        concurrency=v["concurrency"],
    )


def _to_candidate(c: Any) -> Dict[str, Any]:
    meta = dict(getattr(c, "metadata", None) or {})
    path = meta.get("section_path") or meta.get("section_title")
    text = str(getattr(c, "text", "") or "")
    rerank_text = f"章节：{path}\n{text}" if path else text
    return {
        "chunk_id": str(getattr(c, "chunk_id", "")),
        "doc_id": str(meta.get("doc_id") or meta.get("doc_code") or ""),
        "section_id": str(meta.get("section_id") or ""),
        "section_title": str(meta.get("section_title") or ""),
        "section_path": str(meta.get("section_path") or ""),
        "vector_score": float(getattr(c, "score", 0.0)),
        "text": text,
        "rerank_text": rerank_text,
    }


def _score_ranked(ranked: List[Dict[str, Any]], gold: Dict[str, Any]) -> Dict[str, Any]:
    chunk_ids = [c["chunk_id"] for c in ranked]
    sec_keys = dedup_keep_order(
        f"{c['doc_id']}::{c['section_id']}" for c in ranked if c["section_id"]
    )
    chunk_m = evaluate_ranking(chunk_ids, gold.get("gold_chunk_ids") or [])
    sec_m = evaluate_ranking(sec_keys, gold.get("gold_section_keys") or [])
    return {"chunk": chunk_m, "section": sec_m}


# --------------------------------------------------------------------------- #
# 阶段 1：检索侧 A/B + 工程优化矩阵
# --------------------------------------------------------------------------- #


def _rank_single(
    cands: List[Dict[str, Any]], reranker: Any, query: str
) -> Tuple[List[Dict[str, Any]], float, str, int, bool]:
    texts = [c["rerank_text"] for c in cands]
    res = reranker.rerank(query, texts, top_n=len(texts))
    ranked = [cands[i] for i, _ in res.order]
    return ranked, res.latency_ms, res.model, res.tokens, res.degraded


def _rank_grouped(
    vector_store: Any, embedder: Any, reranker: Any, query: str, doc_ids: List[str]
) -> Tuple[List[Dict[str, Any]], float, str, int, bool]:
    from app.core.cross_doc import grouped_search

    grouped = grouped_search(
        vector_store=vector_store,
        embedder=embedder,
        reranker=reranker,
        query=query,
        collection=COLLECTION,
        doc_ids=doc_ids,
        per_doc_candidates=10,
        per_doc_k=RERANK_TOP_K,
        entry_min_score=0.0,
        include_section_path=True,
    )
    ranked = [
        {
            "chunk_id": h.chunk_id,
            "doc_id": h.doc_id,
            "section_id": h.section_id,
            "section_title": h.section_title,
            "section_path": h.section_path,
            "vector_score": h.vector_score,
            "text": h.text,
            "rerank_text": h.text,
        }
        for h in grouped.hits
    ]
    return (
        ranked,
        grouped.rerank_latency_ms,
        grouped.rerank_model,
        0,
        grouped.rerank_degraded,
    )


def run_retrieval(limit: int = 0) -> Dict[str, Any]:
    from app.core.embedder import build_embedder
    from app.core.vector_store import ChromaVectorStore

    dataset = load_dataset(str(DATASET))
    gold = _load_gold(GOLD)
    if limit:
        dataset = dataset[:limit]

    embedder = build_embedder()
    vector_store = ChromaVectorStore()

    # 候选向量召回只做一次，跨变体复用（单文档通道）
    cached: Dict[str, List[Dict[str, Any]]] = {}
    for q in dataset:
        emb = embedder.embed_query(str(q["question"] or ""))
        cands = vector_store.search(
            collection_name=COLLECTION, query_embedding=emb, top_k=TOP_K
        )
        cached[str(q["id"])] = [_to_candidate(c) for c in cands]

    per_q: List[Dict[str, Any]] = []
    t0 = time.perf_counter()
    for variant in VARIANTS:
        reranker = make_reranker(variant)
        for q in dataset:
            qid = str(q["id"])
            g = gold.get(qid, {})
            is_xdoc = q.get("type") == "cross_doc_compare" and g.get("gold_doc_ids")
            try:
                if is_xdoc:
                    ranked, ms, model, tokens, degraded = _rank_grouped(
                        vector_store, embedder, reranker,
                        str(q["question"] or ""), g["gold_doc_ids"],
                    )
                    channel = "grouped"
                else:
                    ranked, ms, model, tokens, degraded = _rank_single(
                        cached[qid], reranker, str(q["question"] or "")
                    )
                    channel = "single"
                scores = _score_ranked(ranked, g)
                row = {
                    "id": qid,
                    "type": q.get("type"),
                    "answerable": bool(q.get("answerable", True)),
                    "variant": variant,
                    "channel": channel,
                    "rerank_ms": round(ms, 1),
                    "tokens": int(tokens),
                    "rerank_model": model,
                    "degraded": bool(degraded),
                    "section_hit6": scores["section"].get("hit@6"),
                    "section_mrr": scores["section"].get("mrr"),
                    "chunk_hit6": scores["chunk"].get("hit@6"),
                    "chunk_mrr": scores["chunk"].get("mrr"),
                }
            except Exception as exc:  # 评测降级记录，不中断整批
                row = {
                    "id": qid, "type": q.get("type"),
                    "answerable": bool(q.get("answerable", True)),
                    "variant": variant, "channel": "error",
                    "rerank_ms": 0.0, "tokens": 0, "rerank_model": "error",
                    "degraded": True, "section_hit6": 0.0, "section_mrr": 0.0,
                    "chunk_hit6": 0.0, "chunk_mrr": 0.0, "error": str(exc),
                }
            per_q.append(row)
        print(f"[retrieval] {variant} done")

    # 聚合：只统计可答题
    summary: Dict[str, Any] = {}
    for variant in VARIANTS:
        rows = [r for r in per_q if r["variant"] == variant and r["answerable"]]
        if not rows:
            continue
        lat = [float(r["rerank_ms"]) for r in rows]
        summary[variant] = {
            "note": VARIANTS[variant]["note"],
            "model": VARIANTS[variant]["model"],
            "n": len(rows),
            "section_hit@6": round(statistics.fmean(r["section_hit6"] for r in rows), 4),
            "section_mrr": round(statistics.fmean(r["section_mrr"] for r in rows), 4),
            "chunk_hit@6": round(statistics.fmean(r["chunk_hit6"] for r in rows), 4),
            "chunk_mrr": round(statistics.fmean(r["chunk_mrr"] for r in rows), 4),
            "rerank_latency": _summary(lat),
            "tokens": int(sum(r["tokens"] for r in rows)),
            "degraded_n": sum(1 for r in rows if r["degraded"]),
        }

    result = {
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "collection": COLLECTION,
        "top_k": TOP_K,
        "rerank_top_k": RERANK_TOP_K,
        "gate": GATE,
        "elapsed_s": round(time.perf_counter() - t0, 1),
        "variants": summary,
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "retrieval_ab.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    with open(OUT_DIR / "retrieval_per_q.jsonl", "w", encoding="utf-8") as fp:
        for r in per_q:
            fp.write(json.dumps(r, ensure_ascii=False) + "\n")
    return result


# --------------------------------------------------------------------------- #
# 阶段 2：答案侧小样本 A/B（引用准确率）
# --------------------------------------------------------------------------- #

# deepseek-flash 公开价（元 / 百万 token，保守按高峰价；缓存命中输入 0.04、未命中 2.0、输出 8.0）
PRICE_INPUT_HIT_PER_M = 0.04
PRICE_INPUT_MISS_PER_M = 2.0
PRICE_OUTPUT_PER_M = 8.0
COST_STOP_YUAN = 0.8  # 触顶即停并报数


class _RecordingChain(RagChain):
    """复用链路原生 ``invoke_with_meta``（含空正文/ length 截断的一次自动重试），
    保留最近一次生成的元数据（finish_reason / reasoning_tokens / body_len / 标记）。"""

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.last_meta: Optional[Dict[str, Any]] = None

    def invoke_with_meta(self, evidence, question, history=None):
        text, meta = super().invoke_with_meta(evidence, question, history)
        self.last_meta = dict(meta)
        return text, meta


def _record_cost(rec: Dict[str, Any]) -> float:
    billed_output = int(rec.get("output_tokens") or 0) + int(rec.get("reasoning_tokens") or 0)
    return (
        int(rec.get("input_tokens") or 0) * PRICE_INPUT_MISS_PER_M
        + billed_output * PRICE_OUTPUT_PER_M
    ) / 1_000_000


def _is_invalid(meta: Optional[Dict[str, Any]]) -> bool:
    """两次生成仍为空 / length 截断 → 无效生成，不计为答错。"""
    return bool(meta) and meta.get("generation_flag") == "invalid_generation_failed"


def _build_engine(reranker: Any):
    from app.core.rag_engine import RAGEngine

    return RAGEngine(chain=_RecordingChain(), reranker=reranker)


def run_answer(sample: int = 40) -> Dict[str, Any]:
    dataset = load_dataset(str(DATASET))
    gold = _load_gold(GOLD)
    answerable = [q for q in dataset if q.get("answerable", True)]
    rng = random.Random(SEED)
    rng.shuffle(answerable)
    sample_q = answerable[:sample]

    reranker_a = make_reranker("A_baseline")
    reranker_b = make_reranker("B_baseline")
    engine_a = _build_engine(reranker_a)
    engine_b = _build_engine(reranker_b)

    rows: List[Dict[str, Any]] = []
    generations = 0
    cost_estimate = 0.0
    budget_stopped = False
    # 按模型累计 token / 费用
    token_tot: Dict[str, Dict[str, int]] = {
        "A": {"prompt": 0, "completion": 0, "reasoning": 0},
        "B": {"prompt": 0, "completion": 0, "reasoning": 0},
    }
    cost_tot = {"A": 0.0, "B": 0.0}
    invalid_count = {"A": 0, "B": 0}
    retry_count = {"A": 0, "B": 0}

    for i, q in enumerate(sample_q, start=1):
        qid = str(q["id"])
        g = gold.get(qid, {})
        row: Dict[str, Any] = {"id": qid, "type": q.get("type"), "question": q["question"]}
        for tag, engine in (("A", engine_a), ("B", engine_b)):
            low = tag.lower()
            if budget_stopped or cost_estimate >= COST_STOP_YUAN:
                budget_stopped = True
                row[f"cite_{low}_doc_ok"] = None
                row[f"cite_{low}_section_ok"] = None
                row[f"gen_{low}"] = None
                continue
            generations += 1
            ans = engine.query(question=str(q["question"] or ""), collection=COLLECTION)
            meta = dict(engine._chain.last_meta) if engine._chain.last_meta else None  # type: ignore[attr-defined]
            if meta is not None:
                cost_estimate += _record_cost(meta)
                cost_tot[tag] += _record_cost(meta)
                token_tot[tag]["prompt"] += int(meta.get("input_tokens") or 0)
                token_tot[tag]["completion"] += int(meta.get("output_tokens") or 0)
                token_tot[tag]["reasoning"] += int(meta.get("reasoning_tokens") or 0)
                if int(meta.get("attempts") or 1) > 1:
                    retry_count[tag] += 1
            invalid = _is_invalid(meta)
            if invalid:
                invalid_count[tag] += 1
            kw = g.get("gold_answer_keywords") or []
            if invalid or ans is None:
                # 无效生成不计入准确率分母，不算答错
                row[f"cite_{low}_doc_ok"] = None
                row[f"cite_{low}_section_ok"] = None
                row[f"keyword_correct_{low}"] = None
            else:
                cite = citation_accuracy(
                    [c.to_dict() for c in ans.citations],
                    g.get("gold_doc_ids") or [],
                    g.get("gold_sections") or [],
                )
                row[f"cite_{low}_doc_ok"] = cite["doc_ok"]
                row[f"cite_{low}_section_ok"] = cite["section_ok"]
                row[f"keyword_correct_{low}"] = is_keyword_correct(ans.answer or "", kw)
            row[f"latency_{low}"] = round(
                (ans.retrieval or {}).get("rerank_latency_ms") or 0.0, 1
            )
            row[f"answer_{low}"] = (ans.answer or "").replace("\n", " ")[:300] if ans else ""
            row[f"gen_{low}"] = meta
            row[f"invalid_generation_{low}"] = invalid
        rows.append(row)
        print(f"[answer] {i}/{len(sample_q)} {qid} cost≈{cost_estimate:.3f} 元")

    def _rate(rows_: List[Dict[str, Any]], key: str) -> float:
        vals = [r[key] for r in rows_ if r.get(key) is not None]
        return round(sum(float(v) for v in vals) / len(vals), 4) if vals else 0.0

    def _denom(rows_: List[Dict[str, Any]], key: str) -> int:
        return sum(1 for r in rows_ if r.get(key) is not None)

    summary = {
        "sample": len(sample_q),
        "seed": SEED,
        "max_generations": MAX_ANSWER_GENERATIONS,
        "generations_used": generations,
        "budget_stop_yuan": COST_STOP_YUAN,
        "budget_stopped": budget_stopped,
        "estimated_cost_yuan": round(cost_estimate, 4),
        "cost_by_model_yuan": {k: round(v, 4) for k, v in cost_tot.items()},
        "tokens_by_model": token_tot,
        "invalid_generation": invalid_count,
        "retry_count": retry_count,
        "A_model": MODEL_A,
        "B_model": MODEL_B,
        "A_cite_doc": _rate(rows, "cite_a_doc_ok"),
        "B_cite_doc": _rate(rows, "cite_b_doc_ok"),
        "A_cite_section": _rate(rows, "cite_a_section_ok"),
        "B_cite_section": _rate(rows, "cite_b_section_ok"),
        "A_keyword_acc": _rate(rows, "keyword_correct_a"),
        "B_keyword_acc": _rate(rows, "keyword_correct_b"),
        "A_cite_doc_n": _denom(rows, "cite_a_doc_ok"),
        "B_cite_doc_n": _denom(rows, "cite_b_doc_ok"),
        "delta_cite_doc_B_minus_A": round(
            _rate(rows, "cite_b_doc_ok") - _rate(rows, "cite_a_doc_ok"), 4
        ),
        "delta_cite_section_B_minus_A": round(
            _rate(rows, "cite_b_section_ok") - _rate(rows, "cite_a_section_ok"), 4
        ),
        "A_rerank_latency": _summary([float(r["latency_a"]) for r in rows if r.get("latency_a")]),
        "B_rerank_latency": _summary([float(r["latency_b"]) for r in rows if r.get("latency_b")]),
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "summary": summary,
        "rows": rows,
    }
    (OUT_DIR / "answer_ab.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return payload


# --------------------------------------------------------------------------- #
# 阶段 3：固定/生成开销拆分
# --------------------------------------------------------------------------- #


def run_overhead(retrieval: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    baseline = json.loads(LATENCY_BASELINE.read_text(encoding="utf-8"))
    s = baseline["summary"]
    recall = s["recall_server_ms"]["p50_ms"]
    rerank_base = s["rerank_server_ms"]["p50_ms"]
    ready = s["ready_ms"]["p50_ms"]
    ttft = s["first_token_ms"]["p50_ms"]
    total = s["answer_total_ms"]["p50_ms"]

    # 优化后重排 p50：优先取 A_combined 实测；缺失则回退 A_baseline
    def _rerank_p50(variant: str) -> Optional[float]:
        if retrieval and retrieval.get("variants"):
            v = retrieval["variants"].get(variant)
            if v and v.get("rerank_latency", {}).get("p50_ms"):
                return v["rerank_latency"]["p50_ms"]
        return None

    def split(recall_ms: float, rerank_ms: float, label: str) -> Dict[str, Any]:
        fixed = recall_ms + rerank_ms
        prefill = max(0.0, ttft - ready)  # 首字前的生成前开销（prefill）
        output = max(0.0, total - ttft)
        return {
            "stage": label,
            "recall_p50_ms": round(recall_ms, 1),
            "rerank_p50_ms": round(rerank_ms, 1),
            "fixed_p50_ms": round(fixed, 1),
            "prefill_p50_ms": round(prefill, 1),
            "output_p50_ms": round(output, 1),
            "generation_p50_ms": round(prefill + output, 1),
            "total_p50_ms": round(ready + prefill + output, 1),
            "fixed_share": round(fixed / (fixed + prefill + output), 4),
            "generation_share": round((prefill + output) / (fixed + prefill + output), 4),
        }

    rows = [split(recall, rerank_base, "现状（Qwen3-Reranker-8B）")]
    combined_rerank = _rerank_p50("A_combined")
    if combined_rerank:
        rows.append(split(recall, combined_rerank, "工程优化后（A_combined：截断512+并发分批）"))
    bge_rerank = _rerank_p50("B_baseline")
    if bge_rerank:
        rows.append(split(recall, bge_rerank, "若切 bge-reranker-v2-m3（检索侧实测）"))

    result = {
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "baseline_source": str(LATENCY_BASELINE),
        "optimized_variant": "A_combined",
        "rows": rows,
        "note": "固定开销=召回+重排；生成开销=prefill(首字前)+输出(首字后)。"
                "生成侧未改动，优化后 prefill/输出沿用基线实测值。",
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "overhead_split.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return result


# --------------------------------------------------------------------------- #
# 阶段 4：重排分数标度对照（纯检索，不调生成模型）
# --------------------------------------------------------------------------- #

SCANNED_DOC_DIR = ROOT / "data" / "ocr"


def _scanned_doc_ids() -> set:
    """离线 OCR 产物目录下的文档即扫描件（目录名即 doc_id）。"""
    if not SCANNED_DOC_DIR.exists():
        return set()
    return {
        p.name
        for p in SCANNED_DOC_DIR.iterdir()
        if p.is_dir() and not p.name.startswith("_")
    }


def _rank_scores(
    cands: List[Dict[str, Any]], reranker: Any, query: str
) -> Tuple[List[float], float, str, int, bool]:
    texts = [c["rerank_text"] for c in cands]
    res = reranker.rerank(query, texts, top_n=len(texts))
    scores = [round(s, 6) for _, s in res.order]
    return scores, res.latency_ms, res.model, res.tokens, res.degraded


def run_score_scale(sample: int = 30) -> Dict[str, Any]:
    """同一批 top-20 候选分别用 A/B 重排，导出 top-6 原始重排分，对照两模型分数标度。

    不调用生成模型；门槛 ``evidence_min_score=0.30`` 只读不改。
    """
    from app.core.embedder import build_embedder
    from app.core.vector_store import ChromaVectorStore

    dataset = load_dataset(str(DATASET))
    gold = _load_gold(GOLD)
    scanned = _scanned_doc_ids()

    def _is_scanned(q: Dict[str, Any]) -> bool:
        g = gold.get(str(q["id"]), {})
        return any(d in scanned for d in (g.get("gold_doc_ids") or []))

    ans = [q for q in dataset if q.get("answerable", True)]
    una = [q for q in dataset if not q.get("answerable", True)]
    rng = random.Random(SEED)
    rng.shuffle(ans)
    rng.shuffle(una)

    n_ans = min(24, len(ans))
    n_una = max(0, min(len(una), sample - n_ans))
    # 可答题：扫描件优先取 4 题，其余按题型轮转补齐，保证难度分层
    picked: List[Dict[str, Any]] = [q for q in ans if _is_scanned(q)][:4]
    rest = [q for q in ans if q not in picked]
    by_type: Dict[str, List[Dict[str, Any]]] = {}
    for q in rest:
        by_type.setdefault(q.get("type", "other"), []).append(q)
    type_order = [
        "single_doc_factual", "chapter_locate", "cross_doc_compare",
        "single_doc_process", "single_doc_specific",
    ]
    queues = [by_type.get(t, []) for t in type_order]
    while len(picked) < n_ans:
        progressed = False
        for qq in queues:
            if qq:
                picked.append(qq.pop(0))
                progressed = True
                if len(picked) >= n_ans:
                    break
        if not progressed:
            break
    picked += una[:n_una]

    embedder = build_embedder()
    vector_store = ChromaVectorStore()
    cached: Dict[str, List[Dict[str, Any]]] = {}
    for q in picked:
        emb = embedder.embed_query(str(q["question"] or ""))
        cands = vector_store.search(
            collection_name=COLLECTION, query_embedding=emb, top_k=TOP_K
        )
        cached[str(q["id"])] = [_to_candidate(c) for c in cands]

    reranker_a = make_reranker("A_baseline")
    reranker_b = make_reranker("B_baseline")

    rows: List[Dict[str, Any]] = []
    for q in picked:
        qid = str(q["id"])
        cands = cached[qid]
        sa, ms_a, ma, ta, da = _rank_scores(cands, reranker_a, str(q["question"]))
        sb, ms_b, mb, tb, db = _rank_scores(cands, reranker_b, str(q["question"]))
        rows.append({
            "id": qid,
            "type": q.get("type"),
            "answerable": bool(q.get("answerable", True)),
            "scanned": _is_scanned(q),
            "n_candidates": len(cands),
            "scores_a": sa,
            "scores_b": sb,
            "rank1_a": sa[0] if sa else None,
            "rank6_a": sa[5] if len(sa) >= 6 else None,
            "rank1_b": sb[0] if sb else None,
            "rank6_b": sb[5] if len(sb) >= 6 else None,
            "rerank_ms_a": round(ms_a, 1),
            "rerank_ms_b": round(ms_b, 1),
            "degraded_a": bool(da),
            "degraded_b": bool(db),
        })

    def _col(tag: str, rank: int) -> List[float]:
        out = []
        for r in rows:
            v = r[f"scores_{tag}"]
            if len(v) >= rank:
                out.append(float(v[rank - 1]))
        return out

    def _dist(xs: List[float]) -> Dict[str, Any]:
        if not xs:
            return {"n": 0}
        return {
            "n": len(xs),
            "p10": round(_pct(xs, 0.10) or 0.0, 4),
            "p50": round(_pct(xs, 0.50) or 0.0, 4),
            "p90": round(_pct(xs, 0.90) or 0.0, 4),
            "mean": round(statistics.fmean(xs), 4),
        }

    def _model_block(tag: str) -> Dict[str, Any]:
        r1, r6 = _col(tag, 1), _col(tag, 6)
        return {
            "rank1": _dist(r1),
            "rank6": _dist(r6),
            "n_rank6_below_gate": sum(1 for v in r6 if v < GATE),
            "n_rank1_below_gate": sum(1 for v in r1 if v < GATE),
        }

    a_block, b_block = _model_block("a"), _model_block("b")

    paired6 = [
        float(r["rank6_b"]) - float(r["rank6_a"])
        for r in rows if r["rank6_a"] is not None and r["rank6_b"] is not None
    ]
    d_p50 = round(
        (b_block["rank6"].get("p50") or 0.0) - (a_block["rank6"].get("p50") or 0.0), 4
    )
    med_delta = round(statistics.median(paired6), 4) if paired6 else 0.0
    n_b_gt = sum(1 for d in paired6 if d > 0.005)
    n_b_lt = sum(1 for d in paired6 if d < -0.005)
    n_tie = len(paired6) - n_b_gt - n_b_lt

    # 判定：① 重合（|p50 差|<0.02）；② B 系统性偏低（p50 差 ≤ −0.02）；③ B 系统性偏高
    if abs(d_p50) < 0.02:
        verdict = "① 分布几乎重合（rank6 p50 差 <0.02），0.30 无需重标定"
    elif d_p50 <= -0.02:
        verdict = "② B 系统性偏低：切换必须同时重标定 evidence_min_score（冻结值，需拍板）"
    else:
        verdict = "③ B 系统性偏高：需评估弱证据被放行风险，用不可答 29 题跑证据闸"

    def _breakdown(pred: str) -> Dict[str, Any]:
        sub = [r for r in rows if pred(r)]
        out = {}
        for tag in ("a", "b"):
            r6 = [float(r[f"rank6_{tag}"]) for r in sub if r[f"rank6_{tag}"] is not None]
            out[tag] = {"n": len(r6), "rank6_p50": round(_pct(r6, 0.5) or 0.0, 4),
                        "n_below_gate": sum(1 for v in r6 if v < GATE)}
        return out

    summary = {
        "sample": len(rows),
        "seed": SEED,
        "gate": GATE,
        "scanned_doc_ids": sorted(scanned),
        "n_scanned": sum(1 for r in rows if r["scanned"]),
        "n_unanswerable": sum(1 for r in rows if not r["answerable"]),
        "A": a_block,
        "B": b_block,
        "paired_rank6_delta": {
            "median": med_delta,
            "p50_B_minus_A": d_p50,
            "n_B_gt_A": n_b_gt,
            "n_B_lt_A": n_b_lt,
            "n_tie": n_tie,
        },
        "by_scanned": {
            "true": _breakdown(lambda r: r["scanned"]),
            "false": _breakdown(lambda r: not r["scanned"]),
        },
        "by_answerable": {
            "true": _breakdown(lambda r: r["answerable"]),
            "false": _breakdown(lambda r: not r["answerable"]),
        },
        "verdict": verdict,
    }
    payload = {
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "collection": COLLECTION,
        "top_k": TOP_K,
        "rerank_top_k": RERANK_TOP_K,
        "summary": summary,
        "rows": rows,
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "score_scale.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return payload


def main() -> int:
    ap = argparse.ArgumentParser(description="P7 重排 A/B 与时延优化评测")
    ap.add_argument("--stage", choices=["retrieval", "answer", "overhead", "score_scale", "all"], default="retrieval")
    ap.add_argument("--limit", type=int, default=0, help="检索阶段只跑前 N 题（调试）")
    ap.add_argument("--sample", type=int, default=40, help="答案侧小样本题数")
    args = ap.parse_args()

    retrieval: Optional[Dict[str, Any]] = None
    if args.stage in ("retrieval", "all"):
        retrieval = run_retrieval(limit=args.limit)
    if args.stage in ("answer", "all"):
        run_answer(sample=args.sample)
    if args.stage in ("score_scale",):
        run_score_scale(sample=30)
    if args.stage in ("overhead", "all"):
        if retrieval is None and (OUT_DIR / "retrieval_ab.json").exists():
            retrieval = json.loads((OUT_DIR / "retrieval_ab.json").read_text(encoding="utf-8"))
        run_overhead(retrieval)
    print(f"[P7] 产物目录：{OUT_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
