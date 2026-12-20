"""离线复演固定的三个版本，展示单项修复如何引入新的回归。"""

import os
import subprocess
import sys
from hashlib import sha256
from time import time_ns
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path

# 同时保留 python examples/coupon/replay.py 与模块导入两种入口。
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from execution_budget import ExecutionBudget
from run_control import checkpoint
from observability import span
from report_validation import active_report, check_inputs, verify_report
from workspace import RunWorkspace, local_workspace, mark_stage

HERE = Path(__file__).resolve().parent
CASES = ("test_below", "test_exact", "test_above")
VERSIONS: tuple[tuple[str, str, set[str]], ...] = (
    ("原始缺陷", "> 10_000", {"test_exact"}),
    ("错误补丁", ">= 9_999", {"test_below"}),
    ("正确补丁", ">= 10_000", set()),
)


@contextmanager
def sample_run(
    source: str,
    *,
    workspace: RunWorkspace | None = None,
    budget: ExecutionBudget | None = None,
) -> Iterator[tuple[Path, set[str]]]:
    """仅运行本仓库的可信样例。每轮都使用新目录，避免沿用上次的结果。"""
    scope = local_workspace() if workspace is None else nullcontext(workspace)
    with scope as work:
        checkpoint()
        root = work.new_attempt()
        (root / "pricing.py").write_bytes(source.encode("utf-8"))
        contract = (HERE / "contract.py").read_bytes()
        (root / "contract.py").write_bytes(contract)
        source_hash = sha256(source.encode("utf-8")).digest()
        test_hash = sha256(contract).digest()
        check_inputs(root, source_hash, test_hash)
        started = time_ns()
        mark_stage(root, "pytest.run")
        with span("pytest.run", attempt_id=root.name):
            checkpoint()
            process = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    "-m",
                    "pytest",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "--disable-plugin-autoload",
                    "--junitxml=report.xml",
                    "contract.py",
                ],
                cwd=root,
                env={
                    k: os.environ[k] for k in ("PATH", "SYSTEMROOT") if k in os.environ
                },
                capture_output=True,
                text=True,
                timeout=min(30, budget.remaining()) if budget is not None else 30,
            )
        checkpoint()
        mark_stage(root, "report.verify")
        record = verify_report(
            work, root, source_hash, test_hash, started, process.returncode, CASES
        )
        if budget is not None:
            budget.remaining()
        mark_stage(root, "report.deliver")
        token = active_report.set((work, record))
        try:
            yield root, set(record.failed)
        finally:
            active_report.reset(token)


def check_version(source: str, *, workspace: RunWorkspace | None = None) -> set[str]:
    with sample_run(source, workspace=workspace) as (_, failed):
        return failed


def main() -> None:
    source = (HERE / "pricing.py").read_text(encoding="utf-8")
    if source.count("cents > 10_000") != 1:
        raise SystemExit("原始样例已改变，请核对补丁位置")
    print("离线对照 · 预设补丁 · 满 100 元减 10 元")
    print("版本     | 99.99 | 100.00 | 100.01 | 结论（元）")
    with local_workspace() as workspace:
        for label, condition, expected in VERSIONS:
            variant = source.replace("cents > 10_000", "cents " + condition)
            failed = check_version(variant, workspace=workspace)
            result = ["失败" if case in failed else "通过" for case in CASES]
            print(
                f"{label} | {result[0]}  | {result[1]}   | {result[2]}   | {'拒绝' if failed else '通过本组回归'}"
            )
            if failed != expected:
                raise SystemExit(f"{label} 未复现预期，实际失败用例 {sorted(failed)}")


if __name__ == "__main__":
    main()
