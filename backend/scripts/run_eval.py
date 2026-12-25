"""阶段4 评估 runner（一键跑实验组）

用法::

    # 跑 E1（关键词基线 vs Qwen3-Reranker）
    python scripts/run_eval.py --group E1

    # 跑全部组
    python scripts/run_eval.py --group E1,E3,E4

    # 阈值三档定点回归（G4-6）：只跑 q029/q031 等指定题
    python scripts/run_eval.py --group E4 --evidence-min-scores 0.30,0.35,0.40 --cases q029,q031

    # 复现一致性（G4-5）：重跑已有 run 的配置
    python scripts/run_eval.py --group E4 --reuse-config

    # 只算检索指标（不调 LLM，快）
    python scripts/run_eval.py --group E4 --answer-mode retrieval
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval.gold import load_dataset
from eval.metrics import DEFAULT_KS, looks_refusal
from eval.report import load_runs, write_summary
from eval.retrieval import RetrievalConfig, build_scorer
from eval.runner import (
    RESULTS_DIR,
    AnswerRunner,
    RunSpec,
    build_runs,
    run_one,
    write_run,
)

DEFAULT_DATASET = str(ROOT / "eval" / "datasets" / "eval_qa.jsonl")
DEFAULT_GOLD = "eval/datasets/gold_chunks.jsonl"


def _load_gold(path: str) -> Dict[str, Dict[str, Any]]:
    rows: Dict[str, Dict[str, Any]] = {}
    with open(path, "r", encoding="utf-8") as fp:
        for line in fp:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            rows[str(row["id"])] = row
    return rows


def _filter_cases(dataset: Sequence[Dict[str, Any]], cases: Optional[str]) -> List[Dict[str, Any]]:
    if not cases:
        return list(dataset)
    wanted = {c.strip() for c in cases.split(",") if c.strip()}
    picked = [q for q in dataset if str(q.get("id")) in wanted]
    missing = wanted - {str(q.get("id")) for q in picked}
    if missing:
        print(f"[WARN] 评测集里没有这些 case：{sorted(missing)}")
    return picked


def _reuse_configs(group: str) -> List[RunSpec]:
    """G4-5：从已有 results 里读回上次的配置，原样重跑"""
    specs: List[RunSpec] = []
    for payload in load_runs(RESULTS_DIR):
        if str(payload.get("group")).upper() != group.upper():
            continue
        cfg = payload.get("config") or {}
        specs.append(
            RunSpec(
                run_id=str(payload.get("run_id")) + "_repro",
                group=str(payload.get("group")),
                cfg=RetrievalConfig(
                    name=str(cfg.get("name") or "repro"),
                    collection=str(cfg.get("collection") or "thesis_bge_m3"),
                    top_k=int(cfg.get("top_k") or 20),
                    rerank_top_k=int(cfg.get("rerank_top_k") or 6),
                    gate=float(cfg.get("gate") or 0.35),
                    rerank_mode=str(cfg.get("rerank_mode") or "semantic"),
                    include_section_path=bool(cfg.get("include_section_path", True)),
                ),
                answer_mode=str(payload.get("answer_mode") or "full"),
                note="复现一致性检查（同配置重跑）",
            )
        )
    return specs


def main() -> int:
    ap = argparse.ArgumentParser(description="阶段4 评估 runner")
    ap.add_argument("--group", default="E1", help="E1 / E3 / E4 / E5，可用逗号组合")
    ap.add_argument("--dataset", default=DEFAULT_DATASET)
    ap.add_argument("--gold", default=DEFAULT_GOLD)
    ap.add_argument("--collection", default="thesis_bge_m3")
    ap.add_argument("--collection-800", default="thesis_bge_m3_c800")
    ap.add_argument("--collection-e5", default="thesis_qwen3")
    ap.add_argument("--answer-mode", choices=["full", "retrieval"], default="full")
    ap.add_argument("--ks", default="1,3,5,6")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 题（调试用）")
    ap.add_argument("--cases", default=None, help="只跑指定题号，如 q029,q031")
    ap.add_argument(
        "--evidence-min-scores",
        default=None,
        help="阈值扫描：逗号分隔的多档门槛（如 0.30,0.35,0.40），产物落 eval/results/threshold_sweep/",
    )
    ap.add_argument("--reuse-config", action="store_true", help="复用已有 run 的配置重跑")
    ap.add_argument(
        "--cross-doc",
        action="store_true",
        help="额外跑一个跨文档分组通道 run（<base>_xdoc），用于 A2 回归对比",
    )
    ap.add_argument(
        "--cross-doc-base", default="E4_c500_k6", help="跨文档 run 的基线 run_id 前缀"
    )
    ap.add_argument("--run-ids", default=None, help="只跑指定 run_id（逗号分隔，便于单点复现）")
    ap.add_argument("--first-token-sample", type=int, default=0, help="前 N 题额外测首 token 延迟")
    ap.add_argument("--judge-sample", type=int, default=0, help="前 N 题做 LLM 双评仲裁")
    ap.add_argument("--out", default=str(RESULTS_DIR), help="结果根目录")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    ks = [int(x) for x in args.ks.split(",") if x.strip()]
    dataset = _filter_cases(load_dataset(args.dataset), args.cases)
    gold = _load_gold(args.gold)
    missing_gold = [q["id"] for q in dataset if q.get("answerable", True) and q["id"] not in gold]
    if missing_gold:
        print(f"[FAIL] 这些题缺 gold 映射：{missing_gold}")
        return 1
    print(f"数据集 {len(dataset)} 题（可答 {sum(1 for q in dataset if q.get('answerable', True))}）")

    # ---- 阈值扫描模式 ----
    if args.evidence_min_scores:
        return _threshold_sweep(args, dataset, gold, ks)

    specs = _reuse_configs(args.group) if args.reuse_config else build_runs(
        args.group,
        collection=args.collection,
        collection_800=args.collection_800,
        collection_e5=args.collection_e5,
        answer_mode=args.answer_mode,
        ks=ks,
    )
    if args.cross_doc:
        from eval.runner import build_cross_doc_runs

        specs = specs + build_cross_doc_runs(
            base_run_id=args.cross_doc_base,
            collection=args.collection,
            answer_mode=args.answer_mode,
        )
    if not specs:
        print(f"[FAIL] 未匹配到任何 run：--group {args.group}")
        return 1

    if args.run_ids:
        wanted = {x.strip() for x in args.run_ids.split(",") if x.strip()}
        specs = [
            s for s in specs
            if s.run_id in wanted or s.run_id.replace("_repro", "") in wanted
        ]
        if not specs:
            print(f"[FAIL] --run-ids {sorted(wanted)} 未匹配到 run")
            return 1

    scorer_cache: Dict[str, Any] = {}
    answer_runner = AnswerRunner() if args.answer_mode == "full" else None
    judge = None
    if args.judge_sample and answer_runner is not None:
        from eval.judge import AnswerJudge

        judge = AnswerJudge(llm=answer_runner.engine._chain.llm)
    out_root = Path(args.out)

    for spec in specs:
        mode = spec.cfg.rerank_mode
        if mode not in scorer_cache:
            scorer_cache[mode] = build_scorer(mode)
        scorer = scorer_cache[mode]
        print(f"\n=== {spec.run_id}（{spec.group}）{spec.cfg.summary()} ===")
        result = run_one(
            spec,
            dataset,
            gold,
            scorer,
            answer_runner,
            ks=ks,
            limit=args.limit or None,
            first_token_sample=args.first_token_sample,
            verbose=not args.quiet,
            judge=judge,
            judge_sample=args.judge_sample,
        )
        run_dir = write_run(spec, result, out_root)
        m = result["metrics"]
        print(
            f"  → {run_dir}  章节 hit@6={m['retrieval_section'].get('hit@6')} "
            f"MRR={m['retrieval_section'].get('mrr')} "
            f"答案准确率={(m.get('answer_side') or {}).get('answer_accuracy')}"
        )

    runs = load_runs(out_root)
    summary = write_summary(path=out_root / "summary.md", runs=load_runs(out_root))
    print(f"\n汇总已写入 {summary}")
    return 0


def _threshold_sweep(
    args: argparse.Namespace,
    dataset: Sequence[Dict[str, Any]],
    gold: Dict[str, Dict[str, Any]],
    ks: Sequence[int],
) -> int:
    """G4-6 / B1：证据门槛三档 + 对比门槛三档的定点回归"""
    gates = [float(x) for x in args.evidence_min_scores.split(",") if x.strip()]
    out_root = Path(args.out) / "threshold_sweep"
    out_root.mkdir(parents=True, exist_ok=True)

    scorer = build_scorer("semantic")
    answer_runner = AnswerRunner() if args.answer_mode == "full" else None

    rows: List[Dict[str, Any]] = []
    details: Dict[str, Any] = {}
    for gate in gates:
        spec = RunSpec(
            run_id=f"gate_{int(gate * 100):03d}",
            group="E3",
            cfg=RetrievalConfig(
                name=f"gate{gate}",
                collection=args.collection,
                rerank_mode="semantic",
                top_k=20,
                rerank_top_k=6,
                gate=gate,
            ),
            answer_mode=args.answer_mode,
            note=f"阈值扫描 gate={gate}",
        )
        print(f"\n=== 阈值 {gate} ===")
        result = run_one(
            spec,
            dataset,
            gold,
            scorer,
            answer_runner,
            ks=ks,
            limit=args.limit or None,
            verbose=not args.quiet,
        )
        write_run(spec, result, out_root)
        m = result["metrics"]
        rows.append(
            {
                "gate": gate,
                "section_hit@6": (m.get("retrieval_section") or {}).get("hit@6"),
                "chunk_hit@6": (m.get("retrieval_chunk") or {}).get("hit@6"),
                "section_mrr": (m.get("retrieval_section") or {}).get("mrr"),
                "gold_avg_rank": (m.get("retrieval_section") or {}).get("gold_avg_rank"),
                "avg_kept": (m.get("answer_side") or {}).get("avg_kept_after_gate"),
                "false_refusal_rate": (m.get("answer_side") or {}).get("false_refusal_rate"),
                "answer_accuracy": (m.get("answer_side") or {}).get("answer_accuracy"),
                "abstention_accuracy": (m.get("answer_side") or {}).get("abstention_accuracy"),
            }
        )
        per_q = {r["id"]: r for r in result["rows"]}
        details[f"gate_{gate}"] = per_q

    header = (
        "| 门槛 | 章节命中@6 | chunk 命中@6 | 章节 MRR | gold 平均位次 | "
        "平均证据条数 | 误拒率 | 答案准确率 | 拒答准确率 |"
    )
    lines = [header, "|" + "---|" * 9]
    for r in rows:
        lines.append(
            "| "
            + " | ".join(
                [
                    f"{r['gate']:.2f}",
                    _s(r["section_hit@6"]),
                    _s(r["chunk_hit@6"]),
                    _s(r["section_mrr"]),
                    _s(r["gold_avg_rank"]),
                    _s(r["avg_kept"]),
                    _s(r["false_refusal_rate"]),
                    _s(r["answer_accuracy"]),
                    _s(r["abstention_accuracy"]),
                ]
            )
            + " |"
        )

    # 逐题明细（q029 等定点题在三档下的行为差异）
    case_ids = [str(q["id"]) for q in dataset]
    case_lines = ["| 题号 | 门槛 | 证据条数 | 最高证据分 | 结构化拒答 | 文本拒答 | 答案准确率(关键词) | 答案片段 |",
                  "|" + "---|" * 8]
    for qid in case_ids:
        for gate_key, per_q in details.items():
            row = per_q.get(qid) or {}
            answer_text = str(row.get("answer") or "")
            text_refused = bool(row.get("refused")) or looks_refusal(answer_text)
            case_lines.append(
                "| "
                + " | ".join(
                    [
                        qid,
                        gate_key.replace("gate_", ""),
                        str(row.get("kept_after_gate")),
                        _s(row.get("evidence_max_score")),
                        "是" if row.get("no_context") else "否",
                        "是" if text_refused else "否",
                        _s(row.get("keyword_coverage")),
                        (answer_text[:80]).replace("|", "／"),
                    ]
                )
                + " |"
            )

    body = "\n".join(
        [
            "# 证据门槛三档回归（G4-6 / 裁定3）",
            "",
            f"题号：{', '.join(case_ids)}；门槛：{gates}",
            "",
            "说明：线上 `EVIDENCE_MIN_SCORE` 恒为 0.35，本表只做评估侧扫描。",
            "",
            "## 三档对比",
            "",
            "\n".join(lines),
            "",
            "## 逐题行为差异",
            "",
            "\n".join(case_lines),
            "",
        ]
    )
    (out_root / "report.md").write_text(body, encoding="utf-8")
    (out_root / "thresholds.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\n阈值扫描报告写入 {out_root / 'report.md'}")
    print("\n".join(lines))
    return 0


def _s(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


if __name__ == "__main__":
    sys.exit(main())