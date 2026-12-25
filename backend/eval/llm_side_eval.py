# -*- coding: utf-8 -*-
"""复用缓存的 per_question.jsonl，在生产配置 0.30/6 下跑 LLM 答案侧评测。

产物：``eval/results/recalibration_12/llm_side.json``
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List

from eval.metrics import citation_accuracy, is_keyword_correct, looks_refusal
from eval.retrieval import RetrievalConfig

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "eval" / "results" / "recalibration_12"
COLLECTION = "thesis_v2_bge_m3"
GATE, K = 0.30, 6


def _load_gold(path: Path) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            out[str(row["id"])] = row
    return out


def main() -> int:
    per_q = [json.loads(l) for l in
             (OUT_DIR / "per_question.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    gold = {**_load_gold(ROOT / "eval" / "datasets" / "gold_chunks_remapped.jsonl"),
            **_load_gold(ROOT / "eval" / "datasets" / "gold_chunks_scanned.jsonl")}

    from eval.runner import AnswerRunner

    runner = AnswerRunner()
    cfg = RetrievalConfig(name="current_0.30_6", collection=COLLECTION, top_k=20,
                          rerank_top_k=K, gate=GATE, rerank_mode="semantic")
    runner.apply(cfg)

    rows: List[Dict[str, Any]] = []
    t0 = time.perf_counter()
    for i, q in enumerate(per_q, start=1):
        g = gold.get(q["id"], {})
        ans = runner.answer(str(q["question"] or ""), COLLECTION)
        verdict = str(ans.get("refused_by") or "")
        if verdict not in ("gate", "answer", "none"):
            verdict = "gate" if ans.get("no_context") else (
                "answer" if looks_refusal(ans.get("answer") or "") else "none")
        cite = citation_accuracy(ans.get("citations") or [], g.get("gold_doc_ids") or [],
                                  g.get("gold_sections") or [])
        kw = g.get("gold_answer_keywords") or []
        rows.append({
            "id": q["id"], "type": q["type"], "answerable": q["answerable"],
            "refused_by": verdict, "no_context": bool(ans.get("no_context")),
            "keyword_correct": is_keyword_correct(ans.get("answer") or "", kw),
            "cite_doc_ok": cite["doc_ok"], "cite_section_ok": cite["section_ok"],
            "citation_count": len(ans.get("citations") or []),
            "latency_ms": ans.get("latency_ms"),
            "answer": (ans.get("answer") or "").replace("\n", " ")[:500],
        })
        print(f"  [{i}/{len(per_q)}] {q['id']} {verdict} kw={rows[-1]['keyword_correct']}")

    a = [r for r in rows if r["answerable"]]
    u = [r for r in rows if not r["answerable"]]

    def rate(rows_: List[Dict[str, Any]], pred) -> float:
        return round(sum(pred(r) for r in rows_) / len(rows_), 4) if rows_ else 0.0

    summary = {
        "config": {"gate": GATE, "rerank_top_k": K, "collection": COLLECTION},
        "elapsed_s": round(time.perf_counter() - t0, 1),
        "metrics": {
            "n_answerable": len(a), "n_unanswerable": len(u),
            "answer_keyword_accuracy": rate(a, lambda r: r["keyword_correct"]),
            "answer_false_refusal_rate": rate(a, lambda r: r["refused_by"] != "none"),
            "gate_false_refusal_rate": rate(a, lambda r: r["refused_by"] == "gate"),
            "answer_model_false_refusal_rate": rate(a, lambda r: r["refused_by"] == "answer"),
            "unanswerable_refusal_accuracy": rate(u, lambda r: r["refused_by"] != "none"),
            "gate_refusal_rate": rate(u, lambda r: r["refused_by"] == "gate"),
            "answer_model_refusal_rate": rate(u, lambda r: r["refused_by"] == "answer"),
            "citation_doc_accuracy": rate(a, lambda r: r["cite_doc_ok"]),
            "citation_section_accuracy": rate(a, lambda r: r["cite_section_ok"]),
        },
        "rows": rows,
    }
    (OUT_DIR / "llm_side.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("[OK] LLM 答案侧：", json.dumps(summary["metrics"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
