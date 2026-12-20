"""006-D · 用事件同步线程，避免靠 sleep 猜取消时机。"""

import io
import json
import subprocess
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from unittest.mock import Mock, patch

import deepseek_demo
from examples.coupon.replay import sample_run
from execution_budget import ExecutionBudget
from mini_paicli import run_turn
from run_control import RunManager, RunCancelled
from tool_registry import Tool, ToolRegistry, ToolResult


def request():
    return {
        "tool_calls": [{"id": "one", "function": {"name": "read", "arguments": "{}"}}]
    }


class ControlTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(TemporaryDirectory()))
        self.rows = []
        self.manager = RunManager(base, self.rows.append)
        self.handle = self.manager.register("alice", "chat")
        self.ident = self.handle.context.run_id
        self.tool = Mock(return_value=ToolResult(True, data="ok"))
        self.registry = ToolRegistry()
        self.registry.register(Tool("read", "测试", {}, self.tool))

    def cancel(self):
        return self.manager.cancel("alice", self.ident)

    def test_cancel_before_start_and_duplicate(self):
        self.assertEqual(self.cancel(), "CANCELLED")
        with self.assertRaises(RunCancelled), self.manager.execute(self.handle):
            self.fail("已取消的任务不应运行")
        self.assertEqual(self.cancel(), "CANCELLED")
        self.assertEqual(self.manager.active_count, 0)

    def test_cancel_during_model_never_dispatches_late_tool(self):
        def chat(_):
            self.assertEqual(self.cancel(), "CANCELLING")
            return request()

        with self.assertRaises(RunCancelled), self.manager.execute(self.handle) as work:
            run_turn("test", registry=self.registry, chat=chat)
        self.tool.assert_not_called()
        self.assertFalse(work.root.exists())
        self.assertEqual(self.handle.state, "CANCELLED")
        self.assertEqual(self.rows[-1]["status"], "cancelled")
        self.assertEqual(self.rows[-1]["trace_id"], self.ident)

    def test_cancel_during_tool_never_starts_next_chat(self):
        def read():
            self.cancel()
            return ToolResult(True, data="late")

        self.tool.side_effect = read
        chat = Mock(return_value=request())
        with self.assertRaises(RunCancelled), self.manager.execute(self.handle):
            run_turn("test", registry=self.registry, chat=chat)
        chat.assert_called_once()
        self.tool.assert_called_once()

    def test_cancel_during_preflight_skips_http_generation(self):
        def count(*args, **kwargs):
            self.cancel()
            return io.BytesIO(json.dumps({"input_tokens": 10}).encode())

        with patch.object(deepseek_demo, "urlopen", side_effect=count) as http:
            with self.assertRaises(RunCancelled), self.manager.execute(self.handle):
                deepseek_demo.request_responses(
                    deepseek_demo.OPENAI_URL,
                    {"input": "x" * 8500, "max_output_tokens": 100},
                    "fake",
                    budget=ExecutionBudget(),
                )
            http.assert_called_once()

    def test_cancel_during_pytest_skips_verification(self):
        def canceled(*args, **kwargs):
            self.cancel()
            return subprocess.CompletedProcess([], 0)

        with (
            patch("examples.coupon.replay.subprocess.run", side_effect=canceled),
            patch("examples.coupon.replay.verify_report") as verify,
        ):
            with (
                self.assertRaises(RunCancelled),
                self.manager.execute(self.handle) as work,
                sample_run("x=1", workspace=work),
            ):
                self.fail()
            verify.assert_not_called()
            self.assertFalse(work.root.exists())

    def test_cancel_before_interrupt_binding(self):
        interrupt = Mock()
        with self.assertRaises(RunCancelled), self.manager.execute(self.handle):
            self.cancel()
            with self.handle.interruptible(interrupt):
                self.fail("停止后不能进入新操作")
        interrupt.assert_called_once()

    def test_same_session_independent_and_double_cancel(self):
        other = self.manager.register("alice", "chat")
        ready = Barrier(3, timeout=5)
        resume = Event()
        interrupt = Mock()

        def worker(handle):
            with self.manager.execute(handle) as work:
                with handle.interruptible(interrupt):
                    ready.wait()
                    self.assertTrue(resume.wait(5))
                    self.assertTrue(work.root.is_dir())
                    return run_turn(
                        "test",
                        chat=lambda _: {"content": "done"},
                        registry=self.registry,
                    )

        with ThreadPoolExecutor(2) as pool:
            a, b = pool.submit(worker, self.handle), pool.submit(worker, other)
            try:
                ready.wait()
                self.assertEqual(self.cancel(), "CANCELLING")
                self.assertEqual(self.cancel(), "CANCELLING")
                interrupt.assert_called_once()
                self.assertEqual(other.state, "RUNNING")
            finally:
                resume.set()
            with self.assertRaises(RunCancelled):
                a.result(timeout=5)
            self.assertEqual(b.result(timeout=5), "done")
        self.assertEqual(self.cancel(), "CANCELLED")
        self.assertEqual(
            self.manager.cancel("alice", other.context.run_id), "SUCCEEDED"
        )
        self.assertEqual(self.manager.active_count, 0)

    def test_wrong_owner_and_failed_job(self):
        with self.assertRaises(KeyError):
            self.manager.cancel("bob", self.ident)
        with (
            self.assertRaisesRegex(ValueError, "bad"),
            self.manager.execute(self.handle),
        ):
            raise ValueError("bad")
        self.assertEqual(self.cancel(), "FAILED")
        self.assertEqual(self.manager.active_count, 0)

    def test_cleanup_precedes_terminal_state(self):
        import shutil

        remove = shutil.rmtree

        def cleanup(root):
            self.assertEqual(self.handle.state, "CANCELLING")
            remove(root)

        with patch("workspace.shutil.rmtree", side_effect=cleanup) as clean:
            with self.assertRaises(RunCancelled), self.manager.execute(self.handle):
                self.cancel()
            clean.assert_called_once()
        self.assertEqual(self.handle.state, "CANCELLED")

    def test_failed_cleanup_cannot_claim_clean_cancellation(self):
        with (
            self.assertLogs("workspace", level="WARNING"),
            patch("workspace.shutil.rmtree", side_effect=OSError("private")),
        ):
            with (
                self.assertRaisesRegex(RuntimeError, "清理失败"),
                self.manager.execute(self.handle),
            ):
                self.cancel()
        self.assertEqual(self.cancel(), "FAILED")
        self.assertEqual(self.manager.active_count, 0)

    def test_interrupt_callback_can_reenter_and_fail(self):
        calls = []

        def interrupt():
            calls.append(self.cancel())
            raise OSError("sensitive")

        with (
            self.assertLogs("run_control", level="WARNING") as log,
            self.assertRaises(RunCancelled),
            self.manager.execute(self.handle),
        ):
            with self.handle.interruptible(interrupt):
                self.cancel()
        self.assertEqual(calls, ["CANCELLING"])
        self.assertNotIn("sensitive", str(log.output))
        self.assertEqual(self.handle.state, "CANCELLED")

    def test_completion_race_has_one_terminal_state(self):
        barrier = Barrier(2, timeout=5)

        def worker():
            with self.manager.execute(self.handle):
                barrier.wait()

        with ThreadPoolExecutor(1) as pool:
            task = pool.submit(worker)
            barrier.wait()
            first = self.cancel()
            if first == "SUCCEEDED":
                task.result(timeout=5)
            else:
                with self.assertRaises(RunCancelled):
                    task.result(timeout=5)
        self.assertEqual(
            self.cancel(), "SUCCEEDED" if first == "SUCCEEDED" else "CANCELLED"
        )
