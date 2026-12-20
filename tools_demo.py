"""工单 004。真实执行固定 pytest 样例，离线回放单次工具请求。"""

import argparse
import json
from contextlib import contextmanager
from collections.abc import Callable, Iterator
from pathlib import Path

from diagnosis import run_decision
from examples.coupon.replay import HERE, VERSIONS, sample_run
from mini_paicli import Message, run_turn
from report_validation import EvidenceError, VerifiedSnapshot, read_verified
from observability import jsonl_sink, span
from workspace import local_workspace
from tool_registry import Tool, ToolRegistry, ToolResult


def coupon_tools(root: Path) -> ToolRegistry:
    def read(filename: str) -> ToolResult:
        try:
            return ToolResult(True, data=read_verified(root, filename))
        except EvidenceError as exc:
            return ToolResult(
                False, error_code=exc.code, message="无法确认本次测试证据，请重新测试"
            )

    return _coupon_registry(read, snapshot=False)


def snapshot_tools(snapshot: VerifiedSnapshot) -> ToolRegistry:
    """诊断只读已交付的内容，不能重新打开可能已变化的测试目录。"""

    def read(filename: str) -> ToolResult:
        if filename == "report.xml":
            return ToolResult(True, data=snapshot.report)
        if filename == "pricing.py":
            return ToolResult(True, data=snapshot.source)
        return ToolResult(False, error_code="PATH_DENIED", message="不在快照中")

    return _coupon_registry(read, snapshot=True)


def _coupon_registry(
    read: Callable[[str], ToolResult], *, snapshot: bool
) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(
        Tool(
            "read_report",
            "读取本次运行的 pytest 报告",
            {},
            lambda: read("report.xml"),
            read_policy="snapshot" if snapshot else "live",
        )
    )
    registry.register(
        Tool(
            "read_source",
            "读取本次运行的计价源码",
            {"path": ("pricing.py",)},
            lambda path: read(path),
            read_policy="snapshot" if snapshot else "live",
        )
    )
    return registry


def replay_call(
    root: Path, registry: ToolRegistry, name: str, args: Message, call_id: str
) -> ToolResult:
    receipts: list[ToolResult] = []

    def chat(messages: list[Message]) -> Message:
        if len(messages) == 1:
            return {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(args)},
                    }
                ],
            }
        receipt = messages[-1]
        if receipt["tool_call_id"] != call_id:
            raise ValueError("工具回执编号不匹配")
        receipts.append(receipt["result"])
        return {"role": "assistant", "content": "已收到回执"}

    run_turn("定位本次满减失败", chat=chat, cwd=root, registry=registry)
    return receipts[0]


def decision_demo() -> None:
    """离线验收。原版、错误补丁、正确补丁均来自固定样例，最后再制造报告覆盖。"""
    source = (HERE / "pricing.py").read_text(encoding="utf-8")
    with local_workspace(
        jsonl_sink(Path(__file__).resolve().parent / ".traces")
    ) as work:
        print(
            f"真实 pytest · 诊断用回调计数 · 无模型请求 · run_id={work.context.run_id}"
        )
        calls: list[VerifiedSnapshot] = []
        for label, condition, expected in VERSIONS:
            calls.clear()
            code = source.replace("cents > 10_000", "cents " + condition)
            result = run_decision(sample_run(code, workspace=work), calls.append)
            print(label, result.action, result.reason, "诊断次数", len(calls))
            if (
                result.action != ("DIAGNOSE" if expected else "PASSED")
                or len(calls) != int(bool(expected))
                or (calls and calls[0].record.failed != expected)
            ):
                raise SystemExit("诊断决策与预期不符")

        @contextmanager
        def overwritten() -> Iterator[tuple[Path, set[str]]]:
            # 只在此次临时目录里替换报告，验证全绿结果也要经过交付前检查。
            with sample_run(
                source.replace("> 10_000", ">= 10_000"), workspace=work
            ) as (root, failed):
                (root / "report.xml").write_bytes(b"<replacement/>")
                yield root, failed

        calls.clear()
        result = run_decision(overwritten(), calls.append)
        print("报告被覆盖", result.action, result.reason, "诊断次数", len(calls))
        if result.action != "BLOCKED" or result.reason != "REPORT_CHANGED" or calls:
            raise SystemExit("未能阻断失效报告")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--decisions", action="store_true", help="复演 005-C 诊断决策")
    if parser.parse_args().decisions:
        decision_demo()
        return

    with local_workspace(
        jsonl_sink(Path(__file__).resolve().parent / ".traces")
    ) as workspace:
        run_id = workspace.context.run_id
        print(f"离线回放 · 真实 pytest · 无模型请求 · run_id={run_id}")
        with sample_run(
            (HERE / "pricing.py").read_text(encoding="utf-8"), workspace=workspace
        ) as (
            root,
            failed,
        ):
            print(f"本地会话 {workspace.context.session_id} · 测试批次 {root.name}")
            if failed != {"test_exact"}:
                raise SystemExit("未复现满 100 元的预期缺陷")
            registry = coupon_tools(root)
            print("可用工具", [tool["name"] for tool in registry.schemas()])
            requests = [
                ("read_report", {}, None),
                ("read_source", {"path": "pricing.py"}, None),
                ("read_source", {"path": "contract.py"}, "PATH_DENIED"),
                ("read_report", {"path": "old.xml"}, "INVALID_ARGUMENTS"),
                ("write_file", {}, "UNKNOWN_TOOL"),
            ]
            for i, (name, args, expected) in enumerate(requests, 1):
                ident = f"call_{i}"
                result = replay_call(root, registry, name, args, ident)
                print(
                    ident,
                    name,
                    args,
                    "→",
                    "OK" if result.success else result.error_code,
                )
                with span("evaluation.run"):
                    if (
                        result.success != (expected is None)
                        or result.error_code != expected
                    ):
                        raise SystemExit(f"{ident} 回执不符")
                    if result.success and not result.data:
                        raise SystemExit(f"{ident} 缺少内容")
            print("验收通过 · 2 次读取成功，3 次请求被拒绝")


if __name__ == "__main__":
    main()
