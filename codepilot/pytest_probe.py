"""主动启用的 pytest 采集插件，仅输出结构化元数据，无网络、无模型调用。

运行者决定测试的工作目录和受信文件清单。禁止收集异常消息、参数值、局部变量和源码正文。
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

SAFE_TYPES = (
    AssertionError,
    ModuleNotFoundError,
    ImportError,
    ValueError,
    TypeError,
    KeyError,
    FileNotFoundError,
    TimeoutError,
    ZeroDivisionError,
    IndexError,
    SyntaxError,
)
ACTIONS = {
    "ASSERTION": "核对测试预期与生效需求。未确认需求前，不修改源码或断言。",
    "DEPENDENCY": "检查同一解释器、项目依赖声明与导入路径。不要按报错自动安装包。",
    "RUNTIME": "查看受信文件中的最内层调用点和输入校验，核对单位与空值。",
    "FIXTURE": "先处理 fixture 或资源清理错误，本轮不能当作业务通过。",
    "COLLECTION": "用例尚未完整收集，检查模块导入、语法与发现路径。",
}


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("codepilot")
    group.addoption("--cp-report", help="输出至新的 .json 文件")
    group.addoption(
        "--cp-source", action="append", default=[], help="相对于运行目录的受信 .py 路径，可重复"
    )


def _checked(root: Path, raw: str) -> Path:
    path = Path(raw)
    target = root / path
    if (
        path.is_absolute()
        or not all(
            re.fullmatch(r"[\w.-]+", part) and not part.startswith(".") for part in path.parts
        )
        or path.suffix != ".py"
        or target.resolve() != target
        or not target.is_file()
        or target.stat().st_size > 2_000_000
    ):
        raise ValueError("仅允许工作目录内的普通 Python 文件")
    return target


def fingerprint(root: Path, files: list[str]) -> dict[str, str]:
    if not 1 <= len(files) <= 64:
        raise ValueError("请提供 1 至 64 个 --cp-source")
    result = {}
    for name in files:
        source = _checked(root, name)
        result[source.relative_to(root).as_posix()] = hashlib.sha256(
            source.read_bytes()
        ).hexdigest()
    return result


def pytest_configure(config: pytest.Config) -> None:
    dest = config.getoption("--cp-report")
    if not dest:
        return
    if hasattr(config, "workerinput") or getattr(config.option, "numprocesses", None):
        raise pytest.UsageError("只支持单进程采集")
    path = Path(dest)
    if path.suffix != ".json" or path.exists() or path.is_symlink() or not path.parent.is_dir():
        raise pytest.UsageError("--cp-report 需要一个尚不存在的 JSON 文件")
    root = Path.cwd().resolve()
    try:
        before = fingerprint(root, config.getoption("--cp-source"))
    except (OSError, ValueError) as exc:
        raise pytest.UsageError("请检查 --cp-source 文件范围") from exc
    config.pluginmanager.register(_Probe(root, path.absolute(), before), "codepilot-record")


def _kind(error: BaseException) -> str:
    # 收集阶段可能有 CollectError 包裹导入异常，沿有限的异常链检查真实类型。
    current: BaseException | None = error
    for _ in range(6):
        if current is None:
            break
        for cls in SAFE_TYPES:
            if isinstance(current, cls):
                return cls.__name__
        current = current.__cause__ or current.__context__
    return "OtherError"


class _Probe:
    def __init__(self, root: Path, dest: Path, before: dict[str, str]):
        self.root, self.dest, self.before = root, dest, before
        self.counts: Counter[str] = Counter()
        self.failures: list[dict[str, Any]] = []
        self.code = ""

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.when == "call" or report.failed or report.skipped:
            self.counts[f"{report.when}.{report.outcome}"] += 1

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if report.failed or report.skipped:
            self.counts[f"collect.{report.outcome}"] += 1

    def pytest_exception_interact(self, node, call, report) -> None:
        if not report.failed or not call.excinfo:
            return
        kind = _kind(call.excinfo.value)
        phase = report.when
        route = (
            "DEPENDENCY"
            if kind in {"ModuleNotFoundError", "ImportError"}
            else "COLLECTION"
            if phase == "collect"
            else "FIXTURE"
            if phase in ("setup", "teardown")
            else "ASSERTION"
            if kind == "AssertionError"
            else "RUNTIME"
        )
        location = None
        # 只发出显式列入清单的相对路径和行号，绝不输出完整 traceback 与参数化 id。
        for frame in reversed(call.excinfo.traceback):
            source = Path(str(frame.path)).resolve()
            if source.is_relative_to(self.root):
                name = source.relative_to(self.root).as_posix()
                if name in self.before:
                    location = {"file": name, "line": int(frame.lineno) + 1}
                    break
        self.failures.append({"phase": phase, "kind": kind, "route": route, "location": location})

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, session, exitstatus) -> None:
        try:
            stable = fingerprint(self.root, list(self.before)) == self.before
        except (ValueError, OSError):
            stable = False
        payload = {
            "schema": 1,
            "request": secrets.token_hex(12),
            "pytest": pytest.__version__,
            "exit_code": int(exitstatus),
            "collected": session.testscollected,
            "files": self.before,
            "stable": stable,
            "counts": dict(self.counts),
            "failures": self.failures,
        }
        raw = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode()
        with self.dest.open("xb") as f:
            f.write(raw)
        self.code = hashlib.sha256(raw).hexdigest()

    def pytest_unconfigure(self, config) -> None:
        if self.code:
            print("CodePilot proof", self.code)


def explain(path: Path, proof: str, root: Path) -> dict:
    if (
        path.suffix != ".json"
        or path.is_symlink()
        or not path.is_file()
        or path.stat().st_size > 4_000_000
    ):
        raise ValueError("无效的采集文件")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != proof:
        raise ValueError("摘要不一致，请重新采集")
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("schema") != 1 or not data.get("stable"):
        raise ValueError("采集期间输入已变化或格式不受支持")
    files = data.get("files")
    if not isinstance(files, dict) or fingerprint(root.resolve(), list(files)) != files:
        raise ValueError("清单文件已经变化，不能沿用历史记录")
    errors = data["failures"]
    counts = data["counts"]
    collected = data["collected"]
    rc = data["exit_code"]
    if (
        not isinstance(errors, list)
        or not isinstance(counts, dict)
        or type(collected) is not int
        or type(rc) is not int
        or any(type(v) is not int or v < 0 for v in counts.values())
    ):
        raise ValueError("采集格式不符合约定")
    good = rc == 0 and collected > 0 and not errors and counts == {"call.passed": collected}
    diagnostics = []
    for e in errors:
        diagnostics.append(
            {
                "stage": e["phase"],
                "type": e["kind"],
                "at": e["location"],
                "route": e["route"],
                "next": ACTIONS[e["route"]],
            }
        )
    return {
        "status": "PASSED" if good else ("ISSUES" if diagnostics else "INCOMPLETE"),
        "pytest_exit": rc,
        "collected": collected,
        "counts": counts,
        "findings": diagnostics,
    }
