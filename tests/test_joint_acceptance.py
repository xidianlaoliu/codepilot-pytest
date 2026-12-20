"""005-D · 从批次创建到决策、回调和资源清理，核对同一条真实执行链。"""

import subprocess
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier
from unittest.mock import Mock, patch

from diagnosis import run_decision
from examples.coupon.replay import HERE, sample_run
from workspace import local_workspace

SOURCE = (HERE / "pricing.py").read_text(encoding="utf-8")
FIXED = SOURCE.replace("> 10_000", ">= 10_000")


def events(rows, name):
    return [row for row in rows if row.get("event") == name]


class JointAcceptance(unittest.TestCase):
    def test_create_failure_never_borrows_previous_id(self):
        rows = []
        callback = Mock()
        with local_workspace(rows.append) as work:
            run_decision(sample_run(FIXED, workspace=work), callback)
            with patch(
                "workspace.mkdtemp", side_effect=PermissionError("PRIVATE_PATH")
            ):
                run_decision(sample_run(SOURCE, workspace=work), callback)
            first, second = events(rows, "diagnosis.decision")
            self.assertEqual(first["action"], "PASSED")
            self.assertEqual(second["trace_id"], work.context.run_id)
            self.assertEqual(second["action"], "BLOCKED")
            self.assertNotIn("attempt_id", second)
            self.assertEqual(second["stage"], "attempt.create")
            self.assertEqual(second["error_type"], "PermissionError")
            self.assertEqual(len(events(rows, "attempt.started")), 1)
        self.assertNotIn("PRIVATE_PATH", str(rows))
        callback.assert_not_called()
        self.assertFalse(work.root.exists())

    def test_after_creation_failures_keep_id(self):
        for target, error, stage, reason in [
            (
                "pathlib.Path.write_bytes",
                PermissionError("PRIVATE_PATH"),
                "attempt.prepare",
                "RUN_ERROR",
            ),
            (
                "examples.coupon.replay.subprocess.run",
                subprocess.TimeoutExpired("pytest", 30),
                "pytest.run",
                "TIMEOUT",
            ),
        ]:
            rows = []
            callback = Mock()
            with self.subTest(stage=stage), local_workspace(rows.append) as work:
                with patch(target, side_effect=error):
                    run_decision(sample_run(SOURCE, workspace=work), callback)
                (started,) = events(rows, "attempt.started")
                (blocked,) = events(rows, "diagnosis.decision")
                self.assertEqual(blocked["attempt_id"], started["attempt_id"])
                self.assertEqual(blocked["stage"], stage)
                self.assertEqual(blocked["reason"], reason)
                callback.assert_not_called()
            self.assertFalse(work.root.exists())

    def test_verification_failure_has_batch_before_snapshot(self):
        rows = []
        callback = Mock()
        with local_workspace(rows.append) as work:
            # 模拟测试进程正常退出却没有产出 XML，不能据此放行。
            with patch(
                "examples.coupon.replay.subprocess.run",
                return_value=subprocess.CompletedProcess([], 0),
            ):
                run_decision(sample_run(FIXED, workspace=work), callback)
            (decision,) = events(rows, "diagnosis.decision")
            (started,) = events(rows, "attempt.started")
            self.assertEqual(decision["attempt_id"], started["attempt_id"])
            self.assertEqual(decision["stage"], "report.verify")
            self.assertEqual(decision["reason"], "REPORT_MISSING")
            callback.assert_not_called()
        self.assertFalse(work.root.exists())

    def test_interleaved_runs_and_overwritten_report(self):
        ready = Barrier(2, timeout=40)

        def worker(overwrite):
            rows = []
            calls = []
            with local_workspace(rows.append) as work:

                @contextmanager
                def synchronized():
                    with sample_run(SOURCE + "\n# PRIVATE_SOURCE", workspace=work) as (
                        root,
                        failed,
                    ):
                        ready.wait()
                        if overwrite:
                            (root / "report.xml").write_bytes(b"PRIVATE_REPORT")
                        yield root, failed

                run_decision(synchronized(), calls.append)
                (started,) = events(rows, "attempt.started")
                (decision,) = events(rows, "diagnosis.decision")
                self.assertEqual(decision["trace_id"], work.context.run_id)
                self.assertEqual(decision["attempt_id"], started["attempt_id"])
                self.assertEqual(
                    decision["action"], "BLOCKED" if overwrite else "DIAGNOSE"
                )
                if overwrite:
                    self.assertEqual(decision["reason"], "REPORT_CHANGED")
                    self.assertEqual(decision["stage"], "report.deliver")
                self.assertEqual(len(calls), int(not overwrite))
                self.assertEqual(len(events(rows, "diagnosis.callback")), len(calls))
                for marker in (
                    "PRIVATE_SOURCE",
                    "PRIVATE_REPORT",
                    "test_exact",
                    "<testsuite",
                    str(work.root),
                ):
                    self.assertNotIn(marker, str(rows))
            self.assertFalse(work.root.exists())
            return decision["attempt_id"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(len(set(pool.map(worker, [True, False]))), 2)

    def test_callback_failure_has_own_outcome_and_cleanup(self):
        rows = []
        callback = Mock(side_effect=ValueError("PRIVATE_CALLBACK"))
        with self.assertRaises(ValueError), local_workspace(rows.append) as work:
            run_decision(sample_run(SOURCE, workspace=work), callback)
        callback.assert_called_once()
        (decision,) = events(rows, "diagnosis.decision")
        (outcome,) = events(rows, "diagnosis.callback")
        self.assertEqual(outcome["attempt_id"], decision["attempt_id"])
        self.assertFalse(outcome["success"])
        self.assertEqual(decision["action"], "DIAGNOSE")
        self.assertNotIn("PRIVATE_CALLBACK", str(rows))
        self.assertFalse(work.root.exists())
