"""从 `citation_ab.json` 已保存的回答里重算角标指标（不重新调用 LLM）

第一版指标有个 bug：`claims` 只在"没有角标"时才自增，导致 `uncited_claim_ratio` 恒为 1.0。
这里改成：先认定"论断句"（≥12 字、非标题、非纯过渡语），再看它有没有角标；同时补两项真实
观察到的漂移指标：
- `format_drift_rate`：用 `[资料 N]` / `[N]` 这类非约定格式的比例（模型跟着参考资料标签走）
- `repeated_cite_rate`：同一句里重复同一个编号

用法：``python -m scripts.citation_metrics_recompute --src citation_ab.json --json out.json``
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Sequence

# 约定格式：[来源 N]
CITE_RE = re.compile(r"[\[【]\s*来源\s*[:：]?\s*\d{1,3}\s*[\]】]")
BARE_RE = re.compile(r"[\[【]\s*来源\s*[:：]?\s*[\]】]")
DRIFT_RE = re.compile(r"[\[【]\s*(?:资料|参考文献|ref|reference)\s*[:：]?\s*\d{1,3}\s*[\]】]", re.I)
BRACKET_NUM_RE = re.compile(r"[\[【]\s*(\d{1,3})\s*[\]】]")
NUM_RE = re.compile(r"[\[【]\s*来源\s*[:：]?\s*(\d{1,3})\s*[\]】]")
SENT_SPLIT = re.compile(r"[。！？\n]")
TRANSITION = re.compile(r"^(根据|综上|因此|所以|首先|其次|最后|另外|总体|结论|说明|注)")


def analyse(answer: str, n_docs: int) -> Dict[str, Any]:
    sents = [s.strip() for s in SENT_SPLIT.split(answer) if s.strip()]
    claims = cites = uncited = 0
    drift_sents = repeated = bare = 0
    numbers: List[int] = []
    for s in sents:
        has_cite = bool(CITE_RE.search(s))
        has_drift = bool(DRIFT_RE.search(s)) or bool(BRACKET_NUM_RE.search(s))
        nums = [int(x) for x in NUM_RE.findall(s)]
        numbers.extend(nums)
        if len(nums) != len(set(nums)):
            repeated += 1
        if BARE_RE.search(s):
            bare += 1
        is_claim = len(s) >= 12 and not TRANSITION.match(s) and not s.endswith(("：", ":"))
        if is_claim:
            claims += 1
            if has_cite:
                cites += 1
            elif has_drift:
                drift_sents += 1
            else:
                uncited += 1
    invalid = [n for n in numbers if n <= 0 or n > n_docs]
    return {
        "sentences": len(sents),
        "claims": claims,
        "claims_cited": cites,
        "claims_drift": drift_sents,
        "claims_uncited": uncited,
        "bare_sents": bare,
        "repeated_sents": repeated,
        "numbered": len(numbers),
        "invalid_numbers": invalid,
    }


def aggregate(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    n = len(rows)
    if not n:
        return {}
    claims = sum(r["claims"] for r in rows)
    return {
        "answers": n,
        "cited_claim_ratio": round(sum(r["claims_cited"] for r in rows) / claims, 4) if claims else 0.0,
        "uncited_claim_ratio": round(sum(r["claims_uncited"] for r in rows) / claims, 4) if claims else 0.0,
        "format_drift_claim_ratio": round(sum(r["claims_drift"] for r in rows) / claims, 4) if claims else 0.0,
        "bare_bracket_answer_rate": round(
            sum(1 for r in rows if r["bare_sents"] > 0) / n, 4
        ),
        "repeated_cite_answer_rate": round(
            sum(1 for r in rows if r["repeated_sents"] > 0) / n, 4
        ),
        "numbered_cite_answer_rate": round(
            sum(1 for r in rows if r["numbered"] > 0) / n, 4
        ),
        "invalid_number_answer_rate": round(
            sum(1 for r in rows if r["invalid_numbers"]) / n, 4
        ),
        "avg_numbered_per_answer": round(sum(r["numbered"] for r in rows) / n, 2),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--json", default="")
    args = ap.parse_args()

    data = json.loads(Path(args.src).read_text(encoding="utf-8"))
    out: Dict[str, Any] = {"sample": data["summary"]["sample"], "model": data["summary"].get("model")}
    for side in ("before", "after"):
        rows = []
        for r in data["rows"]:
            ans = r[side]["answer"]
            rows.append(analyse(ans, r["docs"]))
        out[side] = aggregate(rows)

    print(f"{'指标':34s} {'改动前':>10s} {'改动后':>10s}")
    for key in out["before"]:
        if key == "answers":
            continue
        print(f"{key:34s} {out['before'][key]:>10} {out['after'][key]:>10}")

    if args.json:
        Path(args.json).write_text(
            json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\n已写入 {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())