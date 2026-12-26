# -*- coding: utf-8 -*-
"""三段式标定：基线答案生成（闸门全关，复用线上 LangChain 链路）

- 证据来自 ``evidence_cache.jsonl``（probe 排序 + 向量库正文），不重新检索；
- 分数闸沿用 ``evidence_min_score=0.30``；实体属性闸 / claim 核验闸默认关闭；
- 逐题生成基线答案，跑确定性 AnswerVerifier，落盘 ``baseline_rows.jsonl``；
- LLM 记账走 RagChain 自带 usage（无 usage 分片时记 0，另行按字符估算）。

用法：
    python -m eval.three_stage_baseline [--limit N] [--resume]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List

from app.config import get_settings
from app.core.answer_verifier import AnswerVerifier
from app.core.langchain_chain import RagChain, build_evidence_block
from app.core.langchain_retriever import EvidenceChunk
from app.core.prompt_manager import PromptManager
from app.core.refusal import classify_refusal, looks_refusal

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "eval/results/three_stage/evidence_cache.jsonl"
OUT_DIR = ROOT / "eval/results/three_stage"
OUT = OUT_DIR / "baseline_rows.jsonl"


def load_cache() -> List[Dict[str, Any]]:
    return [
        json.loads(line)
        for line in CACHE.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def to_chunk(row: Dict[str, Any], i: int) -> EvidenceChunk:
    c = row
    return EvidenceChunk(
        index=i + 1,
        chunk_id=c["chunk_id"],
        text=c["text"],
        score=float(c.get("score") or 0.0),
        vector_score=float(c.get("score") or 0.0),
        metadata={
            "doc_id": c.get("doc_id", ""),
            "doc_name": c.get("doc_name", ""),
            "section_title": c.get("section_title", ""),
            "section_path": c.get("section_path", ""),
        },
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()

    settings = get_settings()
    rows = load_cache()
    if args.limit:
        rows = rows[: args.limit]

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    existing: Dict[str, Dict[str, Any]] = {}
    if args.resume and OUT.exists():
        for line in OUT.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                existing[r["id"]] = r

    chain = RagChain()
    verifier = AnswerVerifier()
    prompts = PromptManager(prompts_dir="prompts")

    results: List[Dict[str, Any]] = list(existing.values())
    done = set(existing)
    threshold = settings.evidence_min_score

    for row in rows:
        qid = row["id"]
        if qid in done:
            continue
        chunks = [to_chunk(c, i) for i, c in enumerate(row["chunks"])]
        kept = [c for c in chunks if c.score >= threshold]
        record: Dict[str, Any] = {
            "id": qid,
            "type": row["type"],
            "answerable": row["answerable"],
            "scanned": row["scanned"],
            "question": row["question"],
            "gold_doc_ids": row.get("gold_doc_ids", []),
            "n_chunks": len(chunks),
            "n_kept": len(kept),
        }

        if not kept:
            answer = prompts.get_no_context(
                question=row["question"],
                mode=settings.no_context_template_mode,
                index=settings.no_context_template_index,
            )
            record.update(
                {
                    "answer": answer,
                    "refused_by": classify_refusal(True, ""),
                    "verification": {"passed": True, "notes": ["gate_no_evidence"]},
                    "citations": [],
                    "llm_called": False,
                }
            )
        else:
            evidence = build_evidence_block(kept)
            raw = chain.invoke(evidence, row["question"])
            citations = [
                {"index": c.index, "chunk_id": c.chunk_id, "text": c.text,
                 "doc_id": c.doc_id, "section_title": c.section_title}
                for c in kept
            ]
            vresult = verifier.verify(raw, citations, [c.text for c in kept])
            refused_by = classify_refusal(False, vresult.answer)
            record.update(
                {
                    "answer": vresult.answer,
                    "refused_by": refused_by,
                    "verification": vresult.metric(),
                    "citations": [c["index"] for c in citations],
                    "llm_called": True,
                }
            )

        results.append(record)
        done.add(qid)
        # 增量落盘，便于中断续跑
        with OUT.open("w", encoding="utf-8") as fp:
            for r in results:
                fp.write(json.dumps(r, ensure_ascii=False) + "\n")

    usage = chain.usage
    summary = {
        "rows": len(results),
        "llm_calls": sum(1 for r in results if r.get("llm_called")),
        "usage": usage,
        "model": settings.llm_model,
    }
    (OUT_DIR / "baseline_usage.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
