"""测试: 第 2 层原子 claim 核验的枚举解析与 fail-open（不打网络）"""
from __future__ import annotations

from app.core.claim_verifier import (
    CLAIM_SCHEMA,
    ClaimVerifier,
    STATUS_PARTIAL,
    STATUS_SUPPORTED,
    STATUS_UNSUPPORTED,
    parse_claims,
)


class TestParseClaims:
    def test_valid_enum_parsed(self):
        raw = (
            '{"claims": ['
            '{"claim": "论文发表于 2001 年", "status": "supported"},'
            '{"claim": "样本量为 142 篇", "status": "partial", "note": "仅有部分依据"}'
            "]} "
        )
        result = parse_claims(raw)
        assert result.parsed is True
        assert result.supported_count == 1
        assert result.partial_count == 1
        assert result.unsupported_count == 0
        assert abs(result.supported_ratio - 0.75) < 1e-3

    def test_illegal_status_falls_back_to_unsupported(self):
        raw = '{"claims": [{"claim": "某断言", "status": "maybe"}]}'
        result = parse_claims(raw)
        assert result.parsed is True
        assert result.unsupported_count == 1
        assert result.claims[0].status == STATUS_UNSUPPORTED

    def test_non_json_fail_open(self):
        result = parse_claims("模型没有返回 JSON，只有一段自然语言。")
        assert result.parsed is False
        assert result.unsupported_count == 0
        assert result.supported_ratio == 0.0

    def test_empty_claims_fail_open(self):
        result = parse_claims('{"claims": []}')
        assert result.parsed is False
        assert result.error == "empty_claims"

    def test_schema_enum_and_closed(self):
        # schema 强制枚举、additionalProperties 关闭
        statuses = CLAIM_SCHEMA["properties"]["claims"]["items"]["properties"]["status"]
        assert statuses["enum"] == [STATUS_SUPPORTED, STATUS_PARTIAL, STATUS_UNSUPPORTED]
        assert CLAIM_SCHEMA["additionalProperties"] is False
        item = CLAIM_SCHEMA["properties"]["claims"]["items"]
        assert item["additionalProperties"] is False

    def test_unexpected_fields_ignored(self):
        raw = '{"claims": [{"claim": "断言", "status": "supported", "extra": "x"}], "junk": 1}'
        result = parse_claims(raw)
        assert result.parsed is True
        assert result.claims[0].status == STATUS_SUPPORTED


class TestVerifierFailOpen:
    def test_empty_answer_no_call(self, monkeypatch):
        verifier = ClaimVerifier(api_key="x", base_url="http://x", model="m")
        # 不实例化客户端即可返回 fail-open 结果
        result = verifier.verify("问题", "", ["证据"])
        assert result.parsed is False
        assert result.unsupported_count == 0

    def test_client_failure_fail_open(self, monkeypatch):
        verifier = ClaimVerifier(api_key="x", base_url="http://x", model="m")

        def _raise(*_a, **_k):
            raise RuntimeError("网络不可用")

        monkeypatch.setattr(verifier, "_ensure_client", _raise)
        result = verifier.verify("问题", "答案内容", ["证据片段"])
        assert result.parsed is False
        assert result.error
