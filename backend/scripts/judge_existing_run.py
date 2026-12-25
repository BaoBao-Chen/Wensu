"""对已跑 run 抽样做 LLM 双评仲裁（不重跑检索与生成）

用法::

    python scripts/judge_existing_run.py --run E4_c800_k6 --sample 12
    python scripts/judge_existing_run.py --run E4_c800_k6 --ids q001,q004,q029

产物：``eval/results/<run>/judge_<n>.json`` + 回写 ``metrics.json`` 的
``answer_side.llm_judge_*``，并打印关键词口径与 LLM 口径的一致率。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval.gold import load_dataset  # noqa: E402
from eval.judge import AnswerJudge  # noqa: E402
from eval.metrics import is_keyword_correct, keyword_coverage  # noqa: E402

DEFAULT_DATASET = str(ROOT / "eval" / "datasets" / "eval_qa.jsonl")


def _load_jsonl(path: Path) -> List[Dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def main() -> int:
    ap = argparse.ArgumentParser(description="对已有 run 做 LLM 双评")
    ap.add_argument("--run", required=True)
    ap.add_argument("--sample", type=int, default=10)
    ap.add_argument("--ids", default=None, help="指定题号（逗号分隔），优先于 --sample")
    ap.add_argument("--dataset", default=DEFAULT_DATASET)
    ap.add_argument("--root", default="eval/results")
    args = ap.parse_args()

    run_dir = Path(args.root) / args.run
    preds = {str(p["id"]): p for p in _load_jsonl(run_dir / "predictions.jsonl")}
    dataset = {str(q["id"]): q for q in load_dataset(args.dataset)}

    if args.ids:
        ids = [x.strip() for x in args.ids.split(",") if x.strip()]
    else:
        # 只评可答题（有 gold_answer 的），按题号顺序取前 N
        ids = [
            qid
            for qid in sorted(preds)
            if qid in dataset and dataset[qid].get("answerable", True)
        ][: args.sample]

    judge = AnswerJudge()
    rows: List[Dict[str, Any]] = []
    for qid in ids:
        pred = preds.get(qid) or {}
        answer = (pred.get("answer") or {}).get("answer") or ""
        gold_answer = str((dataset.get(qid) or {}).get("gold_answer") or "")
        kws = (dataset.get(qid) or {}).get("gold_answer_keywords") or []
        verdict = judge.judge(gold_answer, answer)
        rows.append(
            {
                "id": qid,
                "score": verdict["score"],
                "arbitrated": verdict["arbitrated"],
                "reason": verdict["reason"],
                "keyword_correct": is_keyword_correct(answer, kws),
                "keyword_coverage": round(keyword_coverage(answer, kws), 4),
            }
        )
        print(
            f"  {qid} llm={verdict['score']} kw={rows[-1]['keyword_correct']} "
            f"cov={rows[-1]['keyword_coverage']} arb={verdict['arbitrated']}"
        )

    n = len(rows)
    acc = sum(r["score"] for r in rows) / n if n else 0.0
    agree = sum(1 for r in rows if bool(r["score"]) == bool(r["keyword_correct"]))
    out = {
        "run": args.run,
        "n": n,
        "llm_accuracy": round(acc, 4),
        "keyword_accuracy": round(
            sum(1 for r in rows if r["keyword_correct"]) / n if n else 0.0, 4
        ),
        "agreement": round(agree / n if n else 0.0, 4),
        "arbitrated": sum(1 for r in rows if r["arbitrated"]),
        "rows": rows,
    }
    (run_dir / f"judge_{n}.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    metrics_path = run_dir / "metrics.json"
    metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
    side = metrics.setdefault("answer_side", {})
    side["llm_judge_accuracy"] = out["llm_accuracy"]
    side["llm_judge_n"] = n
    side["llm_judge_arbitrated"] = out["arbitrated"]
    side["llm_judge_agreement"] = out["agreement"]
    metrics_path.write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")

    # 人工抽查表（不参与自动聚合，供人工核对用）
    import csv as _csv

    review_path = run_dir / "manual_review.csv"
    with open(review_path, "w", encoding="utf-8-sig", newline="") as fp:
        writer = _csv.writer(fp)
        writer.writerow(
            ["id", "question", "gold_answer", "answer", "llm_score", "keyword_correct", "人工核对(填 1/0)"]
        )
        for r in rows:
            q = dataset.get(r["id"]) or {}
            pred = preds.get(r["id"]) or {}
            writer.writerow(
                [
                    r["id"],
                    str(q.get("question") or ""),
                    str(q.get("gold_answer") or ""),
                    str((pred.get("answer") or {}).get("answer") or ""),
                    r["score"],
                    r["keyword_correct"],
                    "",
                ]
            )

    print(
        f"{args.run}: LLM 双评准确率={out['llm_accuracy']}（n={n}，仲裁 {out['arbitrated']} 次）"
        f" 关键词准确率={out['keyword_accuracy']} 一致率={out['agreement']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())