"""用可控时钟检查预算，断言实际调用次数，避免测试真实等待或联网。"""

import io
import json
import unittest
from unittest.mock import Mock, patch

import deepseek_demo as demo
from execution_budget import BudgetExceeded, ExecutionBudget
from mini_paicli import Message, run_turn
from observability import run
from tool_registry import Tool, ToolRegistry, ToolResult


def ask(ident: str) -> Message:
    return {
        "tool_calls": [{"id": ident, "function": {"name": "check", "arguments": "{}"}}]
    }


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.tool = Mock(return_value=ToolResult(True, data="PRIVATE_CONTENT"))
        self.registry = ToolRegistry()
        self.registry.register(Tool("check", "离线", {}, self.tool))

    def budget(self, **kwargs):
        return ExecutionBudget(clock=lambda: self.now, **kwargs)

    def play(self, chat, budget):
        return run_turn(
            "PRIVATE_PROMPT", chat=chat, registry=self.registry, budget=budget
        )

    def test_http_timeout_shrinks_with_remaining_time(self):
        budget = self.budget()
        self.assertEqual(budget.timeout(), 30)
        self.now = 50
        body = {
            "input": [{"role": "user", "content": "hello"}],
            "max_output_tokens": 1024,
        }
        payload = {
            "status": "completed",
            "output": [],
            "usage": {"input_tokens": 30, "output_tokens": 4},
        }
        with patch.object(
            demo, "urlopen", return_value=io.BytesIO(json.dumps(payload).encode())
        ) as http:
            demo.request_responses(demo.OPENAI_URL, body, "test-only", budget=budget)
            self.assertEqual(http.call_args.kwargs["timeout"], 8)
        self.now = 58
        chat = Mock()
        with self.assertRaises(BudgetExceeded) as error:
            self.play(chat, budget)
        self.assertEqual(error.exception.reason, "TIME_LIMIT")
        chat.assert_not_called()

    def test_tool_limit_allows_final_answer(self):
        chat = Mock(side_effect=[ask("one"), {"content": "done"}])
        self.assertEqual(self.play(chat, self.budget(max_tools=1)), "done")
        self.tool.assert_called_once()

    def test_partial_receipts_without_payload_in_trace(self):
        rows = []
        chat = Mock(side_effect=[ask("one"), ask("two")])
        with run(rows.append), self.assertRaises(BudgetExceeded) as error:
            self.play(chat, self.budget(max_tools=1))
        self.assertEqual(error.exception.reason, "TOOL_LIMIT")
        self.assertEqual(error.exception.partial["one"].data, "PRIVATE_CONTENT")
        self.tool.assert_called_once()
        self.assertEqual(chat.call_count, 2)
        self.assertNotIn("PRIVATE_CONTENT", str(rows) + str(error.exception))
        self.assertNotIn("PRIVATE_PROMPT", str(rows))
        self.assertTrue(any(r.get("reason") == "TOOL_LIMIT" for r in rows))

    def test_late_model_cannot_start_tool(self):
        def late(messages):
            self.now = 59
            return ask("one")

        with self.assertRaises(BudgetExceeded) as error:
            self.play(late, self.budget())
        self.assertEqual(error.exception.reason, "TIME_LIMIT")
        self.tool.assert_not_called()

    def test_slow_tool_prevents_second_chat(self):
        def slow_tool():
            self.now = 58
            return ToolResult(True, data="already verified")

        self.tool.side_effect = slow_tool
        chat = Mock(return_value=ask("first"))
        with self.assertRaises(BudgetExceeded) as error:
            self.play(chat, self.budget())
        self.assertEqual(error.exception.partial["first"].data, "already verified")
        chat.assert_called_once()

    def test_input_must_fit_before_first_chat(self):
        chat = Mock()
        with self.assertRaises(BudgetExceeded) as error:
            self.play(chat, self.budget(max_tokens=1))
        self.assertEqual(error.exception.reason, "TOKEN_LIMIT")
        chat.assert_not_called()

    def test_reported_tokens_stop_followup(self):
        reply = ask("one")
        reply["usage"] = {"input_tokens": 900, "output_tokens": 100}
        chat = Mock(return_value=reply)
        budget = self.budget(max_tokens=1000)
        with self.assertRaises(BudgetExceeded) as error:
            self.play(chat, budget)
        self.assertEqual(error.exception.reason, "TOKEN_LIMIT")
        self.assertEqual(budget.tokens_used, 1000)
        self.tool.assert_not_called()
        chat.assert_called_once()

    def test_model_timeout(self):
        def late(messages):
            self.now = 31
            return {"content": "too late"}

        with self.assertRaises(BudgetExceeded) as error:
            self.play(late, self.budget())
        self.assertEqual(error.exception.reason, "REQUEST_TIMEOUT")

    def test_output_cap_and_zero_usage_not_double_counted(self):
        budget = self.budget(max_tokens=500)
        payload = {
            "status": "completed",
            "output": [],
            "usage": {"input_tokens": 0, "output_tokens": 0},
        }

        def chat(messages):
            demo.request_responses(
                demo.OPENAI_URL,
                {"input": messages, "max_output_tokens": 1024},
                "test-only",
                budget=budget,
            )
            return {"content": "done"}

        with patch.object(
            demo, "urlopen", return_value=io.BytesIO(json.dumps(payload).encode())
        ) as http:
            self.assertEqual(self.play(chat, budget), "done")
            self.assertLess(
                json.loads(http.call_args.args[0].data)["max_output_tokens"], 500
            )
        self.assertEqual(budget.tokens_used, 0)
        self.assertEqual(budget.usage_reports, 1)

    def test_full_history_is_checked_again(self):
        self.tool.return_value = ToolResult(True, data="x" * 2000)
        chat = Mock(return_value=ask("one"))
        budget = self.budget(max_tokens=1000)
        with self.assertRaises(BudgetExceeded) as error:
            self.play(chat, budget)
        self.assertEqual(error.exception.reason, "TOKEN_LIMIT")
        self.assertIn("one", error.exception.partial)
        chat.assert_called_once()

    def test_http_timeout_does_not_become_a_tool_error(self):
        with (
            patch.object(demo, "urlopen", side_effect=TimeoutError),
            self.assertRaises(BudgetExceeded) as error,
        ):
            demo.request_responses(
                demo.OPENAI_URL,
                {"input": [], "max_output_tokens": 1024},
                "test-only",
                budget=self.budget(),
            )
        self.assertEqual(error.exception.reason, "REQUEST_TIMEOUT")

    def test_pytest_shares_deadline_before_agent(self):
        from examples.coupon.replay import sample_run
        from workspace import local_workspace

        budget = self.budget()
        self.now = 58
        with (
            local_workspace() as work,
            patch("examples.coupon.replay.subprocess.run") as process,
        ):
            with self.assertRaises(BudgetExceeded):
                with sample_run("x=1", workspace=work, budget=budget):
                    self.fail("没有剩余时间不能启动测试")
            process.assert_not_called()
        self.assertFalse(work.root.exists())

    def test_invalid_limits(self):
        for opts in (
            {"total_seconds": float("nan")},
            {"reserve_seconds": 60},
            {"max_tools": -1},
            {"max_tokens": True},
            {"request_seconds": 0},
        ):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                self.budget(**opts)
