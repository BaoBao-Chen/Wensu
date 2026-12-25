"""拒答判定：把"两道闸"在代码层面彻底分开（阶段4.1 / A1）

线上拒答有两条完全不同的路径：

- **gate 闸（证据门槛）**：检索后过 `EVIDENCE_MIN_SCORE` 没剩证据 → 直接回拒答模板，
  不会调用 LLM。它衡量的是"检索到的片段是否与问题主题相关"，**不是**"这个问题能不能答"。
- **answer 闸（答案层）**：证据过了门槛、也确实送进了 prompt，但模型自己判断
  "资料没覆盖这个问题"，在答案开头声明答不了。这才是实际起作用的主闸。

因此每个回答都要带 `refused_by ∈ {gate, answer, none}`，否则论文里会被质疑
"拒答是靠调阈值实现的"——实测恰恰相反：门槛一次都没触发，全部拒答来自模型。
"""
from __future__ import annotations

from typing import Any, Optional

# 答案层面的拒答话术标记
REFUSAL_MARKERS: tuple[str, ...] = (
    "无法回答",
    "无法从",
    "没有找到",
    "未找到",
    "未提及",
    "没有提及",
    "未涉及",
    "不包含",
    "抱歉",
    "没有相关",
)

# 只在前 N 个字符内判定：避免"某一点未提及，但整体答案有效"被误判为拒答
REFUSAL_PREFIX_CHARS = 40

GATE = "gate"
ANSWER = "answer"
NONE = "none"


def looks_refusal(answer: Optional[str]) -> bool:
    """答案文本是否在开头就声明"答不了"（answer 闸的判定器）"""
    head = "".join(str(answer or "").split())[:REFUSAL_PREFIX_CHARS]
    if not head:
        return False
    return any(marker in head for marker in REFUSAL_MARKERS)


def classify_refusal(gate_refused: bool, answer: Optional[str]) -> str:
    """给出 ``refused_by``：gate（无证据）> answer（模型文本拒答）> none"""
    if gate_refused:
        return GATE
    if looks_refusal(answer):
        return ANSWER
    return NONE


def refused_by_of(payload: Any) -> str:
    """从已有数据里取 ``refused_by``（兼容老记录）：老记录只有 ``no_context``

    优先级：显式字段 → verification.refused_by → no_context 推断
    """
    if isinstance(payload, dict):
        value = payload.get("refused_by")
        if value in (GATE, ANSWER, NONE):
            return str(value)
        verification = payload.get("verification") or {}
        if isinstance(verification, dict) and verification.get("refused_by") in (
            GATE,
            ANSWER,
            NONE,
        ):
            return str(verification["refused_by"])
        if payload.get("no_context"):
            return GATE
        if looks_refusal(payload.get("answer")):
            return ANSWER
    return NONE