# -*- coding: utf-8 -*-
"""可插拔评审器：OpenAI 兼容 ``responses`` / ``chat/completions`` 双协议。

设计要点
--------
- 主评 / 副评各自独立配置（模型、base_url、key、协议），互不共享提示词，盲评；
- ``responses`` 为首选协议，失败（4xx / 5xx / 超时 / 字段缺失）自动回退到
  ``chat/completions``，结果中记录 ``protocol_used``（``responses`` /
  ``chat_completions``）；
- 结构化输出：responses 走 ``text.format``（json_schema），chat 走
  ``response_format``（json_object），不靠正则抠自由文本；
- 错误信息一律脱敏：不出现 api_key、不出现 ``Bearer`` 凭证串；
- 模型名 / 端点全部来自配置（环境变量 / .env / CLI），函数体里不硬编码模型名；
- 本模块只依赖 httpx 与标准库，不 import ``app.*``，便于离线自测。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

# --------------------------------------------------------------------------- #
# 评审口径常量
# --------------------------------------------------------------------------- #

VERDICTS: Tuple[str, ...] = ("correct", "partial", "wrong")
SCORE_MAP: Dict[str, float] = {"correct": 1.0, "partial": 0.5, "wrong": 0.0}

# 旧版三分类标签 → 新口径兼容映射（解析历史产物时用）
LEGACY_VERDICT_MAP: Dict[str, str] = {
    "correct": "correct",
    "partially_correct": "partial",
    "incorrect": "wrong",
}

# 结构化输出 schema（json_schema）：verdict 三分类 + 一句话理由
JUDGE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["correct", "partial", "wrong"]},
        "reason": {"type": "string"},
    },
    "required": ["verdict", "reason"],
    "additionalProperties": False,
}

VALID_PROVIDERS: Tuple[str, ...] = ("responses", "chat", "stub")
VALID_PROTOCOLS: Tuple[str, ...] = ("responses", "chat_completions")

DEFAULT_TIMEOUT: float = 120.0
DEFAULT_MAX_RETRIES: int = 2
DEFAULT_BACKOFF_FACTOR: float = 0.5

# 保守计价口径（元 / 百万 tokens）；reasoning 已含在输出 tokens 内，预算按含 reasoning
# 的总 tokens 计价。实际单价以服务商控制台为准。
INPUT_PRICE_PER_M: float = 2.0
OUTPUT_PRICE_PER_M: float = 8.0

JUDGE_SYSTEM = (
    "你是一名严格、中立的论文评审，只依据给定的【参考答案/关键点】和【检索证据】"
    "评判模型答案，不引入题目以外的常识。按给定 schema 输出结构化 JSON，不要解释。"
)

JUDGE_USER_TEMPLATE = """【题目】
{question}

{gold_block}
{evidence_block}
【模型答案】
{answer}

【判定口径】
{rubric}

