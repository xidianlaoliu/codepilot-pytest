"""单进程运行句柄。每次注册一项任务，取消只影响该任务后续调度。"""

import logging
import secrets
from collections import OrderedDict
from collections.abc import Callable, Iterator
from concurrent.futures import CancelledError
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from threading import Event, Lock

from observability import Sink, event, run
from workspace import RunContext, RunWorkspace, WorkspaceManager


class RunCancelled(CancelledError):
    """用户停止了当前运行。不得把它当成上游故障重试。"""


_current: ContextVar["RunHandle | None"] = ContextVar("run_handle", default=None)


def checkpoint() -> None:
    """每次开始新操作前和阻塞操作返回后检查。兼容未注册的独立教学入口。"""
    handle = _current.get()
    if handle is not None and handle.cancelled.is_set():
        raise RunCancelled("任务已请求停止")


class RunHandle:
    def __init__(self, context: RunContext):
        self.context = context
        self.cancelled = Event()
        self._lock = Lock()
        self._state = "PENDING"
        self._interrupt: Callable[[], None] | None = None

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    def _start(self) -> None:
        with self._lock:
            if self._state == "CANCELLED":
                raise RunCancelled("启动前已取消")
            if self._state != "PENDING":
                raise RuntimeError("不能重复启动任务")
            self._state = "RUNNING"

    @staticmethod
    def _notify(callback: Callable[[], None]) -> None:
        # 回调只通知正在执行的操作尽快退出。不能持锁等待网络或调用用户函数。
        try:
            callback()
        except Exception as exc:
            logging.getLogger(__name__).warning("中断通知失败 %s", type(exc).__name__)

    def _cancel(self) -> str:
        with self._lock:
            if self._state not in ("PENDING", "RUNNING"):
                return self._state
            # 排队时还没有工作目录，无需等待清理。
            self._state = "CANCELLED" if self._state == "PENDING" else "CANCELLING"
            self.cancelled.set()
            callback, self._interrupt = self._interrupt, None
            state = self._state
        if callback is not None:
            self._notify(callback)
        return state

    @contextmanager
    def interruptible(self, callback: Callable[[], None]) -> Iterator[None]:
        """串行操作的可选中断钩子。取消先到时补发通知，不进入操作正文。"""
        with self._lock:
            late = self.cancelled.is_set()
            if not late:
                if self._state != "RUNNING" or self._interrupt is not None:
                    raise RuntimeError("没有可绑定的运行中操作")
                self._interrupt = callback
        if late:
            self._notify(callback)
            raise RunCancelled("绑定前已收到取消")
        try:
            yield
        finally:
            with self._lock:
                self._interrupt = None

    def _finish(self, failed: bool) -> str:
        # 只由工作线程在退出工作区之后提交终态。完成和取消竞争同一把锁。
        with self._lock:
            self._interrupt = None
            self._state = (
                "FAILED"
                if failed
                else ("CANCELLED" if self.cancelled.is_set() else "SUCCEEDED")
            )
            return self._state


class RunManager:
    """控制端按用户和运行号查找，最近 256 个终态只保留状态字符串。"""

    def __init__(self, base: Path, sink: Sink | None = None):
        self._workspaces = WorkspaceManager(base)
        self._sink = sink
        self._lock = Lock()
        self._active: dict[tuple[str, str], RunHandle] = {}
        self._done: OrderedDict[tuple[str, str], str] = OrderedDict()

    @property
    def active_count(self) -> int:
        with self._lock:
            return len(self._active)

    def register(self, user_id: str, session_id: str) -> RunHandle:
        context = RunContext(user_id, session_id, secrets.token_hex(16))
        handle = RunHandle(context)
        key = (user_id, context.run_id)
        with self._lock:
            if key in self._active or key in self._done:
                raise RuntimeError("重复运行编号")
            self._active[key] = handle
        return handle

    def _retire(self, key: tuple[str, str], state: str) -> None:
        with self._lock:
            if self._active.pop(key, None) is not None:
                self._done[key] = state
                if len(self._done) > 256:
                    self._done.popitem(last=False)

    def cancel(self, user_id: str, run_id: str) -> str:
        key = (user_id, run_id)
        with self._lock:
            handle = self._active.get(key)
            if handle is None:
                if key in self._done:
                    return self._done[key]
                raise KeyError("任务不存在或无权访问")
        state = handle._cancel()
        if state == "CANCELLED":
            self._retire(key, state)
        return state

    @contextmanager
    def execute(self, handle: RunHandle) -> Iterator[RunWorkspace]:
        ctx = handle.context
        key = (ctx.user_id, ctx.run_id)
        with self._lock:
            if self._active.get(key) is not handle:
                if handle.state == "CANCELLED":
                    raise RunCancelled("启动前已取消")
                raise RuntimeError("任务未注册或已结束")
        handle._start()
        token = _current.set(handle)
        try:
            with run(self._sink, trace_id=ctx.run_id):
                event("run.state", action="RUNNING")
                work = None
                try:
                    checkpoint()
                    with self._workspaces.open_run(ctx) as work:
                        checkpoint()
                        try:
                            yield work
                        finally:
                            # 由工作线程写入自己的追踪，控制线程不一定有本任务的上下文。
                            if handle.cancelled.is_set():
                                event("run.state", action="CANCELLING")
                    if work.cleanup_failed:
                        raise RuntimeError("工作目录清理失败")
                except BaseException as exc:
                    # 清理异常优先标记失败，避免声称已回收仍在磁盘的目录。
                    cleanup_failed = work is not None and work.cleanup_failed
                    cancelled = handle.cancelled.is_set() and isinstance(exc, Exception)
                    state = handle._finish(cleanup_failed or not cancelled)
                    event("run.state", action=state)
                    if cleanup_failed and isinstance(exc, RunCancelled):
                        raise RuntimeError("工作目录清理失败") from exc
                    if state == "CANCELLED" and not isinstance(exc, RunCancelled):
                        raise RunCancelled("停止期间操作已退出") from exc
                    raise
                else:
                    state = handle._finish(False)
                    event("run.state", action=state)
                    if state == "CANCELLED":
                        raise RunCancelled("任务已停止")
        finally:
            _current.reset(token)
            self._retire(key, handle.state)


@contextmanager
def interruptible_operation(callback: Callable[[], None]) -> Iterator[None]:
    """仅绑定当前受管操作。先退出操作再清理临时目录。"""
    handle = _current.get()
    if handle is None:
        yield
    else:
        with handle.interruptible(callback):
            yield
