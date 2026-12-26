"""实验组定义与批跑：E1 / E3 / E4 / E5（+ 阈值扫描）

产物目录：``eval/results/{run_id}/``
- ``metrics.json``：聚合指标 + 配置 + 环境信息
- ``per_question.csv``：逐题明细（检索指标 / 答案侧判定 / 时延）
- ``predictions.jsonl``：原始排序与答案（便于复核与失败样本分析）
- ``report.md``：该 run 的单页摘要

设计要点：
- **检索指标不过门槛**（门槛只决定"送不送进 prompt / 要不要拒答"），因此
  Recall@k / MRR / nDCG@k 反映纯排序质量，E3 的三档阈值不会污染它们；
- 门槛影响的是 ``kept`` 数量、拒答率与答案准确率，单独列在答案侧指标里；
- 所有数值都来自真实调用，不做任何平滑或补值。
"""
from __future__ import annotations

import csv
import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from eval.metrics import (
    DEFAULT_KS,
    answer_side_metrics,
    average_metrics,
    citation_accuracy,
    evaluate_ranking,
    is_keyword_correct,
    keyword_coverage,
    looks_refusal,
)
from eval.retrieval import RankOutcome, RetrievalConfig, RetrievalScorer

RESULTS_DIR = Path("eval/results")


# --------------------------------------------------------------------------- #
# 实验组
# --------------------------------------------------------------------------- #


@dataclass
class RunSpec:
    """一次 run 的定义"""

    run_id: str
    group: str
    cfg: RetrievalConfig
    answer_mode: str = "full"  # full | retrieval
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "group": self.group,
            "answer_mode": self.answer_mode,
            "note": self.note,
            "config": self.cfg.summary(),
        }


def build_runs(
    group: str,
    collection: str = "thesis_bge_m3",
    collection_800: str = "thesis_bge_m3_c800",
    collection_e5: str = "thesis_qwen3",
    answer_mode: str = "full",
    ks: Sequence[int] = DEFAULT_KS,
) -> List[RunSpec]:
    """把 ``--group`` 展开成具体 run 列表

    - E1：关键词重排基线 vs Qwen3-Reranker-8B（其余参数同线上）
    - E3：证据门槛三档 0.30 / 0.35 / 0.40（同一检索配置）
    - E4：chunk_size 500/800 × top_k 3/5/6 正交（top_k 指 rerank_top_k）
    - E5：换 Qwen3-Embedding-8B 库（同 E4 主配置），需先建库
    """
    groups = [g.strip().upper() for g in group.split(",") if g.strip()]
    runs: List[RunSpec] = []
    base = dict(top_k=20, rerank_top_k=6, gate=0.35)

    if "E1" in groups:
        runs.append(
            RunSpec(
                run_id="E1_keyword_rerank",
                group="E1",
                cfg=RetrievalConfig(
                    name="E1-keyword", collection=collection, rerank_mode="keyword", **base
                ),
                answer_mode=answer_mode,
                note="关键词重合重排基线（0.7*向量 + 0.3*关键词），无外部重排调用",
            )
        )
        runs.append(
            RunSpec(
                run_id="E1_qwen3_rerank",
                group="E1",
                cfg=RetrievalConfig(
                    name="E1-rerank", collection=collection, rerank_mode="semantic", **base
                ),
                answer_mode=answer_mode,
                note="Qwen/Qwen3-Reranker-8B 语义重排",
            )
        )

    if "E3" in groups:
        for gate in (0.30, 0.35, 0.40):
            runs.append(
                RunSpec(
                    run_id=f"E3_gate_{int(gate * 100):03d}",
                    group="E3",
                    cfg=RetrievalConfig(
                        name=f"E3-gate{gate}",
                        collection=collection,
                        rerank_mode="semantic",
                        top_k=20,
                        rerank_top_k=6,
                        gate=gate,
                    ),
                    answer_mode=answer_mode,
                    note=f"证据门槛 {gate}（线上冻结值 0.35）",
                )
            )

    if "E4" in groups:
        for chunk_size, coll in ((500, collection), (800, collection_800)):
            for top_k in (3, 5, 6):
                runs.append(
                    RunSpec(
                        run_id=f"E4_c{chunk_size}_k{top_k}",
                        group="E4",
                        cfg=RetrievalConfig(
                            name=f"E4-c{chunk_size}-k{top_k}",
                            collection=coll,
                            rerank_mode="semantic",
                            top_k=20,
                            rerank_top_k=top_k,
                            gate=0.35,
                        ),
                        answer_mode=answer_mode,
                        note=f"chunk_size={chunk_size} × 证据条数 {top_k}",
                    )
                )

    if "E5" in groups:
        runs.append(
            RunSpec(
                run_id="E5_qwen3_embedding",
                group="E5",
                cfg=RetrievalConfig(
                    name="E5-qwen3-embed",
                    collection=collection_e5,
                    rerank_mode="semantic",
                    **base,
                ),
                answer_mode=answer_mode,
                note="Qwen/Qwen3-Embedding-8B 建库 + 同 E4 主配置",
            )
        )
    return runs


