"""阶段4.1 / A2 验收取证：跨文档对比独立通道

做四件事并把证据落 JSON：
1. 判定器在 40 条评测集上的触发情况（应只命中 q029~q032，其余零误触发）
2. 同口径回归：eval/results_a2 里 E4_c500_k6 与 E4_c500_k6_xdoc 的指标对比
   （同一天、同 collection、同参数，唯一差别是 cross_doc=auto）
3. 线上真实 API：q029/q030/q031/q032 四道跨文档题，记录 refused_by、引用文档集合、
   retrieval.cross_doc 与分组条数
4. 逐题差异：xdoc 相对基线在哪几题改变了命中

用法：
    .venv\\Scripts\\python.exe scripts\\verify_a2_cross_doc.py
"""
from __future__ import annotations

import csv
import json
import sys
import urllib.request
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
DATASET = ROOT / "eval" / "datasets" / "eval_qa.jsonl"
A2_DIR = ROOT / "eval" / "results_a2"
OUT = Path(
    r"C:\Users\21372\Desktop\珲\改造方案\阶段报告\阶段5_证据\a2_cross_doc.json"
)
API = "http://127.0.0.1:8000/api/chat"
COLLECTION = "thesis_bge_m3"
CROSS_IDS = ("q029", "q030", "q031", "q032")


