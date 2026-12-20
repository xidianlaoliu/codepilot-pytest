"""可信本地样例的文件生命周期。用户和会话标识由入口提供，工具不接收路径。"""

import logging
import re
import secrets
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

from observability import Sink, event, run


@dataclass(frozen=True)
class RunContext:
    user_id: str
    session_id: str
    run_id: str

    def __post_init__(self) -> None:
        for value in (self.user_id, self.session_id, self.run_id):
            # 小写标识在大小写不敏感的文件系统上也不会出现大小写别名。
            if not isinstance(value, str) or not re.fullmatch(
                r"[a-z0-9][a-z0-9_-]{0,63}", value
            ):
                raise ValueError(
                    "工作空间标识仅允许 1–64 位小写字母、数字、下划线或短横线，首位必须是字母或数字"
                )


@dataclass
class RunWorkspace:
    context: RunContext
    root: Path
    latest_attempt: Path | None = None
    cleanup_failed: bool = False

    def new_attempt(self) -> Path:
        """目录名即批次号。旧批次保留到整个任务退出。"""
        self.latest_attempt = None
        self.latest_attempt = Path(mkdtemp(prefix="attempt-", dir=self.root))
        attempt_started(self.latest_attempt)
        return self.latest_attempt


class WorkspaceManager:
    def __init__(self, base: Path) -> None:
        self.base = base.resolve(strict=True)

    @contextmanager
    def open_run(self, context: RunContext) -> Iterator[RunWorkspace]:
        parent = self.base
        for part in (context.user_id, context.session_id):
            parent = parent / part
            if parent.is_symlink():
                raise ValueError("工作空间不允许符号链接")
            parent.mkdir(mode=0o700, exist_ok=True)

        root = parent / context.run_id
        # 只有创建成功的调用者负责回收；重名创建失败不能进入 finally。
        root.mkdir(mode=0o700, exist_ok=False)
        work = RunWorkspace(context, root)
        try:
            yield work
        finally:
            try:
                shutil.rmtree(root)
            except OSError as exc:
                work.cleanup_failed = True
                logging.getLogger(__name__).warning(
                    "任务目录清理失败 %s", type(exc).__name__
                )


@contextmanager
def local_workspace(sink: Sink | None = None) -> Iterator[RunWorkspace]:
    """独立 CLI 入口每次生成一个会话，复用追踪的运行编号。"""
    with run(sink) as run_id, TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        context = RunContext("local", secrets.token_hex(8), run_id)
        with WorkspaceManager(Path(tmp)).open_run(context) as work:
            yield work


# 进度只用来排障，不参与报告授权。一次决策结束后恢复外层值，避免重试串号。
@dataclass(frozen=True)
class AttemptProgress:
    stage: str
    attempt_id: str | None = None


_progress: ContextVar[AttemptProgress | None] = ContextVar(
    "attempt_progress", default=None
)


@contextmanager
def track_attempt() -> Iterator[None]:
    token = _progress.set(AttemptProgress("attempt.create"))
    try:
        yield
    finally:
        _progress.reset(token)


def attempt_started(root: Path) -> None:
    event("attempt.started", attempt_id=root.name)
    previous = _progress.get()
    if previous is not None and previous.attempt_id is None:
        _progress.set(AttemptProgress("attempt.prepare", root.name))


def mark_stage(root: Path, stage: str) -> None:
    current = _progress.get()
    if current is not None and current.attempt_id == root.name:
        _progress.set(AttemptProgress(stage, root.name))


def attempt_progress() -> AttemptProgress:
    progress = _progress.get()
    if progress is None:
        raise RuntimeError("尚未进入批次追踪范围")
    return progress
