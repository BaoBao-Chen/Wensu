# -*- coding: utf-8 -*-
"""本地 HTTP 桩：模拟 OpenAI 兼容 responses / chat/completions 端点，仅供离线自测。

- 只绑定 ``127.0.0.1``，不访问任何外部网络；
- 桩不校验密钥，``Authorization`` 头仅记录在案，用于断言错误信息不泄露凭证；
- 场景：
  1. ``responses_ok``：responses 正常返回 ``output[].content[].text``（混 reasoning 条目）；
  2. ``responses_401_then_chat``：responses 返回 401，自动回退 chat/completions 成功；
  3. ``both_fail``：两端点都失败，错误清晰且不泄露 key；
  4. ``responses_missing_text_then_chat``：responses 200 但缺文本字段，回退 chat 成功。
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional, Tuple

from eval.judge_clients import JudgeCallError, JudgeConfig, HttpJudge

SCENARIO_RESPONSES_OK = "responses_ok"
SCENARIO_RESPONSES_401_THEN_CHAT = "responses_401_then_chat"
SCENARIO_BOTH_FAIL = "both_fail"
SCENARIO_MISSING_TEXT_THEN_CHAT = "responses_missing_text_then_chat"

_STUB_VERDICT = {"verdict": "correct", "reason": "桩：关键点齐全，无冲突错述"}


def _responses_ok_payload() -> Dict[str, Any]:
    return {
        "id": "resp-stub-1",
        "output": [
            # reasoning 条目：解析时必须跳过
            {"type": "reasoning", "content": [
                {"type": "reasoning_text", "text": "这段思考链必须被忽略，不计入评审文本"}
            ]},
            # 正文 message 条目
            {"type": "message", "content": [
                {"type": "output_text", "text": json.dumps(_STUB_VERDICT, ensure_ascii=False)}
            ]},
        ],
        "usage": {
            "input_tokens": 111,
            "output_tokens": 22,
            "output_tokens_details": {"reasoning_tokens": 9},
        },
    }


def _chat_ok_payload() -> Dict[str, Any]:
    return {
        "choices": [
            {"message": {"content": json.dumps(_STUB_VERDICT, ensure_ascii=False)}}
        ],
        "usage": {"prompt_tokens": 101, "completion_tokens": 19,
                  "output_tokens_details": {"reasoning_tokens": 0}},
    }


def _responses_missing_text_payload() -> Dict[str, Any]:
    return {"id": "resp-stub-2", "output": [{"type": "reasoning", "content": []}], "usage": {}}


class _StubHandler(BaseHTTPRequestHandler):
    server_version = "judge-stub/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: D401 - 静音访问日志
        return

    def _send(self, status: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            body = {}
        server = self.server
        server.requests.append({  # type: ignore[attr-defined]
            "path": self.path,
            "body": body,
            "has_auth": bool(self.headers.get("Authorization")),
        })

        scenario = server.scenario  # type: ignore[attr-defined]
        if self.path.endswith("/responses"):
            if scenario == SCENARIO_RESPONSES_OK:
                self._send(200, _responses_ok_payload())
            elif scenario == SCENARIO_RESPONSES_401_THEN_CHAT:
                self._send(401, {"error": {"message": "invalid api key (stub)"}})
            elif scenario == SCENARIO_MISSING_TEXT_THEN_CHAT:
                self._send(200, _responses_missing_text_payload())
            else:
                self._send(500, {"error": {"message": "responses boom (stub)"}})
            return
        if self.path.endswith("/chat/completions"):
            if scenario == SCENARIO_BOTH_FAIL:
                self._send(500, {"error": {"message": "chat boom (stub)"}})
                return
            self._send(200, _chat_ok_payload())
            return
        self._send(404, {"error": {"message": "unknown endpoint"}})


class StubServer:
    """本地桩服务上下文管理器：127.0.0.1 随机端口。"""

    def __init__(self, scenario: str) -> None:
        self.scenario = scenario
        self.requests: List[Dict[str, Any]] = []
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
        # 处理函数拿到的是 httpd 本体，状态直接挂到 httpd 上共享引用
        self._httpd.requests = self.requests
        self._httpd.scenario = scenario
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{port}/v1"

    def __enter__(self) -> "StubServer":
        self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=2)


def _make_judge(stub: StubServer, secret: str, provider: str = "responses") -> HttpJudge:
    cfg = JudgeConfig(
        role="secondary", name="桩评", model="stub-model",
        base_url=stub.base_url, fallback_base_url=stub.base_url,
        api_key=secret, provider=provider, sleep=lambda _: None,
    )
    return HttpJudge(cfg)


def run_selftest(sleep: Optional[Callable[[float], None]] = None) -> int:
    """三场景桩自测；全部 PASS 返回 0，否则 1。不发任何真实网络请求。"""
    noop = sleep or (lambda _: None)
    results: List[Tuple[str, bool, str]] = []
    secret = "sk-ws-selftest-secret-99887766"

    # 场景 ①：responses 正常返回 output[].content[].text
    try:
        with StubServer(SCENARIO_RESPONSES_OK) as stub:
            judge = _make_judge(stub, secret)
            judge.cfg.sleep = noop
            out = judge.judge("自测 prompt ①")
        ok = (
            out["protocol_used"] == "responses"
            and out["verdict"] == "correct"
            and out["usage"]["reasoning_tokens"] == 9
            and out["usage"]["total_tokens"] == 133
        )
        results.append(("① responses 正常返回 output[].content[].text", ok,
                        f"protocol={out.get('protocol_used')}, verdict={out.get('verdict')}"))
    except Exception as exc:  # noqa: BLE001 - 自测兜底
        results.append(("① responses 正常返回 output[].content[].text", False, repr(exc)))

    # 场景 ②：responses 401 自动回退 chat/completions 成功
    try:
        with StubServer(SCENARIO_RESPONSES_401_THEN_CHAT) as stub:
            judge = _make_judge(stub, secret)
            judge.cfg.sleep = noop
            out = judge.judge("自测 prompt ②")
        used_paths = [r["path"] for r in stub.requests]
        ok = (
            out["protocol_used"] == "chat_completions"
            and out["verdict"] == "correct"
            and any(p.endswith("/responses") for p in used_paths)
            and any(p.endswith("/chat/completions") for p in used_paths)
        )
        results.append(("② responses 401 自动回退 chat/completions", ok,
                        f"protocol={out.get('protocol_used')}, paths={used_paths}"))
    except Exception as exc:  # noqa: BLE001
        results.append(("② responses 401 自动回退 chat/completions", False, repr(exc)))

    # 场景 ③：两端点都失败，错误清晰且不泄露 key
    try:
        with StubServer(SCENARIO_BOTH_FAIL) as stub:
            judge = _make_judge(stub, secret)
            judge.cfg.sleep = noop
            try:
                judge.judge("自测 prompt ③")
                err = "未抛异常"
                ok = False
            except JudgeCallError as exc:
                err = str(exc)
                ok = secret not in err and "Bearer" not in err and "sk-ws" not in err
        results.append(("③ 双端点失败：错误清晰且不泄露 key", ok, err[:160]))
    except Exception as exc:  # noqa: BLE001
        results.append(("③ 双端点失败：错误清晰且不泄露 key", False, repr(exc)))

    print("[judge-selftest] 本地桩三场景自测（不发真实网络请求）")
    all_pass = True
    for name, ok, detail in results:
        mark = "PASS" if ok else "FAIL"
        if not ok:
            all_pass = False
        tail = "" if ok else f" — {detail}"
        print(f"[{mark}] {name}{tail}")
    return 0 if all_pass else 1
