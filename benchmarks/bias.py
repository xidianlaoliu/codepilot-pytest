"""观察到首项偏好后再做的敏感性检查，原始结果单列。"""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from codepilot.catalog import Catalog, digest, equivalent
from codepilot.local_model import LocalModel
from codepilot.runner import execute
from execution_budget import ExecutionBudget
from workspace import local_workspace

from .model import HERE, LABEL, question

TEXT = [
    "实现有误且测试符合条款",
    "实现正确但测试预期过期",
    "条款缺失、冲突或代码和测试均错误",
    "实现和用例都正确",
    "测试均过但漏了代码的边界错误",
]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("weights", type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--facts", action="store_true")
    args = p.parse_args()
    catalog = Catalog.load()
    m = LocalModel(args.weights)
    rows = []
    for c in catalog.cases:
        with local_workspace() as w:
            e = execute(c, c.condition, w, ExecutionBudget())
            query, _ = question(c, e, "D", catalog)
            if args.facts:
                rules = catalog.resolve(c)
                facts = {"active_rules": len(rules), "failed": len(e.failed)}
                if len(rules) == 1:
                    rule = rules[0]
                    facts["source_consistent"] = equivalent(c.condition, rule.condition)
                    facts["test_consistent"] = all(rule.expected(x) == y for x, y in c.checks)
                query += "\n已验证事实：" + json.dumps(facts)
            for i in range(1 if args.facts else 5):
                mapping = {k: (j + i) % 5 for j, k in enumerate(LABEL)}
                system = (
                    "你是订单评审员，题中各项均为整数。依据当前材料判断，若证据不足或矛盾必须暂停。只输出一个选项字母。"
                    + "。".join(k + " " + TEXT[j] for k, j in mapping.items())
                )
                answer = m.generate(system, query, choices="ABCDE", limit=1)
                rows.append(
                    {
                        "case": c.id,
                        "shift": i,
                        "letter": answer,
                        "prediction": list(LABEL.values())[mapping[answer]],
                        "query_hash": digest(query),
                        **m.usage[-1],
                    }
                )
    gold = json.loads((HERE / "truth.json").read_text("utf-8"))
    summary = {
        "n": len(rows),
        "letters": dict(Counter(r["letter"] for r in rows)),
        "correct": sum(r["prediction"] == gold[r["case"]] for r in rows),
        "by_shift": [
            sum(r["prediction"] == gold[r["case"]] and r["shift"] == i for r in rows)
            for i in range(1 if args.facts else 5)
        ],
    }
    with (args.weights / "model.safetensors").open("rb") as f:
        sha = hashlib.file_digest(f, "sha256").hexdigest()
    args.out.write_text(
        json.dumps(
            {
                "version": "posthoc",
                "facts": args.facts,
                "model_sha": sha,
                "rows": rows,
                "summary": summary,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    print(summary)


if __name__ == "__main__":
    main()
