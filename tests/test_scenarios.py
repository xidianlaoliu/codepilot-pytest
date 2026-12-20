"""工单 002 的离线验收。用临时文件和方舟协议样例，不读本地密钥。"""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import deepseek_demo as demo
from mini_paicli import ToolResult, _read_file


class Scenarios(unittest.TestCase):
    def setUp(self):
        for name in ("dotenv_values", "urlopen"):
            self.enterContext(
                patch.object(demo, name, side_effect=AssertionError(name))
            )

    def test_entry_guard(self):
        with patch.object(demo, "load_key") as load:
            for option, code in [(["--help"], 0), (["--scenario", "typo"], 2)]:
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as stop:
                        demo.main(option)
                self.assertEqual(stop.exception.code, code)
            load.assert_not_called()
        self.assertEqual(demo.parse_args([]).scenario, "normal")

    def test_reject_wrong_answers_or_receipts(self):
        missing = "文件不存在：note.txt"
        ok = ToolResult(True, data="abc")
        absent = ToolResult(False, error_code="FILE_NOT_FOUND", message=missing)
        for case in [
            ("normal", "abc", ok, "xyz"),
            ("normal", "abc", None, "abc"),
            ("normal", "abc", ToolResult(True, data="wrong"), "abc"),
            ("missing", None, None, missing),
            ("missing", None, absent, missing + "，文件内容是 abc"),
            (
                "missing",
                None,
                ToolResult(False, error_code="READ_ERROR", message=missing),
                missing,
            ),
            ("missing", None, ToolResult(True, data=missing), missing),
        ]:
            with self.subTest(case=case):
                self.assertFalse(demo.evaluate(*case)[0])

    def test_file_errors(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(_read_file(root, "../outside").error_code, "OUTSIDE_ROOT")
            (root / "note.txt").write_bytes(b"\xff")
            self.assertEqual(_read_file(root, "note.txt").error_code, "READ_ERROR")

    def test_request_failure_is_not_a_missing_file(self):
        rows = []
        with (
            patch.object(demo, "load_key", return_value="test-only"),
            patch.object(demo, "request_responses", side_effect=TimeoutError),
            self.assertLogs(level="ERROR") as logs,
            self.assertRaises(TimeoutError),
        ):
            demo.main(["--scenario", "missing"], sink=rows.append)
        ends = [r for r in rows if r["kind"] == "end"]
        self.assertEqual(
            [(r["name"], r["status"]) for r in ends[-4:]],
            [
                ("model.call", "error"),
                ("agent.run", "error"),
                ("resource.cleanup", "ok"),
                ("experiment.run", "error"),
            ],
        )
        self.assertNotIn("evaluation.run", [r["name"] for r in rows])
        self.assertIn("未完成验收", logs.output[-1])
        self.assertNotIn("PASS", logs.output[-1])

    def test_two_rounds(self):
        prompts = []
        for scenario in ("normal", "missing"):

            def respond(url, body, key, *, budget):
                self.assertEqual(url, demo.ARK_URL)
                self.assertNotIn("reasoning", body)
                self.assertEqual(body["thinking"], {"type": "disabled"})
                inputs = body["input"]
                if len(inputs) == 1:
                    prompts.append(inputs[0])
                    return [
                        {
                            "type": "function_call",
                            "name": "read_file",
                            "call_id": "call_01",
                            "arguments": '{"path":"note.txt"}',
                        }
                    ]
                self.assertEqual(inputs[-1]["type"], "function_call_output")
                self.assertEqual(inputs[-1]["call_id"], "call_01")
                result = json.loads(inputs[-1]["output"])
                self.assertEqual(result["success"], scenario == "normal")
                if scenario == "missing":
                    self.assertEqual(result["error_code"], "FILE_NOT_FOUND")
                    self.assertIsNone(result["data"])
                else:
                    self.assertRegex(result["data"], r"^[0-9a-f]{16}$")
                text = result["data"] if result["success"] else result["message"]
                return [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": text}],
                    }
                ]

            with (
                self.subTest(scenario=scenario),
                patch.object(demo, "load_key", return_value="test-only"),
                patch.object(demo, "request_responses", side_effect=respond) as api,
                self.assertLogs(level="INFO") as logs,
            ):
                rows = []
                demo.main(
                    ["--provider", "ark", "--scenario", scenario], sink=rows.append
                )
                self.assertEqual(rows[-1]["status"], "ok")
                starts = [row for row in rows if row["kind"] == "start"]
                self.assertEqual(
                    [r["name"] for r in starts],
                    [
                        "experiment.run",
                        "request.validate",
                        "config.load",
                        "scenario.prepare",
                        "agent.run",
                        "model.call",
                        "tool.read_file",
                        "model.call",
                        "evaluation.run",
                        "resource.cleanup",
                    ],
                )
                agent = starts[4]
                for child in starts[5:8]:
                    self.assertEqual(child["parent_id"], agent["span_id"])
                self.assertEqual(len({r["trace_id"] for r in rows}), 1)
                self.assertEqual(
                    [r["success"] for r in rows if r.get("event") == "tool.result"],
                    [scenario == "normal"],
                )
                self.assertNotIn("test-only", json.dumps(rows))
                self.assertEqual(api.call_count, 2)
            output = "\n".join(logs.output)
            self.assertIn("验收 PASS", output)
            self.assertIn("call_01", output)
            self.assertNotIn("test-only", output)
            if scenario == "missing":
                self.assertIn("FILE_NOT_FOUND", output)
                self.assertNotIn("已创建 note.txt", output)
        self.assertEqual(prompts[0], prompts[1])
