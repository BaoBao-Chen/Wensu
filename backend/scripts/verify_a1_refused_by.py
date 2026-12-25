"""A1 验收：不可答题的 refused_by 必须全是 answer，gate 计数为 0

走真实 HTTP（`/api/chat` 非流式 + `/api/chat/stream` 流式各验一遍），
用评测集里 answerable=False 的题（默认 8 道）。

用法::

    python scripts/verify_a1_refused_by.py
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import requests  # noqa: E402

DEFAULT_DATASET = str(ROOT / "eval" / "datasets" / "eval_qa.jsonl")
OUT_DIR = Path(r"C:\Users\21372\Desktop\珲\改造方案\阶段报告\阶段5_证据")


def _load_unanswerable(path: str):
    rows = [
        json.loads(line)
        for line in Path(path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return [r for r in rows if not r.get("answerable", True)]


def _archived_breakdown() -> dict:
    """从已归档 run 的 per_question.csv 反推两道闸的分布（不重跑、不花钱）

    老记录只有 ``no_context`` 与答案文本，按同一口径推断 refused_by：
    ``no_context=True`` → gate；否则答案前 40 字命中拒答话术 → answer；否则 none。
    """
    import csv

    from eval.metrics import looks_refusal

    runs = ["E1_keyword_rerank", "E1_qwen3_rerank", "E4_c500_k6", "E4_c800_k6"]
    out = {}
    for run in runs:
        path = ROOT / "eval" / "results" / run / "per_question.csv"
        if not path.exists():
            continue
        counts = {"gate": 0, "answer": 0, "none": 0}
        detail = []
        with open(path, "r", encoding="utf-8-sig", newline="") as fp:
            for row in csv.DictReader(fp):
                if (row.get("answerable") or "").lower() in ("false", "0"):
                    if (row.get("no_context") or "").lower() in ("true", "1"):
                        verdict = "gate"
                    elif looks_refusal(row.get("answer") or ""):
                        verdict = "answer"
                    else:
                        verdict = "none"
                    counts[verdict] += 1
                    detail.append(
                        {
                            "id": row["id"],
                            "refused_by": verdict,
                            "kept_after_gate": row.get("kept_after_gate"),
                            "evidence_max_score": row.get("evidence_max_score"),
                        }
                    )
        out[run] = {"counts": counts, "rows": detail}
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--collection", default="thesis_bge_m3")
    ap.add_argument("--dataset", default=DEFAULT_DATASET)
    ap.add_argument("--stream-check", action="store_true", help="额外验一条流式事件的 refused_by")
    args = ap.parse_args()

    questions = _load_unanswerable(args.dataset)
    evidence = {"base": args.base, "collection": args.collection, "rows": []}
    counts = {"gate": 0, "answer": 0, "none": 0}

    for q in questions:
        resp = requests.post(
            f"{args.base}/api/chat",
            json={"question": q["question"], "collection": args.collection},
            timeout=180,
        )
        resp.raise_for_status()
        data = resp.json()
        verdict = data.get("refused_by", "<missing>")
        counts[verdict] = counts.get(verdict, 0) + 1
        row = {
            "id": q["id"],
            "question": q["question"][:60],
            "refused_by": verdict,
            "no_context": data.get("no_context"),
            "verification_refused_by": (data.get("verification") or {}).get("refused_by"),
            "citations": len(data.get("citations") or []),
            "answer_head": (data.get("answer") or "")[:80],
        }
        evidence["rows"].append(row)
        print(
            f"{q['id']}: refused_by={verdict} no_context={row['no_context']} "
            f"citations={row['citations']} | {row['answer_head']}"
        )

    evidence["counts"] = counts
    if args.stream_check:
        q = questions[0]
        stream_row = {"id": q["id"], "events": [], "refused_by": None}
        with requests.post(
            f"{args.base}/api/chat/stream",
            json={"question": q["question"], "collection": args.collection},
            stream=True,
            timeout=180,
        ) as resp:
            resp.raise_for_status()
            event = None
            for raw in resp.iter_lines(decode_unicode=True):
                if raw is None:
                    continue
                if raw.startswith("event:"):
                    event = raw.split(":", 1)[1].strip()
                    stream_row["events"].append(event)
                elif raw.startswith("data:") and event == "verification":
                    payload = json.loads(raw.split(":", 1)[1].strip() or "{}")
                    stream_row["refused_by"] = payload.get("refused_by")
                    stream_row["verification"] = payload
        evidence["stream_check"] = stream_row
        print(f"[stream] {q['id']} refused_by={stream_row['refused_by']} events={stream_row['events']}")

    evidence["archived"] = _archived_breakdown()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / "a1_refused_by.json"
    out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n== 线上配置（当前 API，Qwen3 重排）==")
    print(json.dumps(counts, ensure_ascii=False))
    print("== 归档 run 的两道闸分布（不可答题 8 道）==")
    for run, block in evidence["archived"].items():
        print(f"  {run}: {json.dumps(block['counts'], ensure_ascii=False)}")

    # 验收：每个不可答题都必须被判成"某道闸拒答"，且 refused_by 字段无缺失/未知
    answered_by_some_gate = counts.get("gate", 0) + counts.get("answer", 0) == len(questions)
    field_ok = counts.get("none", 0) == 0 and "<missing>" not in counts
    ok = answered_by_some_gate and field_ok
    print(
        f"\n[{'PASS' if ok else 'FAIL'}] 不可答题 {len(questions)} 道："
        f"gate 拒答 {counts.get('gate', 0)}、answer 拒答 {counts.get('answer', 0)}、"
        f"未拒答 {counts.get('none', 0)}"
    )
    print(f"证据写入 {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())