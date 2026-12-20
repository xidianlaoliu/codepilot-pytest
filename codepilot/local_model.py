"""可选的 Apple Silicon 离线模型。仅从显式本地目录加载权重，不自动下载。"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from execution_budget import ExecutionBudget
from mini_paicli import Message
from observability import event, span
from run_control import checkpoint

from .agent import Advice


class LocalModel:
    def __init__(self, path: Path):
        if not (path / "model.safetensors").is_file():
            raise ValueError("需要本地 MLX 模型目录")
        import os

        os.environ["HF_HUB_OFFLINE"] = "1"
        from mlx_lm import load

        loaded = load(str(path.resolve()), tokenizer_config={"trust_remote_code": False})
        self.model, self.tokenizer = loaded[:2]
        self.usage: list[dict[str, Any]] = []

    def generate(
        self,
        system: str,
        query: str,
        *,
        limit: int = 256,
        choices: str = "",
        budget: ExecutionBudget | None = None,
    ) -> str:
        from mlx_lm import stream_generate
        from mlx_lm.sample_utils import make_sampler

        start = time.monotonic()
        tokens = self.tokenizer.apply_chat_template(
            [{"role": "system", "content": system}, {"role": "user", "content": query}],
            tokenize=True,
            add_generation_prompt=True,
            enable_thinking=False,
        )
        if hasattr(tokens, "input_ids"):
            tokens = tokens.input_ids
        if budget is not None:
            limit = min(limit, budget.output_room(len(tokens)))
        processors = []
        if choices:
            # 只在合法工具中选一个。屏蔽无效 token，不代替模型决定优先读哪份证据。
            import mlx.core as mx

            allowed = [self.tokenizer.encode(key, add_special_tokens=False) for key in choices]
            if any(len(x) != 1 for x in allowed):
                raise ValueError("当前分词器不能使用单字符选择")

            def mask(_history, logits):
                indices = mx.arange(logits.shape[-1])
                valid = indices == allowed[0][0]
                for item in allowed[1:]:
                    valid = valid | (indices == item[0])
                return mx.where(valid, logits, -float("inf"))

            processors = [mask]
        text = []
        last = None
        for part in stream_generate(
            self.model,
            self.tokenizer,
            prompt=tokens,
            max_tokens=limit,
            sampler=make_sampler(temp=0),
            logits_processors=processors,
        ):
            checkpoint()
            if budget:
                budget.remaining()
                if time.monotonic() - start >= budget.request_seconds:
                    budget.stop("REQUEST_TIMEOUT")
            text.append(part.text)
            last = part

        if last is None:
            raise ValueError("模型未输出内容")
        counts = {
            "input_tokens": int(last.prompt_tokens),
            "output_tokens": int(last.generation_tokens),
        }
        self.usage.append({**counts, "latency_ms": round((time.monotonic() - start) * 1000, 2)})
        if budget:
            budget.charge(counts, counts["input_tokens"], None)
            event("model.usage", **counts)
        reply = "".join(text).strip()
        return reply

    def __call__(
        self, messages: list[Message], schemas: list[dict[str, Any]], budget: ExecutionBudget
    ) -> Message:
        # 只将已读取的证据交给本轮模型，下一步动作完全由模型选择。
        available = {s["name"]: s["description"] for s in schemas}
        evidence = {}
        for i, msg in enumerate(messages):
            if msg["role"] == "tool":
                name = messages[i - 1]["tool_calls"][0]["function"]["name"]
                if msg["result"].success and msg["result"].data:
                    evidence[name] = json.loads(msg["result"].data)
        pending = {k: v for k, v in available.items() if k not in evidence}
        menu = dict(zip("ABC", pending))
        if pending:
            system = (
                "你是诊断 Agent。从列表选择下一个要调用的工具。只输出工具对应的英文选项字母。"
            )
            query = f"分析订单测试失败。已知证据 {evidence}。下一步用哪个工具？" + str(
                {k: pending[v] for k, v in menu.items()}
            )
        else:
            system = "根据给定的测试报告、规则和源码，按指定 JSON 格式返回诊断，不要 Markdown。"
            query = (
                messages[0]["content"]
                + "\n"
                + json.dumps(evidence, ensure_ascii=False)
                + "\n输出字段 "
                + str(list(Advice.model_fields))
                + "。file 是 pricing.py，line 是 return 行号整数，test 是 passed 为 false 的用例名称，rule 必须完整复制 ref 字符串。operator,threshold,delta 依次取自 condition。不要代码围栏。"
            )
        with span("model.call", round=budget.rounds, model="mlx-local"):
            answer = self.generate(
                system, query, limit=1 if pending else 260, choices="".join(menu), budget=budget
            )
        if pending:
            name = menu.get(answer, "")
            if name not in pending:
                raise ValueError("本地模型未选中可用工具")
            return {
                "role": "assistant",
                "tool_calls": [
                    {
                        "type": "function",
                        "id": f"local_{budget.rounds}",
                        "function": {"name": name, "arguments": "{}"},
                    }
                ],
            }
        return {"role": "assistant", "content": answer}