def build_cross_doc_runs(
    base_run_id: str = "E4_c500_k6",
    collection: str = "thesis_bge_m3",
    answer_mode: str = "full",
) -> List[RunSpec]:
    """阶段4.1 / A2：把基线 run 复用一份配置，只打开跨文档分组通道

    run_id 用 ``<base>_xdoc``，与基线同 collection / top_k / gate，
    唯一差别是 ``cross_doc="auto"``——这样对比表能把通道的净效果单独摘出来。
    """
    return [
        RunSpec(
            run_id=f"{base_run_id}_xdoc",
            group="E6",
            cfg=RetrievalConfig(
                name="E6-cross-doc",
                collection=collection,
                rerank_mode="semantic",
                top_k=20,
                rerank_top_k=6,
                gate=0.35,
                cross_doc="auto",
                cross_doc_per_doc_k=3,
                cross_doc_candidates_per_doc=10,
                compare_min_score=0.35,
            ),
            answer_mode=answer_mode,
            note="跨文档对比独立通道（分组召回 + 组内重排 + 组间合并）",
        )
    ]


class AnswerRunner:
    """用线上链路回答一个问题，可覆盖检索超参（top_k / rerank_top_k / gate）"""

    def __init__(self) -> None:
        from app.core.rag_engine import RAGEngine

        self.engine = RAGEngine()
        self._ttft_cache: Dict[str, float] = {}

    def apply(self, cfg: RetrievalConfig) -> None:
        from app.core.langchain_retriever import build_langchain_retriever

        reranker = None
        if cfg.rerank_mode == "semantic":
            reranker = self.engine.reranker
            if reranker is None:
                from app.core.reranker import build_reranker

                reranker = build_reranker()
        from app.config import get_settings

        settings = get_settings()
        self.engine.lc_retriever = build_langchain_retriever(
            vector_store=self.engine.vector_store,
            embedder=self.engine.embedder,
            reranker=reranker,
            top_k=cfg.top_k,
            rerank_top_k=cfg.rerank_top_k,
            evidence_min_score=cfg.gate,
            rerank_include_section_path=cfg.include_section_path,
            evidence_min_score_by_branch=settings.evidence_min_score_by_branch,
            section_index=getattr(self.engine, "section_index", None),
            section_recall_enabled=settings.p7_section_recall_enabled,
            section_recall_top_n=settings.p7_section_recall_top_n,
            section_title_boost=settings.p7_section_title_boost,
        )

    def answer(self, question: str, collection: str) -> Dict[str, Any]:
        started = time.perf_counter()
        result = self.engine.query(question=question, collection=collection)
        latency_ms = (time.perf_counter() - started) * 1000
        return {
            "answer": result.answer,
            "no_context": bool(result.no_context),
            "refused_by": getattr(result, "refused_by", "none"),
            "citations": [c.to_dict() for c in result.citations],
            "retrieval": result.retrieval or {},
            "verification": result.verification or {},
            "latency_ms": round(latency_ms, 1),
        }

    def first_token_ms(self, question: str, collection: str) -> Optional[float]:
        """流式取首 token 延迟（样本用，成本等于一次正常回答）"""
        started = time.perf_counter()
        try:
            for event in self.engine.query_stream(
                question=question, collection=collection
            ):
                if event.get("type") == "delta":
                    return round((time.perf_counter() - started) * 1000, 1)
        except Exception:  # pragma: no cover - 流式失败不影响主结果
            return None
        return None


