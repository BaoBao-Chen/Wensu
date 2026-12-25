# -*- coding: utf-8 -*-
"""评审器可插拔 / responses 协议 / 回退与脱敏逻辑自测（本地桩，不发真实网络请求）。

运行::

    F:\\project\\smartkb-rag\\.venv\\Scripts\\python.exe -m pytest tests/ -q -k "dual or judge"
"""
from __future__ import annotations

import json

import pytest

from eval.judge_clients import (
    JUDGE_SCHEMA,
    BudgetTracker,
    HttpJudge,
    JudgeCallError,
    JudgeConfig,
    extract_chat_text,
    extract_responses_text,
    parse_verdict,
    provider_of,
    read_dotenv_file,
    same_provider,
    usage_from_payload,
    resolve_judge_configs,
)
from eval.judge_stub import (
    SCENARIO_BOTH_FAIL,
    SCENARIO_MISSING_TEXT_THEN_CHAT,
    SCENARIO_RESPONSES_401_THEN_CHAT,
    SCENARIO_RESPONSES_OK,
    StubServer,
    run_selftest,
)

NOOP = lambda _: None  # noqa: E731 - 测试注入空退避


def _make_judge(stub: StubServer, secret: str, provider: str = "responses") -> HttpJudge:
    cfg = JudgeConfig(
        role="secondary", name="桩评", model="stub-model",
        base_url=stub.base_url, fallback_base_url=stub.base_url,
        api_key=secret, provider=provider, sleep=NOOP,
    )
    return HttpJudge(cfg)


# --------------------------------------------------------------------------- #
# 解析纯函数
# --------------------------------------------------------------------------- #


def test_extract_responses_text_skips_reasoning_and_scans_all_items():
    payload = {
        "output": [
            {"type": "reasoning", "content": [
                {"type": "reasoning_text", "text": "思考链必须忽略"}
            ]},
            {"type": "message", "content": [
                {"type": "output_text", "text": '{"verdict": "correct", "reason": "一"}'}
            ]},
            {"type": "message", "content": [
                {"type": "output_text", "text": '{"verdict": "partial", "reason": "二"}'}
            ]},
        ]
    }
    text = extract_responses_text(payload)
    assert "思考链" not in text
    assert "一" in text and "二" in text


def test_extract_responses_text_missing():
    assert extract_responses_text({}) == ""
    assert extract_responses_text({"output": "not-list"}) == ""


def test_extract_chat_text():
    payload = {"choices": [{"message": {"content": '{"verdict": "wrong"}'}}]}
    assert extract_chat_text(payload) == '{"verdict": "wrong"}'
    assert extract_chat_text({"choices": []}) == ""


def test_usage_responses_incl_reasoning():
    payload = {"usage": {"input_tokens": 111, "output_tokens": 22,
                         "output_tokens_details": {"reasoning_tokens": 9}}}
    usage = usage_from_payload(payload, "responses")
    assert usage["prompt_tokens"] == 111
    assert usage["completion_tokens"] == 22
    assert usage["reasoning_tokens"] == 9
    assert usage["total_tokens"] == 133


def test_parse_verdict_normalizes_legacy():
    parsed = parse_verdict('{"verdict": "partially_correct", "reason": "x"}')
    assert parsed["verdict"] == "partial"
    parsed = parse_verdict('{"verdict": "incorrect", "reason": "y"}')
    assert parsed["verdict"] == "wrong"
    bad = parse_verdict("不是 JSON")
    assert bad["verdict"] == "wrong" and bad["parsed"] is False


def test_provider_and_same_provider():
    assert provider_of("deepseek-flash") == "deepseek"
    assert provider_of("qwen4-max") == "qwen"
    assert same_provider("deepseek-flash", "deepseek-chat") is True
    assert same_provider("deepseek-flash", "qwen4-max") is False


# --------------------------------------------------------------------------- #
# 本地桩三场景
# --------------------------------------------------------------------------- #


