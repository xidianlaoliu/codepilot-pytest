"""005-B · 真实样例用于回放，进程替身仅用于异常注入。"""

import subprocess
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

from examples.coupon.replay import HERE, sample_run
from report_validation import EvidenceError, active_report
from tools_demo import coupon_tools
from workspace import local_workspace

SOURCE = (HERE / "pricing.py").read_text(encoding="utf-8")
# 金额单位是分。只改内存里的字符串，让恰好 100 元也满足条件，仓库源码保持原样。
FIXED = SOURCE.replace("> 10_000", ">= 10_000")


class ReportTests(unittest.TestCase):
    # unittest 每次执行测试方法前都会调用 setUp，给这条测试准备独立工作区和追踪记录。
    def setUp(self):
        self.rows = []
        self.work = self.enterContext(local_workspace(self.rows.append))

    def start(self, code=SOURCE):
        # enterContext 相当于进入 with，直到本条测试结束才退出，所以临时报告还在。
        # root 是这轮 pytest 的目录，第二个返回值是失败用例集合，这里用 _ 忽略它。
        root, _ = self.enterContext(sample_run(code, workspace=self.work))
        return root, coupon_tools(root)

    # 共用的验收规则。证据失效时，报告和配套源码都不能交给模型。
    def reject(self, registry, code):
        for name, args in [
            ("read_report", "{}"),
            ("read_source", '{"path":"pricing.py"}'),
        ]:
            result = registry.execute(name, args, call_id="read")
            # 依次确认工具拒绝了请求、拒绝原因正确、回执里没有夹带正文。
            self.assertFalse(result.success)
            self.assertEqual(result.error_code, code)
            self.assertIsNone(result.data)

    # 建议从这里开始读。要复现的是“A 的代码没改，报告却变成全绿”。
    def test_green_report_copied_over_failure(self):
        root, registry = self.start()
        # ① A 运行原版。工具能成功读取报告，XML 中的 failures="1" 表示有一项业务测试失败。
        original = registry.execute("read_report", "{}", call_id="before")
        assert original.data is not None
        self.assertIn('failures="1"', original.data)
        # ② B 在独立工作区运行修复版。failed 是集合，空集合表示没有失败项。
        with sample_run(FIXED) as (other, failed):
            self.assertFalse(failed)
            # ③ 先读 B 的报告，再覆盖 A 的同名文件。只动磁盘文件，A 的内存记录保持原样。
            (root / "report.xml").write_bytes((other / "report.xml").read_bytes())
        # ④ 再读 A 时，磁盘上的报告与 A 保存的摘要不一致，应该拒绝交付。
        self.reject(registry, "REPORT_CHANGED")
        # 另外确认追踪中有校验阶段，但没有记录这个失败用例的名字。
        self.assertNotIn("test_exact", str(self.rows))
        self.assertTrue(any(r["name"] == "report.verify" for r in self.rows))

    def test_wrong_owner_batch_or_path_even_with_identical_bytes(self):
        root, registry = self.start()
        binding = active_report.get()
        assert binding is not None
        work, record = binding
        # 保持文件字节不变。replace 每次复制一份记录，只改一个归属字段，模拟拿错记录。
        for change in [
            dict(context=replace(work.context, user_id="other")),
            dict(context=replace(work.context, session_id="other")),
            dict(context=replace(work.context, run_id="other")),
            dict(attempt_id="old"),
            dict(path=root / "old.xml"),
        ]:
            with self.subTest(change=change):
                # 临时换上错误记录。finally 中用 token 恢复，避免影响下一个子用例。
                token = active_report.set((work, replace(record, **change)))
                try:
                    self.reject(registry, "WRONG_RUN")
                finally:
                    active_report.reset(token)
        self.assertLessEqual(record.started_ns, record.finished_ns)
        self.assertEqual(record.failed, {"test_exact"})

    def test_retry_retires_old_attempt(self):
        old, first = self.start()
        # 这次明确复用同一工作区。新批次一开始，旧批次就失效，即使两份报告内容相同。
        with sample_run(FIXED, workspace=self.work) as (new, failed):
            self.assertFalse(failed)
            (old / "report.xml").write_bytes((new / "report.xml").read_bytes())
            self.reject(first, "WRONG_RUN")
            self.assertTrue(
                coupon_tools(new).execute("read_report", "{}", call_id="ok").success
            )
        self.reject(first, "WRONG_RUN")

    def test_failed_retry_never_reuses_last_success(self):
        # 先得到一次全绿结果，再用 patch 模拟复测超时，无需真的等 30 秒。旧结果不能顶替本次复测。
        _, registry = self.start(FIXED)
        with patch(
            "examples.coupon.replay.subprocess.run",
            side_effect=subprocess.TimeoutExpired("pytest", 30),
        ):
            with self.assertRaises(subprocess.TimeoutExpired):
                self.start()
        self.reject(registry, "WRONG_RUN")

    def test_no_active_record(self):
        with sample_run(SOURCE, workspace=self.work) as (root, _):
            registry = coupon_tools(root)
        # 已离开 sample_run。文件还在，但本轮读取资格已经结束。
        self.assertTrue((root / "report.xml").exists())
        self.reject(registry, "WRONG_RUN")

    def test_changed_inputs(self):
        root, registry = self.start()
        for name in ("pricing.py", "contract.py"):
            path = root / name
            # 每次只改一个文件。检查后写回原内容，避免两个原因混在一起。
            old = path.read_bytes()
            path.write_bytes(old + b"# changed")
            self.reject(registry, "INPUT_CHANGED")
            path.write_bytes(old)

    def test_wrong_file_type(self):
        root, registry = self.start()
        path = root / "report.xml"
        path.unlink()
        # 先把报告换成指向测试文件的链接，再换成同名目录，两者都不能当成普通报告。
        path.symlink_to("contract.py")
        self.reject(registry, "PATH_DENIED")
        path.unlink()
        path.mkdir()
        self.reject(registry, "REPORT_MISSING")

    def test_only_verified_bytes_are_delivered(self):
        root, registry = self.start()
        read = Path.read_bytes
        path = root / "report.xml"
        original = read(path)

        # 模拟刚读完文件就有人覆盖了它。本次只能交付已经读到的原文，下次读取才会发现变化。
        def change_after_read(p):
            data = read(p)
            if p == path:
                path.write_bytes(b"replacement")
            return data

        with patch.object(Path, "read_bytes", change_after_read):
            self.assertEqual(
                registry.execute("read_report", "{}", call_id="one").data,
                original.decode(),
            )
        # ④ 再读 A 时，磁盘上的报告与 A 保存的摘要不一致，应该拒绝交付。
        self.reject(registry, "REPORT_CHANGED")

    def test_refuse_invalid_runner_outputs(self):
        root, _ = self.start(FIXED)
        good = (root / "report.xml").read_bytes()

        # 从真实的全绿报告出发，每次只破坏一处，例如删掉一个用例，或把统计数改错。
        def altered(kind):
            doc = ET.fromstring(good)
            suite = doc[0]
            if kind == "missing":
                suite.remove(suite[0])
            elif kind == "duplicate":
                suite[0].set("name", suite[1].attrib["name"])
            elif kind == "foreign":
                suite[0].set("classname", "other")
            elif kind == "counts":
                suite.set("failures", "1")
            else:
                ET.SubElement(suite[0], kind)
            return ET.tostring(doc)

        # 每行依次是模拟报告的字节、pytest 退出码、预期错误码。None 表示没有生成报告。
        for raw, rc, code in [
            (None, 0, "REPORT_MISSING"),
            (b"<bad", 0, "INVALID_REPORT"),
            (b"<testsuites><testsuite/></testsuites>", 0, "NO_TESTS"),
            (good, 5, "NO_TESTS"),
            (good, 2, "RUN_ERROR"),
            (good, 1, "INCOMPLETE"),
            *(
                (altered(k), 0, "INCOMPLETE")
                for k in (
                    "missing",
                    "duplicate",
                    "foreign",
                    "counts",
                    "skipped",
                    "error",
                )
            ),
        ]:

            def fake(*args, cwd, **kwargs):
                if raw is not None:
                    (cwd / "report.xml").write_bytes(raw)
                # 模拟子进程退出，让真实的校验代码处理这些异常输入。
                return subprocess.CompletedProcess([], rc)

            with (
                self.subTest(rc=rc, raw=raw),
                patch("examples.coupon.replay.subprocess.run", fake),
            ):
                with self.assertRaisesRegex(EvidenceError, code):
                    self.start(FIXED)

    # 模拟 pytest 运行期间输入被改动。即使退出码为 0，也不能据此认定当前版本通过。
    def test_input_modified_during_pytest(self):
        for name in ("contract.py", "pricing.py"):

            def fake(*args, cwd, **kwargs):
                (cwd / name).write_bytes(b"changed")
                # 模拟子进程退出，让真实的校验代码处理这些异常输入。
                return subprocess.CompletedProcess([], 0)

            with patch("examples.coupon.replay.subprocess.run", fake):
                with self.assertRaisesRegex(EvidenceError, "INPUT_CHANGED"):
                    self.start()
