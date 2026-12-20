"""真实 Python 文件的窄接口。只解析 AST，在隔离副本运行等价的整数模板。"""

from __future__ import annotations

import ast
import difflib
import re
from hashlib import sha256
from pathlib import Path

from pydantic import TypeAdapter

from execution_budget import ExecutionBudget
from workspace import local_workspace

from .catalog import Catalog, Condition, digest, render_source
from .review import grade, summarize
from .runner import execute
from .store import Conflict

OPS = {ast.Gt: ">", ast.GtE: ">=", ast.Lt: "<", ast.LtE: "<="}


def _constant(node: ast.expr) -> int:
    if not isinstance(node, ast.Constant) or type(node.value) is not int or node.value < 0:
        raise ValueError("仅支持非负整数字面量")
    return node.value


def extract(source: str, function: str) -> tuple[Condition, ast.IfExp, str]:
    """拒绝未知形态。不能用包含函数调用或任意计算的片段拼装可执行文件。"""
    tree = ast.parse(source)
    selected = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == function]
    if len(selected) != 1:
        raise ValueError("请选择唯一的模块级函数")
    fn = selected[0]
    args = fn.args
    body = fn.body[1:] if ast.get_docstring(fn) is not None else fn.body
    if (
        fn.decorator_list
        or len(args.args) != 1
        or args.posonlyargs
        or args.kwonlyargs
        or args.vararg
        or args.kwarg
        or args.defaults
        or len(body) != 1
        or not isinstance(body[0], ast.Return)
    ):
        raise ValueError("仅支持无装饰器、单参数、单条 return 的整数函数")
    expr = body[0].value
    if not isinstance(expr, ast.IfExp) or expr.lineno != expr.end_lineno:
        raise ValueError("仅支持单行条件表达式")
    compare, hit, base = expr.test, expr.body, expr.orelse
    if (
        not isinstance(compare, ast.Compare)
        or len(compare.ops) != 1
        or type(compare.ops[0]) not in OPS
        or not isinstance(hit, ast.BinOp)
        or not isinstance(hit.op, (ast.Add, ast.Sub))
    ):
        raise ValueError("仅支持比较门槛并增加或扣减固定金额")
    name = args.args[0].arg
    if not all(isinstance(n, ast.Name) and n.id == name for n in (compare.left, hit.left, base)):
        raise ValueError("两条分支和条件必须使用同一个输入")
    op = OPS[type(compare.ops[0])]
    delta = _constant(hit.right) * (-1 if isinstance(hit.op, ast.Sub) else 1)
    condition = TypeAdapter(Condition).validate_python(
        (op, _constant(compare.comparators[0]), delta)
    )
    return condition, expr, name


def _patch(source: str, expr: ast.IfExp, name: str, condition: Condition) -> str:
    # AST 的列索引按 UTF-8 字节计数，中文标识符不能直接按字符切片。
    lines = source.splitlines(keepends=True)
    index = expr.lineno - 1
    raw = lines[index].encode()
    replacement = render_source(condition).split("return ", 1)[1].strip().replace("amount", name)
    lines[index] = (
        raw[: expr.col_offset] + replacement.encode() + raw[expr.end_col_offset :]
    ).decode()
    return "".join(lines)


def inspect_file(
    path: Path,
    case_id: str,
    function: str,
    *,
    approval: str | None = None,
    output: Path | None = None,
    root: Path | None = None,
    manifest: Path | None = None,
) -> dict:
    """操作显式给定的相对 .py 文件。永不写源文件；成功时只新建 .patch。"""
    root = (root or Path.cwd()).resolve(strict=True)
    if (
        path.is_absolute()
        or path.suffix != ".py"
        or not all(
            re.fullmatch(r"[\w.-]+", part) and not part.startswith(".") for part in path.parts
        )
    ):
        raise ValueError("请使用项目目录内不含隐藏路径的相对 .py 文件名")
    target = root / path
    if (
        target.resolve(strict=True) != target
        or not target.is_file()
        or target.stat().st_size > 512_000
    ):
        raise ValueError("拒绝链接、非普通文件或过大文件")
    raw = target.read_bytes()
    source = raw.decode("utf-8")
    if not source.endswith("\n") or "\r" in source:
        raise ValueError("请使用带末尾换行的 UTF-8 LF 文件")
    before, expr, arg = extract(source, function)
    from .gate import Manifest

    def load() -> Catalog:
        if manifest is None:
            return Catalog.load()
        return Manifest.load(manifest).project(case_id, path, function, before)

    catalog = load()
    case = catalog.get(case_id).model_copy(update={"condition": before})
    rules = catalog.resolve(case)
    fingerprint = catalog.fingerprint(case)
    base_hash = sha256(raw).hexdigest()
    answer = {
        "path": path.as_posix(),
        "function": function,
        "line": expr.lineno,
        "source_sha": base_hash,
        "scope": "isolated_integer_projection",
        "case": case.id,
    }
    with local_workspace() as work:
        budget = ExecutionBudget()
        initial = execute(case, before, work, budget)
        report = summarize(case, rules, initial)
        answer.update(
            {"state": report["verdict"], "reason": report["reason"], "witness": report["witness"]}
        )
        if target.resolve() != target or target.read_bytes() != raw:
            raise Conflict("检查期间源文件已经变化")
        if (
            report["verdict"] == "PASSED"
            and len(rules) == 1
            and any(rules[0].expected(x) != y for x, y in case.probes)
        ):
            answer.update(state="REVIEW_TEST", reason="PROBE_CONFLICT")
        if report["verdict"] != "FIX_CODE":
            if approval:
                raise Conflict("已有审批失效，请重新检查文件")
            return answer
        proposed = rules[0].condition
        revised = _patch(source, expr, arg, proposed)
        if extract(revised, function)[0] != proposed:
            raise Conflict("差异回读不匹配")
        diff = "".join(
            difflib.unified_diff(
                source.splitlines(True),
                revised.splitlines(True),
                fromfile="a/" + path.as_posix(),
                tofile="b/" + path.as_posix(),
            )
        )
        binding = digest([path.as_posix(), function, base_hash, fingerprint, diff])
        answer.update(state="AWAITING_APPROVAL", diff=diff, proposal_id=binding)
        if not approval:
            return answer
        if approval != binding:
            raise Conflict("审批不匹配，源码或生效规则可能已变化")
        if not output or output.suffix != ".patch":
            raise ValueError("批准后需指定新的 .patch 文件")
        verification = execute(case, proposed, work, budget, extended=True)
        result = grade(report["baseline"], verification, proposed, rules[0])
        if not result["accepted"]:
            raise Conflict("独立复验失败，未导出补丁")
        refreshed = load()
        updated = refreshed.get(case_id).model_copy(update={"condition": before})
        if (
            target.resolve() != target
            or target.read_bytes() != raw
            or refreshed.fingerprint(updated) != fingerprint
        ):
            raise Conflict("复验期间输入已变化，须重新检查")
        # x 模式拒绝覆盖同名文件。输出的 patch 也需要调用者在目标仓库独立评审。
        dest = output if output.is_absolute() else root / output
        with dest.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(diff)
        answer.update(state="EXPORTED", verification=result["reason"], patch=output.name)
    return answer
