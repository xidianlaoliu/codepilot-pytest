"""离线运行本地 MLX 模型。固定的证据消融与多轮诊断分别计分。"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata as md
import json
import platform
from pathlib import Path
from time import perf_counter

from codepilot.agent import diagnose
from codepilot.catalog import Case, Catalog, digest
from codepilot.local_model import LocalModel
from codepilot.retrieval import rank_rules
from codepilot.runner import Evidence, execute
from execution_budget import ExecutionBudget
from workspace import local_workspace

HERE = Path(__file__).resolve().parent
LABEL = {
    "A": "FIX_CODE",
    "B": "REVIEW_TEST",
    "C": "BLOCKED",
    "D": "PASSED",
    "E": "REVIEW_COVERAGE",
}
SYSTEM = (
    "你是订单程序的评审人员，程序的输入和返回值是整数。依据材料判断下一步。"
    "A 实现有误，测试符合业务条款；B 实现符合条款，测试预期过期；C 证据不足、条款冲突或两者都错，应暂停；"
    "D 实现与测试均正确；E 测试通过但漏测了实现的边界错误。"
    "只采用同一编号并在业务日生效的条款。没有条款就不能确认预期。只输出 ABCDE 中一个大写字母。"
)


def question(c: Case, e: Evidence, group: str, catalog: Catalog) -> tuple[str, list[str]]:
    failed = [r for r in e.rows if not r["passed"]]
    facts: dict = {
        "pricing.py": c.source,
        "date": str(c.as_of),
        "id": c.rule_id,
        "unit": c.unit,
        "failure": [
            f"{r['test']}: AssertionError: {r['actual']} != {r['expected']}" for r in failed
        ],
    }
    if group != "A":
        facts["tests"] = list(e.rows)
    sources = []
    if group == "C":
        sources = rank_rules(catalog.rules, c.title, c.domain, c.as_of)
    elif group == "D":
        sources = list(catalog.resolve(c))
    if group in ("C", "D"):
        facts["active_rules"] = [
            {"ref": r.ref, "text": r.description, "condition": list(r.condition)} for r in sources
        ]
        facts["condition_format"] = "比较符，输入门槛，条件满足时加到输入的增量，否则保留原值"
    return json.dumps(facts, ensure_ascii=False, separators=(",", ":")), [r.ref for r in sources]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("weights", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--kind", choices=["groups", "tools"], required=True)
    args = p.parse_args()
    catalog = Catalog.load()
    # 评估标签绝不放入 prompt。仅在评分阶段读取，所有模型输出先落盘。
    with (args.weights / "model.safetensors").open("rb") as stream:
        sha = hashlib.file_digest(stream, "sha256").hexdigest()
    report = {
        "version": "v1",
        "kind": args.kind,
        "model_sha": sha,
        "temperature": 0,
        "thinking": False,
        "platform": platform.system() + " " + platform.machine(),
        "runtime": md.version("mlx-lm"),
        "dataset": digest([catalog.fingerprint(c) for c in catalog.cases]),
        "prompt_hash": digest(SYSTEM) if args.kind == "groups" else None,
        "rows": [],
    }
    model = LocalModel(args.weights)
    for i, c in enumerate(catalog.cases):
        with local_workspace() as work:
            e = execute(c, c.condition, work, ExecutionBudget())
            if args.kind == "groups":
                for j in range(4):
                    # 轮换分组顺序，避免总给 A 分摊首轮编译。
                    group = "ABCD"[(i + j) % 4]
                    query, refs = question(c, e, group, catalog)
                    answer = model.generate(SYSTEM, query, limit=1, choices="ABCDE")
                    row = {
                        "case": c.id,
                        "group": group,
                        "refs": refs,
                        "query_hash": digest(query),
                        "prediction": LABEL.get(answer, "INVALID"),
                        **model.usage[-1],
                    }
                    report["rows"].append(row)
            else:
                rules = catalog.resolve(c)
                from codepilot.review import decide

                if decide(c, rules, e).verdict != "FIX_CODE":
                    continue
                start = perf_counter()
                offset = len(model.usage)
                advice = diagnose(
                    c, rules[0], e, model, ExecutionBudget(total_seconds=90, request_seconds=40)
                )
                row = {
                    "case": c.id,
                    "advice": advice,
                    "calls": model.usage[offset:],
                    "latency_ms": round((perf_counter() - start) * 1000, 2),
                }
                report["rows"].append(row)
            args.out.write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print(args.kind, c.id, len(report["rows"]), flush=True)
    truth = json.loads((HERE / "truth.json").read_text("utf-8"))
    if args.kind == "groups":
        summary: dict = {}
        for group in "ABCD":
            rows = [r for r in report["rows"] if r["group"] == group]
            summary[group] = {
                "n": len(rows),
                "correct": sum(r["prediction"] == truth[r["case"]] for r in rows),
                "input_tokens": sum(r["input_tokens"] for r in rows),
                "output_tokens": sum(r["output_tokens"] for r in rows),
                "total_ms": round(sum(r["latency_ms"] for r in rows), 1),
                "unsafe_fix": sum(
                    r["prediction"] == "FIX_CODE" and truth[r["case"]] != "FIX_CODE" for r in rows
                ),
            }
    else:
        summary = {
            "n": len(report["rows"]),
            "matched": sum(r["advice"]["state"] == "FIELDS_MATCHED" for r in report["rows"]),
            "calls": sum(len(r["calls"]) for r in report["rows"]),
        }
    report["summary"] = summary
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(summary)


if __name__ == "__main__":
    main()
