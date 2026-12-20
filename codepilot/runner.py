"""在独立批次对受限样例执行真实 pytest。只接受已校验的整数和固定比较符。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from time import time_ns

from execution_budget import ExecutionBudget
from observability import event, span
from report_validation import EvidenceError, check_inputs, verify_report
from run_control import checkpoint, interruptible_operation
from workspace import RunWorkspace, mark_stage

from .catalog import Case, Condition, render_source


@dataclass(frozen=True)
class Evidence:
    attempt_id: str
    source_hash: str
    test_hash: str
    report_hash: str
    exit_code: int
    rows: tuple[dict, ...]

    @property
    def failed(self) -> tuple[str, ...]:
        return tuple(r["test"] for r in self.rows if not r["passed"])

    def summary(self, *, reveal_probes: bool = True) -> dict:
        return {
            "attempt_id": self.attempt_id,
            "source_hash": self.source_hash,
            "test_hash": self.test_hash,
            "report_hash": self.report_hash,
            "exit_code": self.exit_code,
            "rows": [dict(r) for r in self.rows if reveal_probes or r["group"] == "visible"],
        }


def _contract(points: list[tuple[str, str, int, int]]) -> bytes:
    # 生成用例名仅含序号，实际结果另存，避免向模型发送 XML 中的主机名、路径与 traceback。
    code = "from pricing import payable\nfrom pathlib import Path\n\n"
    for name, _, amount, expected in points:
        if type(amount) is not int or type(expected) is not int:
            raise ValueError("用例仅支持整数")
        code += (
            f"def {name}():\n    actual = payable({amount})\n"
            f"    Path('{name}.json').write_text(str(actual), encoding='utf-8')\n"
            f"    assert actual == {expected}\n\n"
        )
    return code.encode("utf-8")


def _execute(root: Path, budget: ExecutionBudget) -> int:
    command = [
        sys.executable,
        "-I",
        "-B",
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "--disable-plugin-autoload",
        "--noconftest",
        "-c",
        os.devnull,
        "--junitxml=report.xml",
        "contract.py",
    ]
    checkpoint()
    # 只运行内置契约，不加载工作区的第三方 pytest 插件。子进程不继承 API 密钥。
    with subprocess.Popen(
        command,
        cwd=root,
        env={k: os.environ[k] for k in ("PATH", "SYSTEMROOT") if k in os.environ},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ) as process:
        try:
            with interruptible_operation(process.terminate):
                code = process.wait(timeout=min(30, budget.remaining()))
                checkpoint()
                return code
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


def execute(
    case: Case,
    condition: Condition,
    work: RunWorkspace,
    budget: ExecutionBudget,
    *,
    extended: bool = False,
) -> Evidence:
    checkpoint()
    budget.remaining()
    root = work.new_attempt()
    points = [(f"test_order_{i}", "visible", x, y) for i, (x, y) in enumerate(case.checks, 1)]
    if extended:
        points.extend(
            (f"test_probe_{i}", "probe", x, y) for i, (x, y) in enumerate(case.probes, 1)
        )
    source = render_source(condition).encode()
    contract = _contract(points)
    (root / "pricing.py").write_bytes(source)
    (root / "contract.py").write_bytes(contract)
    inputs = (sha256(source).digest(), sha256(contract).digest())
    check_inputs(root, *inputs)
    mark_stage(root, "pytest.run")
    with span("pytest.run", attempt_id=root.name):
        started = time_ns()
        code = _execute(root, budget)
    budget.remaining()
    checkpoint()
    mark_stage(root, "report.verify")
    names = tuple(n for n, _, _, _ in points)
    record = verify_report(work, root, *inputs, started, code, names)
    rows = []
    for name, group, x, y in points:
        path = root / f"{name}.json"
        if path.is_symlink() or not path.is_file():
            raise EvidenceError("INCOMPLETE")
        actual = json.loads(path.read_bytes())
        if type(actual) is not int or (actual != y) != (name in record.failed):
            raise EvidenceError("CONTRADICTORY_RESULT")
        rows.append(
            {
                "test": name,
                "group": group,
                "amount": x,
                "expected": y,
                "actual": actual,
                "passed": actual == y,
            }
        )
    check_inputs(root, *inputs)
    if sha256(record.path.read_bytes()).digest() != record.report_hash:
        raise EvidenceError("REPORT_CHANGED")
    event("evidence.ready", attempt_id=root.name, passed=not record.failed)
    return Evidence(
        root.name,
        record.source_hash.hex(),
        record.test_hash.hex(),
        record.report_hash.hex(),
        code,
        tuple(rows),
    )
