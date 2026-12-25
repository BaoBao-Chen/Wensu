"""答案侧全量 LLM 双评 + 不一致项第三人裁决（不重跑检索与生成）

对指定 run 的全部可答题（默认全量，不抽样）做两轮独立评审：
- 评审 A：侧重「答案中的事实是否被参考答案支持」；
- 评审 B：侧重「是否完整回答了问题」；
两轮分差 ≥0.5 视为不一致，再由第三人评审（告知前两评结论与理由）仲裁。

用法::

    python scripts/judge_arbitration.py --run E1_keyword_rerank,E4_c800_k6
    python scripts/judge_arbitration.py --run E4_c800_k6 --ids q001,q002,q009
    python scripts/judge_arbitration.py --run E1_keyword_rerank --dry-run

产物：``eval/results/<run>/review_arbitration.csv``，并回写 ``metrics.json`` 的
``answer_side.llm_judge_*`` 字段（不改动其他字段）。LLM 配置复用项目既有
DeepSeek 设置（``LLM_BASE_URL`` / ``LLM_API_KEY`` / ``LLM_MODEL``），不硬编码密钥。
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval.gold import load_dataset  # noqa: E402

DEFAULT_DATASET = str(ROOT / "eval" / "datasets" / "eval_qa.jsonl")

# 分档：0 / 0.5 / 1
SCORES = (0.0, 0.5, 1.0)
DISAGREE_GAP = 0.5
# 疑似编造 / 自相矛盾线索（命中任一关键词即提示人工复核）
FABRICATION_KEYWORDS = (
    "编造", "臆造", "虚构", "杜撰", "无中生有", "缺乏依据", "缺乏参考答案依据",
    "无据", "矛盾", "冲突", "前后不一", "不一致",
)
# 否定语境（如「无冲突」「不矛盾」「未见编造」）先剔除，避免误报
_NEG_RE = re.compile(
    r"(无|未|没有|不|未见)[^，。；,;]{0,10}(冲突|矛盾|依据|编造|虚构|杜撰|前后不一|不一致|无据)"
)

PROMPT_A = """你是一名严格的论文评审。请从「答案中的事实是否被参考答案支持」的角度判断【考生答案】。

问题：{question}
参考答案：{gold}
考生答案：{answer}

判定口径：
- 答案中陈述的关键事实、数值、结论必须与参考答案一致，不得出现参考答案之外的臆造数字、条款或与参考答案冲突的表述；
- 所述事实均能在参考答案中找到依据、数值一致，判 1；存在无依据或与参考答案冲突的关键事实，判 0；部分事实有据、部分存疑，判 0.5；
- 允许措辞不同、允许有额外但不矛盾的信息。

只输出一行 JSON：{{"score": 0 或 0.5 或 1, "reason": "不超过 30 字的理由"}}"""

PROMPT_B = """你是一名严格的论文评审。请从「是否完整回答了问题」的角度判断【考生答案】。

问题：{question}
参考答案：{gold}
考生答案：{answer}

判定口径：
- 参考答案里的全部关键事实都应在考生答案中覆盖；
- 关键事实齐全、无遗漏，判 1；缺失大部分关键事实或答非所问，判 0；覆盖了部分关键事实，判 0.5；
- 不要求措辞与参考答案一致。

只输出一行 JSON：{{"score": 0 或 0.5 或 1, "reason": "不超过 30 字的理由"}}"""

PROMPT_ARBITER = """你是一名独立仲裁评审。下面两道评审意见不一致，请你重新核对【考生答案】与【参考答案】，给出最终结论。

问题：{question}
参考答案：{gold}
考生答案：{answer}

评审甲（侧重事实证据支持）：score={score_a}，理由：{reason_a}
评审乙（侧重回答完整性）：score={score_b}，理由：{reason_b}

