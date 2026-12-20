"""版本化 CI 清单。读取业务规则和检查输入，任何不支持的目标都禁止静默跳过。"""

from __future__ import annotations

import subprocess
import tomllib
from pathlib import Path
from typing import Literal
from xml.etree import ElementTree as ET

from pydantic import Field, model_validator

from .catalog import Case, Catalog, Condition, Rule, Strict


class Target(Case):
    path: str = Field(min_length=1, max_length=280)
    function: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    # 用户不填写源码参数，由指定文件提取，默认值不会作为待检输入使用。
    condition: Condition = (">", 0, 0)


class Manifest(Strict):
    version: Literal[1]
    rule: tuple[Rule, ...] = Field(max_length=200)
    target: tuple[Target, ...] = Field(min_length=1, max_length=30)

    @model_validator(mode="after")
    def distinct(self) -> Manifest:
        if len({t.id for t in self.target}) != len(self.target) or len(
            {r.ref for r in self.rule}
        ) != len(self.rule):
            raise ValueError("用例编号或规则版本重复")
        if any("condition" in t.model_fields_set for t in self.target):
            raise ValueError("target 不得声明源码条件")
        return self

    @classmethod
    def load(cls, path: Path) -> Manifest:
        if (
            path.suffix != ".toml"
            or not path.is_file()
            or path.is_symlink()
            or path.stat().st_size > 300_000
        ):
            raise ValueError("需要小于 300 KB 的 TOML 清单文件")
        return cls.model_validate(tomllib.loads(path.read_text(encoding="utf-8")))

    def project(self, ident: str, path: Path, function: str, condition: Condition) -> Catalog:
        t = next((v for v in self.target if v.id == ident), None)
        if t is None or t.path != path.as_posix() or t.function != function:
            raise ValueError("清单目标与文件或函数不匹配")
        case = Case.model_validate(
            t.model_dump(exclude={"path", "function"}) | {"condition": condition}
        )
        return Catalog((case,), self.rule)


def check(manifest: Path, root: Path, out: Path | None) -> dict:
    from .file_review import inspect_file

    spec = Manifest.load(manifest)
    results = []
    suite = ET.Element("testsuite", name="codepilot", tests=str(len(spec.target)))
    for t in spec.target:
        node = ET.SubElement(suite, "testcase", classname="codepilot.integer", name=t.id)
        try:
            result = inspect_file(Path(t.path), t.id, t.function, root=root, manifest=manifest)
            detail = {
                "target": t.id,
                "status": result["state"],
                "reason": result["reason"],
                "line": result["line"],
                "witness": result["witness"],
            }
            if result["state"] != "PASSED":
                f = ET.SubElement(node, "failure", type=result["state"], message=result["reason"])
                f.text = f"{t.path}:{result['line']} {t.function} · {result['witness']}"
        except (
            ValueError,
            SyntaxError,
            OSError,
            KeyError,
            RuntimeError,
            subprocess.SubprocessError,
        ) as exc:
            ET.SubElement(node, "error", type=type(exc).__name__, message="任务无法完整执行")
            detail = {"target": t.id, "status": "ERROR", "reason": type(exc).__name__}
        results.append(detail)
    errors = len(suite.findall(".//error"))
    failures = len(suite.findall(".//failure"))
    suite.set("failures", str(failures))
    suite.set("errors", str(errors))
    if out:
        if out.suffix != ".xml":
            raise ValueError("报告路径必须以 .xml 结尾")
        ET.indent(suite)
        with out.open("xb") as stream:
            ET.ElementTree(suite).write(stream, encoding="utf-8", xml_declaration=True)
    return {
        "targets": results,
        "errors": errors,
        "failures": failures,
        "exit": 2 if errors else 1 if failures else 0,
    }
