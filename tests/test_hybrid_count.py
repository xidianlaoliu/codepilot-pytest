"""HTTP 替身检查近限预检、时限和厂商隔离，不加载本地配置。"""

import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import deepseek_demo as demo
from execution_budget import BudgetExceeded, ExecutionBudget
from mini_paicli import run_turn


def response(**data):
    return io.BytesIO(json.dumps(data).encode())


class HybridCountTests(unittest.TestCase):
    def setUp(self):
        self.body = {
            "model": demo.DEFAULT_MODEL,
            "input": "x" * 900,
            "max_output_tokens": 1024,
            "reasoning": {"effort": "medium"},
            "tools": [demo.TOOL],
            "store": False,
        }
        self.budget = ExecutionBudget(max_tokens=1000)

    def test_preflight_can_rescue_overestimate_and_charges_once(self):
        finished = response(
            status="completed",
            output=[],
            usage={"input_tokens": 400, "output_tokens": 12},
        )

        def chat(messages):
            demo.request_responses(
                demo.OPENAI_URL, self.body, "test-only", budget=self.budget
            )
            return {"content": "done"}

        with patch.object(
            demo, "urlopen", side_effect=[response(input_tokens=400), finished]
        ) as http:
            self.assertEqual(
                run_turn(
                    "x" * 1200,
                    chat=chat,
                    budget=self.budget,
                    adapter_checks_input=True,
                    cwd=Path("."),
                ),
                "done",
            )
        first, second = http.call_args_list
        self.assertEqual(
            first.args[0].full_url, "https://api.openai.com/v1/responses/input_tokens"
        )
        self.assertEqual(
            set(json.loads(first.args[0].data)),
            {"model", "input", "reasoning", "tools"},
        )
        self.assertEqual(json.loads(second.args[0].data)["max_output_tokens"], 600)
        self.assertEqual(self.budget.tokens_used, 412)
        self.assertEqual(self.budget.usage_reports, 1)

    def test_near_limit_or_unavailable_never_generates(self):
        for value, reason in [
            (1000, "TOKEN_LIMIT"),
            (-1, "COUNT_UNAVAILABLE"),
            (True, "COUNT_UNAVAILABLE"),
            (None, "COUNT_UNAVAILABLE"),
            (TimeoutError(), "COUNT_UNAVAILABLE"),
        ]:
            item = (
                value if isinstance(value, Exception) else response(input_tokens=value)
            )
            with (
                self.subTest(value=value),
                patch.object(demo, "urlopen", side_effect=[item]) as http,
                self.assertRaises(BudgetExceeded) as err,
            ):
                demo.request_responses(
                    demo.OPENAI_URL, self.body, "test-only", budget=self.budget
                )
            self.assertEqual(err.exception.reason, reason)
            self.assertEqual(http.call_count, 1)

    def test_ark_never_forwards_to_openai(self):
        with patch.object(demo, "urlopen") as http, self.assertRaises(BudgetExceeded):
            demo.request_responses(
                demo.ARK_URL, self.body, "fake-ark", budget=self.budget
            )
        http.assert_not_called()

    def test_long_input_counts_before_generation_even_with_room(self):
        self.body["input"] = "x" * 8300
        with patch.object(
            demo,
            "urlopen",
            side_effect=[
                response(input_tokens=1600),
                response(status="completed", output=[]),
            ],
        ) as http:
            demo.request_responses(
                demo.OPENAI_URL, self.body, "fake", budget=ExecutionBudget()
            )
        self.assertEqual(http.call_count, 2)

    def test_preflight_exhausts_time(self):
        now = 0

        def wait(*args, **kwargs):
            nonlocal now
            now = 31
            return response(input_tokens=400)

        with (
            patch.object(demo, "urlopen", side_effect=wait) as http,
            self.assertRaises(BudgetExceeded) as err,
        ):
            demo.request_responses(
                demo.OPENAI_URL,
                self.body,
                "fake",
                budget=ExecutionBudget(clock=lambda: now, max_tokens=1000),
            )
        self.assertEqual(err.exception.reason, "REQUEST_TIMEOUT")
        http.assert_called_once()
        self.assertTrue(http.call_args.args[0].full_url.endswith("/input_tokens"))

    def test_count_spends_same_request_time(self):
        now = 0

        def respond(req, timeout):
            nonlocal now
            if req.full_url.endswith("input_tokens"):
                self.assertEqual(timeout, 30)
                now = 12
                return response(input_tokens=120)
            self.assertEqual(timeout, 18)
            return response(status="completed", output=[])

        with patch.object(demo, "urlopen", side_effect=respond) as http:
            demo.request_responses(
                demo.OPENAI_URL,
                self.body,
                "dummy",
                budget=ExecutionBudget(clock=lambda: now, max_tokens=1000),
            )
        self.assertEqual(http.call_count, 2)
