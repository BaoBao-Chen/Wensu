"""第 2 层拒答闸：原子 claim 逐条支撑核验（生成后，结构化 LLM 判定）

定位
----
旧版逐句核验（``answer_verifier`` 的 ``supported_claim_ratio``）按字面二元组重合
判断"话题沾边"，识别不了"答案复述了 chunk 措辞、但断言在证据里定位不到"的题。
本层把答案拆成**原子 claim**，对 top-k 证据逐条判：

- ``supported``：该断言能在证据中找到直接依据；
- ``partial``：仅有部分依据 / 表述不完整或轻微不精确；
- ``unsupported``：证据中找不到依据，或与证据冲突。

输出走 **json_schema 强制枚举**（``additionalProperties: false``），解析时再次
白名单校验；状态非法一律回落 ``unsupported``，不接受自由文本。

接线约定（复用既有拒答组件，不另起一套）：
- 拒答来源仍是 ``refusal.SUPPORT``；本层只产出"支撑不足"的判定信号，
  由 ``rag_engine._support_refused`` 统一接线；
- LLM 配置全部走 ``app.config`` 的 ``LLM_*``（.env 配置对象），不读环境变量里
  其他坏 key；调用失败时**失败放开**（fail-open），不阻断主链路。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from app.utils.logger import logger

# 原子 claim 状态枚举（必须与下方 JSON schema 保持一致）
STATUS_SUPPORTED = "supported"
STATUS_PARTIAL = "partial"
STATUS_UNSUPPORTED = "unsupported"
CLAIM_STATUSES: tuple[str, ...] = (
    STATUS_SUPPORTED,
    STATUS_PARTIAL,
    STATUS_UNSUPPORTED,
)

# 结构化输出 schema：顶层只允许 claims 数组；每条 claim 只允许
# claim / status / note 三个字段，status 强制枚举，additionalProperties 关闭。
CLAIM_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "claim": {"type": "string"},
                    "status": {"type": "string", "enum": list(CLAIM_STATUSES)},
                    "note": {"type": "string"},
                },
                "required": ["claim", "status"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["claims"],
    "additionalProperties": False,
}

_STATUS_SCORE: Dict[str, float] = {
    STATUS_SUPPORTED: 1.0,
    STATUS_PARTIAL: 0.5,
    STATUS_UNSUPPORTED: 0.0,
}

_SYSTEM_PROMPT = (
    "你是一名严谨的 RAG 答案核验员。只依据给定的【检索证据】判断模型答案里的每个"
    "原子断言是否有依据，不引入证据以外的常识。按给定 JSON schema 输出，不要解释。"
)

_USER_TEMPLATE = """【问题】
{question}

【检索证据】
{evidence}

【模型答案】
{answer}

【任务】
1. 把模型答案拆成若干最小可判定的原子 claim（一个断言一句，不含过渡语）；
2. 逐条对照检索证据判定状态：
   - supported：证据中有直接、完整的依据；
   - partial：仅有部分依据，或表述不完整/轻微不精确；
   - unsupported：证据中找不到依据，或与证据冲突，或属于模型编造。
