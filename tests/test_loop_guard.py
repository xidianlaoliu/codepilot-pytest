"""A 代表源码，B 代表报告。切换调用编号不应绕开检测。"""

import json
import unittest
from typing import Literal
from unittest.mock import Mock

from execution_budget import BudgetExceeded, ExecutionBudget
from mini_paicli import run_turn
from observability import run
from tool_registry import Tool, ToolRegistry, ToolResult


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.registry = ToolRegistry()
        self.a = Mock(return_value=ToolResult(True, data="PRIVATE_SOURCE"))
        self.b = Mock(return_value=ToolResult(True, data="PRIVATE_REPORT"))
        self.rows = []
        self.inputs = []
        self.budget = ExecutionBudget()

    def play(self, seq, policy: Literal["live", "snapshot"] | None = "snapshot"):
        self.registry.register(
            Tool(
                "A", "源码", {"path": ("a",), "start": None}, self.a, read_policy=policy
            )
        )
        self.registry.register(Tool("B", "报告", {}, self.b, read_policy=policy))

        def chat(messages):
            self.inputs.append(messages)
            i = len(self.inputs) - 1
            if i == len(seq):
                return {"content": "done"}
            name = seq[i]
            args = {"path": "a", "start": "1"} if name == "A" else {}
            if i % 2:
                args = dict(reversed(list(args.items())))
            return {
                "tool_calls": [
                    {
                        "id": f"id{i}",
                        "function": {"name": name, "arguments": json.dumps(args)},
                    }
                ]
            }

        with run(self.rows.append):
            return run_turn(
                "demo", chat=chat, registry=self.registry, budget=self.budget
            )

    def test_aba_is_allowed_without_duplicating_body(self):
        self.assertEqual(self.play("ABA"), "done")
        self.a.assert_called_once()
        self.assertEqual(self.budget.tools_used, 3)
        last = self.inputs[-1][-1]
        self.assertEqual(last["tool_call_id"], "id2")
        self.assertIn("id0", last["content"])
        self.assertNotIn("PRIVATE_SOURCE", str(last) + str(self.rows))

    def test_aaa_warns_then_accepts_final_answer(self):
        self.assertEqual(self.play("AAA"), "done")
        self.assertIn("改变", self.inputs[-1][-1]["content"])
        self.a.assert_called_once()

    def test_aaaa_stops_before_more_chat(self):
        with self.assertRaises(BudgetExceeded) as err:
            self.play("AAAA")
        self.assertEqual(err.exception.reason, "NO_PROGRESS")
        self.assertEqual(len(self.inputs), 4)
        self.a.assert_called_once()

    def test_alternating_same_results(self):
        with self.assertRaises(BudgetExceeded) as err:
            self.play("ABABAB")
        self.assertEqual(err.exception.reason, "NO_PROGRESS")
        self.assertIn("改变", self.inputs[4][-1]["content"])
        self.a.assert_called_once()
        self.b.assert_called_once()

    def test_changed_live_content_is_progress(self):
        self.a.side_effect = [ToolResult(True, data=str(i)) for i in range(4)]
        self.assertEqual(self.play("AAAA", "live"), "done")
        self.assertEqual(self.a.call_count, 4)
        self.assertEqual(self.inputs[-1][-1]["content"], "3")

    def test_failed_read_never_reuses_success(self):
        self.a.side_effect = [
            ToolResult(True, data="old"),
            ToolResult(False, error_code="INPUT_CHANGED"),
        ]
        self.play("AA", "live")
        self.assertEqual(self.inputs[-1][-1]["result"].error_code, "INPUT_CHANGED")
        self.assertNotIn("old", str(self.inputs[-1][-1]))

    def test_unchanged_live_results_still_recheck(self):
        self.play("AAA", "live")
        self.assertEqual(self.a.call_count, 3)
        self.assertIn("改变", self.inputs[-1][-1]["content"])

    def test_reuse_does_not_cross_turns(self):
        self.play("AA")
        chat = Mock(side_effect=[self.inputs[1][1], {"content": "new turn"}])
        run_turn("again", chat=chat, registry=self.registry)
        self.assertEqual(self.a.call_count, 2)

    def test_unmarked_tools_are_never_reused(self):
        self.play("AAAA", None)
        self.assertEqual(self.a.call_count, 4)
