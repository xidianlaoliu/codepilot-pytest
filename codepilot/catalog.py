"""受限的整数门槛规则。只从固定应用数据构造源码，模型和网页均不能提交 Python。"""

from __future__ import annotations

import ast
import difflib
import hashlib
import json
import operator
import tomllib
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

DATA = Path(__file__).with_name("data")
OPS = {">": operator.gt, ">=": operator.ge, "<": operator.lt, "<=": operator.le}
Amount = Annotated[int, Field(strict=True, ge=0, le=100_000_000)]
Delta = Annotated[int, Field(strict=True, ge=-100_000, le=100_000)]
Condition = tuple[Literal[">", ">=", "<", "<="], Amount, Delta]
Pair = tuple[Amount, Amount]
Domain = Literal["coupon", "shipping", "points"]


def digest(value: object) -> str:
    raw = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return hashlib.sha256(raw.encode()).hexdigest()


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Rule(Strict):
    id: str = Field(pattern=r"^[A-Z]+-\d+$")
    domain: Domain
    title: str
    version: str
    description: str
    from_date: date
    until: date
    condition: Condition

    @model_validator(mode="after")
    def valid_window(self) -> Rule:
        if self.until <= self.from_date:
            raise ValueError("规则有效期为空")
        return self

    @property
    def ref(self) -> str:
        return f"{self.id}@{self.version}"

    def expected(self, x: int) -> int:
        op, threshold, delta = self.condition
        return x + delta if OPS[op](x, threshold) else x


class Case(Strict):
    id: str = Field(pattern=r"^[a-z][a-z0-9-]{0,48}$")
    title: str
    rule_id: str
    domain: Domain
    as_of: date
    condition: Condition
    checks: tuple[Pair, ...] = Field(min_length=1, max_length=50)
    probes: tuple[Pair, ...] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def disjoint(self) -> Case:
        values = [x for x, _ in self.checks + self.probes]
        if len(set(values)) != len(values):
            raise ValueError("可见测试和独立样例的输入必须互斥")
        return self

    @property
    def source(self) -> str:
        return render_source(self.condition)

    @property
    def unit(self) -> str:
        return "积分" if self.domain == "points" else "分"

    def public(self) -> dict:
        return self.model_dump(mode="json", exclude={"probes", "condition"}) | {"unit": self.unit}


def render_source(condition: Condition) -> str:
    op, threshold, delta = condition
    # 只准固定比较符及整数。输出完全由模板生成，无法执行模型给出的自由文本。
    if op not in OPS or type(threshold) is not int or type(delta) is not int:
        raise ValueError("不支持的规则参数")
    sign = "+" if delta >= 0 else "-"
    return (
        "def payable(amount: int) -> int:\n"
        f"    return amount {sign} {abs(delta):_} if amount {op} {threshold:_} else amount\n"
    )


def source_location(source: str) -> dict:
    comparisons = [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Compare)]
    if len(comparisons) != 1:
        raise ValueError("无法唯一定位计价分支")
    line = comparisons[0].lineno
    return {"file": "pricing.py", "line": line, "text": source.splitlines()[line - 1].strip()}


def patch_text(before: str, after: str) -> str:
    return "".join(
        difflib.unified_diff(
            before.splitlines(True),
            after.splitlines(True),
            fromfile="a/pricing.py",
            tofile="b/pricing.py",
        )
    )


def witness(a: Condition, b: Condition) -> dict[str, int] | None:
    """找出最小的非负整数反例，actual 来自实现，expected 来自条款。"""
    # 对整数门槛的分段常数增量，只需检查分界两侧即可覆盖全部不同区间。
    points = {0, 100_000_000}
    for _, threshold, _ in (a, b):
        points.update(
            x for x in (threshold - 1, threshold, threshold + 1) if 0 <= x <= 100_000_000
        )

    def increment(c: Condition, x: int) -> int:
        return c[2] if OPS[c[0]](x, c[1]) else 0

    for x in sorted(points):
        actual, expected = x + increment(a, x), x + increment(b, x)
        if actual != expected:
            return {"amount": x, "actual": actual, "expected": expected}
    return None


def equivalent(a: Condition, b: Condition) -> bool:
    return witness(a, b) is None


@dataclass(frozen=True)
class Catalog:
    cases: tuple[Case, ...]
    rules: tuple[Rule, ...]

    @classmethod
    def load(cls, root: Path = DATA) -> Catalog:
        cases = tuple(
            Case.model_validate(x)
            for x in tomllib.loads((root / "cases.toml").read_text("utf-8"))["case"]
        )
        rules = tuple(
            Rule.model_validate(x)
            for x in tomllib.loads((root / "rules.toml").read_text("utf-8"))["rule"]
        )
        if len({c.id for c in cases}) != len(cases) or len({r.ref for r in rules}) != len(rules):
            raise ValueError("重复业务案例或规则版本")
        return cls(cases, rules)

    def get(self, ident: str) -> Case:
        for case in self.cases:
            if case.id == ident:
                return case
        raise KeyError("未收录的场景")

    def resolve(self, case: Case) -> tuple[Rule, ...]:
        return tuple(
            r
            for r in self.rules
            if r.id == case.rule_id
            and r.domain == case.domain
            and r.from_date <= case.as_of < r.until
        )

    def fingerprint(self, case: Case) -> str:
        # 绑定业务日、所有可见测试、留出检查和当前全部有效规则。审批后重读。
        return digest(
            {
                "case": case.model_dump(mode="json"),
                "source": case.source,
                "rules": [r.model_dump(mode="json") for r in self.resolve(case)],
            }
        )