def load_questions() -> List[Dict[str, Any]]:
    rows = []
    with DATASET.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def detector_sweep(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    from app.core.cross_doc import detect_cross_doc

    primary, secondary = {}, {}
    for row in rows:
        q = row.get("question", "")
        p = detect_cross_doc(q, secondary=False)
        s = detect_cross_doc(q, secondary=True)
        if p.is_cross_doc:
            primary[row["id"]] = {"doc_ids": p.doc_ids, "reason": p.reason}
        if s.is_cross_doc:
            secondary[row["id"]] = {"doc_ids": s.doc_ids, "reason": s.reason}
    return {
        "n_questions": len(rows),
        "primary_triggered": primary,
        "secondary_triggered": secondary,
        "unexpected_primary": sorted(set(primary) - set(CROSS_IDS)),
        "missed_primary": sorted(set(CROSS_IDS) - set(primary)),
    }


def read_metrics(run: str) -> Dict[str, Any]:
    p = A2_DIR / run / "metrics.json"
    d = json.loads(p.read_text(encoding="utf-8"))
    rs, a = d["retrieval_section"], d["answer_side"]
    return {
        "run_id": d["run_id"],
        "cross_doc": d["config"].get("cross_doc"),
        "hit@1": rs["hit@1"],
        "hit@3": rs["hit@3"],
        "hit@5": rs["hit@5"],
        "hit@6": rs["hit@6"],
        "mrr": rs["mrr"],
        "ndcg@6": rs["ndcg@6"],
        "gold_miss": rs["gold_miss"],
        "answer_accuracy": a["answer_accuracy"],
        "citation_doc_accuracy": a["citation_doc_accuracy"],
        "citation_section_accuracy": a["citation_section_accuracy"],
        "gate_refusal_rate": a["gate_refusal_rate"],
        "answer_refusal_rate": a["answer_refusal_rate"],
        "false_refusal_rate": a["false_refusal_rate"],
        "latency_avg_ms": a["latency_avg_ms"],
        "elapsed_s": d.get("elapsed_s"),
    }


def per_question_diff(base: str, other: str) -> List[Dict[str, Any]]:
    def load(run: str) -> Dict[str, Dict[str, str]]:
        with (A2_DIR / run / "per_question.csv").open(encoding="utf-8-sig") as f:
            return {r["id"]: r for r in csv.DictReader(f)}

    a, b = load(base), load(other)
    cols = (
        "section_hit@6",
        "chunk_hit@6",
        "section_mrr",
        "kept_after_gate",
        "evidence_max_score",
        "keyword_correct",
        "cite_doc_ok",
        "cite_section_ok",
    )
    out = []
    for qid in a:
        changes = {
            c: [a[qid].get(c), b[qid].get(c)]
            for c in cols
            if a[qid].get(c) != b[qid].get(c)
            and not (c == "evidence_max_score")  # 第四位小数的 API 抖动单独统计
        }
        if changes:
            out.append({"id": qid, "changes": changes})
    jitter = sum(
        1
        for qid in a
        if a[qid].get("evidence_max_score") != b[qid].get("evidence_max_score")
    )
    return {"changed": out, "max_score_jitter_questions": jitter}


def ask(question: str) -> Dict[str, Any]:
    body = json.dumps({"question": question, "collection": COLLECTION}).encode()
    req = urllib.request.Request(
        API, data=body, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=300) as resp:  # noqa: S310
        d = json.loads(resp.read().decode())
    citations = d.get("citations") or []
    retrieval = d.get("retrieval") or {}
    answer = d.get("answer") or ""
    return {
        "refused_by": d.get("refused_by"),
        "verification_refused_by": (d.get("verification") or {}).get("refused_by"),
        "cross_doc": retrieval.get("cross_doc"),
        "cross_doc_groups": retrieval.get("cross_doc_groups"),
        "docs_requested": retrieval.get("cross_doc_docs_requested"),
        "docs_matched": retrieval.get("cross_doc_docs_matched"),
        "kept": retrieval.get("kept"),
        "cited_docs": sorted({c.get("doc_id") for c in citations if c.get("doc_id")}),
        "citation_count": len(citations),
        "answer_head": answer[:220],
        "answer_chars": len(answer),
    }


def main() -> int:
    rows = load_questions()
    result: Dict[str, Any] = {}
    result["detector"] = detector_sweep(rows)

    base = read_metrics("E4_c500_k6")
    xdoc = read_metrics("E4_c500_k6_xdoc")
    result["same_day_regression"] = {
        "baseline": base,
        "cross_doc": xdoc,
        "delta": {
            k: round(xdoc[k] - base[k], 4)
            for k in ("hit@6", "mrr", "answer_accuracy", "citation_doc_accuracy",
                      "citation_section_accuracy", "false_refusal_rate")
        },
    }
    result["per_question_diff"] = per_question_diff(
        "E4_c500_k6", "E4_c500_k6_xdoc"
    )

    live: Dict[str, Any] = {}
    for row in rows:
        if row["id"] not in CROSS_IDS:
            continue
        try:
            live[row["id"]] = {
                "question": row["question"],
                "gold_doc_ids": row.get("gold_doc_ids") or [],
                **ask(row["question"]),
            }
        except Exception as exc:  # noqa: BLE001
            live[row["id"]] = {"question": row["question"], "error": repr(exc)}
    result["live_api"] = live

    # 判定
    hard = result["same_day_regression"]
    checks = {
        "detector_no_false_trigger": not result["detector"]["unexpected_primary"],
        "detector_hits_all_cross_questions": not result["detector"]["missed_primary"],
        "hit_at_6_not_dropped": hard["delta"]["hit@6"] >= 0,
        "answer_accuracy_not_dropped": hard["delta"]["answer_accuracy"] >= 0,
        "q031_two_docs_answered": bool(
            live.get("q031", {}).get("cited_docs")
            and set(live["q031"]["cited_docs"]) >= {"doc_02", "doc_04"}
            and live["q031"].get("refused_by") == "none"
        ),
        "all_cross_questions_answered": all(
            live.get(q, {}).get("refused_by") == "none" for q in CROSS_IDS
        ),
    }
    result["checks"] = checks
    result["verdict"] = "PASS" if all(checks.values()) else "FAIL"

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(f"[A2] 判定器触发：{sorted(result['detector']['primary_triggered'])}")
    print(f"[A2] 误触发：{result['detector']['unexpected_primary'] or '无'}")
    print(
        "[A2] 同口径回归 hit@6 %.4f → %.4f (%+.4f) | 答案 %.4f → %.4f | MRR %.4f → %.4f"
        % (
            base["hit@6"], xdoc["hit@6"], hard["delta"]["hit@6"],
            base["answer_accuracy"], xdoc["answer_accuracy"],
            base["mrr"], xdoc["mrr"],
        )
    )
    for q in CROSS_IDS:
        d = live.get(q, {})
        print(
            f"[A2] {q} refused_by={d.get('refused_by')} cross_doc={d.get('cross_doc')} "
            f"引用={d.get('cited_docs')} 分组={d.get('cross_doc_groups')}"
        )
    print(f"[A2] checks={checks}")
    print(f"[A2] {result['verdict']} → {OUT}")
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())