def test_responses_ok_via_stub():
    secret = "sk-ws-unit-secret-123"
    with StubServer(SCENARIO_RESPONSES_OK) as stub:
        judge = _make_judge(stub, secret)
        out = judge.judge("题面")
    assert out["protocol_used"] == "responses"
    assert out["verdict"] == "correct"
    assert out["usage"]["reasoning_tokens"] == 9
    assert out["usage"]["total_tokens"] == 133
    # responses 请求体带 json_schema 结构化输出格式
    body = stub.requests[0]["body"]
    assert body["model"] == "stub-model"
    assert body["text"]["format"]["type"] == "json_schema"
    assert body["text"]["format"]["schema"] == JUDGE_SCHEMA


def test_fallback_on_401_to_chat():
    secret = "sk-ws-unit-secret-456"
    with StubServer(SCENARIO_RESPONSES_401_THEN_CHAT) as stub:
        judge = _make_judge(stub, secret)
        out = judge.judge("题面")
    paths = [r["path"] for r in stub.requests]
    assert any(p.endswith("/responses") for p in paths)
    assert any(p.endswith("/chat/completions") for p in paths)
    assert out["protocol_used"] == "chat_completions"
    assert out["verdict"] == "correct"


def test_fallback_on_missing_text_field():
    with StubServer(SCENARIO_MISSING_TEXT_THEN_CHAT) as stub:
        judge = _make_judge(stub, "sk-x")
        out = judge.judge("题面")
    assert out["protocol_used"] == "chat_completions"
    assert out["verdict"] == "correct"


def test_both_fail_error_is_sanitized():
    secret = "sk-ws-unit-secret-789"
    with StubServer(SCENARIO_BOTH_FAIL) as stub:
        judge = _make_judge(stub, secret)
        with pytest.raises(JudgeCallError) as exc_info:
            judge.judge("题面")
    err = str(exc_info.value)
    assert secret not in err
    assert "Bearer" not in err
    assert "sk-ws" not in err
    assert "responses" in err and "chat" in err


def test_judge_twice_self_consistency():
    with StubServer(SCENARIO_RESPONSES_OK) as stub:
        judge = _make_judge(stub, "sk-x")
        twice = judge.judge_twice("题面")
    assert twice["self_consistent"] is True
    assert twice["pass1"]["verdict"] == twice["pass2"]["verdict"] == "correct"


# --------------------------------------------------------------------------- #
# 配置解析
# --------------------------------------------------------------------------- #


def test_resolve_configs_two_models():
    file_env = {
        "LLM_MODEL": "deepseek-flash",
        "LLM_BASE_URL": "https://api.deepseek.com",
        "LLM_API_KEY": "sk-main",
        "JUDGE_MODEL": "qwen4-max",
        "JUDGE_BASE_URL": "https://qianwenaiapi.example/v1",
        "JUDGE_FALLBACK_BASE_URL": "https://dashscope.example/v1",
        "JUDGE_LLM_API_KEY": "sk-ws-secret",
        "JUDGE_PROVIDER": "responses",
    }
    main, sec, mode = resolve_judge_configs(
        cli={}, file_env=file_env,
        fallback_llm_model="deepseek-flash",
        fallback_llm_base_url="https://api.deepseek.com",
        fallback_llm_api_key="sk-main",
    )
    assert main.model == "deepseek-flash"
    assert main.provider == "chat"
    assert sec.model == "qwen4-max"
    assert sec.provider == "responses"
    assert sec.fallback_base_url == "https://dashscope.example/v1"
    assert sec.api_key == "sk-ws-secret"
    assert mode == "two_models"


def test_main_prefers_llm_env_not_judge_env():
    """主评默认完全复用 LLM_*，不得落到副评的 JUDGE_BASE_URL / JUDGE_LLM_API_KEY。"""
    file_env = {
        "LLM_MODEL": "deepseek-flash",
        "LLM_BASE_URL": "https://api.deepseek.com",
        "LLM_API_KEY": "sk-main-llm",
        "JUDGE_MODEL": "qwen4-max",
        "JUDGE_BASE_URL": "https://qianwenaiapi.example/v1",
        "JUDGE_LLM_API_KEY": "sk-ws-secondary",
        "JUDGE_PROVIDER": "responses",
    }
    main, sec, _ = resolve_judge_configs(
        cli={}, file_env=file_env,
        fallback_llm_model="deepseek-flash",
        fallback_llm_base_url="https://api.deepseek.com",
        fallback_llm_api_key="sk-main-llm",
    )
    assert main.base_url == "https://api.deepseek.com"
    assert main.api_key == "sk-main-llm"
    assert main.api_key != "sk-ws-secondary"
    assert main.provider == "chat"
    # 副评仍走异厂端点与共用评审 key
    assert sec.base_url == "https://qianwenaiapi.example/v1"
    assert sec.api_key == "sk-ws-secondary"


