"""006-D · 两个任务真实跑 pytest，在 A 的第二轮模拟模型等待时停止 A。"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from typing import Any

from diagnosis import run_decision
from examples.coupon.replay import HERE, sample_run
from execution_budget import ExecutionBudget
from mini_paicli import Message, run_turn
from observability import jsonl_sink
from react_demo import scripted_chat
from report_validation import VerifiedSnapshot
from run_control import RunCancelled, RunHandle, RunManager
from tools_demo import snapshot_tools


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--interactive", action="store_true", help="按回车停止 A，建议在 20 秒内操作"
    )
    interactive = parser.parse_args().interactive
    source = (HERE / "pricing.py").read_text(encoding="utf-8")
    rows: list[dict[str, Any]] = []
    persist = jsonl_sink(Path(__file__).resolve().parent / ".traces")

    def sink(row: dict[str, Any]) -> None:
        persist(row)
        rows.append(row)

    # 两个任务都读完报告再触发取消，确保例子不依赖机器速度和线程调度顺序。
    ready = Barrier(3, timeout=40)
    release = Event()
    with TemporaryDirectory() as base, ThreadPoolExecutor(max_workers=2) as pool:
        manager = RunManager(Path(base), sink)
        a = manager.register("local", "coupon")
        b = manager.register("local", "coupon")

        def worker(handle: RunHandle) -> None:
            with manager.execute(handle) as work:
                budget = ExecutionBudget(max_rounds=3)

                def chat(messages: list[Message]) -> Message:
                    if len(messages) == 3:
                        ready.wait()
                        if not release.wait(timeout=25):
                            raise TimeoutError("演示等待超时")
                    return scripted_chat(messages)

                def diagnose(snapshot: VerifiedSnapshot) -> None:
                    run_turn(
                        "查看失败用例",
                        chat=chat,
                        registry=snapshot_tools(snapshot),
                        budget=budget,
                    )

                run_decision(
                    sample_run(source, workspace=work, budget=budget), diagnose
                )

        first, second = pool.submit(worker, a), pool.submit(worker, b)
        try:
            ready.wait()
            if interactive:
                input("两项任务均已读取报告。请在 20 秒内按回车，只停止 A：")
            print("第一次停止 A", manager.cancel("local", a.context.run_id))
            print("再次停止 A", manager.cancel("local", a.context.run_id))
        finally:
            release.set()
        try:
            first.result()
        except RunCancelled:
            pass
        second.result()
        for label, handle, expected in [("A", a, "CANCELLED"), ("B", b, "SUCCEEDED")]:
            ident = handle.context.run_id
            tools = [
                r["name"]
                for r in rows
                if r["trace_id"] == ident
                and r["kind"] == "start"
                and r["name"].startswith("tool.")
            ]
            print(label, handle.state, "→", ", ".join(tools), f"run_id={ident}")
            required = (
                ["tool.read_report"]
                if handle is a
                else ["tool.read_report", "tool.read_source"]
            )
            if (
                handle.state != expected
                or tools != required
                or (Path(base) / "local" / "coupon" / ident).exists()
            ):
                raise SystemExit("任务隔离、停止或清理未通过验收")
        if manager.active_count:
            raise SystemExit("仍有运行句柄没有回收")
        print("验收通过 · 两个目录已清理，活动句柄 0 · 没有模型请求")


if __name__ == "__main__":
    main()
