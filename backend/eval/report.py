"""把 run 产物汇总成论文表格（表 6-1 / 6-2 口径）

- 表 6-1「检索效果」：章节级与 chunk 级的命中率/召回/nDCG @k（k=1/3/5/6）+ MRR + gold 平均位次
- 表 6-2「答案侧效果」：答案准确率、引用准确率、拒答准确率、误拒率、平均时延、首 token
- 另有「实验矩阵总表」：每个 run 一行，配置与全部主指标
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from eval.metrics import DEFAULT_KS

RESULTS_DIR = Path("eval/results")


def load_runs(root: Path = RESULTS_DIR) -> List[Dict[str, Any]]:
    runs: List[Dict[str, Any]] = []
    if not root.exists():
        return runs
    for metrics_file in sorted(root.glob("*/metrics.json")):
        try:
            runs.append(json.loads(metrics_file.read_text(encoding="utf-8")))
        except json.JSONDecodeError:
            continue
    return runs


def _f(value: Any, digits: int = 4) -> str:
    if value is None or value == "":
        return "-"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def _cfg_label(payload: Dict[str, Any]) -> str:
    cfg = payload.get("config") or {}
    bits = [str(cfg.get("rerank_mode") or "")]
    if cfg.get("collection"):
        bits.append(str(cfg["collection"]))
    if cfg.get("rerank_top_k"):
        bits.append(f"top{cfg['rerank_top_k']}")
    if cfg.get("gate") is not None:
        bits.append(f"gate{cfg['gate']}")
    return " / ".join(b for b in bits if b)


def table_retrieval(
    runs: Sequence[Dict[str, Any]], ks: Sequence[int] = DEFAULT_KS, level: str = "section"
) -> str:
    header = (
        "| 实验 | 配置 | 命中率@1 | 命中率@3 | 命中率@5 | 命中率@6 | "
        "MRR | gold 平均位次 | 未命中题数 |"
    )
    lines = [header, "|" + "---|" * 9]
    for run in runs:
        block = run.get(f"retrieval_{level}") or {}
        if not block:
            continue
        row = [
            str(run.get("run_id")),
            _cfg_label(run),
            *[_f(block.get(f"hit@{k}")) for k in ks],
            _f(block.get("mrr")),
            _f(block.get("gold_avg_rank"), 2),
            _f(block.get("gold_miss"), 0),
        ]
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def table_answer(runs: Sequence[Dict[str, Any]]) -> str:
    header = (
        "| 实验 | 配置 | 答案准确率 | 引用准确率(文档) | 引用准确率(章节) | "
        "门槛拒答率(不可答) | 模型拒答率(不可答) | 误拒率(可答) | 平均时延(ms) | 首 token(ms) |"
    )
    lines = [header, "|" + "---|" * 10]
    for run in runs:
        side = run.get("answer_side") or {}
        if not side:
            continue
        row = [
            str(run.get("run_id")),
            _cfg_label(run),
            _f(side.get("answer_accuracy")),
            _f(side.get("citation_doc_accuracy")),
            _f(side.get("citation_section_accuracy")),
            _f(side.get("gate_refusal_rate")),
            _f(side.get("answer_refusal_rate")),
            _f(side.get("false_refusal_rate")),
            _f(side.get("latency_avg_ms"), 1),
            _f(side.get("first_token_avg_ms"), 1),
        ]
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def table_matrix(runs: Sequence[Dict[str, Any]], ks: Sequence[int] = DEFAULT_KS) -> str:
    header = (
        "| run | 组别 | collection | 重排 | top_k | gate | 章节命中@6 | chunk 命中@6 | "
        "章节 MRR | 答案准确率 | 误拒率 | 耗时(s) |"
    )
    lines = [header, "|" + "---|" * 12]
    for run in runs:
        cfg = run.get("config") or {}
        sec = run.get("retrieval_section") or {}
        chk = run.get("retrieval_chunk") or {}
        side = run.get("answer_side") or {}
        row = [
            str(run.get("run_id")),
            str(run.get("group")),
            str(cfg.get("collection")),
            str(cfg.get("rerank_mode")),
            _f(cfg.get("rerank_top_k"), 0),
            _f(cfg.get("gate"), 2),
            _f(sec.get("hit@6")),
            _f(chk.get("hit@6")),
            _f(sec.get("mrr")),
            _f(side.get("answer_accuracy")) if side else "-",
            _f(side.get("false_refusal_rate")) if side else "-",
            _f(run.get("elapsed_s"), 1),
        ]
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def rank_shift(
    run_a: str, run_b: str, root: Path = RESULTS_DIR, level: str = "section"
) -> Dict[str, Any]:
    """比较两个 run 的逐题首命中位次：改善 / 退化 / 持平（裁定3 主指标之一）

    位次 0 表示未命中；从"未命中"到"命中"记改善，"命中"到"未命中"记退化。
    """
    import csv

    col = f"{level}_first_rank"

    def _load(run_id: str) -> Dict[str, int]:
        path = root / run_id / "per_question.csv"
        out: Dict[str, int] = {}
        if not path.exists():
            return out
        with open(path, "r", encoding="utf-8-sig", newline="") as fp:
            for row in csv.DictReader(fp):
                qid = str(row.get("id"))
                try:
                    out[qid] = int(float(row.get(col) or 0))
                except ValueError:
                    out[qid] = 0
        return out

    a = _load(run_a)
    b = _load(run_b)
    improved: List[str] = []
    degraded: List[str] = []
    same = 0
    for qid in sorted(set(a) & set(b)):
        ra, rb = a[qid], b[qid]
        if ra == rb:
            same += 1
        elif rb == 0 and ra > 0:
            degraded.append(f"{qid}({ra}→未命中)")
        elif ra == 0 and rb > 0:
            improved.append(f"{qid}(未命中→{rb})")
        elif rb < ra:
            improved.append(f"{qid}({ra}→{rb})")
        else:
            degraded.append(f"{qid}({ra}→{rb})")
    avg_a = sum(a[k] for k in set(a) & set(b) if a[k] > 0) / max(
        1, sum(1 for k in set(a) & set(b) if a[k] > 0)
    )
    avg_b = sum(b[k] for k in set(a) & set(b) if b[k] > 0) / max(
        1, sum(1 for k in set(a) & set(b) if b[k] > 0)
    )
    return {
        "run_a": run_a,
        "run_b": run_b,
        "level": level,
        "n": len(set(a) & set(b)),
        "improved": len(improved),
        "degraded": len(degraded),
        "same": same,
        "improved_ids": improved,
        "degraded_ids": degraded,
        "avg_rank_a": round(avg_a, 2),
        "avg_rank_b": round(avg_b, 2),
    }


def shift_table(shifts: Sequence[Dict[str, Any]]) -> str:
    lines = [
        "| 对比 | 口径 | 题数 | gold 平均位次(前) | gold 平均位次(后) | 改善题数 | 退化题数 | 持平 |",
        "|" + "---|" * 8,
    ]
    for s in shifts:
        lines.append(
            "| "
            + " | ".join(
                [
                    f"{s['run_a']} → {s['run_b']}",
                    s["level"],
                    str(s["n"]),
                    f"{s['avg_rank_a']:.2f}",
                    f"{s['avg_rank_b']:.2f}",
                    str(s["improved"]),
                    str(s["degraded"]),
                    str(s["same"]),
                ]
            )
            + " |"
        )
    return "\n".join(lines)


def write_summary(
    path: Path = RESULTS_DIR / "summary.md",
    extra_sections: Optional[Dict[str, str]] = None,
    runs: Optional[Sequence[Dict[str, Any]]] = None,
) -> Path:
    if runs is None:
        runs = load_runs(path.parent)
    parts = [
        "# 阶段4 评估汇总",
        "",
        f"共 {len(runs)} 个 run。指标来源：真实调用（embedding / rerank / LLM），无平滑无补值。",
        "",
        "## 实验矩阵总表",
        "",
        table_matrix(runs),
        "",
        "## 表 6-1 检索效果（章节级：命中率 / MRR / gold 平均位次）",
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
    if extra_sections:
        for title, body in extra_sections.items():
            parts += [f"## {title}", "", body, ""]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(parts), encoding="utf-8")
    return path