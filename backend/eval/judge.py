"""答案正确性判定：关键词 + LLM 双评仲裁（用户裁定 D4-2）

- 关键词匹配：``eval.metrics.keyword_coverage``，覆盖 ≥0.67 视为正确（自动、可复现）
- LLM 双评：两名评委独立盲评（互不可见对方结论），不一致时第三人裁决
- 人工抽查：由脚本导出 ``manual_review.csv`` 供人工核对，不参与自动聚合
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, Optional

_JUDGE_PROMPT = """你是一名严格的论文评审。请判断【考生答案】是否包含【参考答案】里的全部关键事实。

参考答案：{gold}
考生答案：{answer}

判定口径：
- 只要关键事实齐全、数值一致、没有与参考答案冲突的表述，即判 1；
- 缺关键事实、数值错误、或答非所问，判 0；
- 允许措辞不同、允许有额外但不矛盾的信息。

只输出一行 JSON：{{"score": 0 或 1, "reason": "不超过 30 字的理由"}}"""


def _parse_verdict(raw: str) -> Dict[str, Any]:
    text = (raw or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    match = re.search(r"\{.*\}", text, re.S)
    if match:
        try:
            data = json.loads(match.group(0))
            return {
                "score": int(bool(int(data.get("score", 0)))),
                "reason": str(data.get("reason", ""))[:120],
            }
        except (json.JSONDecodeError, ValueError, TypeError):
            pass
    low = text.lower()
    if low.startswith("1") or '"score": 1' in low or "score: 1" in low:
        return {"score": 1, "reason": text[:120]}
    return {"score": 0, "reason": text[:120] or "unparsed"}


class AnswerJudge:
    """两名 LLM 评委 + 第三人仲裁（全部走现有 DeepSeek 配置）"""

    def __init__(self, llm: Optional[Any] = None) -> None:
        if llm is None:
            from app.core.langchain_chain import RagChain

            llm = RagChain().llm
        self.llm = llm
        self.calls = 0

    def _ask(self, gold: str, answer: str, persona: str) -> Dict[str, Any]:
        from langchain_core.messages import HumanMessage

        prompt = _JUDGE_PROMPT.format(gold=gold, answer=answer)
        if persona:
            prompt = f"（评审视角：{persona}）\n" + prompt
        self.calls += 1
        resp = self.llm.invoke([HumanMessage(content=prompt)])
        return _parse_verdict(getattr(resp, "content", "") or str(resp))

    def judge(self, gold_answer: str, answer: str) -> Dict[str, Any]:
        first = self._ask(gold_answer, answer, "事实完整性")
        second = self._ask(gold_answer, answer, "数值与结论一致性")
        if first["score"] == second["score"]:
            return {
                "score": first["score"],
                "votes": [first, second],
                "arbitrated": False,
                "reason": first["reason"] or second["reason"],
            }
        third = self._ask(
            gold_answer,
            answer,
            "仲裁者：请重新核对关键事实是否齐全，并给出最终结论",
        )
        final = third["score"] if third["score"] in (0, 1) else first["score"]
        return {
            "score": final,
            "votes": [first, second, third],
            "arbitrated": True,
            "reason": third["reason"],
        }