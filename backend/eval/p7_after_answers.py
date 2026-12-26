# -*- coding: utf-8 -*-
"""P7 after 全量答案回归（线上链路，含多文档合并救援；断点续跑）

在 ``backend/`` 目录运行：

    python -m eval.p7_after_answers            # 193 题全量
    python -m eval.p7_after_answers --limit 12 # 调试

产物（``eval/results/p7_after_answers/``）：
- ``answer_rows.jsonl``：逐题答案、拒答判定、救援诊断、引用、生成元数据（可续跑）
- ``summary.json``：两套口径拒答/误拒、P6 vs P7 逐题 diff、无效生成计数、usage 与费用

口径与历史归档一致：
- 含扫描件：164 可答 / 29 不可答；不含扫描件：137 / 24；
- 不可答判拒答 = refused_by ∈ {gate, answer}；可答误拒 = refused_by != none；
- ``invalid_generation_failed``（空正文/截断重试仍失败）不计入误拒或答错，单独计数；
- 不换模型、不改标签、不调 evidence_min_score（0.30 冻结）。
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any, Dict, List

from app.config import get_settings
from eval.metrics import is_keyword_correct, keyword_coverage, looks_refusal
from eval.retrieval import RetrievalConfig
from eval.runner import AnswerRunner

ROOT = Path(__file__).resolve().parents[1]
QA = ROOT / "eval/datasets/eval_qa_all.jsonl"
GOLD = ROOT / "eval/datasets/gold_chunks_all.jsonl"
CACHE = ROOT / "eval/results/three_stage/evidence_cache.jsonl"
P6_BASELINE = ROOT / "eval/results/three_stage/baseline_rows.jsonl"
OUT_DIR = ROOT / "eval/results/p7_after_answers"
OUT = OUT_DIR / "answer_rows.jsonl"

# 费用估算口径（与 eval/judge_clients.py 一致，deepseek-flash）
INPUT_PRICE_PER_M = 2.0
OUTPUT_PRICE_PER_M = 8.0
COST_STOP_CNY = 4.0  # 累计触 4 元停下报数，预算上限 5 元

FOCUS_FALSE_REFUSED = ["Q039", "Q071", "Q074", "Q078"]
RISK_UNANSWERABLE = ["N052", "N053", "N054", "N055", "N056", "N057", "S16", "S32"]


def _load_jsonl(p: Path) -> List[Dict[str, Any]]:
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def _scanned_map() -> Dict[str, bool]:
    return {row["id"]: bool(row.get("scanned")) for row in _load_jsonl(CACHE)}


def _p6_map() -> Dict[str, Dict[str, Any]]:
    return {row["id"]: row for row in _load_jsonl(P6_BASELINE)}


def _verdict(ans: Dict[str, Any]) -> str:
    verdict = str(ans.get("refused_by") or "")
    if verdict not in ("gate", "answer", "none"):
        verdict = "gate" if ans.get("no_context") else (
            "answer" if looks_refusal(ans.get("answer") or "") else "none"
        )
    return verdict


def _gen_meta(ans: Dict[str, Any]) -> Dict[str, Any]:
    """从核验结果取生成元数据（finish_reason / reasoning_tokens / body_len / 旗标）"""
    gen = (ans.get("verification") or {}).get("generation") or {}
    return {
        "finish_reason": gen.get("finish_reason"),
        "reasoning_tokens": int(gen.get("reasoning_tokens") or 0),
        "body_len": int(gen.get("body_len") or 0),
        "attempts": int(gen.get("attempts") or 1),
        "generation_flag": gen.get("generation_flag") or "unknown",
    }


def _cost(usage: Dict[str, int]) -> float:
    return round(
        usage.get("input_tokens", 0) / 1e6 * INPUT_PRICE_PER_M
        + usage.get("output_tokens", 0) / 1e6 * OUTPUT_PRICE_PER_M, 4)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 题（调试）")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    qa = {row["id"]: row for row in _load_jsonl(QA)}
    gold = {row["id"]: row for row in _load_jsonl(GOLD)}
    scanned = _scanned_map()
    p6 = _p6_map()
    ids = list(qa.keys())
    if args.limit:
        ids = ids[: args.limit]

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    existing: Dict[str, Dict[str, Any]] = {}
    if OUT.exists():
        for line in OUT.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                existing[row["id"]] = row

    runner = AnswerRunner()
    runner.apply(RetrievalConfig(
        name="p7-after", collection=get_settings().default_collection,
        top_k=20, rerank_top_k=6, gate=get_settings().evidence_min_score,
        rerank_mode="semantic",
    ))

    rows: List[Dict[str, Any]] = list(existing.values())
    done = set(existing)
    t0 = time.perf_counter()
    cost_stopped = False

    for qid in ids:
        if qid in done:
            continue
        usage = getattr(runner.engine._chain, "usage", {})
        if _cost(usage) >= COST_STOP_CNY:
            cost_stopped = True
            print(f"[abort] 累计费用 {_cost(usage)} 元 ≥ {COST_STOP_CNY}，停止，剩余题目未跑")
            break

        q = qa[qid]
        g = gold.get(qid, {})
        started = time.perf_counter()
        ans = runner.answer(str(q["question"]), get_settings().default_collection)
        latency_ms = (time.perf_counter() - started) * 1000
        verdict = _verdict(ans)
        kw = q.get("gold_answer_keywords") or []
        retrieval = ans.get("retrieval") or {}
        gen = _gen_meta(ans)
        row: Dict[str, Any] = {
            "id": qid,
            "type": q.get("type"),
            "answerable": bool(q.get("answerable", True)),
            "scanned": scanned.get(qid, False),
            "question": q["question"],
            "gold_doc_ids": g.get("gold_doc_ids") or [],
            "refused_by": verdict,
            "no_context": bool(ans.get("no_context")),
            "keyword_coverage": round(keyword_coverage(ans.get("answer") or "", kw), 4),
            "keyword_correct": is_keyword_correct(ans.get("answer") or "", kw),
            "citation_count": len(ans.get("citations") or []),
            "citations": ans.get("citations") or [],
            "rescue": retrieval.get("p7_rescue"),
            "rescue_cross_doc": retrieval.get("cross_doc", False),
            "latency_ms": round(latency_ms, 1),
            "answer": (ans.get("answer") or "").replace("\n", " ")[:500],
            **gen,
        }
        rows.append(row)
        done.add(qid)
        with OUT.open("w", encoding="utf-8") as fp:
            for r in rows:
                fp.write(json.dumps(r, ensure_ascii=False) + "\n")
        if not args.quiet:
            print(f"[{len(done)}/{len(ids)}] {qid} {verdict} kept={row['citation_count']} "
                  f"flag={gen['generation_flag']} rescue={bool(row['rescue'])}")

    # ---- 两套口径聚合（无效生成失败题隔离出分母）----
    def metrics(rows: List[Dict[str, Any]], exclude_scanned: bool) -> Dict[str, Any]:
        sel = [r for r in rows if not (exclude_scanned and r["scanned"])]
        invalid = [r for r in sel if r["generation_flag"] == "invalid_generation_failed"]
        valid = [r for r in sel if r["generation_flag"] != "invalid_generation_failed"]
        answerable = [r for r in valid if r["answerable"]]
        unanswerable = [r for r in valid if not r["answerable"]]
        false_refused = [r for r in answerable if r["refused_by"] != "none"]
        refused_u = [r for r in unanswerable if r["refused_by"] in ("gate", "answer")]
        answered_u = [r for r in unanswerable if r["refused_by"] == "none"]
        return {
            "n_answerable": len(answerable),
            "n_unanswerable": len(unanswerable),
            "invalid_generation_failed_n": len(invalid),
            "invalid_generation_failed_ids": [r["id"] for r in invalid],
            "false_refused_n": len(false_refused),
            "false_refused_rate": round(len(false_refused) / len(answerable), 4) if answerable else 0.0,
            "unanswerable_refused_n": len(refused_u),
            "unanswerable_refusal_rate": round(len(refused_u) / len(unanswerable), 4) if unanswerable else 0.0,
            "unanswerable_answered_n": len(answered_u),
            "unanswerable_answered_ids": [r["id"] for r in answered_u],
            "false_refused_ids": [r["id"] for r in false_refused],
            "false_refused_detail": [
                {"id": r["id"], "refused_by": r["refused_by"], "flag": r["generation_flag"],
                 "answer": r["answer"][:120], "rescue": r.get("rescue")}
                for r in false_refused
            ],
        }

    # ---- P6 vs P7 逐题 diff（可答：P6 答了 → P7 拒；P6 拒 → P7 答）----
    by_id = {r["id"]: r for r in rows}
    newly_refused, recovered, regressed_correctness = [], [], []
    for qid, p6r in p6.items():
        r7 = by_id.get(qid)
        if not r7 or r7["generation_flag"] == "invalid_generation_failed":
            continue
        p6_verdict = p6r.get("refused_by") or "none"
        p7_verdict = r7["refused_by"]
        if p6r.get("answerable", True):
            if p6_verdict == "none" and p7_verdict != "none":
                newly_refused.append({"id": qid, "p6": p6_verdict, "p7": p7_verdict,
                                      "answer": r7["answer"][:120], "rescue": r7.get("rescue")})
            if p6_verdict != "none" and p7_verdict == "none":
                recovered.append({"id": qid, "p6": p6_verdict, "p7": p7_verdict,
                                  "rescue": r7.get("rescue")})

    def _focus(qid: str) -> Dict[str, Any]:
        r = by_id.get(qid)
        if not r:
            return {"id": qid, "status": "not_run"}
        return {
            "id": qid, "p6_refused_by": (p6.get(qid) or {}).get("refused_by"),
            "p7_refused_by": r["refused_by"], "rescue": r.get("rescue"),
            "generation_flag": r["generation_flag"], "keyword_correct": r["keyword_correct"],
            "citation_count": r["citation_count"], "answer": r["answer"][:160],
        }

    usage = getattr(runner.engine._chain, "usage",
                    {"calls": 0, "input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0})
    cost_cny = _cost(usage)

    summary = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_s": round(time.perf_counter() - t0, 1),
        "cost_stopped": cost_stopped,
        "config": {
            "model": get_settings().llm_model,
            "gate": get_settings().evidence_min_score,
            "max_tokens": get_settings().llm_max_tokens,
            "rescue_enabled": get_settings().p7_rescue_enabled,
            "section_recall_enabled": get_settings().p7_section_recall_enabled,
        },
        "with_scanned": metrics(rows, exclude_scanned=False),
        "without_scanned": metrics(rows, exclude_scanned=True),
        "diff": {
            "newly_refused_answerable": newly_refused,
            "recovered_from_refusal": recovered,
        },
        "focus_false_refused": [_focus(q) for q in FOCUS_FALSE_REFUSED],
        "risk_unanswerable": [_focus(q) for q in RISK_UNANSWERABLE],
        "usage": usage,
        "cost_estimate_cny": cost_cny,
        "price_assumption": {"input_per_m_cny": INPUT_PRICE_PER_M, "output_per_m_cny": OUTPUT_PRICE_PER_M,
                             "note": "reasoning_tokens 计入 completion(output) tokens"},
    }
    (OUT_DIR / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"rows": len(rows), "usage": usage, "cost_cny": cost_cny,
                      "summary": str(OUT_DIR / "summary.json")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