def test_resolve_configs_legacy_same_model_and_cli_override():
    main, sec, mode = resolve_judge_configs(
        cli={"secondary_model": "", "main_protocol": "responses"},
        file_env={},
        fallback_llm_model="deepseek-flash",
        fallback_llm_base_url="https://api.deepseek.com",
        fallback_llm_api_key="sk-main",
    )
    assert sec.model == main.model == "deepseek-flash"
    assert mode == "same_model_two_temp"
    assert main.provider == "responses"

    main2, sec2, _ = resolve_judge_configs(
        cli={"main_model": "cli-main", "secondary_model": "cli-sec"},
        file_env={},
        fallback_llm_model="deepseek-flash",
        fallback_llm_base_url="https://api.deepseek.com",
        fallback_llm_api_key="sk-main",
    )
    assert main2.model == "cli-main" and sec2.model == "cli-sec"


def test_read_dotenv_file(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# 注释行\nLLM_MODEL=deepseek-flash\nJUDGE_LLM_API_KEY=\"sk-ws-abc\"\n",
        encoding="utf-8",
    )
    env = read_dotenv_file(env_file)
    assert env["LLM_MODEL"] == "deepseek-flash"
    assert env["JUDGE_LLM_API_KEY"] == "sk-ws-abc"


# --------------------------------------------------------------------------- #
# 自测入口
# --------------------------------------------------------------------------- #


def test_selftest_all_pass():
    assert run_selftest() == 0


# --------------------------------------------------------------------------- #
# N 次自洽与预算闸
# --------------------------------------------------------------------------- #


def test_judge_n_times_self_consistent():
    with StubServer(SCENARIO_RESPONSES_OK) as stub:
        judge = _make_judge(stub, "sk-x")
        outcome = judge.judge_n_times("题面", 3)
    assert outcome["self_consistent"] is True
    assert set(outcome["verdicts"]) == {"correct"}
    assert set(outcome["passes"].keys()) == {"pass1", "pass2", "pass3"}
    assert len(stub.requests) == 3


def test_budget_tracker_gate_counts_reasoning():
    budget = BudgetTracker(cap_cny=0.0)
    # 即使金额为 0，先计入一笔含 reasoning 的 usage
    budget.add({"prompt_tokens": 100, "completion_tokens": 50, "reasoning_tokens": 20,
                "total_tokens": 150})
    assert budget.calls == 1
    assert budget.reasoning_tokens == 20
    assert budget.exceeded is True  # 实际费用 > 0 即超零元上限
    dumped = budget.as_dict()
    assert dumped["budget_exceeded"] is True
    assert dumped["actual_cost_cny"] == budget.total_cost_est
    assert dumped["usage"]["reasoning_tokens"] == 20


def test_budget_gate_stops_before_stub_call():
    """预算闸：超闸时在发请求前停止，桩上不产生任何调用。"""
    budget = BudgetTracker(cap_cny=0.0)
    with StubServer(SCENARIO_RESPONSES_OK) as stub:
        judge = _make_judge(stub, "sk-x")
        proj = budget.estimate(prompt_tokens=1000, max_output_tokens=1200)
        if budget.total_cost_est + proj > budget.cap_cny:
            budget.stopped_reason = "预算触顶：未发起评审调用"
        else:
            judge.judge_n_times("题面", 2)
    assert budget.stopped_reason.startswith("预算触顶")
    assert stub.requests == []


def test_budget_estimate_and_gate():
    budget = BudgetTracker(cap_cny=3.0)
    proj = budget.estimate(prompt_tokens=1000, max_output_tokens=1200)
    assert proj > 0
    # 上限内：未超闸
    assert budget.exceeded is False
    # 直接把台账推到超闸
    budget.add({"prompt_tokens": 10_000_000, "completion_tokens": 10_000_000,
                "reasoning_tokens": 1_000_000, "total_tokens": 10_000_000})
    assert budget.exceeded is True
