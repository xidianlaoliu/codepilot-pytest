"""005-C · 让 Mock 代替诊断服务，直接检查它被调用几次。"""

import subprocess
import unittest
from contextlib import contextmanager
from unittest.mock import Mock, patch

from diagnosis import Decision, run_decision
from examples.coupon.replay import HERE, sample_run
from workspace import local_workspace

SOURCE = (HERE / "pricing.py").read_text(encoding="utf-8")
FIXED = SOURCE.replace("> 10_000", ">= 10_000")


class DecisionTests(unittest.TestCase):
    def setUp(self):
        self.rows = []
        self.work = self.enterContext(local_workspace(self.rows.append))
        self.diagnose = Mock()

    def attempt(self, code=SOURCE):
        return sample_run(code, workspace=self.work)

    def check_blocked(self, attempt, reason):
        self.assertEqual(
            run_decision(attempt, self.diagnose), Decision("BLOCKED", reason)
        )
        self.diagnose.assert_not_called()

    def test_original_and_bad_patch_start_one_diagnosis_each(self):
        for code, name in [
            (SOURCE, "test_exact"),
            (SOURCE.replace("> 10_000", ">= 9_999"), "test_below"),
        ]:
            self.diagnose.reset_mock()
            result = run_decision(self.attempt(code), self.diagnose)
            self.assertEqual(result, Decision("DIAGNOSE", "ASSERTION_FAILED"))
            self.diagnose.assert_called_once()
            # 确认诊断拿到的是对应版本和失败项，避免只验证调用次数。
            snapshot = self.diagnose.call_args.args[0]
            self.assertEqual(snapshot.record.failed, {name})
            self.assertIn(name, snapshot.report)
            self.assertEqual(snapshot.source, code)
            self.assertEqual(snapshot.record.context, self.work.context)
            self.assertNotIn(name, str(self.rows))

    def test_all_passed_skips_diagnosis(self):
        result = run_decision(self.attempt(FIXED), self.diagnose)
        self.assertEqual(result, Decision("PASSED", "ALL_PASSED"))
        self.diagnose.assert_not_called()

    def test_recheck_before_either_branch(self):
        @contextmanager
        def changed(code, filename):
            with self.attempt(code) as (root, failed):
                (root / filename).write_bytes(b"replacement")
                yield root, failed

        for code in (SOURCE, FIXED):
            for filename, reason in [
                ("report.xml", "REPORT_CHANGED"),
                ("pricing.py", "INPUT_CHANGED"),
            ]:
                with self.subTest(code=code, filename=filename):
                    self.check_blocked(changed(code, filename), reason)

    def test_no_tests_and_runner_error(self):
        for rc, reason in [(5, "NO_TESTS"), (2, "RUN_ERROR")]:
            with patch(
                "examples.coupon.replay.subprocess.run",
                return_value=subprocess.CompletedProcess([], rc),
            ):
                self.check_blocked(self.attempt(), reason)

    def test_timeout(self):
        with patch(
            "examples.coupon.replay.subprocess.run",
            side_effect=subprocess.TimeoutExpired("pytest", 30),
        ):
            self.check_blocked(self.attempt(), "TIMEOUT")

    def test_runtime_exception_is_not_an_assertion(self):
        # 真实执行 pytest。测试函数调用 payable 时抛异常也可能产生 failure 节点。
        self.check_blocked(
            self.attempt("def payable(cents): raise ValueError('AssertionError')"),
            "NON_ASSERTION_FAILURE",
        )

    def test_callback_error_does_not_change_test_decision(self):
        self.diagnose.side_effect = subprocess.TimeoutExpired("diagnosis", 1)
        with self.assertRaises(subprocess.TimeoutExpired):
            run_decision(self.attempt(), self.diagnose)
        self.diagnose.assert_called_once()
        decisions = [r for r in self.rows if r.get("event") == "diagnosis.decision"]
        self.assertEqual([r["action"] for r in decisions], ["DIAGNOSE"])