# --------------------------------------------------------------------------- #
# 单 run 执行
# --------------------------------------------------------------------------- #


def _env_info() -> Dict[str, Any]:
    """记录本次 run 的模型与环境（论文可复现所需）"""
    try:
        from app.config import get_settings

        s = get_settings()
        return {
            "embedding_model": s.embedding_model,
            "embedding_dimension": s.embedding_dimension,
            "llm_model": s.llm_model,
            "rerank_model": s.rerank_model if s.rerank_enabled else "disabled",
            "chunk_size": s.chunk_size,
            "chunk_overlap": s.chunk_overlap,
            "retrieval_top_k": s.retrieval_top_k,
            "evidence_min_score": s.evidence_min_score,
        }
    except Exception:  # pragma: no cover
        return {}


def _csv_row(
    question: Dict[str, Any],
    gold: Dict[str, Any],
    rank: RankOutcome,
    chunk_metrics: Dict[str, float],
    section_metrics: Dict[str, float],
    answer: Optional[Dict[str, Any]],
    cfg: RetrievalConfig,
    ks: Sequence[int],
) -> Dict[str, Any]:
    row: Dict[str, Any] = {
        "id": question.get("id"),
        "type": question.get("type"),
        "answerable": bool(question.get("answerable", True)),
        "question": question.get("question"),
        "gold_doc_ids": ";".join(gold.get("gold_doc_ids") or []),
        "gold_chunk_ids": ";".join(gold.get("gold_chunk_ids") or []),
        "gold_section_titles": ";".join(gold.get("gold_sections") or []),
        "retrieved_top6": ";".join(rank.ranked_chunk_ids[:6]),
        "kept_after_gate": len(rank.kept),
        "candidates": rank.candidates,
        "rerank_model": rank.rerank_model,
        "retrieve_ms": round(rank.retrieve_ms, 1),
        "rerank_ms": round(rank.rerank_ms, 1),
    }
    for k in ks:
        row[f"chunk_hit@{k}"] = chunk_metrics.get(f"hit@{k}")
        row[f"chunk_recall@{k}"] = chunk_metrics.get(f"recall@{k}")
        row[f"chunk_ndcg@{k}"] = chunk_metrics.get(f"ndcg@{k}")
        row[f"section_hit@{k}"] = section_metrics.get(f"hit@{k}")
        row[f"section_recall@{k}"] = section_metrics.get(f"recall@{k}")
        row[f"section_ndcg@{k}"] = section_metrics.get(f"ndcg@{k}")
    row["chunk_first_rank"] = chunk_metrics.get("first_rank")
    row["section_first_rank"] = section_metrics.get("first_rank")
    row["chunk_mrr"] = chunk_metrics.get("mrr")
    row["section_mrr"] = section_metrics.get("mrr")

    if answer is not None:
        kw = question.get("gold_answer_keywords") or []
        row["no_context"] = bool(answer.get("no_context"))
        verdict = str(answer.get("refused_by") or "")
        if verdict not in ("gate", "answer", "none"):
            verdict = "gate" if answer.get("no_context") else (
                "answer" if looks_refusal(answer.get("answer") or "") else "none"
            )
        row["refused_by"] = verdict
        row["refused"] = verdict != "none"
        row["answer"] = (answer.get("answer") or "").replace("\n", " ")[:500]
        row["keyword_coverage"] = round(keyword_coverage(answer.get("answer") or "", kw), 4)
        row["keyword_correct"] = is_keyword_correct(answer.get("answer") or "", kw)
        cite = citation_accuracy(
            answer.get("citations") or [],
            gold.get("gold_doc_ids") or [],
            gold.get("gold_sections") or [],
        )
        row["cite_doc_ok"] = cite["doc_ok"]
        row["cite_section_ok"] = cite["section_ok"]
        row["citation_count"] = len(answer.get("citations") or [])
        row["latency_ms"] = answer.get("latency_ms")
        meta = answer.get("retrieval") or {}
        row["gate_threshold"] = meta.get("gate_threshold")
        row["evidence_max_score"] = meta.get("evidence_max_score")
        if answer.get("first_token_ms"):
            row["first_token_ms"] = answer["first_token_ms"]
    return row


