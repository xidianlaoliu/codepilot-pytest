"""一次任务共用一份预算。同步操作在边界检查时限，不能抢占正在执行的代码。"""

import json
import math
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import NoReturn

from observability import event
from tool_registry import ToolResult


class BudgetExceeded(RuntimeError):
    """部分回执单独交给上层，异常文本和追踪只包含停止原因。"""

    def __init__(self, reason: str, partial: dict[str, ToolResult]):
        self.reason = reason
        self.partial = dict(partial)
        super().__init__(f"执行轮次或资源预算耗尽（{reason}），未完成最终回答")


def estimate_tokens(value: object) -> int:
    # 没有厂商分词器时用紧凑 JSON 的 UTF-8 字节数作偏保守估计。
    # 每轮包含完整历史，不能只算最新回执。估算不会作为真实账单展示。
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=asdict)
    return len(raw.encode("utf-8"))


@dataclass
class ExecutionBudget:
    max_rounds: int = 8
    max_tools: int = 6
    total_seconds: float = 60
    request_seconds: float = 30
    reserve_seconds: float = 2
    max_tokens: int = 32_000
    clock: Callable[[], float] = field(default=time.monotonic, repr=False)
    rounds: int = field(init=False, default=0)
    retries: int = field(init=False, default=0)
    tools_used: int = field(init=False, default=0)
    usage_reports: int = field(init=False, default=0)
    tokens_used: int = field(init=False, default=0)
    deadline: float = field(init=False)
    receipts: dict[str, ToolResult] = field(
        init=False, default_factory=dict, repr=False
    )

    def __post_init__(self) -> None:
        for n in (self.max_rounds, self.max_tokens, self.max_tools):
            if type(n) is not int or n < 0:
                raise ValueError("预算计数必须是非负整数")
        if self.max_rounds == 0 or self.max_tokens == 0:
            raise ValueError("轮次和 Token 上限必须大于零")
        for seconds in (self.total_seconds, self.request_seconds, self.reserve_seconds):
            if type(seconds) not in (int, float) or not math.isfinite(seconds):
                raise ValueError("时间必须是有限数值")
        if (
            self.request_seconds <= 0
            or not 0 <= self.reserve_seconds < self.total_seconds
        ):
            raise ValueError("单次时限必须为正，收尾时间必须非负且小于总时限")
        self.deadline = self.clock() + self.total_seconds

    def stop(self, reason: str) -> NoReturn:
        event(
            "agent.stopped",
            reason=reason,
            round=self.rounds,
            tools_used=self.tools_used,
            tokens_used=self.tokens_used,
        )
        raise BudgetExceeded(reason, self.receipts)

    def remaining(self) -> float:
        """所有请求共用最初的截止时刻，最后几秒留给清理和报告。"""
        available = self.deadline - self.clock() - self.reserve_seconds
        if available <= 0:
            self.stop("TIME_LIMIT")
        return available

    def timeout(self) -> float:
        return min(self.request_seconds, self.remaining())

    def output_room(self, input_estimate: int) -> int:
        room = self.max_tokens - self.tokens_used - input_estimate
        if room <= 0:
            self.stop("TOKEN_LIMIT")
        return room

    def charge(self, usage: object, estimated_input: int, output: object) -> None:
        """优先使用响应中的输入和输出总数，离线脚本或缺字段时回退到估算。"""
        counts = usage if isinstance(usage, dict) else {}
        incoming = counts.get("input_tokens")
        outgoing = counts.get("output_tokens")
        estimated = not all(type(v) is int and v >= 0 for v in (incoming, outgoing))
        if isinstance(incoming, int) and isinstance(outgoing, int) and not estimated:
            amount = incoming + outgoing
        else:
            amount = estimated_input + estimate_tokens(output)
        self.usage_reports += 1
        self.tokens_used += amount
        event("budget.usage", tokens_used=self.tokens_used, estimated=estimated)
        if self.tokens_used > self.max_tokens:
            self.stop("TOKEN_LIMIT")
