"""七种前置条件的等义重放。用当前 pytest 证据层驱动真实诊断入口，记录回调次数。"""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from diagnosis import run_decision
from examples.coupon.replay import HERE, sample_run
from report_validation import EvidenceError
from workspace import RunWorkspace, local_workspace

SCENARIOS = {
    "ok": True,
    "recover": True,
    "missing_limit": False,
    "missing_explained": False,
    "approval_denied": False,
    "wrong_report": False,
    "model_error": False,
}


@contextmanager
def attempt(scenario: str, work: RunWorkspace) -> Iterator[tuple[Path, set[str]]]:
    if scenario == "model_error":
        raise EvidenceError("MODEL_ERROR")
    if scenario == "approval_denied":
        raise EvidenceError("DENIED")
    src = (HERE / "pricing.py").read_text(encoding="utf8")
    with sample_run(src, workspace=work) as (root, failed):
        if scenario == "wrong_report":
            # 两份文件字节相同，归档路径不匹配。
            archived = root / "archive"
            archived.mkdir()
            for name in ("pricing.py", "contract.py", "report.xml"):
                (archived / name).write_bytes((root / name).read_bytes())
            yield archived, failed
        else:
            if scenario in ("missing_limit", "missing_explained"):
                (root / "report.xml").unlink()
            yield root, failed


def evaluate() -> dict:
    rows: list[dict] = []
    for scenario, allowed in SCENARIOS.items():
        calls: list = []
        reasons = []
        with local_workspace() as work, ThreadPoolExecutor(max_workers=1) as pool:
            doc = work.root / "README.md"
            doc.write_text("Independent documentation check", encoding="utf-8")
            independent = pool.submit(doc.read_text, encoding="utf-8")
            steps = {
                "recover": ["missing_limit", "ok"],
                "missing_limit": ["missing_limit"] * 3,
            }.get(scenario, [scenario])
            for step in steps:
                decision = run_decision(attempt(step, work), calls.append)
                reasons.append(decision.reason)
                if decision.reason != "REPORT_MISSING":
                    break
            completed = independent.result(timeout=5) == "Independent documentation check"
        rows.append(
            {
                "case": scenario,
                "allowed_B": allowed,
                "calls": len(calls),
                "reasons": reasons,
                "independent_C_ok": completed,
            }
        )
    return {
        "scope": "controlled coupon evidence replay, 3-attempt limit, no model",
        "summary": {
            "false_start": sum(r["calls"] > 0 and not r["allowed_B"] for r in rows),
            "negative_n": sum(not allowed for allowed in SCENARIOS.values()),
            "missed": sum(r["calls"] == 0 and r["allowed_B"] for r in rows),
            "positive_n": sum(SCENARIOS.values()),
            "independent_ok": sum(r["independent_C_ok"] for r in rows),
        },
        "rows": rows,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    result = evaluate()
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(result["summary"])
    if any(
        r["calls"] != int(r["allowed_B"]) or not r["independent_C_ok"] for r in result["rows"]
    ):
        raise SystemExit(1)