def run_one(
    spec: RunSpec,
    dataset: Sequence[Dict[str, Any]],
    gold_by_id: Dict[str, Dict[str, Any]],
    scorer: RetrievalScorer,
    answer_runner: Optional[AnswerRunner],
    ks: Sequence[int] = DEFAULT_KS,
    limit: Optional[int] = None,
    first_token_sample: int = 0,
    verbose: bool = True,
    judge: Optional[Any] = None,
    judge_sample: int = 0,
) -> Dict[str, Any]:
    rows: List[Dict[str, Any]] = []
    predictions: List[Dict[str, Any]] = []
    section_metric_rows: List[Dict[str, Any]] = []
    chunk_metric_rows: List[Dict[str, Any]] = []
    started = time.perf_counter()

    if answer_runner is not None:
        answer_runner.apply(spec.cfg)

    questions = list(dataset)
    if limit:
        questions = questions[:limit]

    for i, q in enumerate(questions, start=1):
        qid = str(q.get("id"))
        gold = gold_by_id.get(qid) or {}
        rank = scorer.rank(str(q.get("question") or ""), spec.cfg)
        chunk_m = evaluate_ranking(
            rank.ranked_chunk_ids, gold.get("gold_chunk_ids") or [], ks
        ) if gold.get("gold_chunk_ids") else {}
        section_m = evaluate_ranking(
            rank.ranked_section_keys, gold.get("gold_section_keys") or [], ks
        ) if gold.get("gold_section_keys") else {}

        answer = None
        if answer_runner is not None:
            answer = answer_runner.answer(str(q.get("question") or ""), spec.cfg.collection)
            if first_token_sample and i <= first_token_sample:
                ttft = answer_runner.first_token_ms(
                    str(q.get("question") or ""), spec.cfg.collection
                )
                if ttft:
                    answer["first_token_ms"] = ttft

        row = _csv_row(q, gold, rank, chunk_m, section_m, answer, spec.cfg, ks)
        # LLM 双评仲裁（可抽样）：前 judge_sample 道可答题
        if (
            judge is not None
            and answer is not None
            and judge_sample
            and q.get("answerable", True)
            and sum(1 for r in rows if r.get("answerable") and "llm_judge_score" in r)
            < judge_sample
        ):
            verdict = judge.judge(str(q.get("gold_answer") or ""), str(answer.get("answer") or ""))
            row["llm_judge_score"] = verdict["score"]
            row["llm_judge_arbitrated"] = verdict["arbitrated"]
            row["llm_judge_reason"] = verdict["reason"]
        rows.append(row)
        if q.get("answerable", True):
            section_metric_rows.append({"answerable": True, **section_m})
            chunk_metric_rows.append({"answerable": True, **chunk_m})
        predictions.append(
            {
                "id": qid,
                "config": spec.cfg.summary(),
                "ranked": [c.to_dict() for c in rank.ranked],
                "kept": [c.to_dict() for c in rank.kept],
                "answer": answer,
            }
        )
        if verbose:
            mark = ""
            if gold.get("gold_chunk_ids"):
                mark = f"hit@6={chunk_m.get('hit@6')}"
            print(f"  [{i}/{len(questions)}] {qid} {mark} kept={len(rank.kept)}")

    elapsed_s = time.perf_counter() - started

    metrics: Dict[str, Any] = {
        "run_id": spec.run_id,
        "group": spec.group,
        "config": spec.cfg.summary(),
        "answer_mode": spec.answer_mode,
        "n_questions": len(rows),
        "elapsed_s": round(elapsed_s, 1),
        "retrieval_section": average_metrics(section_metric_rows, ks),
        "retrieval_chunk": average_metrics(chunk_metric_rows, ks),
    }
    if answer_runner is not None:
        metrics["answer_side"] = answer_side_metrics(rows)
        kept = [int(r["kept_after_gate"]) for r in rows]
        metrics["answer_side"]["avg_kept_after_gate"] = round(
            sum(kept) / len(kept), 2
        ) if kept else 0.0
        judged = [r for r in rows if "llm_judge_score" in r]
        if judged:
            metrics["answer_side"]["llm_judge_accuracy"] = round(
                sum(float(r["llm_judge_score"]) for r in judged) / len(judged), 4
            )
            metrics["answer_side"]["llm_judge_n"] = float(len(judged))
            metrics["answer_side"]["llm_judge_arbitrated"] = float(
                sum(1 for r in judged if r.get("llm_judge_arbitrated"))
            )
    return {"rows": rows, "predictions": predictions, "metrics": metrics}


