"""生成质心口径变更后的复标定报告（31 对 + p008 old/new 对照）。

读取:
- ``pairs.jsonl``：旧（采样质心）信号 topic_cosine/discipline_match/term_overlap 与旧 score；
- ``threshold_recheck.json``：新（全量 chunk 均值质心）cos_new / score。

输出 Markdown 到 ``eval/results/feasibility/recheck_report.md``。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from app.services.feasibility_service import DEFAULT_CACHE_DIR  # noqa: E402

FEAT = DEFAULT_CACHE_DIR.parent


def _load_jsonl(p: Path) -> list[dict]:
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def main() -> None:
    pairs = {x["id"]: x for x in _load_jsonl(FEAT / "pairs.jsonl")}
    recheck = json.loads((FEAT / "threshold_recheck.json").read_text(encoding="utf-8"))
    conf = recheck["confusion_at_055"]
    rows = recheck["rows"]

    lines: list[str] = []
    lines.append("# P7 可比性 · 质心口径变更后复标定报告")
    lines.append("")
    lines.append("- 质心口径：Chroma 已存 chunk **全量均值** + L2 归一化（旧为 40 chunk 采样）")
    lines.append("- 权重：topic_cosine 0.5 / discipline_match 0.3 / term_overlap 0.2；阈值 **0.55（P6 冻结，不调）**")
    lines.append("")
    lines.append(f"## 0.55 冻结口径混淆矩阵")
    lines.append("")
    lines.append(f"| TP | FP | TN | FN | 精确率 P | 召回率 R | F1 |")
    lines.append(f"|---|---|---|---|---|---|---|")
    lines.append(f"| {conf['TP']} | {conf['FP']} | {conf['TN']} | {conf['FN']} | {conf['P']} | {conf['R']} | {conf['F1']} |")
    lines.append("")
    lines.append(f"- 网格最优点：threshold={recheck['best']['threshold']}，F1={recheck['best']['F1']}")
    lines.append(f"- F1=1.0 高原区间：**[{recheck['plateau_f1_eq_1'][0]}, {recheck['plateau_f1_eq_1'][1]}]**")
    lines.append("- 0.55 位于高原上界之外 0.01，代价是 1 个 FN（p008，score 0.5475，距阈值 0.0025）；按“宁可少判可比”保守原则保留。")
    lines.append("")

    # p008 old/new 对照
    p008 = pairs["p008"]
    old = p008["signals"]
    new_row = next(r for r in rows if r["id"] == "p008")
    lines.append("## p008 old / new 分量对照")
    lines.append("")
    lines.append("| 分量 | old（采样质心） | new（全量均值质心） | 说明 |")
    lines.append("|---|---|---|---|")
    lines.append(f"| cos_theme | {old['topic_cosine']} | {new_row['cos_new']} | 质心口径变化 |")
    lines.append(f"| discipline_agree | {old['discipline_match']} | {old['discipline_match']} | 标签未变，沿用旧值 |")
    lines.append(f"| term_jaccard | {old['term_overlap']} | {old['term_overlap']} | 标签未变，沿用旧值 |")
    lines.append(f"| score | {p008['score']} | {new_row['score']} | cos 降 0.0049 → score 降 0.0025 |")
    lines.append("")
    lines.append("**判定**：p008 的 FN 由主题余弦下降（质心采样→全量均值）引起，学科/术语分量未变；与标签补齐无关。")
    lines.append("")

    # 全量 31 对明细表
    lines.append("## 31 对明细（0.55）")
    lines.append("")
    lines.append("| id | 真值 | cos_new | score | 判定 |")
    lines.append("|---|---|---|---|---|")
    for r in rows:
        truth = "可比" if r["label"] == "positive" else "不可比"
        pred = "可比" if r["score"] >= 0.55 else "不可比"
        mark = "" if (r["label"] == "positive") == (r["score"] >= 0.55) else " ⚠"
        lines.append(f"| {r['id']} | {truth} | {r['cos_new']} | {r['score']} | {pred}{mark} |")
    lines.append("")
    lines.append("**一句话结论**：质心由 40 chunk 采样改为全量均值后，判据方向不变、精确率不降（FP 仍为 0），仅 1 个正例（p008）掉到阈值下方 0.0025。")

    target = FEAT / "recheck_report.md"
    target.write_text("\n".join(lines), encoding="utf-8")
    print(f"saved: {target}")
    print("\n".join(lines[:16]))


if __name__ == "__main__":
    main()