仲裁口径：综合事实有据性与完整性给出最终分数；若答案存在疑似编造、虚构依据或自相矛盾，必须在理由中点明。
只输出一行 JSON：{{"score": 0 或 0.5 或 1, "reason": "不超过 40 字的理由"}}"""


def _parse_score(raw: Any) -> float:
    v = float(raw)
    if v < 0.25:
        return 0.0
    if v < 0.75:
        return 0.5
    return 1.0


def _parse_verdict(text: str) -> Dict[str, Any]:
    """解析 LLM 输出，返回 {"score": 0/0.5/1, "reason": str}。解析失败抛异常。"""
    t = (text or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", t, re.S)
    if fence:
        t = fence.group(1).strip()
    match = re.search(r"\{.*\}", t, re.S)
    if match:
        data = json.loads(match.group(0))
        score = _parse_score(data.get("score", 0))
        return {"score": score, "reason": str(data.get("reason", ""))[:120]}
    low = t.lower()
    if low.startswith("1") or '"score": 1' in low or "score: 1" in low:
        return {"score": 1.0, "reason": t[:120]}
    return {"score": 0.0, "reason": t[:120] or "unparsed"}


def _load_per_question(run_dir: Path) -> List[Dict[str, str]]:
    with open(run_dir / "per_question.csv", encoding="utf-8-sig", newline="") as fp:
        return list(csv.DictReader(fp))


def _build_llm():
    from app.core.langchain_chain import RagChain

    return RagChain().llm


class DoubleJudge:
    """两轮独立评审 + 第三人仲裁，失败重试由调用方控制。"""

    def __init__(self, llm: Any, retries: int = 2) -> None:
        self.llm = llm
        self.retries = retries
        self.failures = 0

    def _invoke(self, prompt: str) -> str:
        from langchain_core.messages import HumanMessage

        last_err: Optional[Exception] = None
        for attempt in range(self.retries + 1):
            try:
                resp = self.llm.invoke([HumanMessage(content=prompt)])
                return getattr(resp, "content", "") or str(resp)
            except Exception as exc:  # 超时 / 网络 / 解析前的接口错误
                last_err = exc
                if attempt < self.retries:
                    time.sleep(1.5 * (attempt + 1))
        self.failures += 1
        raise RuntimeError(f"LLM 调用失败（重试 {self.retries} 次）: {last_err}")

    def judge_one(self, prompt: str) -> Dict[str, Any]:
        return _parse_verdict(self._invoke(prompt))

    @staticmethod
    def _reason_flags(*reasons: str) -> bool:
        blob = " ".join(r for r in reasons if r)
        blob = _NEG_RE.sub("", blob)
        return any(k in blob for k in FABRICATION_KEYWORDS)

    def run(self, question: str, gold: str, answer: str) -> Dict[str, Any]:
        row: Dict[str, Any] = {
            "judge_a_score": "",
            "judge_a_reason": "",
            "judge_b_score": "",
            "judge_b_reason": "",
            "agree": "",
            "arbitrated_score": "",
            "arbiter_reason": "",
            "final_score": "",
            "needs_human": 0,
            "error": "",
        }
        answer = (answer or "").strip()
        if not answer:
            row["error"] = "答案为空（疑似拒答）"
            row["judge_a_score"] = 0.0
            row["judge_b_score"] = 0.0
            row["agree"] = 1
            row["arbitrated_score"] = 0.0
            row["final_score"] = 0.0
            row["needs_human"] = 1
            return row

        try:
            verdict_a = self.judge_one(PROMPT_A.format(question=question, gold=gold, answer=answer))
            verdict_b = self.judge_one(PROMPT_B.format(question=question, gold=gold, answer=answer))
        except Exception as exc:
            row["error"] = f"双评调用失败: {exc}"
            return row

        row["judge_a_score"] = verdict_a["score"]
        row["judge_a_reason"] = verdict_a["reason"]
        row["judge_b_score"] = verdict_b["score"]
        row["judge_b_reason"] = verdict_b["reason"]

        disagree = abs(verdict_a["score"] - verdict_b["score"]) >= DISAGREE_GAP
        row["agree"] = 0 if disagree else 1

        if not disagree:
            final = verdict_a["score"]
            row["arbitrated_score"] = final
            row["arbiter_reason"] = "两评一致，未触发仲裁"
        else:
            try:
                arb = self.judge_one(
                    PROMPT_ARBITER.format(
                        question=question,
                        gold=gold,
                        answer=answer,
                        score_a=verdict_a["score"],
                        reason_a=verdict_a["reason"],
                        score_b=verdict_b["score"],
                        reason_b=verdict_b["reason"],
                    )
                )
                arb_score = arb["score"]
                arb_reason = arb["reason"]
            except Exception as exc:
                # 仲裁失败：以评审甲为准，保留失败记录并提示人工复核
                arb_score = verdict_a["score"]
                arb_reason = f"仲裁调用失败: {exc}"
                row["error"] = arb_reason
            row["arbitrated_score"] = arb_score
            row["arbiter_reason"] = arb_reason
            final = arb_score
            # 仲裁后仍与两评都不一致 → 人工复核
            if arb_score != verdict_a["score"] and arb_score != verdict_b["score"]:
                row["needs_human"] = 1

        row["final_score"] = final

        # 疑似编造 / 自相矛盾线索 → 人工复核
        if self._reason_flags(verdict_a["reason"], verdict_b["reason"], row["arbiter_reason"]):
            row["needs_human"] = 1
        return row


def _mean(values: List[float]) -> float:
    return round(sum(values) / len(values), 4) if values else 0.0


def process_run(
    root: Path,
    run: str,
    dataset: Dict[str, Dict[str, Any]],
    judge: DoubleJudge,
    dry_run: bool,
    ids: Optional[List[str]] = None,
) -> Dict[str, Any]:
    run_dir = root / run
    rows = _load_per_question(run_dir)
    answerable = [r for r in rows if str(r.get("answerable", "True")).strip().lower() == "true"]
    if ids:
        wanted = set(ids)
        answerable = [r for r in answerable if r["id"] in wanted]
    answerable.sort(key=lambda r: r["id"])

    records: List[Dict[str, Any]] = []
    for r in answerable:
        qid = r["id"]
        q = dataset.get(qid, {})
        question = str(r.get("question") or q.get("question") or "")
        gold = str(q.get("gold_answer") or "")
        answer = str(r.get("answer") or "")
        result = judge.run(question, gold, answer)
        result["id"] = qid
        result["question"] = question
        result["answer"] = answer
        result["gold"] = gold
        records.append(result)
        print(
            f"  {qid} A={result['judge_a_score']} B={result['judge_b_score']} "
            f"agree={result['agree']} final={result['final_score']} "
            f"human={result['needs_human']}"
            + (f"  ERR={result['error']}" if result["error"] else "")
        )

    n = len(records)
    ok = [x for x in records if not x["error"]]
    agree_n = sum(1 for x in records if x["agree"] == 1)
    changed = sum(
        1 for x in records if x["agree"] == 0 and x["final_score"] != x["judge_a_score"]
    )
    human_n = sum(1 for x in records if x["needs_human"] == 1)
    summary = {
        "run": run,
        "n": n,
        "llm_judge_n": n,
        "llm_judge_a": _mean([float(x["judge_a_score"]) for x in ok if x["judge_a_score"] != ""]),
        "llm_judge_b": _mean([float(x["judge_b_score"]) for x in ok if x["judge_b_score"] != ""]),
        "llm_judge_arbitrated": _mean([float(x["final_score"]) for x in ok if x["final_score"] != ""]),
        "llm_judge_agreement": round(agree_n / n, 4) if n else 0.0,
        "llm_judge_changed": changed,
        "needs_human": human_n,
        "llm_failures": n - len(ok),
    }

    if dry_run:
        print(f"[dry-run] {run}: {json.dumps(summary, ensure_ascii=False)}")
        return summary

    # 落盘 review_arbitration.csv
    csv_path = run_dir / "review_arbitration.csv"
    columns = [
        "id", "question", "answer", "gold",
        "judge_a_score", "judge_a_reason",
        "judge_b_score", "judge_b_reason",
        "agree", "arbitrated_score", "arbiter_reason",
        "final_score", "needs_human", "error",
    ]
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=columns)
        writer.writeheader()
        for x in records:
            writer.writerow({k: x.get(k, "") for k in columns})

    # 回写 metrics.json（仅新增/更新 llm_judge_*，不改动其他字段）
    metrics_path = run_dir / "metrics.json"
    metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
    side = metrics.setdefault("answer_side", {})
    side["llm_judge_n"] = summary["llm_judge_n"]
    side["llm_judge_a"] = summary["llm_judge_a"]
    side["llm_judge_b"] = summary["llm_judge_b"]
    side["llm_judge_arbitrated"] = summary["llm_judge_arbitrated"]
    side["llm_judge_agreement"] = summary["llm_judge_agreement"]
    side["llm_judge_changed"] = summary["llm_judge_changed"]
    side["llm_judge_needs_human"] = summary["needs_human"]
    metrics_path.write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"[write] {csv_path}")
    return summary


def main() -> int:
    ap = argparse.ArgumentParser(description="答案侧全量 LLM 双评 + 第三人裁决")
    ap.add_argument("--run", required=True, help="run 名，逗号分隔可传多个")
    ap.add_argument("--ids", default=None, help="指定题号（逗号分隔），小样本验证用")
    ap.add_argument("--dataset", default=DEFAULT_DATASET)
    ap.add_argument("--root", default="eval/results")
    ap.add_argument("--retries", type=int, default=2, help="单题 LLM 失败重试次数")
    ap.add_argument("--dry-run", action="store_true", help="只打印不落盘")
    args = ap.parse_args()

    runs = [x.strip() for x in args.run.split(",") if x.strip()]
    ids = [x.strip() for x in args.ids.split(",") if x.strip()] if args.ids else None
    dataset = {str(q["id"]): q for q in load_dataset(args.dataset)}

    llm = _build_llm()
    judge = DoubleJudge(llm, retries=args.retries)

    summaries: List[Dict[str, Any]] = []
    for run in runs:
        print(f"== {run} ==")
        summaries.append(
            process_run(Path(args.root), run, dataset, judge, args.dry_run, ids)
        )

    print("\n== 汇总 ==")
    print(json.dumps(summaries, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