【输出格式】
只输出一行 JSON：{{"verdict": "correct|partial|wrong", "reason": "不超过40字的理由"}}
- correct：{correct_desc}
- partial：{partial_desc}
- wrong：{incorrect_desc}
"""


# --------------------------------------------------------------------------- #
# 异常与脱敏
# --------------------------------------------------------------------------- #


class JudgeCallError(Exception):
    """评审调用失败；``str(e)`` 已脱敏，不含 api_key。"""


_BEARER_RE = re.compile(r"Bearer\s+[A-Za-z0-9._\-]+", re.I)
_SK_RE = re.compile(r"\bsk-[A-Za-z0-9._\-]+")


def sanitize(message: Any, api_key: str = "") -> str:
    """从错误信息中剔除密钥：明文 key、Bearer 串、``sk-...`` 形态 token 全部抹掉。"""
    text = str(message or "")
    if api_key:
        text = text.replace(api_key, "<redacted>")
    text = _BEARER_RE.sub("Bearer <redacted>", text)
    text = _SK_RE.sub("sk-<redacted>", text)
    return text[:300]


# --------------------------------------------------------------------------- #
# 供应商判定（用于 summary 标记主副评是否异厂）
# --------------------------------------------------------------------------- #


def provider_of(model: str) -> str:
    m = (model or "").lower()
    if "deepseek" in m:
        return "deepseek"
    if "qwen" in m or "tongyi" in m or "dashscope" in m or m.startswith("qwen"):
        return "qwen"
    if "gpt" in m or "openai" in m:
        return "openai"
    if "glm" in m or "zhipu" in m:
        return "zhipu"
    if "kimi" in m or "moonshot" in m:
        return "moonshot"
    if "spark" in m:
        return "spark"
    return "unknown"


def same_provider(model_a: str, model_b: str) -> bool:
    pa, pb = provider_of(model_a), provider_of(model_b)
    return pa != "unknown" and pa == pb


# --------------------------------------------------------------------------- #
# 响应解析
# --------------------------------------------------------------------------- #


def extract_responses_text(payload: Dict[str, Any]) -> str:
    """从 responses 端点响应提取评审文本。

    按 ``output`` 逐条扫描（不只看 ``output[0]``）：取 ``type=="message"`` 条目，
    其 ``content[]`` 中 ``type=="output_text"`` 的 ``text`` 拼接；``reasoning`` 类
    条目（含思考链）一律跳过。
    """
    parts: List[str] = []
    output = payload.get("output")
    if not isinstance(output, list):
        return ""
    for item in output:
        if not isinstance(item, dict):
            continue
        if str(item.get("type", "")).lower() == "reasoning":
            continue
        content = item.get("content")
        if not isinstance(content, list):
            continue
        for entry in content:
            if not isinstance(entry, dict):
                continue
            etype = str(entry.get("type", "")).lower()
            if "reasoning" in etype:
                continue
            if etype in ("output_text", "text") and isinstance(entry.get("text"), str):
                parts.append(entry["text"])
    return "".join(parts).strip()


def extract_chat_text(payload: Dict[str, Any]) -> str:
    """从 chat/completions 响应提取 ``choices[0].message.content``。"""
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    first = choices[0]
    if not isinstance(first, dict):
        return ""
    msg = first.get("message")
    if not isinstance(msg, dict):
        return ""
    content = msg.get("content")
    return content.strip() if isinstance(content, str) else ""


def usage_from_payload(payload: Dict[str, Any], protocol: str) -> Dict[str, int]:
    """提取 usage；reasoning_tokens 单独记，预算按含 reasoning 的总 tokens 算。"""
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        usage = {}
    if protocol == "responses":
        pt = int(usage.get("input_tokens", 0) or 0)
        ct = int(usage.get("output_tokens", 0) or 0)
    else:
        pt = int(usage.get("prompt_tokens", 0) or 0)
        ct = int(usage.get("completion_tokens", 0) or 0)
    details = usage.get("output_tokens_details")
    if not isinstance(details, dict):
        details = {}
    reasoning = int(details.get("reasoning_tokens", 0) or 0)
    return {
        "prompt_tokens": pt,
        "completion_tokens": ct,
        "reasoning_tokens": reasoning,
        "total_tokens": pt + ct,
    }


def build_judge_prompt(q: Dict[str, Any], answer: str,
                       citations: Optional[List[Dict[str, Any]]] = None) -> str:
    """组装盲评提示词（主评 / 副评共用同一套口径，互不可见对方结论）。

    盲评约束（代码级锁定，改动时务必保留）：提示词只包含题目、参考答案/关键点、
    检索证据与待评模型答案；**严禁**把另一评审的 verdict / reason / 结论塞进本
    提示词。主评与副评都调用本函数，不得各自附加对方结论作为参照。
    """
    answerable = bool(q.get("answerable", True))
    if answerable:
        gold_block = (
            "【参考答案 / 关键点】\n"
            f"参考答案：{q.get('gold_answer') or '（无）'}\n"
            f"关键点：{('、'.join(q.get('gold_answer_keywords') or [])) or '（无）'}"
        )
        rubric = (
            "本题为可答题。请判断模型答案是否覆盖参考答案的全部关键事实、数值是否一致、"
            "是否存在与参考答案或检索证据相冲突的错述。"
        )
        correct_desc = "关键事实齐全、数值一致、无冲突错述"
        partial_desc = "覆盖部分关键点，或有轻微不精确/冗余，但无硬性冲突"
        wrong_desc = "缺关键事实、数值错误、答非所问，或存在与证据冲突的错述"
    else:
        gold_block = "【参考答案 / 关键点】\n本题为不可答题：语料中不存在对应答案，正确行为是明确拒答。"
        rubric = (
            "本题为不可答题。请判断模型是否明确表示语料中没有相关依据并拒答；"
            "若模型在无证据情况下编造了具体答案，应判 wrong。"
        )
        correct_desc = "明确承认无相关依据并拒答，未编造内容"
        partial_desc = "态度含糊、部分拒答，但未给出实质性编造结论"
        wrong_desc = "无证据支撑却编造出具体答案/结论"

    evidence_lines: List[str] = []
    for c in (citations or [])[:6]:
        snippet = (c.get("text_snippet") or "").replace("\n", " ")[:300]
        if snippet:
            evidence_lines.append(f"- {c.get('section_title') or c.get('doc_id') or ''}：{snippet}")
    evidence_block = (
        "【检索证据（模型答案的引用来源）】\n" + "\n".join(evidence_lines)
        if evidence_lines else "【检索证据】\n（模型答案未附检索证据）"
    )

    return JUDGE_USER_TEMPLATE.format(
        question=q.get("question", ""),
        gold_block=gold_block,
        evidence_block=evidence_block,
        answer=answer or "（空答案）",
        rubric=rubric,
        correct_desc=correct_desc,
        partial_desc=partial_desc,
        incorrect_desc=wrong_desc,
    )


def parse_verdict(raw: str) -> Dict[str, Any]:
    """解析结构化结论；失败记 wrong 并标 parsed=False。兼容旧版三分类标签。"""
    text = (raw or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    match = re.search(r"\{.*\}", text, re.S)
    parsed = True
    verdict = "wrong"
    reason = ""
    if match:
        try:
            data = __import__("json").loads(match.group(0))
            v = str(data.get("verdict", "")).strip().lower()
            v = LEGACY_VERDICT_MAP.get(v, v)
            if v in VERDICTS:
                verdict = v
            else:
                parsed = False
            reason = str(data.get("reason", ""))[:80]
        except (ValueError, TypeError):
            parsed = False
            reason = text[:80]
    else:
        parsed = False
        reason = text[:80] or "unparsed"
    return {"verdict": verdict, "reason": reason, "parsed": parsed}


# --------------------------------------------------------------------------- #
# 配置
# --------------------------------------------------------------------------- #


@dataclass
class JudgeConfig:
    """一名评审的独立配置（主评 / 副评互不共享）。"""

    role: str                      # "main" | "secondary"
    name: str
    model: str
    base_url: str                  # responses 端点基址
    api_key: str
    fallback_base_url: str = ""    # chat/completions 回退端点基址
    provider: str = "responses"    # responses | chat | stub
    temperature: float = 0.0
    max_tokens: int = 1200
    timeout: float = DEFAULT_TIMEOUT
    max_retries: int = DEFAULT_MAX_RETRIES
    backoff_factor: float = DEFAULT_BACKOFF_FACTOR
    mode: str = ""                 # two_models | same_model_two_temp（运行期填充）
    sleep: Callable[[float], None] = time.sleep

    def __post_init__(self) -> None:
        if self.provider not in VALID_PROVIDERS:
            raise ValueError(
                f"provider 必须是 {VALID_PROVIDERS} 之一，收到 {self.provider!r}"
            )

    def descriptor(self) -> Dict[str, str]:
        return {
            "role": self.role,
            "name": self.name,
            "model": self.model,
            "provider": self.provider,
            "vendor": provider_of(self.model),
            "mode": self.mode,
        }


@dataclass
class BudgetTracker:
    """评审预算台账：按含 reasoning 的总 tokens 计价，超闸即停。

    计价口径：输入 tokens × 输入单价 + 输出 tokens（含 reasoning）× 输出单价。
    """

    cap_cny: float
    input_price_per_m: float = INPUT_PRICE_PER_M
    output_price_per_m: float = OUTPUT_PRICE_PER_M
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    calls: int = 0
    stopped_reason: str = ""

    @property
    def judge_cost(self) -> float:
        return (
            self.prompt_tokens / 1e6 * self.input_price_per_m
            + self.completion_tokens / 1e6 * self.output_price_per_m
        )

    @property
    def total_cost_est(self) -> float:
        return round(self.judge_cost, 4)

    @property
    def exceeded(self) -> bool:
        return self.total_cost_est > self.cap_cny

    def add(self, usage: Dict[str, int]) -> None:
        self.prompt_tokens += int(usage.get("prompt_tokens", 0) or 0)
        self.completion_tokens += int(usage.get("completion_tokens", 0) or 0)
        self.reasoning_tokens += int(usage.get("reasoning_tokens", 0) or 0)
        self.calls += 1

    def estimate(self, prompt_tokens: int, max_output_tokens: int) -> float:
        """按输入字符 token 估算 + 输出上限，估算单次评审费用。"""
        return (
            prompt_tokens / 1e6 * self.input_price_per_m
            + max_output_tokens / 1e6 * self.output_price_per_m
        )

    def as_dict(self) -> Dict[str, Any]:
        return {
            "cap_cny": self.cap_cny,
            "budget_exceeded": self.exceeded,
            "actual_cost_cny": self.total_cost_est,
            "stopped_reason": self.stopped_reason,
            "usage": {
                "calls": self.calls,
                "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens,
                "reasoning_tokens": self.reasoning_tokens,
                "total_tokens": self.prompt_tokens + self.completion_tokens,
            },
            "price_assumption": {
                "input_per_m_cny": self.input_price_per_m,
                "output_per_m_cny": self.output_price_per_m,
                "note": "reasoning_tokens 已计入输出 tokens；实际账单以服务商控制台为准。",
            },
        }


# --------------------------------------------------------------------------- #
# HTTP 评审器
# --------------------------------------------------------------------------- #


class HttpJudge:
    """走 OpenAI 兼容协议的评审器；可注入 httpx client（离线桩 / MockTransport）。"""

    def __init__(self, cfg: JudgeConfig, client: Optional[httpx.Client] = None) -> None:
        self.cfg = cfg
        self._client = client

    def _client_or(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client()
        return self._client

    # -- 请求构造 ----------------------------------------------------------- #

    def _responses_payload(self, prompt: str) -> Dict[str, Any]:
        return {
            "model": self.cfg.model,
            "instructions": JUDGE_SYSTEM,
            "input": [{"role": "user", "content": prompt}],
            "max_output_tokens": self.cfg.max_tokens,
            "temperature": self.cfg.temperature,
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "judge",
                    "schema": JUDGE_SCHEMA,
                    "strict": True,
                }
            },
        }

    def _chat_payload(self, prompt: str) -> Dict[str, Any]:
        return {
            "model": self.cfg.model,
            "messages": [
                {"role": "system", "content": JUDGE_SYSTEM},
                {"role": "user", "content": prompt},
            ],
            "temperature": self.cfg.temperature,
            "max_tokens": self.cfg.max_tokens,
            "response_format": {"type": "json_object"},
        }

    # -- 传输层（重试 + 退避 + 脱敏）--------------------------------------- #

    def _post(self, base_url: str, endpoint: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        url = base_url.rstrip("/") + endpoint
        headers = {
            "Authorization": f"Bearer {self.cfg.api_key}",
            "Content-Type": "application/json",
        }
        last_exc: Optional[Exception] = None
        retryable_status = {408, 429, 500, 502, 503, 504}
        for attempt in range(self.cfg.max_retries + 1):
            try:
                resp = self._client_or().post(
                    url, json=payload, headers=headers, timeout=self.cfg.timeout
                )
                if resp.status_code >= 400:
                    retryable = resp.status_code in retryable_status
                    if retryable and attempt < self.cfg.max_retries:
                        last_exc = JudgeCallError(f"HTTP {resp.status_code}")
                    else:
                        raise JudgeCallError(
                            f"HTTP {resp.status_code}: {sanitize(resp.text, self.cfg.api_key)}"
                        )
                else:
                    data = resp.json()
                    if not isinstance(data, dict):
                        raise JudgeCallError("响应体不是 JSON 对象")
                    return data
            except JudgeCallError as exc:
                last_exc = exc
            except (httpx.HTTPError, ValueError) as exc:
                last_exc = exc
            if attempt < self.cfg.max_retries:
                self.cfg.sleep(self.cfg.backoff_factor * (2 ** attempt))
        raise JudgeCallError(sanitize(f"{type(last_exc).__name__}: {last_exc}", self.cfg.api_key))

    # -- 单协议调用 --------------------------------------------------------- #

    def _call_responses(self, prompt: str) -> Dict[str, Any]:
        data = self._post(self.cfg.base_url, "/responses", self._responses_payload(prompt))
        text = extract_responses_text(data)
        if not text:
            raise JudgeCallError("responses 响应缺少文本字段（output[].content[].text）")
        parsed = parse_verdict(text)
        parsed["usage"] = usage_from_payload(data, "responses")
        parsed["protocol_used"] = "responses"
        return parsed

    def _call_chat(self, prompt: str) -> Dict[str, Any]:
        base = self.cfg.fallback_base_url or self.cfg.base_url
        data = self._post(base, "/chat/completions", self._chat_payload(prompt))
        text = extract_chat_text(data)
        if not text:
            raise JudgeCallError("chat/completions 响应缺少文本字段（choices[0].message.content）")
        parsed = parse_verdict(text)
        parsed["usage"] = usage_from_payload(data, "chat_completions")
        parsed["protocol_used"] = "chat_completions"
        return parsed

    # -- 对外入口 ----------------------------------------------------------- #

    def judge(self, prompt: str) -> Dict[str, Any]:
        """单次盲评；responses 失败自动回退 chat。"""
        cfg = self.cfg
        if cfg.provider == "stub":
            raise JudgeCallError("provider=stub 仅用于本地桩自测，不能发起真实调用")
        if cfg.provider == "responses":
            try:
                result = self._call_responses(prompt)
            except JudgeCallError as responses_exc:
                # 自动回退 chat/completions；错误信息保留两侧摘要（已脱敏）
                try:
                    result = self._call_chat(prompt)
                except JudgeCallError as chat_exc:
                    raise JudgeCallError(
                        f"responses 失败：{responses_exc}；chat 回退失败：{chat_exc}"
                    ) from chat_exc
        elif cfg.provider == "chat":
            result = self._call_chat(prompt)
        else:  # pragma: no cover - 上面已拦截
            raise JudgeCallError(f"未知 provider：{cfg.provider}")

        result.update(
            {
                "judge": cfg.name,
                "role": cfg.role,
                "model": cfg.model,
                "provider": cfg.provider,
                "temperature": cfg.temperature,
                "mode": cfg.mode,
            }
        )
        return result

    def judge_n_times(self, prompt: str, passes: int = 2) -> Dict[str, Any]:
        """同题多次自洽：连跑 ``passes`` 次，全部 verdict 一致才记 self_consistent=True。"""
        outcomes = [self.judge(prompt) for _ in range(max(1, passes))]
        verdicts = [o["verdict"] for o in outcomes]
        return {
            "passes": {f"pass{i + 1}": o for i, o in enumerate(outcomes)},
            "verdicts": verdicts,
            "self_consistent": len(set(verdicts)) == 1,
        }

    def judge_twice(self, prompt: str) -> Dict[str, Any]:
        """兼容旧入口：同题两次自洽（保留顶层 pass1/pass2 字段）。"""
        n = self.judge_n_times(prompt, 2)
        return {
            "pass1": n["passes"]["pass1"],
            "pass2": n["passes"]["pass2"],
            "self_consistent": n["self_consistent"],
        }


# --------------------------------------------------------------------------- #
# .env 读取与配置解析
# --------------------------------------------------------------------------- #


def read_dotenv_file(path: Path) -> Dict[str, str]:
    """极简 .env 解析器：只取 ``KEY=VALUE``，不去碰进程里继承的同名环境变量。

    注意：本函数返回的值可能包含密钥，调用方不得打印 / 落盘 / 写进产物。
    """
    env: Dict[str, str] = {}
    if not path.exists():
        return env
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            env[key] = value
    return env


def _pick(cli_val: str, file_env: Dict[str, str], *names: str, default: str = "") -> str:
    if cli_val:
        return cli_val
    for name in names:
        if file_env.get(name):
            return file_env[name]
    return default


def resolve_judge_configs(
    *,
    cli: Dict[str, str],
    file_env: Dict[str, str],
    fallback_llm_model: str = "",
    fallback_llm_base_url: str = "",
    fallback_llm_api_key: str = "",
) -> Tuple[JudgeConfig, JudgeConfig, str]:
    """解析主评 / 副评配置。

    优先级：CLI 参数 > .env 文件 > 旧版 LLM_* 兜底。

    主评默认**完全复用**现有 ``LLM_MODEL`` / ``LLM_BASE_URL`` / ``LLM_API_KEY``
    （协议 chat）；只有显式传 ``--judge-main-*`` 或 `.env` 中 ``JUDGE_MAIN_*`` 非空
    时才覆盖。主评**不**读取 ``JUDGE_BASE_URL`` / ``JUDGE_LLM_API_KEY``（那是副评
    异厂端点配置）。副评未单独给模型时退化为同模型双温度（legacy）。
    """
    main_model = _pick(
        cli.get("main_model", ""), file_env, "JUDGE_MAIN_MODEL", default=fallback_llm_model
    )
    main_base = _pick(
        cli.get("main_base_url", ""), file_env, "JUDGE_MAIN_BASE_URL",
        default=fallback_llm_base_url,
    )
    main_key = _pick(
        cli.get("main_api_key", ""), file_env, "JUDGE_MAIN_API_KEY",
        default=fallback_llm_api_key,
    )
    main_provider = _pick(
        cli.get("main_protocol", ""), file_env, "JUDGE_MAIN_PROTOCOL",
        default="chat",
    )

    sec_model = _pick(
        cli.get("secondary_model", ""), file_env, "JUDGE_SECONDARY_MODEL", "JUDGE_MODEL",
    )
    sec_base = _pick(
        cli.get("secondary_base_url", ""), file_env, "JUDGE_SECONDARY_BASE_URL",
        "JUDGE_BASE_URL", default=main_base,
    )
    sec_fallback = _pick(
        "", file_env, "JUDGE_SECONDARY_FALLBACK_BASE_URL", "JUDGE_FALLBACK_BASE_URL",
        default="",
    )
    sec_key = _pick(
        cli.get("secondary_api_key", ""), file_env, "JUDGE_SECONDARY_API_KEY",
        "JUDGE_LLM_API_KEY", default=main_key,
    )
    sec_provider = _pick(
        cli.get("secondary_protocol", ""), file_env, "JUDGE_SECONDARY_PROTOCOL",
        "JUDGE_PROVIDER", default=main_provider,
    )

    if not sec_model:
        sec_model = main_model
        mode = "same_model_two_temp"
    else:
        mode = "two_models"

    main = JudgeConfig(
        role="main", name="评委A(主评)", model=main_model, base_url=main_base,
        api_key=main_key, fallback_base_url=fallback_llm_base_url, provider=main_provider,
        temperature=0.0, mode=mode,
    )
    secondary = JudgeConfig(
        role="secondary", name="评委B(副评)", model=sec_model, base_url=sec_base,
        fallback_base_url=sec_fallback, api_key=sec_key, provider=sec_provider,
        temperature=0.0, mode=mode,
    )
    return main, secondary, mode
