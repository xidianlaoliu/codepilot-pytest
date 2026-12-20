"""工单 004 · 本地协议回放，无模型请求。"""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from examples.coupon.replay import HERE, sample_run
from mini_paicli import ToolResult, run_turn
from observability import run
from tool_registry import Tool, ToolRegistry
from tools_demo import coupon_tools, replay_call


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.registry = coupon_tools(self.root)

    def test_invalid_requests_never_reach_handlers(self):
        handler = Mock()
        registry = ToolRegistry()
        registry.register(
            Tool("read_source", "源码", {"path": ("pricing.py",)}, handler)
        )
        registry.register(Tool("read_report", "报告", {}, handler))
        for name, raw, code in [
            ("unknown", "{}", "UNKNOWN_TOOL"),
            ("read_report", '{"path":"old.xml"}', "INVALID_ARGUMENTS"),
            ("read_source", '{"path":"../pricing.py"}', "PATH_DENIED"),
            ("read_source", '{"path":"contract.py"}', "PATH_DENIED"),
            ("read_source", '{"path":"pricing.py","extra":1}', "INVALID_ARGUMENTS"),
            ("read_source", '{"path":5}', "INVALID_ARGUMENTS"),
            ("read_source", "{}", "INVALID_ARGUMENTS"),
            ("read_source", "[]", "INVALID_ARGUMENTS"),
            ("read_source", "{", "INVALID_ARGUMENTS"),
        ]:
            with self.subTest(raw=raw, name=name):
                result = registry.execute(name, raw, call_id="x")
                self.assertFalse(result.success)
                self.assertEqual(result.error_code, code)
                handler.assert_not_called()

    def test_registration_and_description(self):
        handler = Mock(return_value=ToolResult(True, data="ok"))
        extra = Tool("check", "检查", {}, handler)
        self.registry.register(extra)
        with self.assertRaises(ValueError):
            self.registry.register(extra)
        tools = {item["name"]: item["parameters"] for item in self.registry.schemas()}
        self.assertEqual(set(tools), {"read_report", "read_source", "check"})
        self.assertFalse(tools["read_report"]["additionalProperties"])
        self.assertEqual(
            tools["read_source"]["properties"]["path"]["enum"], ["pricing.py"]
        )
        self.assertEqual(self.registry.execute("check", "{}", call_id="z").data, "ok")
        handler.assert_called_once_with()

    def use_sample(self):
        self.root, _ = self.enterContext(sample_run((HERE / "pricing.py").read_text()))
        self.registry = coupon_tools(self.root)

    def test_dispatch_and_receipt(self):
        self.use_sample()
        for name, args, expected in [
            ("read_report", {}, (self.root / "report.xml").read_text()),
            (
                "read_source",
                {"path": "pricing.py"},
                (self.root / "pricing.py").read_text(),
            ),
        ]:
            ident = "id_" + name

            def chat(messages):
                if len(messages) == 1:
                    return {
                        "tool_calls": [
                            {
                                "id": ident,
                                "function": {
                                    "name": name,
                                    "arguments": json.dumps(args),
                                },
                            }
                        ]
                    }
                receipt = messages[-1]
                self.assertEqual(receipt["tool_call_id"], ident)
                self.assertEqual(receipt["result"], ToolResult(True, data=expected))
                return {"content": receipt["content"]}

            self.assertEqual(
                run_turn("诊断", chat=chat, cwd=self.root, registry=self.registry),
                expected,
            )

    def test_no_fallback_and_no_payload_in_trace(self):
        self.use_sample()
        marker = (self.root / "report.xml").read_text()[:40]
        rows = []
        with run(rows.append):
            result = self.registry.execute("read_report", "{}", call_id="a")
            self.assertTrue(result.success)
            for name in ("read_file", "UNTRUSTED_NAME"):
                rejected = self.registry.execute(
                    name, '{"path":"PRIVATE_PATH"}', call_id="b"
                )
                self.assertEqual(rejected.error_code, "UNKNOWN_TOOL")
        encoded = json.dumps(rows)
        for marker in (marker, "PRIVATE_PATH", "UNTRUSTED_NAME"):
            self.assertNotIn(marker, encoded)
        self.assertTrue(
            any(
                r.get("call_id") == "b" and r.get("error_code") == "UNKNOWN_TOOL"
                for r in rows
            )
        )

    def test_read_file_cannot_bypass_business_registry(self):
        with patch.object(Path, "read_text") as read:
            result = replay_call(
                self.root, self.registry, "read_file", {"path": "contract.py"}, "x"
            )
            self.assertEqual(result.error_code, "UNKNOWN_TOOL")
            read.assert_not_called()

    def test_missing_id_rejected_before_execution(self):
        handler = Mock()
        self.registry.register(Tool("check", "检查", {}, handler))
        with self.assertRaises(ValueError):
            self.registry.execute("check", "{}", call_id="")
        handler.assert_not_called()

    def test_missing_report_and_alias(self):
        self.use_sample()
        (self.root / "report.xml").unlink()
        result = self.registry.execute("read_report", "{}", call_id="x")
        self.assertEqual(result.error_code, "REPORT_MISSING")
        (self.root / "pricing.py").unlink()
        (self.root / "pricing.py").symlink_to("contract.py")
        with patch.object(Path, "read_text") as read:
            result = self.registry.execute(
                "read_source", '{"path":"pricing.py"}', call_id="y"
            )
            self.assertEqual(result.error_code, "PATH_DENIED")
            read.assert_not_called()
