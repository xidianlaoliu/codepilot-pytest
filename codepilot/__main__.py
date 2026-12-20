"""python -m codepilot --help · 默认离线，只有 analyze --openai 才读取 OpenAI 密钥。"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from .agent import Transport
from .catalog import Catalog
from .export import markdown
from .service import ReviewService
from .store import Conflict, public


def main() -> None:
    p = argparse.ArgumentParser(
        prog="codepilot", description="面向 Python 门槛规则的本地诊断、审批与复验"
    )
    p.add_argument(
        "--home", type=Path, default=Path(".codepilot"), help="工作目录和 SQLite 数据位置"
    )
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="隔离副本运行六个评审场景，不保存任务")
    sub.add_parser("cases", help="列出案例")
    s = sub.add_parser("serve", help="本机工作台，无云端模型请求")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--mlx", type=Path, help="可选的本地 MLX 权重目录，浏览器启用模型复核")
    s.add_argument("--encoder", type=Path, help="本地 BGE ONNX 目录，启用融合检索")
    s = sub.add_parser("analyze", help="保存评审，等待人工决策")
    s.add_argument("case")
    model = s.add_mutually_exclusive_group()
    model.add_argument(
        "--openai", action="store_true", help="明确同意向 OpenAI 发送内置示例并产生 API 用量"
    )
    model.add_argument("--mlx", type=Path, help="可选的本地 MLX 模型目录")
    sub.add_parser("list")
    s = sub.add_parser("locate", help="从指定源码树查找可能相关的 Python 文件与符号，不导入代码")
    s.add_argument("root", type=Path)
    s.add_argument("query")
    s.add_argument("--top", type=int, default=5)
    s.add_argument(
        "--mode",
        choices=["plain", "symbols", "title", "fusion"],
        default="plain",
        help="正文、分列、首行分列或融合",
    )

    s = sub.add_parser("explain", help="本地校验并分类显式采集的 pytest 故障证据")
    s.add_argument("report", type=Path)
    s.add_argument("--proof", required=True)
    s = sub.add_parser("file", help="解析本地整数门槛函数，审批后只导出补丁")
    s.add_argument("path", type=Path)
    s.add_argument("--case", required=True)
    s.add_argument("--function", default="payable")
    s.add_argument("--approve")
    s.add_argument("--out", type=Path)
    s.add_argument("--manifest", type=Path, help="使用自定义规则清单")
    s = sub.add_parser("ci", help="逐个检查清单目标，退出码 0 通过、1 需评审、2 未完成")
    s.add_argument("manifest", type=Path)
    s.add_argument("--junit", type=Path)
    for command in ("approve", "decline", "show", "recover", "export"):
        s = sub.add_parser(command)
        s.add_argument("id")
        if command in ("approve", "decline", "recover"):
            s.add_argument("--revision", type=int, required=True)
        if command in ("approve", "decline"):
            s.add_argument("--proposal", required=True)
    args = p.parse_args()
    url = os.getenv("CODEPILOT_DATABASE_URL") or None
    if args.command == "locate":
        from .locate import locate

        try:
            result = locate(args.root, args.query, args.top, mode=args.mode)
        except (ValueError, OSError, SyntaxError, UnicodeError) as exc:
            p.error(str(exc))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if args.command == "explain":
        from .pytest_probe import explain

        try:
            summary = explain(args.report, args.proof, Path.cwd())
        except (KeyError, TypeError, OSError, ValueError) as exc:
            p.error(str(exc))
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        raise SystemExit({"PASSED": 0, "ISSUES": 1, "INCOMPLETE": 2}[summary["status"]])
    if args.command == "ci":
        from .gate import check

        try:
            summary = check(args.manifest, Path.cwd(), args.junit)
        except (OSError, ValueError) as exc:
            p.error(str(exc))
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        raise SystemExit(summary["exit"])
    if args.command == "file":
        from .file_review import inspect_file

        try:
            report = inspect_file(
                args.path,
                args.case,
                args.function,
                approval=args.approve,
                output=args.out,
                manifest=args.manifest,
            )
        except (Conflict, KeyError, ValueError, OSError, SyntaxError) as exc:
            raise SystemExit(str(exc)) from None
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    if args.command == "serve":
        import uvicorn

        from .api import create_app

        app = create_app(args.home, database=url, encoder=args.encoder, mlx=args.mlx)
        uvicorn.run(app, host="127.0.0.1", port=args.port, proxy_headers=False, access_log=False)
        return
    if args.command == "cases":
        for example in Catalog.load().cases:
            print(f"{example.id:18} {example.title}")
        return
    if args.command == "demo":
        with TemporaryDirectory() as tmp:
            service = ReviewService(Path(tmp))
            try:
                for case, kind, expected in [
                    ("coupon", "rule", "VERIFIED"),
                    ("coupon", "challenge", "REGRESSION"),
                    ("sparse", "challenge", "PROBE_FAILED"),
                    ("stale-test", None, "REVIEW_TEST"),
                    ("conflict", None, "BLOCKED"),
                    ("green-drift", None, "REVIEW_COVERAGE"),
                ]:
                    item = service.start("cli", case)
                    if kind:
                        option = next(x for x in item["data"]["options"] if x["kind"] == kind)
                        item = service.decide(
                            "cli", item["id"], item["revision"], option["id"], True
                        )
                    result = item["data"].get("grade", {}).get("reason", item["state"])
                    print(case, kind or "—", result)
                    if result != expected:
                        raise SystemExit("复演与预期不一致")
            finally:
                service.close()
        return
    transport: Transport | None = None
    mode = "rules"
    if getattr(args, "openai", False):
        from deepseek_demo import load_key

        from .agent import OpenAIResponses

        transport = OpenAIResponses(load_key("openai"))
        mode = "openai"
    if getattr(args, "mlx", None):
        from .local_model import LocalModel

        transport = LocalModel(args.mlx)
        mode = "mlx"
    service = ReviewService(args.home, database=url, transport=transport, mode=mode)
    try:
        if args.command == "analyze":
            record = service.start("cli", args.case)
        elif args.command == "list":
            print(json.dumps(service.store.list("cli"), ensure_ascii=False, indent=2))
            return
        elif args.command in ("approve", "decline"):
            record = service.decide(
                "cli", args.id, args.revision, args.proposal, args.command == "approve"
            )
        elif args.command == "recover":
            record = service.store.recover("cli", args.id, args.revision)
        else:
            record = service.read("cli", args.id)
        if args.command == "export":
            print(markdown(record))
        else:
            print(json.dumps(public(record), ensure_ascii=False, indent=2))
        if record["state"] in (
            "FAILED",
            "REJECTED",
            "STALE",
            "BLOCKED",
            "REVIEW_TEST",
            "REVIEW_COVERAGE",
            "CANCELLED",
        ):
            raise SystemExit(2)
    except (Conflict, KeyError, ValueError) as exc:
        raise SystemExit(str(exc)) from None
    finally:
        service.close()


if __name__ == "__main__":
    main()
