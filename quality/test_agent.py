import json
from unittest.mock import Mock

import pytest

from codepilot.agent import OpenAIResponses
from codepilot.service import ReviewService


def replay(tmp_path, **changes):
    answer = {
        "file": "pricing.py",
        "line": 2,
        "test": "test_order_2",
        "rule": "CPN-100@2026.12",
        "operator": ">=",
        "threshold": 10000,
        "delta": -1000,
        "analysis": "测试建议",
    } | changes
    tools = ["read_rule", "read_report", "read_source"]

    def send(url, body, key, budget):
        assert url == "https://api.openai.com/v1/responses" and key == "test-only"
        assert not body["store"] and not body["parallel_tool_calls"]
        assert body["text"]["format"]["strict"] is True
        assert {t["name"] for t in body["tools"]} == set(tools)
        assert "test_probe" not in json.dumps(body)
        assert "hostname" not in json.dumps(body)
        i = budget.rounds - 1
        assert len(body["input"]) == 1 + 3 * i
        if i:
            assert body["input"][-1]["call_id"] == f"call_{i - 1}"
            assert body["input"][-3]["encrypted_content"] == "private-reasoning"
        if i < len(tools):
            return [
                {"type": "reasoning", "encrypted_content": "private-reasoning"},
                {
                    "type": "function_call",
                    "name": tools[i],
                    "arguments": "{}",
                    "call_id": f"call_{i}",
                },
            ]
        return [
            {"type": "message", "content": [{"type": "output_text", "text": json.dumps(answer)}]}
        ]

    adapter = OpenAIResponses("test-only", send)
    s = ReviewService(tmp_path, transport=adapter, mode="test")
    try:
        row = s.start("a", "coupon")
        body = json.dumps(row, ensure_ascii=False)
        assert "test-only" not in body and "private-reasoning" not in body
        assert row["state"] == "AWAITING_APPROVAL"
        assert row["data"]["runs"][0]["rounds"] == 4
        return row["data"]["model"]
    finally:
        s.close()


def test_multiple_calls_keep_encrypted_items_out_of_storage(tmp_path):
    assert replay(tmp_path)["state"] == "FIELDS_MATCHED"


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"rule": "CPN-100@2026.10"}, "INVALID_CITATION"),
        ({"line": 1}, "INVALID_CITATION"),
        ({"test": "test_order_1"}, "INVALID_CITATION"),
        ({"threshold": 9999}, "RULE_DISAGREEMENT"),
        ({"extra": "unapproved code"}, "INVALID_OUTPUT"),
    ],
)
def test_invalid_advice_cannot_change_patch(tmp_path, changes, reason):
    assert replay(tmp_path, **changes)["reason"] == reason


@pytest.mark.parametrize(
    "error,reason",
    [(TimeoutError(), "MODEL_UNAVAILABLE"), (ValueError("PRIVATE"), "INVALID_OUTPUT")],
)
def test_degraded_model_keeps_verified_result(tmp_path, error, reason):
    model = Mock(side_effect=error)
    s = ReviewService(tmp_path, transport=model, mode="test")
    try:
        result = s.start("tester", "coupon")
        assert model.call_count == 1
        assert result["data"]["model"]["reason"] == reason
        assert "PRIVATE" not in str(result)
        assert result["state"] == "AWAITING_APPROVAL"
        assert result["data"]["options"][0]["condition"] == [">=", 10000, -1000]
        for name in ("conflict", "healthy", "stale-test", "green-drift"):
            r = s.start("tester", name)
            assert r["data"]["model"]["state"] == "SKIPPED"
        assert model.call_count == 1
    finally:
        s.close()
