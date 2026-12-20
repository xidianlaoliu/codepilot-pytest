"""OpenAI / 火山方舟 Responses 工具调用实验。只向模型提供本次生成的教学文件。"""

import argparse
import json
import logging
import os
import secrets
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from dotenv import dotenv_values

from execution_budget import BudgetExceeded, ExecutionBudget, estimate_tokens
from mini_paicli import Message, ToolResult, run_turn
from run_control import checkpoint
from observability import Sink, event, jsonl_sink, run, span

OPENAI_URL = "https://api.openai.com/v1/responses"
DEFAULT_MODEL = "gpt-6-luna"
REASONING_EFFORT = "medium"
ARK_URL = "https://ark.cn-beijing.volces.com/api/v3/responses"
ARK_MODEL = "deepseek-v4-1-flash-261017"
TOOL: Message = {
    "type": "function",
    "name": "read_file",
    "description": "读取本次实验的 note.txt，返回文件原文。",
    "parameters": {
        "type": "object",
        "properties": {"path": {"type": "string", "enum": ["note.txt"]}},
        "required": ["path"],
    },
}


def _count_openai(body: Message, key: str, budget: ExecutionBudget) -> int:
    """仅发送计数接口支持的输入字段，不提交生成参数或其他厂商的数据。"""
    fields = (
        "model",
        "input",
        "instructions",
        "reasoning",
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "text",
    )
    payload = {k: body[k] for k in fields if k in body}
    req = Request(
        OPENAI_URL + "/input_tokens",
        data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    try:
        checkpoint()
        with urlopen(req, timeout=budget.timeout()) as response:
            data = json.load(response)
        checkpoint()
    except (OSError, ValueError):
        budget.remaining()
        return budget.stop("COUNT_UNAVAILABLE")
    count = data.get("input_tokens") if isinstance(data, dict) else None
    if type(count) is not int or count < 0:
        return budget.stop("COUNT_UNAVAILABLE")
    event("budget.preflight", input_tokens=count)
    return count


def request_responses(
    url: str, body: Message, key: str, *, budget: ExecutionBudget
) -> list[Message]:
    # 厂商请求还包含工具描述和上一轮输出，以完整请求再次检查余量。
    started = budget.clock()
    size = estimate_tokens(body)
    remaining = budget.output_room(0)
    # 80% 是本地试验阈值。普通短请求不增加往返，长输入或临界请求才计数。
    if url == OPENAI_URL and (size >= 8192 or size * 5 >= remaining * 4):
        size = _count_openai(body, key, budget)
    body = {
        **body,
        "max_output_tokens": min(body["max_output_tokens"], budget.output_room(size)),
    }
    req = Request(
        url,
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    # 计数、生成共用单次调用时限，预检消耗的时间也要扣除。
    timeout = min(budget.timeout(), budget.request_seconds - (budget.clock() - started))
    if timeout <= 0:
        budget.stop("REQUEST_TIMEOUT")
    try:
        checkpoint()
        with urlopen(req, timeout=timeout) as response:
            data = json.load(response)
        checkpoint()
    except (TimeoutError, URLError) as exc:
        if isinstance(exc, URLError) and not isinstance(exc.reason, TimeoutError):
            raise
        budget.remaining()
        budget.stop("REQUEST_TIMEOUT")
    usage = data.get("usage")
    budget.charge(usage, size, data.get("output", []))
    if isinstance(usage, dict):
        event(
            "model.usage",
            input_tokens=usage.get("input_tokens"),
            output_tokens=usage.get("output_tokens"),
        )
    budget.remaining()
    if data.get("status") != "completed":
        raise ValueError("模型没有完成本轮生成，请检查模型及输出长度。")
    return data["output"]


def responses_chat(
    messages: list[Message],
    key: str,
    model: str,
    provider: str,
    *,
    budget: ExecutionBudget,
) -> Message:
    """在 run_turn 的消息格式与厂商 Responses 格式之间转换。"""
    first = messages[-1]["role"] == "user"
    inputs = [messages[0]]
    body: Message = {
        "model": model,
        "input": inputs,
        "stream": False,
        "store": False,
        "max_output_tokens": 1024,
    }
    if provider == "openai":
        url = OPENAI_URL
        # 不在云端保存对话，第二轮随原始工具请求带回加密推理项。
        body["reasoning"] = {"effort": REASONING_EFFORT}
        body["include"] = ["reasoning.encrypted_content"]
        if first:
            body["parallel_tool_calls"] = False
            body["tool_choice"] = {"type": "function", "name": "read_file"}
            body["tools"] = [
                {
                    **TOOL,
                    "strict": True,
                    "parameters": {**TOOL["parameters"], "additionalProperties": False},
                }
            ]
    elif provider == "ark":
        url = ARK_URL
        body["thinking"] = {"type": "disabled"}
        if first:
            body["tools"] = [TOOL]
    else:
        raise ValueError("未知模型服务")
    if not first:
        # 不依赖云端存储。第二轮带回原始调用以及相同 call_id 的本地回执。
        receipt = messages[-1]
        inputs.extend(messages[-2]["response_output"])
        inputs.append(
            {
                "type": "function_call_output",
                "call_id": receipt["tool_call_id"],
                "output": json.dumps(asdict(receipt["result"]), ensure_ascii=False),
            }
        )

    event("request.ready")
    output = request_responses(url, body, key, budget=budget)
    event("response.received")
    calls = [item for item in output if item["type"] == "function_call"]
    if first:
        if len(calls) != 1:
            raise ValueError(
                "未收到唯一的工具调用。请确认接入点支持 Responses 函数调用。"
            )
        call = calls[0]
        if (
            call.get("name") != "read_file"
            or not call.get("call_id")
            or json.loads(call["arguments"]) != {"path": "note.txt"}
        ):
            raise ValueError("工具请求不符合本课限定范围，未执行读取。")
        event("tool.validated", call_id=call["call_id"])
        function = {"name": call["name"], "arguments": call["arguments"]}
        return {
            "role": "assistant",
            "response_output": output,
            "tool_calls": [
                {"id": call["call_id"], "type": "function", "function": function}
            ],
        }

    text = "".join(
        part["text"]
        for item in output
        if item["type"] == "message"
        for part in item["content"]
        if part["type"] == "output_text"
    )
    if calls or not text:
        raise ValueError("第二轮未收到最终文本。")
    return {"role": "assistant", "content": text}


def load_key(provider: str) -> str:
    """两家独立配置，缺少密钥时停止，绝不自动换服务或使用另一家的密钥。"""
    variable, filename = {
        "openai": ("OPENAI_API_KEY", ".env.openai"),
        "ark": ("ARK_API_KEY", ".env.local"),
    }[provider]
    key = os.getenv(variable, "").strip()
    if not key:
        config = Path(__file__).resolve().with_name(filename)
        values = dotenv_values(config, interpolate=False)
        key = (values.get(variable) or "").strip()
    if not key:
        raise SystemExit(f"请在项目的 {filename} 中填写 {variable} 并保存。")
    if not key.isascii() or not key.isprintable() or " " in key:
        raise SystemExit("密钥格式异常，请只粘贴密钥本身。")
    return key


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="CodePilot 文件读取实验", allow_abbrev=False
    )
    parser.add_argument(
        "--provider",
        choices=["openai", "ark"],
        default="openai",
        help="默认 OpenAI，ark 使用火山方舟",
    )
    parser.add_argument(
        "--scenario",
        choices=["normal", "missing"],
        default="normal",
        help="normal 创建文件（默认），missing 不创建文件",
    )
    return parser.parse_args(argv)


def evaluate(
    scenario: str, expected: str | None, result: ToolResult | None, answer: str
) -> tuple[bool, str]:
    if result is None:
        return False, "没有工具回执"
    if scenario == "normal" and expected is not None:
        target = ToolResult(True, data=expected)
        text = expected
    elif scenario == "missing" and expected is None:
        text = "文件不存在：note.txt"
        target = ToolResult(False, error_code="FILE_NOT_FOUND", message=text)
    else:
        raise ValueError("场景与实验准备数据不匹配")
    if result != target:
        return False, "工具回执与场景预期不符"
    if answer.strip() != text:
        return False, "模型回答与工具回执不一致"
    return True, "工具回执和模型回答均符合场景预期"


def main(argv: list[str] | None = None, *, sink: Sink | None = None) -> None:
    with run(sink) as run_id:
        with span("request.validate"):
            args = parse_args(argv)
            scenario = args.scenario
            event("scenario.selected", scenario=scenario)
        _experiment(scenario, run_id, args.provider)


def _experiment(scenario: str, run_id: str, provider: str) -> None:
    budget = ExecutionBudget()
    with span("config.load"):
        key = load_key(provider)
    model = (
        DEFAULT_MODEL
        if provider == "openai"
        else (os.getenv("ARK_MODEL", "").strip() or ARK_MODEL)
    )
    if model.startswith(("ark-", "sk-")):
        raise SystemExit("ARK_MODEL 应填写模型或接入点 ID，请勿填入密钥。")
    event("config.ready", model=model)
    log = logging.getLogger(f"run_id={run_id}")
    log.info("实验开始 scenario=%s model=%s", scenario, model)
    result: ToolResult | None = None

    def tracked_chat(messages: list[Message]) -> Message:
        nonlocal result
        receipt = messages[-1]
        if receipt["role"] == "tool":
            result = receipt["result"]
            if not isinstance(result, ToolResult):
                raise ValueError("回执格式错误")
            log.info(
                "工具 read_file call_id=%r success=%s error_code=%s",
                receipt["tool_call_id"],
                result.success,
                result.error_code,
            )
        log.info("请求 %s round=%d", provider, 1 if result is None else 2)
        try:
            with span("model.call", round=1 if result is None else 2, model=model):
                return responses_chat(messages, key, model, provider, budget=budget)
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            IndexError,
        ) as exc:
            if isinstance(exc, HTTPError):
                event("http.failure", http_status=exc.code)
            log.error(
                "模型调用或响应解析失败 round=%d type=%s，未完成验收",
                1 if result is None else 2,
                type(exc).__name__,
            )
            raise

    tmp = TemporaryDirectory()
    try:
        with span("scenario.prepare", scenario=scenario):
            root = Path(tmp.name)
            expected = None
            if scenario == "normal":
                expected = secrets.token_hex(8)
                (root / "note.txt").write_text(expected, encoding="utf-8")
                log.info("已创建 note.txt")
            else:
                log.info("缺失场景，未创建 note.txt")

        answer = run_turn(
            "请务必调用一次 read_file 工具读取 note.txt。回执为 JSON。"
            "success 为 true 时只返回 data 原文，否则只返回 message 原文。"
            "不要猜测，不加引号、解释或 Markdown。",
            chat=tracked_chat,
            cwd=root,
            budget=budget,
            adapter_checks_input=provider == "openai",
        )
        # 仅展示能独立核对的教学样本，避免打印任意模型输出。
        known = expected if expected is not None else "文件不存在：note.txt"
        if answer.strip() == known:
            log.info("模型回答=%s", known)
        else:
            log.warning("模型回答与预期文本不同，长度=%d", len(answer))
        with span("evaluation.run"):
            passed, reason = evaluate(scenario, expected, result, answer)
            event("evaluation.result", passed=passed)
            if not passed:
                log.error("验收 FAIL | %s", reason)
                raise SystemExit(1)
    finally:
        with span("resource.cleanup"):
            tmp.cleanup()
    log.info("验收 PASS | %s", reason)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        main(sink=jsonl_sink(Path(__file__).resolve().parent / ".traces"))
    except BudgetExceeded as exc:
        raise SystemExit(f"{exc}，已有 {len(exc.partial)} 条成功回执。")
    except HTTPError as exc:
        tips = {
            400: "请求参数有误",
            401: "检查所选服务的 API Key",
            403: "检查模型开通及密钥授权",
            404: "检查所选模型及接口权限",
            402: "账户余额不足",
            429: "检查请求频率、组织额度和可用余额",
        }
        raise SystemExit(
            f"模型服务 HTTP {exc.code}，{tips.get(exc.code, '请检查服务状态')}。"
        )
    except (URLError, TimeoutError) as exc:
        raise SystemExit(f"模型网络请求失败（{type(exc).__name__}），未完成验收。")
    except (
        OSError,
        EOFError,
        KeyError,
        IndexError,
        ValueError,
        TypeError,
        AttributeError,
    ) as exc:
        raise SystemExit(
            f"实验未完成（{type(exc).__name__}），请检查本地文件和模型响应格式。"
        )
