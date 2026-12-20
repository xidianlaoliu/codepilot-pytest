"""固定满减样例的证据校验。记录仅由本进程的运行器创建。"""

import re
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from time import time_ns
from xml.etree import ElementTree as ET

from observability import span
from workspace import RunContext, RunWorkspace


# 校验失败时携带稳定的错误码。tools_demo.py 捕获它并转成工具失败回执。
class EvidenceError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _read(path: Path, problem: str) -> bytes:
    try:
        # 拒绝链接文件和经由链接跳转的父目录，避免同名路径指向其他位置。
        if path.is_symlink() or path.parent.resolve() != path.parent:
            raise EvidenceError("PATH_DENIED")
        if not path.is_file():
            raise EvidenceError(problem)
        # 保留文件原始字节，计算摘要前不做换行转换或文本处理。
        return path.read_bytes()
    except OSError as exc:
        raise EvidenceError(problem) from exc


# 把 pytest 刚结束时确认过的信息保存在内存中。frozen=True 防止之后给字段重新赋值。
@dataclass(frozen=True)
class VerifiedReport:
    # 前三项回答“谁的任务、哪次复测、报告应当在哪”。
    context: RunContext
    attempt_id: str
    path: Path
    source_hash: bytes
    test_hash: bytes
    report_hash: bytes
    started_ns: int
    finished_ns: int
    exit_code: int
    cases: tuple[str, ...]
    # 例如原版是 {"test_exact"}，全通过时是空集合。frozenset 不允许增删元素。
    failed: frozenset[str]


# 对照测试前的两份摘要。业务代码或测试规则任一变化，旧报告都无法说明当前版本的结果。
def check_inputs(root: Path, source_hash: bytes, test_hash: bytes) -> bytes:
    source = _read(root / "pricing.py", "INPUT_CHANGED")
    tests = _read(root / "contract.py", "INPUT_CHANGED")
    # sha256(...).digest() 把文件内容算成固定长度的字节串，便于比较前后是否一致。
    if sha256(source).digest() != source_hash or sha256(tests).digest() != test_hash:
        raise EvidenceError("INPUT_CHANGED")
    return source


