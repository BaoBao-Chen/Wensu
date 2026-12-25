"""`[来源]` 角标编号修复的前后对照实测（A/B，同一份检索结果）

背景：模型会输出不带编号的 `[来源]`，前端拿不到可跳转的引用。根因不是 verifier（它只剥非法编号），
而是两处：① 参考资料编号写的是 `[资料 3]`，而提示词要求写 `[来源 X]`，模型对不上号；
② 提示词只说"标注编号"，没给正反例。修法是改提示词（对齐编号 + few-shot 正反例 + 明令禁止裸角标）。

本脚本固定检索结果，只换提示词，跑同一批题，比较：
- `bare_answer_rate`：回答里出现不带编号角标（`[来源]`/`[来源 ]`/`【来源】`）的比例
- `bare_claim_ratio`：句子级"带角标但不带编号"占全部带角标句子的比例
- `uncited_claim_ratio`：长句（≥12 字、非标题）里完全没有角标的比例
- `numbered_cite_rate`：至少有一个 `[来源 N]` 的回答比例
- `invalid_number_rate`：引用了不存在的资料号（N > 送入的资料条数）的比例

用法（backend 目录）::

    python -m scripts.citation_format_ab --sample 20 --seed 7
    python -m scripts.citation_format_ab --sample 20 --json out.json
"""
from __future__ import annotations

import argparse
import json
import random
import re
import statistics
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.core.llm_client import ChatMessage, LLMClient  # noqa: E402
from app.core.rag_engine import RAGEngine  # noqa: E402

AB_DIR = ROOT / "eval" / "prompts_ab"
DATASET = ROOT / "eval" / "datasets" / "eval_qa.jsonl"

BARE_RE = re.compile(r"[\[【]\s*来源\s*[:：]?\s*[\]】]")
NUM_RE = re.compile(r"[\[【]\s*来源\s*[:：]?\s*(\d{1,3})\s*[\]】]")
SENT_SPLIT = re.compile(r"[。！？\n]")


def _context(retrieved) -> Tuple[str, int]:
    parts = []
    for idx, r in enumerate(retrieved, start=1):
        label = Path(r.source).name if r.source else f"snippet_{idx}"
        parts.append(f"[资料 {idx}] (来源: {label})\n{r.text}")
    return "\n\n".join(parts), len(retrieved)


def _metrics(answer: str, n_docs: int) -> Dict[str, Any]:
    bare = len(BARE_RE.findall(answer))
    numbers = [int(x) for x in NUM_RE.findall(answer)]
    invalid = [n for n in numbers if n <= 0 or n > n_docs]

    sents = [s.strip() for s in SENT_SPLIT.split(answer) if s.strip()]
    with_num, with_bare, claims_uncited, claims = 0, 0, 0, 0
    for s in sents:
        has_num = bool(NUM_RE.search(s))
        has_bare = bool(BARE_RE.search(s))
        if has_num:
            with_num += 1
        if has_bare:
            with_bare += 1
        if len(s) >= 12 and not has_num and not has_bare:
            claims += 1
            claims_uncited += 1
    return {
        "bare_count": bare,
        "numbered_count": len(numbers),
        "invalid_numbers": invalid,
        "sentences": len(sents),
        "sent_numbered": with_num,
        "sent_bare": with_bare,
        "claims_uncited": claims_uncited,
        "claims": claims,
    }


def _run_variant(
    llm: LLMClient,
    system_text: str,
    user_tmpl: str,
    context: str,
    question: str,
    n_docs: int,
) -> Dict[str, Any]:
    user = user_tmpl.replace("$context", context).replace("$question", question)
    messages: List[ChatMessage] = []
    if system_text.strip():
        messages.append(ChatMessage("system", system_text))
    messages.append(ChatMessage("user", user))
    answer = llm.chat(messages, temperature=0.2)
    m = _metrics(answer, n_docs)
    m["answer"] = answer
    return m


def _aggregate(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    n = len(rows)
    if not n:
        return {}
    numbered_sents = sum(r["sent_numbered"] for r in rows)
    bare_sents = sum(r["sent_bare"] for r in rows)
    claims = sum(r["claims"] for r in rows)
    return {
        "answers": n,
        "bare_answer_rate": round(sum(1 for r in rows if r["bare_count"] > 0) / n, 4),
        "bare_claim_ratio": round(bare_sents / (bare_sents + numbered_sents), 4)
        if (bare_sents + numbered_sents)
        else 0.0,
        "uncited_claim_ratio": round(sum(r["claims_uncited"] for r in rows) / claims, 4)
        if claims
        else 0.0,
        "numbered_cite_rate": round(
            sum(1 for r in rows if r["numbered_count"] > 0) / n, 4
        ),
        "invalid_number_rate": round(
            sum(1 for r in rows if r["invalid_numbers"]) / n, 4
        ),
        "avg_numbered_per_answer": round(
            statistics.fmean(r["numbered_count"] for r in rows), 2
        ),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="[来源] 角标编号修复 A/B")
    ap.add_argument("--sample", type=int, default=20)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--dataset", default=str(DATASET))
    ap.add_argument("--json", default="")
    args = ap.parse_args()

    settings = get_settings()
    engine = RAGEngine()
    llm = LLMClient()

    old_system = (AB_DIR / "old_system.txt").read_text(encoding="utf-8")
    old_user = (AB_DIR / "old_user.txt").read_text(encoding="utf-8")
    new_system = (ROOT / "prompts" / "rag_qa_system.txt").read_text(encoding="utf-8")
    new_user = (ROOT / "prompts" / "rag_qa.txt").read_text(encoding="utf-8")

    rows = [json.loads(l) for l in Path(args.dataset).open(encoding="utf-8")]
    answerable = [r for r in rows if r.get("answerable") and r.get("question")]
    random.Random(args.seed).shuffle(answerable)
    picked = answerable[: args.sample]

    out: List[Dict[str, Any]] = []
    for i, row in enumerate(picked, start=1):
        q = row["question"]
        retrieved = engine.retriever.retrieve(
            query=q,
            collection_name=settings.default_collection,
            top_k=settings.retrieval_top_k,
            rerank_top_k=settings.rerank_top_k,
        )
        if not retrieved:
            print(f"  [{i}/{len(picked)}] {row['id']} 无检索结果，跳过")
            continue
        context, n_docs = _context(retrieved)
        before = _run_variant(llm, old_system, old_user, context, q, n_docs)
        after = _run_variant(llm, new_system, new_user, context, q, n_docs)
        out.append({"id": row["id"], "question": q, "docs": n_docs,
                    "before": before, "after": after})
        print(
            f"  [{i}/{len(picked)}] {row['id']} 裸角标 前={before['bare_count']} 后={after['bare_count']} "
            f"带号 前={before['numbered_count']} 后={after['numbered_count']}"
        )

    summary = {
        "dataset": Path(args.dataset).name,
        "sample": len(out),
        "seed": args.seed,
        "model": settings.llm_model,
        "before": _aggregate([r["before"] for r in out]),
        "after": _aggregate([r["after"] for r in out]),
    }
    print("\n=== 角标编号修复前后 ===")
    for key in (
        "bare_answer_rate",
        "bare_claim_ratio",
        "uncited_claim_ratio",
        "numbered_cite_rate",
        "invalid_number_rate",
        "avg_numbered_per_answer",
    ):
        print(f"{key:26s} 前 {summary['before'].get(key)}  →  后 {summary['after'].get(key)}")

    if args.json:
        Path(args.json).write_text(
            json.dumps({"summary": summary, "rows": out}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"\n已写入 {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())