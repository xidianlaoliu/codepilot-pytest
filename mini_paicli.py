"""一次用户请求可包含多轮模型回复，每轮最多执行一个工具。"""

from collections.abc import Callable
from pathlib import Path
from typing import Any

from execution_budget import ExecutionBudget, estimate_tokens
from run_control import checkpoint
from observability import event, span
from tool_registry import (
    NoProgress,
    ReadHistory,
    Tool,
    ToolRegistry,
    ToolResult as ToolResult,
)

Message = dict[str, Any]


def _read_file(cwd: Path, filename: str) -> ToolResult:
    root = cwd.resolve()
    try:
        path = (root / filename).resolve()
        if not path.is_relative_to(root):
            return ToolResult(
                False,
                error_code="OUTSIDE_ROOT",
                message=f"拒绝读取工作目录外的文件：{filename}",
            )
        return ToolResult(True, data=path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ToolResult(
            False, error_code="FILE_NOT_FOUND", message=f"文件不存在：{filename}"
        )
    except (OSError, UnicodeError):
        return ToolResult(
            False, error_code="READ_ERROR", message=f"读取失败：{filename}"
        )


@span("agent.run")
def run_turn(
    prompt: str,
    *,
    chat: Callable[[list[Message]], Message],
    cwd: Path | None = None,
    registry: ToolRegistry | None = None,
    max_rounds: int | None = None,
    budget: ExecutionBudget | None = None,
    adapter_checks_input: bool = False,
) -> str:
    """按模型回执循环。轮次按 chat 调用计数，最后一轮只能交付答案。"""
    if max_rounds is not None and (type(max_rounds) is not int or max_rounds < 1):
        raise ValueError("max_rounds 必须为正整数")
    if budget is None:
        budget = ExecutionBudget(max_rounds=max_rounds or 8)
    # 调用者可进一步收紧本轮限制，不能放宽任务已有的总预算。
    limit = min(budget.max_rounds, budget.rounds + (max_rounds or budget.max_rounds))
    if registry is None:
        # 第一课保留目录读文件功能，诊断入口只使用显式注册的工具。
        if cwd is None:
            raise ValueError("请提供工具注册表或教学工作目录")
        registry = ToolRegistry()
        registry.register(
            Tool(
                "read_file",
                "读取工作目录内的文件",
                {"path": None},
                lambda path: _read_file(cwd, path),
            )
        )

    messages: list[Message] = [{"role": "user", "content": prompt}]
    seen: set[str] = set()
    history = ReadHistory()
    while budget.rounds < limit:
        checkpoint()
        input_size = estimate_tokens(messages)
        # OpenAI 适配器会对最终请求预检，避免通用字节估算提前误拦。
        budget.output_room(0 if adapter_checks_input else input_size)
        timeout = budget.timeout()
        budget.rounds += 1
        step = budget.rounds
        event("agent.round", round=step, timeout_ms=int(timeout * 1000))
        started = budget.clock()
        previous = budget.usage_reports
        checkpoint()
        reply = chat(messages)
        checkpoint()
        # HTTP 适配器按实际请求计费。普通替身则用回复中的 usage 或估计值。
        if budget.usage_reports == previous:
            budget.charge(
                reply.get("usage") if isinstance(reply, dict) else None,
                input_size,
                reply,
            )
        budget.timeout()
        if budget.clock() - started >= budget.request_seconds:
            budget.stop("REQUEST_TIMEOUT")
        if not isinstance(reply, dict) or reply.get("role", "assistant") != "assistant":
            raise ValueError("模型回复必须是 assistant 消息")
        calls = reply.get("tool_calls")
        if calls is None or calls == []:
            content = reply.get("content")
            if not isinstance(content, str):
                raise ValueError("模型未提供最终文本")
            event("agent.finished", round=step)
            return content

        # 先验证整轮请求，避免处理一半才发现模型请求了并行调用。
        if not isinstance(calls, list) or len(calls) != 1:
            raise ValueError("每轮只支持一个工具调用")
        call = calls[0]
        if not isinstance(call, dict) or call.get("type", "function") != "function":
            raise ValueError("工具调用格式错误")
        ident = call.get("id")
        function = call.get("function")
        if (
            not isinstance(ident, str)
            or not ident.strip()
            or not isinstance(function, dict)
        ):
            raise ValueError("工具请求缺少调用编号或函数")
        name, raw = function.get("name"), function.get("arguments")
        if not isinstance(name, str) or not name.strip() or not isinstance(raw, str):
            raise ValueError("工具请求需要名称和 JSON 参数字符串")
        if ident in seen:
            raise ValueError("工具调用编号重复")
        if step == limit:
            # 没有下一轮来消费回执，不能再执行本次请求。
            budget.stop("ROUND_LIMIT")
        budget.output_room(0)
        if budget.tools_used >= budget.max_tools:
            budget.stop("TOOL_LIMIT")
        budget.timeout()
        budget.tools_used += 1

        seen.add(ident)
        try:
            checkpoint()
            result = registry.execute(name, raw, call_id=ident, history=history)
        except NoProgress:
            return budget.stop("NO_PROGRESS")
        checkpoint()
        if result.success:
            budget.receipts[ident] = result
        budget.timeout()
        receipt = {
            "role": "tool",
            "tool_call_id": ident,
            "content": result.data
            if result.success and result.data is not None
            else result.message,
            "result": result,
        }
        # 调用和回执成对进入历史。可恢复的错误也交给模型，让下一轮有机会纠正。
        event("receipt.ready", call_id=ident, round=step)
        messages = [*messages, reply, receipt]

    budget.stop("ROUND_LIMIT")