def write_run(
    spec: RunSpec,
    result: Dict[str, Any],
    out_root: Path = RESULTS_DIR,
) -> Path:
    run_dir = out_root / spec.run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    payload = dict(result["metrics"])
    payload["generated_at"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    payload["env"] = _env_info()
    (run_dir / "metrics.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    rows = result["rows"]
    if rows:
        with open(run_dir / "per_question.csv", "w", encoding="utf-8-sig", newline="") as fp:
            writer = csv.DictWriter(fp, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)

    with open(run_dir / "predictions.jsonl", "w", encoding="utf-8") as fp:
        for p in result["predictions"]:
            fp.write(json.dumps(p, ensure_ascii=False) + "\n")

    (run_dir / "report.md").write_text(_run_report(payload), encoding="utf-8")
    return run_dir


def _fmt(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def _run_report(payload: Dict[str, Any]) -> str:
    cfg = payload.get("config") or {}
    lines = [
        f"# 评估 run：{payload.get('run_id')}",
        "",
        f"- 组别：{payload.get('group')}",
        f"- 配置：`{json.dumps(cfg, ensure_ascii=False)}`",
        f"- 题数：{payload.get('n_questions')}；answer_mode：{payload.get('answer_mode')}",
        f"- 耗时：{payload.get('elapsed_s')} s",
        "",
        "## 章节级检索指标",
        "",
        "| 指标 | 值 |",
        "|---|---|",
    ]
    for k, v in (payload.get("retrieval_section") or {}).items():
        lines.append(f"| {k} | {_fmt(v)} |")
    lines += ["", "## chunk 级检索指标", "", "| 指标 | 值 |", "|---|---|"]
    for k, v in (payload.get("retrieval_chunk") or {}).items():
        lines.append(f"| {k} | {_fmt(v)} |")
    if payload.get("answer_side"):
        lines += ["", "## 答案侧指标", "", "| 指标 | 值 |", "|---|---|"]
        for k, v in payload["answer_side"].items():
            lines.append(f"| {k} | {_fmt(v)} |")
    return "\n".join(lines) + "\n"