"""005-C · 只有当前批次的可信断言失败才能启动诊断。"""

import subprocess
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from run_control import checkpoint
from observability import event
from workspace import attempt_progress, track_attempt
from report_validation import EvidenceError, VerifiedSnapshot, verified_snapshot


@dataclass(frozen=True)
class Decision:
    action: Literal["BLOCKED", "PASSED", "DIAGNOSE"]
    reason: str


@track_attempt()
def run_decision(
    attempt: AbstractContextManager[tuple[Path, set[str]]],
    diagnose: Callable[[VerifiedSnapshot], None],
) -> Decision:
    """每次调用消费一次测试尝试。回调只接收核验过的内容，不需要重新打开目录。"""
    try:
        # 进入 with 时才真正运行 pytest。即使首次检查全绿，也需要再次核对。
        with attempt as (root, _):
            snapshot = verified_snapshot(root)
    except (EvidenceError, OSError, subprocess.SubprocessError) as exc:
        checkpoint()
        reason = "RUN_ERROR"
        if isinstance(exc, subprocess.TimeoutExpired):
            reason = "TIMEOUT"
        elif isinstance(exc, EvidenceError):
            reason = exc.code
        # 即使没有拿到可信快照，仍可从创建目录的运行器得知本批次编号。
        progress = attempt_progress()
        event(
            "diagnosis.decision",
            action="BLOCKED",
            reason=reason,
            attempt_id=progress.attempt_id,
            stage=progress.stage,
            error_type=type(exc).__name__,
        )
        return Decision("BLOCKED", reason)
    else:
        # 005-B 已核对退出码、用例集合和 XML 明细，只使用不可变记录。
        if snapshot.record.failed:
            decision = Decision("DIAGNOSE", "ASSERTION_FAILED")
        else:
            decision = Decision("PASSED", "ALL_PASSED")

        event(
            "diagnosis.decision",
            action=decision.action,
            reason=decision.reason,
            attempt_id=snapshot.record.attempt_id,
        )
        # 回调在异常捕获范围之外。诊断自身超时，不能误报成 pytest 超时。
        if decision.action == "DIAGNOSE":
            completed = False
            try:
                checkpoint()
                diagnose(snapshot)
                checkpoint()
                completed = True
            finally:
                event(
                    "diagnosis.callback",
                    attempt_id=snapshot.record.attempt_id,
                    success=completed,
                )
        return decision