@span("report.verify")
# 第一关，在 pytest 结束后执行。只有通过这些检查，才能创建可信记录。
def verify_report(
    work: RunWorkspace,
    root: Path,
    source_hash: bytes,
    test_hash: bytes,
    started_ns: int,
    exit_code: int,
    cases: tuple[str, ...],
) -> VerifiedReport:
    # 0 表示全部通过，1 表示测试有失败，两者都可能有有效报告。5 表示一个测试也没收集到。
    if exit_code not in (0, 1):
        raise EvidenceError("NO_TESTS" if exit_code == 5 else "RUN_ERROR")
    # work.root 是任务目录，root 是其下的一次测试批次。只认本任务最新一批。
    if root != work.latest_attempt or root.parent != work.root:
        raise EvidenceError("WRONG_RUN")
    check_inputs(root, source_hash, test_hash)
    path = root / "report.xml"
    raw = _read(path, "REPORT_MISSING")
    try:
        # 把 XML 文本解析成树。固定样例的层次是 testsuites → testsuite → testcase。
        doc = ET.fromstring(raw.decode("utf-8"))
    except (ET.ParseError, UnicodeError, ValueError) as exc:
        raise EvidenceError("INVALID_REPORT") from exc
    if doc.tag != "testsuites" or len(doc) != 1 or doc[0].tag != "testsuite":
        raise EvidenceError("INVALID_REPORT")
    suite = doc[0]
    items = suite.findall("testcase")
    if not items:
        raise EvidenceError("NO_TESTS")
    # 检查用例明细，防止缺了恰好 100 元的测试，剩下两项却显示全绿。
    names = [item.get("name", "") for item in items]
    if (
        # 排序后逐项比较，顺序可变，重复和缺项都能被发现。
        sorted(names) != sorted(cases)
        # 本样例只接受 contract 模块的测试用例，套件里不能多出其他节点。
        or len(items) != len(suite)
        or any(item.get("classname") != "contract" for item in items)
        or any(
            # 通过的用例没有子节点，失败的用例只有一个 failure。跳过或运行错误均不接受。
            len(item) > 1 or (len(item) and item[0].tag != "failure")
            for item in items
        )
    ):
        raise EvidenceError("INCOMPLETE")
    # 从每条用例的 failure 标签找出失败项，再和 XML 汇总数字、进程退出码交叉核对。
    failed = frozenset(c.attrib["name"] for c in items if c.find("failure") is not None)
    counts = {"tests": len(cases), "failures": len(failed), "errors": 0, "skipped": 0}
    # int(bool(failed)) 在集合为空时是 0，有失败时是 1。即使失败两项，预期退出码仍是 1。
    if exit_code != int(bool(failed)) or any(
        suite.get(k) != str(v) for k, v in counts.items()
    ):
        raise EvidenceError("INCOMPLETE")
    # 这个固定样例中，pytest 也会把函数抛出的异常写成 failure。
    # 仅放行当前 pytest 格式下以 AssertionError 结尾的断言，未知格式保守阻断。
    for failure in suite.iter("failure"):
        # 只看最后一行的完整位置和异常类型，避免把 ValueError("AssertionError") 误判为断言。
        last_line = (failure.text or "").rstrip().rpartition("\n")[2]
        if not re.fullmatch(r"contract\.py:\d+: AssertionError", last_line):
            raise EvidenceError("NON_ASSERTION_FAILURE")
    return VerifiedReport(
        work.context,
        root.name,
        path,
        source_hash,
        test_hash,
        # 记录刚才解析的那份 XML 的摘要，避免重新打开文件读到另一份内容。
        sha256(raw).digest(),
        started_ns,
        time_ns(),
        exit_code,
        cases,
        failed,
    )


# 兼容 sample_run 的 (root, failed) 接口。不同线程/异步上下文各自持有当前批次。
active_report: ContextVar[tuple[RunWorkspace, VerifiedReport] | None] = ContextVar(
    "active_report", default=None
)


@dataclass(frozen=True)
class VerifiedSnapshot:
    """保留同一次核验的源码、报告和记录，供工具或诊断入口使用。"""

    record: VerifiedReport
    source: str
    report: str


@span("report.verify")
def verified_snapshot(root: Path) -> VerifiedSnapshot:
    """第二关，交付前检查首次校验之后文件有无变化。"""
    # sample_run 进入 yield 前绑定 (工作区, 记录)，退出时恢复之前的绑定。没有记录就拒绝。
    binding = active_report.get()
    if binding is None:
        raise EvidenceError("WRONG_RUN")
    # 先核对归属。同样的内容可以出现在两个任务里，仅比较文件摘要区分不了它们。
    work, record = binding
    if (
        record.context != work.context
        or root != work.latest_attempt
        or root.parent != work.root
        or root.name != record.attempt_id
        or root / "report.xml" != record.path
    ):
        raise EvidenceError("WRONG_RUN")
    # 再核对内容。这里即使只请求源码，也要确保它和报告仍是一组有效证据。
    source = check_inputs(root, record.source_hash, record.test_hash)
    raw = _read(record.path, "REPORT_MISSING")
    # 覆盖实验会走进这里。raw 是现在读到的 B 报告，record.report_hash 仍是 A 当时的摘要。
    if sha256(raw).digest() != record.report_hash:
        raise EvidenceError("REPORT_CHANGED")
    # 直接把已校验的字节解码成文字。如果重新按路径打开，可能读到校验后才被换入的文件。
    return VerifiedSnapshot(record, source.decode("utf-8"), raw.decode("utf-8"))


def read_verified(root: Path, filename: str) -> str:
    snapshot = verified_snapshot(root)
    if filename == "pricing.py":
        return snapshot.source
    if filename == "report.xml":
        return snapshot.report
    raise EvidenceError("PATH_DENIED")
