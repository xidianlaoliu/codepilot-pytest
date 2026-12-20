"""Z3 作为独立检查器。只验证整数域上单条件两条仿射分支的等价性和最小反例。"""

import argparse
import json
from importlib.metadata import version
from pathlib import Path
from random import Random

from z3 import If, Int, Solver, sat, unsat

from codepilot.catalog import Catalog, Condition, witness

from .repair import independent_oracle, variants


def check(left: Condition, right: Condition) -> dict:
    x = Int("amount")

    def formula(c):
        op, point, d = c
        condition = {"<": x < point, "<=": x <= point, ">": x > point, ">=": x >= point}[op]
        return If(condition, x + d, x)

    s = Solver()
    a, b = formula(left), formula(right)
    s.add(x >= 0, x <= 100_000_000, a != b)
    w = witness(left, right)
    if w is None:
        ok = s.check() == unsat
    else:
        s.push()
        s.add(x == w["amount"], a == w["actual"], b == w["expected"])
        valid = s.check() == sat
        s.pop()
        s.add(x < w["amount"])
        ok = valid and s.check() == unsat
    return {"lhs": left, "rhs": right, "counterexample": w, "ok": ok}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    truth = json.loads(Path(__file__).with_name("truth.json").read_text("utf-8"))
    catalog = Catalog.load()
    rows = []
    for c in catalog.cases:
        if truth[c.id] != "FIX_CODE":
            continue
        r = catalog.resolve(c)[0]
        for variant in variants(c, r):
            item = check(variant, r.condition)
            item["case"] = c.id
            item["ok"] &= (item["counterexample"] is None) == independent_oracle(variant, r)
            rows.append(item)
    rng = Random(614)

    def sample():
        return (
            rng.choice(["<", "<=", ">", ">="]),
            rng.choice([0, 1, 100_000_000, rng.randrange(100_000_001)]),
            rng.choice([-100, -1, 0, 1, 100]),
        )

    extra = [check(sample(), sample()) for _ in range(256)]
    report = {
        "version": version("z3-solver"),
        "domain": [0, 100_000_000],
        "seed": 614,
        "candidate_pairs": len(rows),
        "supplementary": len(extra),
        "disagreements": [v for v in rows + extra if not v["ok"]],
        "case_witnesses": rows,
    }
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print({k: v for k, v in report.items() if k != "case_witnesses"})
    if report["disagreements"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