3. 只输出符合 schema 的 JSON：{{"claims": [{{"claim": "...", "status": "supported|partial|unsupported", "note": "≤30字依据或缺口"}}]}}。
"""


@dataclass
class ClaimItem:
    """单条原子 claim 的核验结果"""

    claim: str
    status: str
    note: str = ""

    def metric(self) -> Dict[str, Any]:
        return {"claim": self.claim, "status": self.status, "note": self.note}


@dataclass
class ClaimVerifyResult:
    """claim 级核验汇总"""

    claims: List[ClaimItem] = field(default_factory=list)
    supported_ratio: float = 0.0
    unsupported_count: int = 0
    partial_count: int = 0
    supported_count: int = 0
    parsed: bool = False
    error: str = ""
    usage: Dict[str, int] = field(default_factory=dict)

    @property
    def has_unsupported(self) -> bool:
        return self.unsupported_count > 0

    def metric(self) -> Dict[str, Any]:
        return {
            "claims": [c.metric() for c in self.claims],
            "supported_ratio": round(self.supported_ratio, 3),
            "unsupported_count": self.unsupported_count,
            "partial_count": self.partial_count,
            "supported_count": self.supported_count,
            "parsed": self.parsed,
            "error": self.error,
        }


def parse_claims(raw: str) -> ClaimVerifyResult:
    """从 LLM 文本解析 claim 列表；状态非法回落 unsupported，结构失败记 parsed=False"""
    text = (raw or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    match = re.search(r"\{.*\}", text, re.S)
    result = ClaimVerifyResult()
    if not match:
        result.error = "no_json_object"
        return result
    try:
        data = json.loads(match.group(0))
    except (ValueError, TypeError) as exc:
        result.error = f"json_parse_error: {type(exc).__name__}"
        return result

    raw_claims = data.get("claims")
    if not isinstance(raw_claims, list):
        result.error = "claims_not_array"
        return result

    for item in raw_claims:
        if not isinstance(item, dict):
            continue
        claim = str(item.get("claim") or "").strip()
        status = str(item.get("status") or "").strip().lower()
        note = str(item.get("note") or "")[:60]
        if not claim:
            continue
        if status not in CLAIM_STATUSES:
            status = STATUS_UNSUPPORTED  # 枚举外取值强制回落
        result.claims.append(ClaimItem(claim=claim, status=status, note=note))

    if not result.claims:
        result.error = "empty_claims"
        return result

    total = len(result.claims)
    score = sum(_STATUS_SCORE[c.status] for c in result.claims)
    result.supported_ratio = round(score / total, 3)
    result.supported_count = sum(c.status == STATUS_SUPPORTED for c in result.claims)
    result.partial_count = sum(c.status == STATUS_PARTIAL for c in result.claims)
    result.unsupported_count = sum(c.status == STATUS_UNSUPPORTED for c in result.claims)
    result.parsed = True
    return result


class ClaimVerifier:
    """原子 claim 核验器；配置走 settings，调用失败 fail-open"""

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        timeout: float = 60.0,
        max_retries: int = 1,
    ) -> None:
        from app.config import get_settings

        settings = get_settings()
        self._api_key = api_key or settings.llm_api_key
        self._base_url = base_url or settings.llm_base_url
        self._model = model or settings.llm_model
        self._timeout = timeout
        self._max_retries = max_retries
        self._client = None

    def _ensure_client(self) -> Any:
        if self._client is None:
            from openai import OpenAI

            self._client = OpenAI(
                api_key=self._api_key, base_url=self._base_url, timeout=self._timeout
            )
        return self._client

    def verify(
        self,
        question: str,
        answer: str,
        evidence_texts: Sequence[str],
    ) -> ClaimVerifyResult:
        """对答案做原子 claim 核验；网络 / 解析异常时返回 fail-open 结果（不拒答）"""
        evidence = "\n\n".join(
            f"[资料 {i + 1}] {text}" for i, text in enumerate(evidence_texts) if text
        )
        if not answer or not answer.strip():
            return ClaimVerifyResult(error="empty_answer")
        if not evidence.strip():
            return ClaimVerifyResult(error="empty_evidence")

        user_prompt = _USER_TEMPLATE.format(
            question=question or "（无问题）",
            evidence=evidence or "（无证据）",
            answer=answer,
        )
        last_error = ""
        for attempt in range(self._max_retries + 1):
            try:
                client = self._ensure_client()
                resp = client.chat.completions.create(
                    model=self._model,
                    messages=[
                        {"role": "system", "content": _SYSTEM_PROMPT},
                        {"role": "user", "content": user_prompt},
                    ],
                    temperature=0.0,
                    max_tokens=1200,
                    response_format={"type": "json_object"},
                )
                raw = resp.choices[0].message.content or ""
                usage = getattr(resp, "usage", None)
                usage_dict: Dict[str, int] = {}
                if usage is not None:
                    usage_dict = {
                        "calls": 1,
                        "input_tokens": int(getattr(usage, "prompt_tokens", 0) or 0),
                        "output_tokens": int(getattr(usage, "completion_tokens", 0) or 0),
                    }
                result = parse_claims(raw)
                result.usage = usage_dict
                return result
            except Exception as exc:  # noqa: BLE001 - 核验器失败放开，不阻断主链路
                last_error = f"{type(exc).__name__}: {exc}"
                logger.warning(f"claim 核验调用失败（第 {attempt + 1} 次）: {last_error}")
        return ClaimVerifyResult(error=last_error or "claim_verify_failed")
