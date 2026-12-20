"""对照业务条款、真实测试和受测实现。纯函数只产生建议，无写入权限。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .catalog import (
    Case,
    Condition,
    Rule,
    digest,
    equivalent,
    patch_text,
    render_source,
    source_location,
    witness,
)
from .runner import Evidence

Verdict = Literal["FIX_CODE", "REVIEW_TEST", "REVIEW_COVERAGE", "PASSED", "BLOCKED"]


@dataclass(frozen=True)
class Finding:
    verdict: Verdict
    reason: str
    explanation: str


def decide(case: Case, rules: tuple[Rule, ...], baseline: Evidence) -> Finding:
    """先核实规则是否唯一适用。结果冲突时不允许自动改测试。"""
    if not rules:
        return Finding(
            "BLOCKED",
            "NO_ACTIVE_RULE",
            f"{case.rule_id} 在 {case.as_of} 没有生效版本。请确认活动日期或补充规则。",
        )
    if len(rules) > 1:
        return Finding(
            "BLOCKED",
            "RULE_CONFLICT",
            "同一业务日期命中多份条款。请先确认活动渠道和唯一的生效版本。",
        )
    rule = rules[0]
    bad_tests = [r for r in baseline.rows if r["expected"] != rule.expected(r["amount"])]
    code_ok = equivalent(case.condition, rule.condition)
    if bad_tests:
        sample = bad_tests[0]
        detail = f"输入 {sample['amount']} 时，用例期望 {sample['expected']}，规则要求 {rule.expected(sample['amount'])}。"
        if not code_ok:
            return Finding(
                "BLOCKED", "BOTH_DISAGREE", detail + "实现也偏离规则，请产品与开发共同复核。"
            )
        return Finding(
            "REVIEW_TEST", "STALE_TEST", detail + "当前实现符合有效条款，保留原测试并转人工复核。"
        )
    if not baseline.failed:
        if not code_ok:
            return Finding(
                "REVIEW_COVERAGE",
                "UNCOVERED_BOUNDARY",
                "现有用例通过，但实现和条款在部分输入上不同。请先补充能重现差异的边界用例。",
            )
        return Finding(
            "PASSED", "CONSISTENT", "本组用例全部通过，受支持的整数范围内实现与规则一致。"
        )
    if code_ok:
        return Finding(
            "BLOCKED", "INCONSISTENT_EVIDENCE", "用例、执行结果和实现不一致，请重新获取测试证据。"
        )
    row = next(r for r in baseline.rows if not r["passed"])
    return Finding(
        "FIX_CODE",
        "IMPLEMENTATION_MISMATCH",
        f"输入 {row['amount']} 时实际返回 {row['actual']}，规则 {rule.ref} 与测试均要求 {row['expected']}。",
    )


def alternative(case: Case, rule: Rule) -> Condition | None:
    """构造受限的反例供复验教学。仅偏移一道门槛，不接收任何源码。"""
    op, n, d = rule.condition
    if op == ">=" and n > 0:
        return (">=", n - 1, d)
    if op == "<" and n > 0:
        return ("<", n - 1, d)
    return None


def proposals(
    review_id: str, case: Case, rule: Rule, base_fingerprint: str, baseline: dict
) -> list[dict]:
    """将审批绑定到本次审查、输入版本、测试凭证和确切的统一差异。"""
    options: list[tuple[str, str, Condition]] = [("rule", "按有效条款修正", rule.condition)]
    alt = alternative(case, rule)
    if alt and not equivalent(alt, case.condition):
        options.append(("challenge", "对照实验 · 再降低一个单位", alt))
    out = []
    for kind, label, condition in options:
        diff = patch_text(case.source, render_source(condition))
        key = digest([review_id, base_fingerprint, digest(baseline), kind, diff])
        out.append(
            {"id": key, "kind": kind, "label": label, "diff": diff, "condition": list(condition)}
        )
    return out


def summarize(case: Case, rules: tuple[Rule, ...], baseline: Evidence) -> dict:
    finding = decide(case, rules, baseline)
    return {
        "verdict": finding.verdict,
        "reason": finding.reason,
        "explanation": finding.explanation,
        "location": source_location(case.source),
        "rules": [r.model_dump(mode="json") | {"ref": r.ref} for r in rules],
        "source": case.source,
        "witness": witness(case.condition, rules[0].condition) if len(rules) == 1 else None,
        "baseline": baseline.summary(reveal_probes=False),
    }


def grade(baseline: dict, after: Evidence, proposed: Condition, rule: Rule) -> dict:
    """区分复现项修复、原本通过项、独立边界和完整整数分段校验。"""
    before = {r["test"]: r for r in baseline["rows"]}
    visible = {r["test"]: r for r in after.rows if r["group"] == "visible"}
    if (
        set(before) != set(visible)
        or not before
        or any(
            (r["amount"], r["expected"]) != (visible[n]["amount"], visible[n]["expected"])
            for n, r in before.items()
        )
    ):
        raise ValueError("复验用例已变化")
    failing = {n for n, r in before.items() if not r["passed"]}
    passing = set(before) - failing
    fixed = sorted(n for n in failing if visible[n]["passed"])
    regression = sorted(n for n in passing if not visible[n]["passed"])
    probes = [r for r in after.rows if r["group"] == "probe"]
    missed = [r["test"] for r in probes if not r["passed"]]
    matches = equivalent(proposed, rule.condition)
    if not failing or not probes:
        raise ValueError("缺少初始失败或独立复验用例")
    reason = (
        "UNFIXED"
        if len(fixed) != len(failing)
        else "REGRESSION"
        if regression
        else "PROBE_FAILED"
        if missed
        else "RULE_MISMATCH"
        if not matches
        else "VERIFIED"
    )
    return {
        "accepted": reason == "VERIFIED",
        "reason": reason,
        "f2p": [len(fixed), len(failing)],
        "p2p": [len(passing) - len(regression), len(passing)],
        "probes": [len(probes) - len(missed), len(probes)],
        "rule_match": matches,
        "witness": witness(proposed, rule.condition),
        "fixed": fixed,
        "regressions": regression,
        "missed": missed,
        "after": after.summary(),
    }
