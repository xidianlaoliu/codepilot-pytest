"""006-A · 模型回复离线构造，工具和 pytest 在本地真实执行。"""

import unittest
from pathlib import Path
from unittest.mock import Mock

from examples.coupon.replay import HERE, sample_run
from mini_paicli import run_turn
from observability import run
from tool_registry import Tool, ToolRegistry, ToolResult
from report_validation import verified_snapshot
from tools_demo import coupon_tools, snapshot_tools
from react_demo import scripted_chat


def request(ident, name="check", args="{}"):
    return {
        "role": "assistant",
        "tool_calls": [
            {
                "id": ident,
                "type": "function",
                "function": {"name": name, "arguments": args},
            }
        ],
    }


class ReactTests(unittest.TestCase):
    def test_report_then_source_in_one_turn(self):
        history = []
        rows = []
        source = (HERE / "pricing.py").read_text(encoding="utf-8")

        def chat(messages):
            history.append(messages)
            if len(messages) == 1:
                return request("report", "read_report")
            if len(messages) == 3:
                self.assertIn("test_exact", messages[-1]["result"].data)
                return request("source", "read_source", '{"path":"pricing.py"}')
            self.assertEqual(
                [m["role"] for m in messages],
                ["user", "assistant", "tool", "assistant", "tool"],
            )
            for i in (1, 3):
                self.assertEqual(
                    messages[i]["tool_calls"][0]["id"], messages[i + 1]["tool_call_id"]
                )
            return {"content": messages[-1]["result"].data}

        with sample_run(source) as (root, _), run(rows.append):
            actual = run_turn(
                "PRIVATE_PROMPT", chat=chat, cwd=root, registry=coupon_tools(root)
            )
        self.assertEqual(actual, source)
        self.assertEqual([len(batch) for batch in history], [1, 3, 5])
        self.assertEqual(
            [r["round"] for r in rows if r.get("event") == "agent.round"], [1, 2, 3]
        )
        for marker in ("PRIVATE_PROMPT", "test_exact", "<testsuite", "def payable"):
            self.assertNotIn(marker, str(rows))

    def test_snapshot_still_works_after_cleanup(self):
        source = (HERE / "pricing.py").read_text(encoding="utf-8")
        with sample_run(source) as (root, _):
            snapshot = verified_snapshot(root)
        self.assertFalse(root.exists())
        registry = snapshot_tools(snapshot)
        self.assertEqual(
            {s["name"] for s in registry.schemas()}, {"read_report", "read_source"}
        )
        answer = run_turn("定位", chat=scripted_chat, registry=registry, max_rounds=3)
        self.assertIn("test_exact", answer)
        self.assertIn("cents > 10_000", answer)
        self.assertEqual(
            registry.execute(
                "read_source", '{"path":"contract.py"}', call_id="bad"
            ).error_code,
            "PATH_DENIED",
        )

    def setUp(self):
        self.handler = Mock(return_value=ToolResult(True, data="ok"))
        self.registry = ToolRegistry()
        self.registry.register(Tool("check", "测试工具", {}, self.handler))

    def play(self, chat, **options):
        return run_turn(
            "test", chat=chat, cwd=Path("."), registry=self.registry, **options
        )

    def test_direct_answer(self):
        self.assertEqual(self.play(lambda _: {"content": "done"}), "done")
        self.handler.assert_not_called()

    def test_rejected_call_can_be_corrected(self):
        def chat(messages):
            if len(messages) == 1:
                return request("bad", "read_file", '{"path":"pricing.py"}')
            if len(messages) == 3:
                self.assertEqual(messages[-1]["result"].error_code, "UNKNOWN_TOOL")
                return request("retry")
            return {"content": messages[-1]["content"]}

        self.assertEqual(self.play(chat), "ok")
        self.handler.assert_called_once()

    def test_duplicate_id_stops_before_second_execution(self):
        chat = Mock(side_effect=[request("same"), request("same")])
        with self.assertRaisesRegex(ValueError, "重复"):
            self.play(chat)
        self.handler.assert_called_once()

    def test_round_limit_does_not_execute_unobservable_tool(self):
        chat = Mock(side_effect=[request("first"), request("last")])
        with self.assertRaisesRegex(RuntimeError, "轮次"):
            self.play(chat, max_rounds=2)
        self.assertEqual(chat.call_count, 2)
        self.handler.assert_called_once()

    def test_final_answer_on_last_round_is_allowed(self):
        chat = Mock(side_effect=[request("first"), {"content": "done"}])
        self.assertEqual(self.play(chat, max_rounds=2), "done")

    def test_bad_limits_rejected_before_chat(self):
        chat = Mock()
        for n in [0, -1, True, 1.5]:
            with self.subTest(limit=n), self.assertRaises(ValueError):
                self.play(chat, max_rounds=n)
        chat.assert_not_called()

    def test_malformed_or_parallel_requests_do_not_execute(self):
        one = request("a")["tool_calls"][0]
        for reply in [
            {"tool_calls": [one, one]},
            {"tool_calls": [{}]},
            {"tool_calls": "x"},
            request(" "),
            {"tool_calls": [{"id": "no_args", "function": {"name": "check"}}]},
            {},
            {"content": None},
            {"tool_calls": [dict(one, type="other")]},
        ]:
            with self.subTest(reply=reply), self.assertRaises(ValueError):
                self.play(lambda _: reply)
        self.handler.assert_not_called()
