# -*- coding: utf-8 -*-
"""第 1 层（实体-属性共现闸）离线标定：参数扫描 + 误伤明细

读 ``evidence_cache.jsonl``，在不同窗口长度 / 是否要求值型 token 下跑共现核验，
输出：
- 不可答题被拦截清单（按题列实体/家族/跳过原因）；
- 可答题被误伤清单（逐题列原因，零误伤目标）；
- 两套口径（含/不含扫描件）下的拦截率与误伤率。

不调 LLM。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from app.core.entity_attr_gate import EvidenceView, check_cooccurrence

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "eval/results/three_stage/evidence_cache.jsonl"
OUT_DIR = ROOT / "eval/results/three_stage"

WINDOWS = (20, 40, 60)
VALUE_FLAGS = (False, True)


def load_cache() -> List[Dict[str, Any]]:
    return [
        json.loads(line)
        for line in CACHE.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def views_of(row: Dict[str, Any]) -> List[EvidenceView]:
    return [
        EvidenceView(
            text=c["text"],
            doc_id=c["doc_id"],
            doc_name=c["doc_name"],
            section_title=c["section_title"],
            section_path=c["section_path"],
            score=c["score"],
        )
        for c in row["chunks"]
    ]


def evaluate(rows: List[Dict[str, Any]], window: int, require_value: bool) -> Dict[str, Any]:
    fired_u: List[Dict[str, Any]] = []
    fired_a: List[Dict[str, Any]] = []
    records: List[Dict[str, Any]] = []
    for row in rows:
        result = check_cooccurrence(
            row["question"],
            views_of(row),
            window_chars=window,
            require_value_token=require_value,
            chunk_ids=[c["chunk_id"] for c in row["chunks"]],
        )
        record = {
            "id": row["id"],
            "answerable": row["answerable"],
            "scanned": row["scanned"],
            "question": row["question"],
            "entities": result.entities,
            "families": result.families,
            "skip_reason": result.skip_reason,
            "refused": result.refused,
            "matched": [m.metric() for m in result.matched],
        }
        records.append(record)
        if result.refused:
            (fired_u if not row["answerable"] else fired_a).append(record)

    def caliber(subset: List[Dict[str, Any]]) -> Dict[str, Any]:
        ids = {r["id"] for r in subset}
        a = [r for r in subset if r["answerable"]]
        u = [r for r in subset if not r["answerable"]]
        fu = [r for r in fired_u if r["id"] in ids]
        fa = [r for r in fired_a if r["id"] in ids]
        return {
            "n_a": len(a),
            "n_u": len(u),
            "fired_u": len(fu),
            "fired_a": len(fa),
            "refusal_rate": round(len(fu) / len(u), 4) if u else 0.0,
            "false_refusal_rate": round(len(fa) / len(a), 4) if a else 0.0,
        }

    return {
        "window": window,
        "require_value_token": require_value,
        "calibers": {
            "含扫描件": caliber(rows),
            "不含扫描件": [r for r in rows if not r["scanned"]] and caliber([r for r in rows if not r["scanned"]]),
        },
        "fired_unanswerable": fired_u,
        "fired_answerable": fired_a,
        "records": records,
    }


def main() -> int:
    rows = load_cache()
    results = [evaluate(rows, w, v) for w in WINDOWS for v in VALUE_FLAGS]

    summary = []
    for res in results:
        summary.append({"window": res["window"], "require_value_token": res["require_value_token"],
                         "calibers": res["calibers"]})
        print(json.dumps(summary[-1], ensure_ascii=False))

    (OUT_DIR / "layer1_sweep.json").write_text(
        json.dumps({"summary": summary, "details": [
            {k: v for k, v in r.items() if k != "records"} for r in results
        ]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    default = next(r for r in results if r["window"] == 40 and not r["require_value_token"])
    print("\n=== 默认参数误伤可答题 ===")
    for r in default["fired_answerable"]:
        print(f"  {r['id']} | ent={r['entities']} fam={r['families']} | {r['question'][:50]}")
    print("\n=== 默认参数拦截不可答题 ===")
    for r in default["fired_unanswerable"]:
        print(f"  {r['id']} | ent={r['entities']} fam={r['families']} | {r['question'][:50]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
