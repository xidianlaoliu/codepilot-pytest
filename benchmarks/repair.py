"""真实执行候选与对照，按受测样例和候选对统计，不将生成规则当作模型。"""

from __future__ import annotations

import argparse
import json
import sys
from importlib.metadata import version
from pathlib import Path
from time import perf_counter

from codepilot.catalog import Case, Catalog, Condition, Rule, digest
from codepilot.review import grade, summarize
from codepilot.runner import execute
from execution_budget import ExecutionBudget
from workspace import local_workspace

HERE = Path(__file__).resolve().parent


def independent_oracle(proposal: Condition, rule: Rule) -> bool:
    """评测侧把整数条件转换为闭区间，与线上抽取断点求值的实现独立。"""

    def interval(c: Condition) -> tuple[int, int, int]:
        op, n, delta = c
        if not delta:
            return (0, 0, 0)
        high = 100_000_000
        if op in ("<", "<="):
            end = n - int(op == "<")
            return (0, end, delta) if end >= 0 else (0, 0, 0)
        start = n + int(op == ">")
        return (start, high, delta) if start <= high else (0, 0, 0)

    return interval(proposal) == interval(rule.condition)


def variants(c: Case, rule: Rule) -> list[Condition]:
    op, n, d = rule.condition
    # 典型门槛偏移，增量偏移，语义等价改写。排除完全相同的代码。
    from typing import Literal

    sister: dict[str, tuple[Literal["<", "<=", ">", ">="], int]] = {
        ">=": (">", n - 1),
        ">": (">=", n + 1),
        "<": ("<=", n - 1),
        "<=": ("<", n + 1),
    }
    alt, m = sister[op]
    results = list(
        dict.fromkeys(
            [
                (op, n, d),
                (op, n - 1, d),
                (op, n + 1, d),
                (op, n, d - 1),
                (op, n, d + 1),
                (alt, m, d),
                (op, n - 2, d),
                (op, n + 2, d),
            ]
        )
    )
    return [x for x in results if x != c.condition]


def evaluate() -> dict:
    catalog = Catalog.load()
    truth = json.loads((HERE / "truth.json").read_text(encoding="utf-8"))
    if set(truth) != {case.id for case in catalog.cases}:
        raise RuntimeError("案例标签缺失或多余")
    decisions = []
    details = []
    for case in catalog.cases:
        with local_workspace() as work:
            base = execute(case, case.condition, work, ExecutionBudget())
            active = catalog.resolve(case)
            report = summarize(case, active, base)
            expected = truth[case.id]
            decisions.append(
                {
                    "case": case.id,
                    "target": expected,
                    "verdict": report["verdict"],
                    "reason": report["reason"],
                    "visible": report["baseline"]["rows"],
                    "hash": catalog.fingerprint(case),
                }
            )
            if expected != "FIX_CODE":
                continue
            if len(active) != 1 or not base.failed:
                raise RuntimeError("标注与输入不符")
            for candidate in variants(case, active[0]):
                start = perf_counter()
                result = execute(case, candidate, work, ExecutionBudget(), extended=True)
                g = grade(report["baseline"], result, candidate, active[0])
                repaired = g["f2p"][0] == g["f2p"][1]
                preserved = g["p2p"][0] == g["p2p"][1]
                probes = g["probes"][0] == g["probes"][1]
                details.append(
                    {
                        "case": case.id,
                        "candidate": candidate,
                        "truth": independent_oracle(candidate, active[0]),
                        "f2p": g["f2p"],
                        "p2p": g["p2p"],
                        "probes": g["probes"],
                        "reasons": g["reason"],
                        "regressions": g["regressions"],
                        "failed_probes": g["missed"],
                        "source_sha": result.source_hash,
                        "duration_ms": round((perf_counter() - start) * 1000, 2),
                        "gates": {
                            "original": repaired,
                            "visible": repaired and preserved,
                            "extended": repaired and preserved and probes,
                            "policy": g["accepted"],
                        },
                    }
                )
    y = [r for r in details if r["truth"]]
    n = [r for r in details if not r["truth"]]
    scores = {}
    for gate in ("original", "visible", "extended", "policy"):
        scores[gate] = {
            "wrong_accepted": sum(r["gates"][gate] for r in n),
            "wrong_n": len(n),
            "correct_rejected": sum(not r["gates"][gate] for r in y),
            "correct_n": len(y),
        }
    summary = {
        "decision_n": len(decisions),
        "decision_correct": sum(r["target"] == r["verdict"] for r in decisions),
        "eligible_cases": sum(r["target"] == "FIX_CODE" for r in decisions),
        "candidate_pairs": len(details),
        "unique_candidates": len({r["source_sha"] for r in details}),
        "gates": scores,
    }
    return {
        "version": "v1",
        "python": sys.version.split()[0],
        "pytest": version("pytest"),
        "dataset": digest([catalog.fingerprint(c) for c in catalog.cases]),
        "summary": summary,
        "decisions": decisions,
        "rows": details,
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    result = evaluate()
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))
    if any(
        result["summary"]["gates"]["policy"][k] for k in ("wrong_accepted", "correct_rejected")
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
