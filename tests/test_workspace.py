"""005-A：真实运行固定样例，工具读取同名报告，验证隔离和清理。"""

import subprocess
import unittest
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from unittest.mock import patch

from examples.coupon.replay import HERE, sample_run
from tools_demo import coupon_tools
from workspace import RunContext, WorkspaceManager, local_workspace


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.manager = WorkspaceManager(self.base)
        self.ctx = RunContext("local", "chat", "one")

    def test_parallel_reports_survive_sibling_cleanup(self):
        source = (HERE / "pricing.py").read_text(encoding="utf-8")
        ready = Barrier(2, timeout=40)
        cleaned = Event()

        def worker(fixed):
            ctx = RunContext("local", "chat", "fixed" if fixed else "original")
            code = source.replace("> 10_000", ">= 10_000") if fixed else source
            with self.manager.open_run(ctx) as work:
                with sample_run(code, workspace=work) as (root, failed):
                    tools = coupon_tools(root)
                    ready.wait()
                    if fixed:
                        self.assertTrue(cleaned.wait(timeout=10))
                    receipt = tools.execute("read_report", "{}", call_id="same")
                    self.assertTrue(receipt.success)
                    assert receipt.data is not None
                    xml = ET.fromstring(receipt.data)
                    names = {
                        c.attrib["name"]
                        for c in xml.iter("testcase")
                        if c.find("failure") is not None
                    }
                    self.assertEqual(names, failed)
                    self.assertEqual(names, set() if fixed else {"test_exact"})
            self.assertFalse(root.parent.exists())
            if not fixed:
                cleaned.set()

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(worker, (False, True)))

    def test_distinct_users_and_sessions(self):
        for user, session in [("alice", "a"), ("bob", "a"), ("alice", "b")]:
            work = self.enterContext(
                self.manager.open_run(RunContext(user, session, "same"))
            )
            self.assertEqual(work.root, self.base / user / session / "same")
            (work.root / "report.xml").write_text(user + session)
        self.assertEqual(len(list(self.base.rglob("report.xml"))), 3)

    def test_attempts_are_new_and_keep_baseline_until_run_ends(self):
        with self.manager.open_run(self.ctx) as work:
            first = work.new_attempt()
            (first / "report.xml").write_text("original")
            second = work.new_attempt()
            self.assertNotEqual(first, second)
            self.assertFalse((second / "report.xml").exists())
            self.assertEqual((first / "report.xml").read_text(), "original")
        self.assertFalse(first.exists())
        self.assertFalse(second.exists())

    def test_duplicate_run_never_deletes_owner(self):
        with self.manager.open_run(self.ctx) as work:
            with self.assertRaises(FileExistsError):
                with self.manager.open_run(self.ctx):
                    self.fail("不得复用活跃目录")
            self.assertTrue(work.root.is_dir())

    def test_reject_invalid_identifiers(self):
        for bad in ("", ".", "..", "a/b", "a\\b", "/tmp", " ", "x" * 65):
            for index in range(3):
                ids = ["local", "chat", "one"]
                ids[index] = bad
                with self.subTest(ids=ids), self.assertRaises(ValueError):
                    RunContext(*ids)

    def test_reject_linked_parent(self):
        with TemporaryDirectory() as other:
            (self.base / "local").symlink_to(other, target_is_directory=True)
            with self.assertRaises(ValueError):
                with self.manager.open_run(self.ctx):
                    self.fail("不得穿过链接创建目录")
            self.assertEqual(list(Path(other).iterdir()), [])

    def test_timeout_cleans_run(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            with self.manager.open_run(self.ctx) as work:
                with patch(
                    "examples.coupon.replay.subprocess.run",
                    side_effect=subprocess.TimeoutExpired("pytest", 30),
                ):
                    with sample_run("x = 1", workspace=work):
                        self.fail("超时不得交付报告")
        self.assertFalse((self.base / "local" / "chat" / "one").exists())

    def test_cleanup_failure_preserves_original_exception(self):
        with (
            self.assertLogs("workspace", level="WARNING"),
            patch("workspace.shutil.rmtree", side_effect=OSError("cleanup")),
        ):
            with self.assertRaisesRegex(RuntimeError, "original"):
                with self.manager.open_run(self.ctx):
                    raise RuntimeError("original")

    def test_batch_trace_matches_directory(self):
        rows = []
        source = (HERE / "pricing.py").read_text(encoding="utf-8")
        with local_workspace(rows.append) as work:
            with sample_run(source, workspace=work) as (root, _):
                attempts = [r for r in rows if r.get("event") == "attempt.started"]
                self.assertEqual(len(attempts), 1)
                self.assertEqual(attempts[0]["attempt_id"], root.name)
                self.assertEqual(attempts[0]["trace_id"], work.context.run_id)
                self.assertNotIn(str(root), str(rows))

    def test_local_workspace_reuses_trace_and_rotates_session(self):
        rows = []
        with local_workspace(rows.append) as work:
            self.assertEqual(work.context.run_id, rows[0]["trace_id"])
            self.assertEqual(work.root.name, work.context.run_id)
            self.assertEqual(work.root.parent.name, work.context.session_id)
        self.assertFalse(work.root.exists())
        with local_workspace() as other:
            self.assertNotEqual(work.context.session_id, other.context.session_id)
