# -*- coding: utf-8 -*-
"""P7 章节召回 / 标题加分：重复测压 + 单因素消融（纯 embedding+rerank，不调 LLM）

重复测压：当前默认 A3（章节聚合 + 标题加分全开）连跑 3 次，报章节 hit@6 /
章节 MRR / chunk hit@6 的三次值、均值、极差，并记录 N048 翻转次数。

单因素消融（各跑一次 164 题可答口径）：
- A0：章节聚合关、标题加分关（等价 P6 旧行为）
- A1：章节聚合关、标题加分开
- A2：章节聚合开、标题加分关
- A3：全开（默认；数值取重复测压 R1）

注意：跨文档题主口径走 gold 文档锚定的分组通道（grouped_search），该通道不经过
章节聚合候选与标题加分，因此消融差异只来自单文档路径；与 run_real_eval 同一套打分口径。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.config import get_settings
from app.core.cross_doc import grouped_search
from eval.gold import load_dataset
from eval.metrics import dedup_keep_order, evaluate_ranking
from eval.retrieval import RetrievalConfig, build_scorer

ROOT = Path(__file__).resolve().parents[1]
QA = ROOT / "eval/datasets/eval_qa_all.jsonl"
GOLD = ROOT / "eval/datasets/gold_chunks_all.jsonl"
OUT_DIR = ROOT / "eval/results/p7_recall_ab"
BOOST_DEFAULT = 0.05
TOP_CANDIDATES = 20
BASELINE_TOP_K = 6
BASELINE_GATE = 0.30


def _load_gold(path: Path) -> Dict[str, Dict[str, Any]]:
    rows: Dict[str, Dict[str, Any]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            row = json.loads(line)
            rows[str(row["id"])] = row
    return rows


def main() -> int:
    dataset = load_dataset(QA)
    gold = _load_gold(GOLD)
    answerable = [q for q in dataset if q.get("answerable", True)]
    print(f"[ab] 可答题 {len(answerable)}，纯检索模式")

    scorer = build_scorer("semantic")
    settings = get_settings()
    cfg = RetrievalConfig(
        name="ab", collection=settings.default_collection, top_k=TOP_CANDIDATES,
        rerank_top_k=BASELINE_TOP_K, gate=BASELINE_GATE, rerank_mode="semantic",
        cross_doc="off",
    )

    def _set_scenario(section_on: bool, boost_on: bool) -> None:
        settings.p7_section_recall_enabled = section_on
        settings.p7_section_title_boost = BOOST_DEFAULT if boost_on else 0.0

    def _grouped(question: str, doc_ids: List[str]) -> List[Dict[str, Any]]:
        grouped = grouped_search(
            vector_store=scorer.vector_store, embedder=scorer.embedder,
            reranker=scorer.reranker, query=question, collection=cfg.collection,
            doc_ids=doc_ids, per_doc_candidates=10, per_doc_k=3,
            entry_min_score=0.0, include_section_path=True,
        )
        return [
            {
                "chunk_id": h.chunk_id, "doc_id": h.doc_id, "section_id": h.section_id,
                "section_title": h.section_title, "section_path": h.section_path,
                "score": round(h.score, 4),
            }
            for h in grouped.hits
        ]

    def run_scenario(label: str, section_on: bool, boost_on: bool) -> Dict[str, Any]:
        _set_scenario(section_on, boost_on)
        t0 = time.perf_counter()
        per_q: List[Dict[str, Any]] = []
        n048_sec_hit: Optional[float] = None
        for q in answerable:
            qid = str(q["id"])
            g = gold.get(qid, {})
            is_xdoc = q.get("type") == "cross_doc_compare"
            outcome = scorer.rank(str(q.get("question") or ""), cfg)
            ranked_single = [c.to_dict() for c in outcome.ranked]
            ranked = ranked_single
            channel = "single"
            if is_xdoc and g.get("gold_doc_ids"):
                grouped = _grouped(str(q.get("question") or ""), g["gold_doc_ids"])
                if grouped:
                    ranked = grouped
                    channel = "grouped"
            chunk_ids = [c["chunk_id"] for c in ranked]
            section_keys = dedup_keep_order(
                f"{c['doc_id']}::{c['section_id']}" for c in ranked if c["section_id"]
            )
            chunk_m = evaluate_ranking(chunk_ids, g.get("gold_chunk_ids") or [])
            section_m = evaluate_ranking(section_keys, g.get("gold_section_keys") or [])
            row = {"id": qid, "channel": channel, "chunk": chunk_m, "section": section_m}
            per_q.append(row)
            if qid == "N048":
                n048_sec_hit = section_m.get("hit@6")

        def agg(key: str, metric: str) -> float:
            vals = [r[key].get(metric, 0.0) for r in per_q]
            return round(sum(vals) / len(vals), 4)

        result = {
            "label": label,
            "section_on": section_on,
            "boost_on": boost_on,
            "section_hit6": agg("section", "hit@6"),
            "section_mrr": agg("section", "mrr"),
            "chunk_hit6": agg("chunk", "hit@6"),
            "n048_section_hit6": n048_sec_hit,
            "elapsed_s": round(time.perf_counter() - t0, 1),
            "n": len(per_q),
        }
        print(f"[ab] {label}: sec_hit@6={result['section_hit6']} sec_mrr={result['section_mrr']} "
              f"chunk_hit@6={result['chunk_hit6']} N048_sec={n048_sec_hit} "
              f"({result['elapsed_s']}s)")
        return result

    # 重复测压：A3 全开，连跑 3 次；已落盘则复用，避免重复调检索
    repeats_path = OUT_DIR / "repeats.json"
    if repeats_path.exists():
        repeats = json.loads(repeats_path.read_text(encoding="utf-8"))
        print("[ab] 载入已完成重复组：", [r["label"] for r in repeats])
    else:
        repeats = [run_scenario(f"A3-R{i}", True, True) for i in (1, 2, 3)]
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        repeats_path.write_text(
            json.dumps(repeats, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def stats(metric: str) -> Dict[str, float]:
        vals = [r[metric] for r in repeats]
        return {
            "r1": vals[0], "r2": vals[1], "r3": vals[2],
            "mean": round(sum(vals) / 3, 4),
            "min": min(vals), "max": max(vals),
            "range": round(max(vals) - min(vals), 4),
        }

    n048_flips = sum(1 for r in repeats if r["n048_section_hit6"] == 0.0)

    # 单因素消融；A3 取重复 R1（同配置）
    ablation = [
        run_scenario("A0", False, False),
        run_scenario("A1", False, True),
        run_scenario("A2", True, False),
        dict(repeats[0], label="A3"),
    ]

    summary = {
        "dataset": {"answerable": len(answerable), "total": len(dataset)},
        "config": {"top_k": TOP_CANDIDATES, "rerank_top_k": BASELINE_TOP_K, "gate": BASELINE_GATE},
        "repeat_block": repeats,
        "repeat_stats": {
            "section_hit6": stats("section_hit6"),
            "section_mrr": stats("section_mrr"),
            "chunk_hit6": stats("chunk_hit6"),
            "n048_flips_to_miss": n048_flips,
            "n048_values": [r["n048_section_hit6"] for r in repeats],
        },
        "ablation": ablation,
        "note": "分组通道不经过章节聚合/标题加分；消融差异来自单文档路径。",
    }

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "ablation.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"[ab] 完成，产物：{OUT_DIR / 'ablation.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
