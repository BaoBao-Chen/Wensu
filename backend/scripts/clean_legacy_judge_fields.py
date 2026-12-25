"""清理历史 metrics.json 里遗留的 LLM 评审字段（阶段4.1 / A3 收口）

背景：阶段4 的 `judge_existing_run.py` 只做 8 题抽样，写的 `llm_judge_accuracy`
恒为 1.0（8 题全对），在论文表格里没有区分度，也容易被误读成"答案全部正确"。
阶段4.1 改为"全量 32 题双评 + 不一致第三人仲裁"，字段口径变为
`llm_judge_a / llm_judge_b / llm_judge_arbitrated / llm_judge_n / llm_judge_agreement`。

本脚本做两件事：
1. 删除所有 run 的 `llm_judge_accuracy`（恒 1.0 的抽样字段）；
2. 对没有 `llm_judge_a`（即未做全量双评）的 run，删除其残留的抽样评审字段，
   避免"半套字段"混进表格。

幂等：重复执行不会改变结果。默认 dry-run，加 --apply 才落盘。

用法：
    .venv\\Scripts\\python.exe scripts\\clean_legacy_judge_fields.py --apply
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ROOT = ROOT / "eval" / "results"
JUDGE_KEYS = (
    "llm_judge_accuracy",
    "llm_judge_a",
    "llm_judge_b",
    "llm_judge_arbitrated",
    "llm_judge_n",
    "llm_judge_agreement",
    "llm_judge_changed",
    "llm_judge_needs_human",
)


def clean(run_dir: Path, apply: bool) -> Dict[str, Any]:
    p = run_dir / "metrics.json"
    if not p.exists():
        return {"run": run_dir.name, "skipped": "no metrics.json"}
    data = json.loads(p.read_text(encoding="utf-8"))
    side = data.get("answer_side") or {}
    removed: List[str] = []
    if "llm_judge_accuracy" in side:
        side.pop("llm_judge_accuracy")
        removed.append("llm_judge_accuracy")
    if "llm_judge_a" not in side:
        for key in JUDGE_KEYS:
            if key in side:
                side.pop(key)
                removed.append(key)
    if removed and apply:
        data["answer_side"] = side
        p.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    kept = {k: v for k, v in side.items() if k.startswith("llm_judge")}
    return {"run": run_dir.name, "removed": removed, "kept": kept}


def main() -> int:
    ap = argparse.ArgumentParser(description="清理遗留 LLM 评审字段")
    ap.add_argument("--root", default=str(DEFAULT_ROOT))
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    rows = [
        clean(d, args.apply)
        for d in sorted(Path(args.root).iterdir())
        if d.is_dir()
    ]
    for r in rows:
        if r.get("removed") or r.get("kept"):
            print(
                f"{r['run']}: 删除={r.get('removed') or '无'} 保留={r.get('kept') or '无'}"
            )
    mode = "已落盘" if args.apply else "dry-run（加 --apply 落盘）"
    print(f"\n{mode}；共 {len(rows)} 个 run 目录。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())