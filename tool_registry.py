"""单次工具分发。只支持本项目需要的必填字符串参数与可选枚举。"""

import json
from collections import deque
from collections.abc import Callable
from hashlib import sha256
from dataclasses import dataclass
from typing import Any, Literal

from observability import event, span


@dataclass(frozen=True)
class ToolResult:
    success: bool
    data: str | None = None
    error_code: str | None = None
    message: str = ""


class NoProgress(RuntimeError):
    """只读请求反复命中同一证据，且提醒后仍在循环。"""


class ReadHistory:
    """只在一次 run_turn 中使用。一个快照注册表绑定一个已核验的批次。"""

    def __init__(self) -> None:
        self.refs: dict[str, tuple[str, bytes]] = {}
        self.recent: deque[tuple[str, bytes]] = deque(maxlen=6)

    def reset(self) -> None:
        self.refs.clear()
        self.recent.clear()

    def read(self, tool: "Tool", args: dict[str, str], ident: str) -> ToolResult:
        # 调用方已验证名称和参数，去掉 JSON 键顺序和空白带来的差异。
        key = json.dumps([tool.name, args], sort_keys=True)
        previous = self.refs.get(key)
        result = None
        if tool.read_policy == "snapshot" and previous is not None:
            digest = previous[1]
        else:
            # 实时工具必须重新执行版本与权限校验，不能依赖旧回执。
            result = tool.handler(**args)
            if not result.success or result.data is None:
                self.reset()
                return result
            digest = sha256(result.data.encode()).digest()

        self.recent.append((key, digest))
        if previous is None or previous[1] != digest:
            assert result is not None
            self.refs[key] = (ident, digest)
            return result

        # A、B 同时包含请求与结果特征。ABA 允许回读，ABAB 提醒，ABABAB 停止。
        seq = list(self.recent)
        same = len(seq) >= 3 and len(set(seq[-3:])) == 1
        alternating = len(seq) >= 4 and seq[-2:] == seq[-4:-2] and seq[-1] != seq[-2]
        if (same and len(seq) >= 4 and seq[-4] == seq[-1]) or (
            alternating and len(seq) == 6 and seq[:2] == seq[-2:]
        ):
            raise NoProgress()
        message = f"内容未变化，请参考先前回执 {previous[0]}。"
        if same or alternating:
            message += "重复读取没有新证据，请改变检索方式或基于已有信息回答。"
        event(
            "tool.reference",
            call_id=ident,
            reason="WARN" if same or alternating else "REUSE",
        )
        return ToolResult(True, message=message)


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    arguments: dict[str, tuple[str, ...] | None]
    handler: Callable[..., ToolResult]
    # 默认不复用。只有明确声明的只读工具参与检测。
    read_policy: Literal["live", "snapshot"] | None = None

    def schema(self) -> dict[str, Any]:
        properties: dict[str, dict[str, Any]] = {}
        for key, choices in self.arguments.items():
            properties[key] = (
                {"type": "string"}
                if choices is None
                else {"type": "string", "enum": list(choices)}
            )
        return {
            "type": "function",
            "name": self.name,
            "description": self.description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": list(properties),
                "additionalProperties": False,
            },
        }

    def invoke(
        self, raw: str, *, history: ReadHistory | None = None, call_id: str = ""
    ) -> ToolResult:
        invalid = ToolResult(
            False, error_code="INVALID_ARGUMENTS", message="参数格式或字段不符合约定"
        )
        try:
            args = json.loads(raw) if isinstance(raw, str) else None
        except (ValueError, RecursionError):
            return invalid
        if not isinstance(args, dict) or args.keys() != self.arguments.keys():
            return invalid
        for key, choices in self.arguments.items():
            if not isinstance(args[key], str):
                return invalid
            if choices is not None and args[key] not in choices:
                if key == "path":
                    return ToolResult(
                        False, error_code="PATH_DENIED", message="路径不在允许范围内"
                    )
                return invalid
        if history is not None and self.read_policy is not None:
            return history.read(self, args, call_id)
        return self.handler(**args)


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"重复注册工具 {tool.name}")
        self._tools[tool.name] = tool

    def schemas(self) -> list[dict[str, Any]]:
        return [tool.schema() for tool in self._tools.values()]

    def execute(
        self, name: str, raw: str, *, call_id: str, history: ReadHistory | None = None
    ) -> ToolResult:
        if not isinstance(call_id, str) or not call_id.strip():
            raise ValueError("工具请求缺少调用编号")
        tool = self._tools.get(name) if isinstance(name, str) else None
        # 仅把注册过的固定名称写入追踪，避免记录未知请求的原文。
        with span(f"tool.{tool.name}" if tool else "tool.unknown", call_id=call_id):
            if tool is None:
                result = ToolResult(
                    False, error_code="UNKNOWN_TOOL", message="工具未注册"
                )
            else:
                result = tool.invoke(raw, history=history, call_id=call_id)
            if history is not None and (
                not result.success or tool is None or tool.read_policy is None
            ):
                history.reset()
            event(
                "tool.result",
                call_id=call_id,
                success=result.success,
                error_code=result.error_code,
            )
            return result
