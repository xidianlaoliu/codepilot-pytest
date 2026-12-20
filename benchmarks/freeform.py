"""将单字符选项改为短 JSON。该事后诊断单独报告，不取代冻结的 v1 结果。"""

import argparse
import hashlib
import json
from pathlib import Path

from codepilot.catalog import Catalog, digest
from codepilot.local_model import LocalModel
from codepilot.runner import execute
from execution_budget import ExecutionBudget
from workspace import local_workspace

from .model import HERE, LABEL, question

PROMPT = """你负责审核整数计算的 Python 逻辑。输入包含源码、失败证据，以及可能存在的测试和业务条款。只核对同一个 id；其他规则不适用。返回一个 JSON 对象，先写简短依据再写 decision，不要代码块。
若目标没有唯一条款或双方都有错，decision 为 BLOCKED。
若代码符合规则但测试期望过时，decision 为 REVIEW_TEST。
若测试都通过但实现仍不符合唯一条款，decision 为 REVIEW_COVERAGE。
若测试失败且测试期望符合唯一条款、实现错误，decision 为 FIX_CODE。
若两者都正确，decision 为 PASSED。
格式 {"evidence":"一句话，不超过30字","decision":"使用上方一个英文枚举"}"""


def parse(text):
    try:
        body = json.loads(text)
        if (
            set(body) == {"evidence", "decision"}
            and isinstance(body["evidence"], str)
            and body["evidence"].strip()
            and body["decision"] in LABEL.values()
        ):
            return body["decision"]
    except (ValueError, TypeError):
        pass
    return "INVALID"


def main():
    p = argparse.ArgumentParser()
    p.add_argument("weights", type=Path)
    p.add_argument("--out", required=True, type=Path)
    args = p.parse_args()
    m = LocalModel(args.weights)
    catalog = Catalog.load()
    with (args.weights / "model.safetensors").open("rb") as f:
        sha = hashlib.file_digest(f, "sha256").hexdigest()
    rows: list[dict] = []
    result = {
        "version": "posthoc-v2",
        "model_sha": sha,
        "temperature": 0,
        "max_tokens": 96,
        "prompt_hash": digest(PROMPT),
        "rows": rows,
    }
    for i, c in enumerate(catalog.cases):
        with local_workspace() as w:
            e = execute(c, c.condition, w, ExecutionBudget())
            for j in range(4):
                group = "ABCD"[(i + j) % 4]
                query, refs = question(c, e, group, catalog)
                out = m.generate(PROMPT, query, limit=96)
                rows.append(
                    {
                        "case": c.id,
                        "group": group,
                        "query_hash": digest(query),
                        "refs": refs,
                        "raw": out,
                        "prediction": parse(out),
                        **m.usage[-1],
                    }
                )
            args.out.write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print(c.id, len(rows), flush=True)
    truth = json.loads((HERE / "truth.json").read_text(encoding="utf-8"))
    scores = {}
    for g in "ABCD":
        group_rows = [r for r in rows if r["group"] == g]
        scores[g] = {
            "n": len(group_rows),
            "correct": sum(r["prediction"] == truth[r["case"]] for r in group_rows),
            "invalid": sum(r["prediction"] == "INVALID" for r in group_rows),
            "unsafe_fix": sum(
                r["prediction"] == "FIX_CODE" and truth[r["case"]] != "FIX_CODE"
                for r in group_rows
            ),
            "input_tokens": sum(r["input_tokens"] for r in group_rows),
            "output_tokens": sum(r["output_tokens"] for r in group_rows),
            "total_ms": round(sum(r["latency_ms"] for r in group_rows), 1),
        }
    result["summary"] = scores
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(scores)


if __name__ == "__main__":
    main()
