"""006-A · 真实执行 pytest，脚本根据回执选择下一步，不请求模型。"""

import json
from pathlib import Path
from xml.etree import ElementTree as ET

from execution_budget import ExecutionBudget, BudgetExceeded
from diagnosis import run_decision
from examples.coupon.replay import HERE, VERSIONS, sample_run
from mini_paicli import Message, run_turn
from observability import jsonl_sink
from report_validation import VerifiedSnapshot
from tools_demo import snapshot_tools
from workspace import local_workspace


def scripted_chat(messages: list[Message]) -> Message:
    """只模拟模型协议。最后一句来自工具结果，不能作为模型定位能力的证据。"""

    def ask(name: str, args: Message) -> Message:
        return {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": f"call_{name}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
            ],
        }

    last = messages[-1]
    if last["role"] == "user":
        return ask("read_report", {})
    if not last["result"].success:
        raise RuntimeError("教学工具读取失败")
    # 只有确实读到了失败报告，才请求受测源码。
    report = messages[2]["content"]
    failed = [
        c.attrib["name"]
        for c in ET.fromstring(report).iter("testcase")
        if c.find("failure") is not None
    ]
    if not failed:
        return {"role": "assistant", "content": "本组没有失败项"}
    if last["tool_call_id"] == "call_read_report":
        return ask("read_source", {"path": "pricing.py"})
    if last["tool_call_id"] != "call_read_source":
        raise ValueError("回执编号不符合本样例")
    line = next(
        s.strip()
        for s in last["content"].splitlines()
        if s.strip().startswith("return ")
    )
    return {
        "role": "assistant",
        "content": f"失败项 {', '.join(failed)}，受测表达式 {line}",
    }


def main() -> None:
    source = (HERE / "pricing.py").read_text(encoding="utf-8")
    with local_workspace(
        jsonl_sink(Path(__file__).resolve().parent / ".traces")
    ) as work:
        print(f"006-A · 真实 pytest，脚本模拟模型 · run_id={work.context.run_id}")
        for label, condition, expected in VERSIONS:
            code = source.replace("cents > 10_000", "cents " + condition)
            # 每个候选版本是一个独立实验，pytest 和它的诊断共用截止时刻。
            budget = ExecutionBudget(max_rounds=3)
            answers: list[str] = []

            def diagnose(snapshot: VerifiedSnapshot) -> None:
                answers.append(
                    run_turn(
                        "核对失败项和受测代码",
                        chat=scripted_chat,
                        registry=snapshot_tools(snapshot),
                        budget=budget,
                    )
                )

            decision = run_decision(
                sample_run(code, workspace=work, budget=budget), diagnose
            )
            print(label, decision.action, *answers)
            if expected:
                if (
                    decision.action != "DIAGNOSE"
                    or len(answers) != 1
                    or not all(name in answers[0] for name in expected)
                    or condition not in answers[0]
                ):
                    raise SystemExit("多轮回放未返回本批次的失败项与代码")
            elif decision.action != "PASSED" or answers:
                raise SystemExit("通过的版本不应进入诊断")


if __name__ == "__main__":
    try:
        main()
    except BudgetExceeded as exc:
        raise SystemExit(f"{exc}，已保留 {len(exc.partial)} 条工具回执，未通过验收。")
