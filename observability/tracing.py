"""每次运行一棵调用树。只记录显式提供的元数据，不抓取函数入参或返回值。"""

import asyncio
import logging
import secrets
from collections.abc import Callable, Iterator
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass
from time import perf_counter_ns, time_ns
from typing import Any, ParamSpec, TypeVar

Sink = Callable[[dict[str, Any]], None]
P = ParamSpec("P")
T = TypeVar("T")
_ALLOWED = {
    "scenario",
    "model",
    "round",
    "call_id",
    "success",
    "error_code",
    "passed",
    "input_tokens",
    "output_tokens",
    "http_status",
    "attempt_id",
    "action",
    "reason",
    "stage",
    "timeout_ms",
    "tools_used",
    "tokens_used",
    "estimated",
    "error_type",
}


@dataclass(frozen=True)
class _Scope:
    trace_id: str
    span_id: str
    parent_id: str | None
    name: str
    sink: Sink | None

    def emit(self, kind: str, **fields: Any) -> None:
        if self.sink is None:
            return
        try:
            self.sink(
                dict(
                    time_ns=time_ns(),
                    trace_id=self.trace_id,
                    span_id=self.span_id,
                    parent_id=self.parent_id,
                    name=self.name,
                    kind=kind,
                    **fields,
                )
            )
        except Exception as exc:
            logging.getLogger(__name__).warning("追踪写入失败 %s", type(exc).__name__)


_current: ContextVar[_Scope | None] = ContextVar("current_span", default=None)


def _metadata(fields: dict[str, Any]) -> dict[str, Any]:
    return {
        k: v
        for k, v in fields.items()
        if k in _ALLOWED and isinstance(v, (str, int, bool))
    }


def event(name: str, **fields: Any) -> None:
    scope = _current.get()
    if scope:
        scope.emit("event", event=name, **_metadata(fields))


@contextmanager
def _activate(scope: _Scope, fields: dict[str, Any]) -> Iterator[None]:
    token = _current.set(scope)
    start = perf_counter_ns()
    outcome = "ok"
    detail = {}
    try:
        scope.emit("start", **_metadata(fields))
        yield
    except BaseException as exc:
        if isinstance(exc, (KeyboardInterrupt, asyncio.CancelledError, CancelledError)):
            outcome = "cancelled"
        elif isinstance(exc, SystemExit) and exc.code in (0, None):
            outcome = "ok"
        else:
            outcome = "error"
        if outcome != "ok":
            detail["error_type"] = type(exc).__name__
        raise
    finally:
        try:
            scope.emit(
                "end", status=outcome, duration_ns=perf_counter_ns() - start, **detail
            )
        finally:
            _current.reset(token)


@contextmanager
def run(sink: Sink | None = None, *, trace_id: str | None = None) -> Iterator[str]:
    """每个入口独立建根。现有日志中的 run_id 直接复用 trace_id。"""
    if trace_id is not None and (
        len(trace_id) != 32 or any(c not in "0123456789abcdef" for c in trace_id)
    ):
        raise ValueError("无效运行编号")
    root = _Scope(
        trace_id or secrets.token_hex(16),
        secrets.token_hex(8),
        None,
        "experiment.run",
        sink,
    )
    with _activate(root, {}):
        yield root.trace_id


@contextmanager
def span(name: str, **fields: Any) -> Iterator[None]:
    """可装饰同步函数。异步函数在函数体中使用 with，覆盖整个 await。"""
    parent = _current.get()
    if not parent or parent.sink is None:
        yield
        return
    child = _Scope(
        parent.trace_id, secrets.token_hex(8), parent.span_id, name, parent.sink
    )
    with _activate(child, fields):
        yield


def submit_with_context(
    pool: ThreadPoolExecutor, fn: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs
) -> Future[T]:
    """每次提交都复制当前上下文，工作线程执行完自动恢复原上下文。"""
    context = copy_context()
    return pool.submit(lambda: context.run(fn, *args, **kwargs))
