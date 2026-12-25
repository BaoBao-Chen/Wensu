"""用已落盘的预测结果重算答案侧指标（不重新调用 LLM）

适用场景：指标定义修正（例如引用章节匹配要看 section_path、gold 串可能带「第X章」
前缀），已跑的 run 不必重跑，只要答案与引用还在 ``predictions.jsonl`` 里。

用法::

    python scripts/recompute_answer_metrics.py --runs E1_qwen3_rerank E4_c500_k6
    python scripts/recompute_answer_metrics.py --all
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval.metrics import (  # noqa: E402
    answer_side_metrics,
    citation_accuracy,
    is_keyword_correct,
    keyword_coverage,
    looks_refusal,
)

DEFAULT_DATASET = str(ROOT / "eval" / "datasets" / "eval_qa.jsonl")
DEFAULT_GOLD = "eval/datasets/gold_chunks.jsonl"


def _load_jsonl(path: Path) -> List[Dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def recompute(
    run_dir: Path, dataset: Dict[str, Dict[str, Any]], gold: Dict[str, Dict[str, Any]]
) -> Dict[str, Any]:
    metrics_path = run_dir / "metrics.json"
    preds_path = run_dir / "predictions.jsonl"
    metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
    if not preds_path.exists():
        return metrics

    rows: List[Dict[str, Any]] = []
    for pred in _load_jsonl(preds_path):
        qid = str(pred.get("id"))
        q = dataset.get(qid) or {}
        g = gold.get(qid) or {}
        answer = pred.get("answer") or {}
        row: Dict[str, Any] = {"answerable": bool(q.get("answerable", True))}
        if answer:
            kws = q.get("gold_answer_keywords") or []
            answer_text = answer.get("answer") or ""
            row["no_context"] = bool(answer.get("no_context"))
            verdict = str(answer.get("refused_by") or "")
            if verdict not in ("gate", "answer", "none"):
                verdict = (
                    "gate"
                    if answer.get("no_context")
                    else ("answer" if looks_refusal(answer_text) else "none")
                )
            row["refused_by"] = verdict
            row["refused"] = verdict != "none"
            row["keyword_coverage"] = keyword_coverage(answer_text, kws)
            row["keyword_correct"] = is_keyword_correct(answer_text, kws)
            cites = answer.get("citations") or []
            cite = citation_accuracy(
                cites, g.get("gold_doc_ids") or [], g.get("gold_sections") or []
            )
            row["cite_doc_ok"] = cite["doc_ok"]
            row["cite_section_ok"] = cite["section_ok"]
            row["citation_count"] = len(cites)
            row["latency_ms"] = answer.get("latency_ms")
            if answer.get("first_token_ms"):
                row["first_token_ms"] = answer["first_token_ms"]
        rows.append(row)

    if not rows:
        return metrics
    side = answer_side_metrics(rows)
    kept_path = run_dir / "per_question.csv"
    if kept_path.exists():
        import csv

        with open(kept_path, "r", encoding="utf-8-sig", newline="") as fp:
            kept = [int(float(r.get("kept_after_gate") or 0)) for r in csv.DictReader(fp)]
        if kept:
            side["avg_kept_after_gate"] = round(sum(kept) / len(kept), 2)

    # 保留已有的 LLM 双评结果（重算只影响关键词/引用口径）
    old_side = metrics.get("answer_side") or {}
    for key in ("llm_judge_accuracy", "llm_judge_n", "llm_judge_arbitrated"):
        if key in old_side:
            side[key] = old_side[key]

    metrics["answer_side"] = side
    metrics["answer_side_recomputed"] = True
    metrics_path.write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return metrics


def main() -> int:
    ap = argparse.ArgumentParser(description="重算答案侧指标")
    ap.add_argument("--runs", nargs="*", default=None)
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--root", default="eval/results")
    ap.add_argument("--dataset", default=DEFAULT_DATASET)
    ap.add_argument("--gold", default=DEFAULT_GOLD)
    args = ap.parse_args()

    dataset = {str(q["id"]): q for q in _load_jsonl(Path(args.dataset))}
    gold = {str(g["id"]): g for g in _load_jsonl(Path(args.gold))}
    root = Path(args.root)
    targets = (
        [p for p in root.iterdir() if (p / "metrics.json").exists()]
        if args.all or not args.runs
        else [root / r for r in args.runs]
    )
    for run_dir in targets:
        if not (run_dir / "metrics.json").exists():
            print(f"[skip] {run_dir} 无 metrics.json")
            continue
        m = recompute(run_dir, dataset, gold)
        side = m.get("answer_side") or {}
        print(
            f"{run_dir.name}: answer_accuracy={side.get('answer_accuracy')} "
            f"cite_doc={side.get('citation_doc_accuracy')} "
            f"cite_section={side.get('citation_section_accuracy')} "
            f"abstention={side.get('abstention_accuracy')}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())