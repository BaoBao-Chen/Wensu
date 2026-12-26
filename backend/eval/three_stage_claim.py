# -*- coding: utf-8 -*-
"""三段式标定：第 2 层 claim 级支撑核验（离线，复用 ClaimVerifier）

- 读 ``baseline_rows.jsonl`` + ``evidence_cache.jsonl``；
- 对有模型答案（非 gate、非 answer 拒答）的题跑原子 claim 逐条判定；
- 落盘 ``claim_rows.jsonl``：supported_ratio / unsupported_count / 逐条 claim / usage；
- 解析失败 / 调用失败 fail-open（不计拒答），错误原因记入行内。

用法：
    python -m eval.three_stage_claim [--limit N] [--resume]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List

from app.core.claim_verifier import ClaimVerifier
from app.core.refusal import ANSWER, GATE

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "eval/results/three_stage"
BASELINE = OUT_DIR / "baseline_rows.jsonl"
CACHE = OUT_DIR / "evidence_cache.jsonl"
OUT = OUT_DIR / "claim_rows.jsonl"


def load_jsonl(path: Path) -> List[Dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()

    baseline = {r["id"]: r for r in load_jsonl(BASELINE)}
    cache = {r["id"]: r for r in load_jsonl(CACHE)}
    if args.limit:
        baseline = dict(list(baseline.items())[: args.limit])

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    existing: Dict[str, Dict[str, Any]] = {}
    if args.resume and OUT.exists():
        for line in OUT.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                existing[r["id"]] = r

    verifier = ClaimVerifier()
    results: List[Dict[str, Any]] = list(existing.values())
    done = set(existing)
    total_usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0}

    for qid, row in baseline.items():
        if qid in done:
            continue
        # gate 挡掉的题没有答案；answer 文本拒答的题已计入基线拒答，不再跑 claim
        if row["refused_by"] in (GATE, ANSWER) or not row.get("llm_called"):
            record = {
                "id": qid,
                "claim_skipped": True,
                "skip_reason": f"baseline_{row['refused_by']}",
            }
            results.append(record)
            done.add(qid)
            continue

        cache_row = cache[qid]
        evidence = [c["text"] for c in cache_row["chunks"] if c["score"] >= 0.30]
        result = verifier.verify(
            question=row["question"],
            answer=row["answer"],
            evidence_texts=evidence,
        )
        u = result.usage
        total_usage["calls"] += u.get("calls", 0)
        total_usage["input_tokens"] += u.get("input_tokens", 0)
        total_usage["output_tokens"] += u.get("output_tokens", 0)
        record = {
            "id": qid,
            "claim_skipped": False,
            "claim": result.metric(),
            "usage": u,
        }
        results.append(record)
        done.add(qid)

        with OUT.open("w", encoding="utf-8") as fp:
            for r in results:
                fp.write(json.dumps(r, ensure_ascii=False) + "\n")

    summary = {"rows": len(results), "usage": total_usage}
    (OUT_DIR / "claim_usage.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
