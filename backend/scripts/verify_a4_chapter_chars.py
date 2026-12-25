"""A4 验收脚本：summary_max_chapter_chars 真正决定章级是否分批

用真实 Chroma + 真实 LLM（DeepSeek），但把摘要写到**临时库**，不污染 dev 库。

对照两组配置跑同一个章节：
- ``SUMMARY_MAX_CHAPTER_CHARS`` 很小（默认 1500）→ 章内超限，应分批 map + reduce
  （调用次数 ≈ 批数 + 1 次 reduce）
- ``SUMMARY_MAX_CHAPTER_CHARS`` 很大（24000）→ 单次直出（1 次调用）

用法::

    python scripts/verify_a4_chapter_chars.py --doc doc_01 --section "第6章"
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import db
from app.config import get_settings


def _counted_service(db_path: str):
    from app.services.summary_service import SummaryService

    service = SummaryService(db_path=db_path)
    calls: List[str] = []
    original = service._invoke

    def wrapper(prompt: str) -> str:
        calls.append(prompt)
        return original(prompt)

    service._invoke = wrapper  # type: ignore[method-assign]
    return service, calls


def _run(doc: str, section: str, collection: str, chapter_chars: int) -> Dict[str, Any]:
    os.environ["SUMMARY_MAX_CHAPTER_CHARS"] = str(chapter_chars)
    get_settings.cache_clear()
    tmpdir = tempfile.mkdtemp(prefix="a4_")
    db_file = os.path.join(tmpdir, "a4.db")
    db.init_db(db_file)

    service, calls = _counted_service(db_file)
    chunks = service.load_chunks(doc, collection)
    target = service.select_chapter(chunks, section)
    total_chars = sum(len(c.text) for c in target)

    out = service.summarize(
        doc, scope="chapter", section_id=section, collection=collection,
        force_refresh=True,
    )
    return {
        "chapter_chars": chapter_chars,
        "input_chars": service.settings.summary_max_input_chars,
        "chunks": len(target),
        "total_chars": total_chars,
        "llm_calls": len(calls),
        "expected_batches": max(1, math.ceil(total_chars / min(chapter_chars, service.settings.summary_max_input_chars))),
        "key_points": len(out["key_points"]),
        "citations": len(out["citations"]),
        "summary_head": (out["summary"] or "")[:80],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="A4：章级分批阈值验收")
    ap.add_argument("--doc", default="doc_01")
    ap.add_argument("--section", default="第6章")
    ap.add_argument("--collection", default="thesis_bge_m3")
    ap.add_argument("--small", type=int, default=1500)
    ap.add_argument("--large", type=int, default=24000)
    ap.add_argument("--json-out", default=None)
    args = ap.parse_args()

    small = _run(args.doc, args.section, args.collection, args.small)
    print(json.dumps(small, ensure_ascii=False, indent=2))
    large = _run(args.doc, args.section, args.collection, args.large)
    print(json.dumps(large, ensure_ascii=False, indent=2))

    failures = []
    if small["total_chars"] > small["chapter_chars"] and small["llm_calls"] < 2:
        failures.append("章内超限却只调用 1 次（分批未生效）")
    if small["llm_calls"] <= large["llm_calls"]:
        failures.append(
            f"小阈值调用次数({small['llm_calls']}) 未超过大阈值({large['llm_calls']})"
        )
    if large["llm_calls"] != 1:
        failures.append(f"大阈值下应单次直出，实际 {large['llm_calls']} 次")

    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as fp:
            json.dump({"small": small, "large": large, "failures": failures}, fp,
                      ensure_ascii=False, indent=2)

    if failures:
        print("\n[FAIL]")
        for f in failures:
            print("  -", f)
        return 1
    print(
        f"\n[PASS] chapter_chars={small['chapter_chars']} 时 {small['llm_calls']} 次调用"
        f"（{small['chunks']} chunk / {small['total_chars']} 字）；"
        f"chapter_chars={large['chapter_chars']} 时 {large['llm_calls']} 次调用。"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())