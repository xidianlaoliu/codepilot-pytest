"""结对第一课的接口约定。模型是本地替身，文件是每次新建的真实文件。"""
import json
import secrets
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from mini_paicli import run_turn


class FirstTurn(unittest.TestCase):
    def exercise(self, root, filename):
        calls = []
        call_id = "read_" + secrets.token_hex(3)

        def chat(messages):
            calls.append(deepcopy(messages))
            if len(calls) == 1:
                self.assertEqual(messages[-1]["role"], "user")
                return {"role": "assistant", "content": "", "tool_calls": [{
                    "id": call_id, "type": "function",
                    "function": {"name": "read_file", "arguments": json.dumps({"path": filename})},
                }]}
            self.assertEqual(len(calls), 2, "模型未再请求工具时应结束")
            previous, receipt = messages[-2:]
            self.assertEqual(previous["tool_calls"][0]["id"], call_id)
            self.assertEqual((receipt["role"], receipt["tool_call_id"]), ("tool", call_id))
            return {"role": "assistant", "content": receipt["content"]}

        result = run_turn("请读教学文件", chat=chat, cwd=root)
        self.assertEqual(len(calls), 2)
        self.assertEqual(result, calls[1][-1]["content"])
        return result

    def test_reads_current_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for _ in range(2):
                token = secrets.token_hex(8)
                (root / "note.txt").write_text(token, encoding="utf-8")
                self.assertIn(token, self.exercise(root, "note.txt"))

    def test_missing_file_becomes_tool_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.exercise(Path(tmp), "absent.txt")
            self.assertIn("absent.txt", result)
            self.assertRegex(result.lower(), r"不存在|找不到|not found|no such file|not a file|missing")

if __name__ == "__main__":
    unittest.main()
