"""汇总阶段4 全部 run → eval/results/summary.md（表 6-1 / 6-1b / 6-2 + 位次改善表）

用法::

    python scripts/make_stage4_tables.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval.report import (  # noqa: E402
    RESULTS_DIR,
    load_runs,
    rank_shift,
    shift_table,
    table_answer,
    table_matrix,
    table_retrieval,
)

# 逐题位次对比的配对（只在两个 run 都存在时输出）
PAIRS: List[Tuple[str, str]] = [
    ("E1_keyword_rerank", "E1_qwen3_rerank"),
    ("E4_c800_k3", "E4_c800_k5"),
    ("E4_c800_k5", "E4_c800_k6"),
    ("E4_c500_k3", "E4_c800_k3"),
    ("E4_c500_k6", "E4_c800_k6"),
    ("E3_gate_030", "E3_gate_035"),
    ("E3_gate_035", "E3_gate_040"),
]


def main() -> int:
    runs = load_runs(RESULTS_DIR)
    if not runs:
        print("没有找到任何 run")
        return 1
    runs.sort(key=lambda r: str(r.get("run_id")))
    present = {str(r.get("run_id")) for r in runs}

    shifts = []
    for a, b in PAIRS:
        if a in present and b in present:
            for level in ("section", "chunk"):
                shifts.append(rank_shift(a, b, level=level))

    # 门槛敏感性：kept 条数（门槛唯一真正改变的量）
    gate_rows = []
    for run in runs:
        side = run.get("answer_side") or {}
        cfg = run.get("config") or {}
        if run.get("group") != "E3":
            continue
        gate_rows.append(
            "| {run} | {gate} | {kept} | {gate_ref} | {ans_ref} | {acc} |".format(
                run=run.get("run_id"),
                gate=cfg.get("gate"),
                kept=side.get("avg_kept_after_gate", "-"),
                gate_ref=side.get("gate_false_refusal_rate", "-"),
                ans_ref=side.get("answer_false_refusal_rate", "-"),
                acc=side.get("answer_accuracy", "-"),
            )
        )

    extra: Dict[str, str] = {}
    if shifts:
        extra["逐题首命中位次：改善 / 退化 / 持平"] = shift_table(shifts)
    if gate_rows:
        extra["E3 门槛敏感性（门槛只影响证据条数与拒答，不影响 Hit@k 口径）"] = "\n".join(
            [
                "| run | gate | 平均送 prompt 证据数 | 门槛误挡率(可答) | 模型误拒率(可答) | 答案准确率 |",
                "|" + "---|" * 6,
                *gate_rows,
            ]
        )

    # 直接复用 write_summary 的版式，但补上 extra 段落
    parts = [
        "# 阶段4 评估汇总",
        "",
        f"共 {len(runs)} 个 run。指标来源：真实调用（embedding / rerank / LLM），无平滑无补值。",
        "",
        "## 实验矩阵总表",
        "",
        table_matrix(runs),
        "",
        "## 表 6-1 检索效果（章节级）",
        "",
        table_retrieval(runs, level="section"),
        "",
        "### 表 6-1b 检索效果（chunk 级）",
        "",
        table_retrieval(runs, level="chunk"),
        "",
        "## 表 6-2 答案侧效果",
        "",
        table_answer(runs),
        "",
    ]
    for title, body in extra.items():
        parts += [f"## {title}", "", body, ""]

    out = RESULTS_DIR / "summary.md"
    out.write_text("\n".join(parts), encoding="utf-8")
    (RESULTS_DIR / "shifts.json").write_text(
        json.dumps(shifts, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"已写入 {out}（{len(runs)} run，{len(shifts)} 组位次对比）")
    return 0


if __name__ == "__main__":
    sys.exit(main())