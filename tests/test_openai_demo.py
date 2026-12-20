"""离线检查 OpenAI 请求，使用虚构密钥、临时配置和 HTTP 替身。"""

import io
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import deepseek_demo as demo


class OpenAIAdapterTests(unittest.TestCase):
    def test_separate_local_keys_and_environment_priority(self):
        with (
            TemporaryDirectory() as tmp,
            patch.dict(os.environ, {}, clear=True),
            patch.object(demo, "__file__", str(Path(tmp) / "demo.py")),
        ):
            (Path(tmp) / ".env.local").write_text("ARK_API_KEY=fake-ark")
            with self.assertRaisesRegex(SystemExit, "OPENAI_API_KEY"):
                demo.load_key("openai")
            (Path(tmp) / ".env.openai").write_text("OPENAI_API_KEY=fake-local")
            self.assertEqual(demo.load_key("openai"), "fake-local")
            self.assertEqual(demo.load_key("ark"), "fake-ark")
            os.environ["OPENAI_API_KEY"] = "fake-shell"
            self.assertEqual(demo.load_key("openai"), "fake-shell")

    def test_default_openai_both_scenarios(self):
        reasoning = {
            "type": "reasoning",
            "id": "rs_1",
            "encrypted_content": "opaque-test",
            "summary": [],
        }
        call = {
            "type": "function_call",
            "name": "read_file",
            "call_id": "call_1",
            "arguments": '{"path":"note.txt"}',
        }
        for scenario in ("normal", "missing"):
            rows = []

            def respond(request, timeout):
                self.assertEqual(
                    request.full_url, "https://api.openai.com/v1/responses"
                )
                self.assertEqual(
                    request.get_header("Authorization"), "Bearer fake-openai"
                )
                body = json.loads(request.data)
                self.assertEqual(body["model"], "gpt-6-luna")
                self.assertEqual(body["reasoning"], {"effort": "medium"})
                self.assertNotIn("thinking", body)
                self.assertFalse(body["store"])
                self.assertIn("reasoning.encrypted_content", body["include"])
                if len(body["input"]) == 1:
                    self.assertFalse(body["parallel_tool_calls"])
                    self.assertTrue(body["tools"][0]["strict"])
                    self.assertFalse(
                        body["tools"][0]["parameters"]["additionalProperties"]
                    )
                    output = [reasoning, call]
                else:
                    self.assertNotIn("tools", body)
                    self.assertEqual(body["input"][1:3], [reasoning, call])
                    item = body["input"][-1]
                    self.assertEqual(item["call_id"], "call_1")
                    result = json.loads(item["output"])
                    self.assertEqual(result["success"], scenario == "normal")
                    text = result["data"] if result["success"] else result["message"]
                    output = [
                        {
                            "type": "message",
                            "content": [{"type": "output_text", "text": text}],
                        }
                    ]
                return io.BytesIO(
                    json.dumps({"status": "completed", "output": output}).encode()
                )

            with (
                self.subTest(scenario=scenario),
                patch.dict(
                    os.environ,
                    {
                        "OPENAI_API_KEY": "fake-openai",
                        "ARK_MODEL": "wrong",
                        "ARK_API_KEY": "fake-ark",
                    },
                    clear=True,
                ),
                patch.object(demo, "urlopen", side_effect=respond) as http,
                patch.object(demo, "dotenv_values", side_effect=AssertionError),
            ):
                demo.main(["--scenario", scenario], sink=rows.append)
                self.assertEqual(http.call_count, 2)
                self.assertNotIn("fake-openai", str(rows))
                self.assertNotIn("opaque-test", str(rows))
