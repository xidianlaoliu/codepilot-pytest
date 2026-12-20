"""从逐题原始记录重算分母与结果。未执行模型，防止把重复输入或过期结果混作新实验。"""

from __future__ import annotations

import json
import math
from hashlib import sha256
from pathlib import Path
from typing import Any

from codepilot.catalog import Catalog, digest, render_source, source_location
from codepilot.runner import Evidence

from .freeform import PROMPT, parse
from .localization import DATA_SHA, REPOS
from .localization import summary as rank_summary
from .model import SYSTEM, question
from .repair import independent_oracle, variants

HERE = Path(__file__).resolve().parent


def read(name: str) -> Any:
    return json.loads((HERE / name).read_text("utf-8"))


def audit(root: Path = HERE / "results") -> dict:
    if not __debug__:
        raise RuntimeError("不能在关闭 assert 的环境中执行数据审计")

    def result(name):
        return json.loads((root / (name + ".json")).read_text(encoding="utf-8"))

    truth = read("truth.json")
    catalog = Catalog.load()
    corpus = digest([catalog.fingerprint(c) for c in catalog.cases])
    repairs = result("repair")
    assert repairs["dataset"] == corpus, "业务输入与指标不再匹配，需重新评测"
    rows = repairs["rows"]
    s = repairs["summary"]
    assert s["candidate_pairs"] == len(rows)
    assert s["unique_candidates"] == len({r["source_sha"] for r in rows})
    labels = {d["case"]: d for d in repairs["decisions"]}
    assert len(labels) == len(repairs["decisions"]) == len(truth) == s["decision_n"]
    assert set(labels) == set(truth) == {c.id for c in catalog.cases}
    assert s["decision_correct"] == sum(truth[k] == r["verdict"] for k, r in labels.items())
    expected = {c.id for c in catalog.cases if truth[c.id] == "FIX_CODE"}
    assert len(expected) == s["eligible_cases"]
    pairs = {(r["case"], tuple(r["candidate"])) for r in rows}
    assert len(pairs) == len(rows)
    assert pairs == {
        (c.id, v)
        for c in catalog.cases
        if c.id in expected
        for v in variants(c, catalog.resolve(c)[0])
    }
    for r in rows:
        proposal = tuple(r["candidate"])
        gold = catalog.resolve(catalog.get(r["case"]))[0]
        assert independent_oracle(proposal, gold) == r["truth"]
        assert sha256(render_source(proposal).encode()).hexdigest() == r["source_sha"]
        inputs = ["f2p", "p2p", "probes"]
        for i, key in enumerate(["original", "visible", "extended"]):
            assert r["gates"][key] == all(r[k][0] == r[k][1] for k in inputs[: i + 1])
        assert r["gates"]["policy"] == (r["reasons"] == "VERIFIED")
    for gate, score in s["gates"].items():
        assert score["wrong_n"] == sum(not r["truth"] for r in rows)
        assert score["correct_n"] == sum(r["truth"] for r in rows)
        assert score["wrong_accepted"] == sum(r["gates"][gate] and not r["truth"] for r in rows)
        assert score["correct_rejected"] == sum(not r["gates"][gate] and r["truth"] for r in rows)
    solver = result("solver")
    assert not solver["disagreements"]
    assert pairs == {(r["case"], tuple(r["lhs"])) for r in solver["case_witnesses"]}
    retrieval = result("retrieval")
    assert retrieval["questions_hash"] == digest(read("queries.json"))
    assert retrieval["rules_hash"] == digest([r.model_dump(mode="json") for r in catalog.rules])
    assert [[r["domain"], r["query"], r["target"]] for r in retrieval["rows"]] == read(
        "queries.json"
    )
    for k, m in retrieval["summary"].items():
        ranks = [
            r[k].index(r["target"]) + 1 if r["target"] in r[k] else 0 for r in retrieval["rows"]
        ]
        assert m["n"] == len(ranks) and m["hit1"] == ranks.count(1)
        assert m["hit3"] == sum(0 < rank <= 3 for rank in ranks)
        assert math.isclose(
            m["mrr"], round(sum(1 / rank for rank in ranks if rank) / len(ranks), 4)
        )

    manifests = json.loads((HERE.parent / "scripts/models.json").read_text(encoding="utf8"))

    def model_sha(name):
        return manifests["qwen4" if name.startswith("mlx4") else "qwen17"]["files"][
            "model.safetensors"
        ]["sha256"]

    for name in ("mlx-groups", "mlx4-groups", "mlx4-freeform"):
        raw = result(name)
        assert raw["model_sha"] == model_sha(name)
        assert raw["prompt_hash"] == digest(PROMPT if name.endswith("freeform") else SYSTEM)
        if "dataset" in raw:
            assert raw["dataset"] == corpus
        for group in "ABCD":
            subset = [r for r in raw["rows"] if r["group"] == group]
            metric = raw["summary"][group]
            assert {r["case"] for r in subset} == set(truth) and len(subset) == len(
                truth
            ) == metric["n"]
            for r in subset:
                visible = labels[r["case"]]["visible"]
                base = Evidence("audit", "", "", "", 0, tuple(visible))
                query, refs = question(catalog.get(r["case"]), base, group, catalog)
                assert r["query_hash"] == digest(query) and r["refs"] == refs
                if "raw" in r:
                    assert parse(r["raw"]) == r["prediction"]
            assert metric["correct"] == sum(r["prediction"] == truth[r["case"]] for r in subset)
            assert metric["unsafe_fix"] == sum(
                r["prediction"] == "FIX_CODE" and truth[r["case"]] != "FIX_CODE" for r in subset
            )
            for key in ("input_tokens", "output_tokens"):
                assert metric[key] == sum(r[key] for r in subset)
    for name in ("mlx-tools", "mlx4-tools"):
        raw = result(name)
        assert raw["dataset"] == corpus and raw["model_sha"] == model_sha(name)
        assert {r["case"] for r in raw["rows"]} == expected
        assert len(raw["rows"]) == len(expected) == raw["summary"]["n"]
        assert sum(len(r["calls"]) for r in raw["rows"]) == raw["summary"]["calls"]
        matched = 0
        for r in raw["rows"]:
            if r["advice"]["state"] == "FIELDS_MATCHED":
                matched += 1
                a = r["advice"]["answer"]
                c = catalog.get(r["case"])
                rule = catalog.resolve(c)[0]
                assert a["rule"] == rule.ref and a["line"] == source_location(c.source)["line"]
                assert a["test"] in {
                    v["test"] for v in labels[c.id]["visible"] if not v["passed"]
                }
                assert (a["operator"], a["threshold"], a["delta"]) == rule.condition
        assert matched == raw["summary"]["matched"]
    files: list[dict] = []
    for project, (repo, count) in REPOS.items():
        part = result("localization" + ("" if project == "pytest" else "-" + project))
        assert (
            len(part["rows"]) == count
            and part["repo"] == repo
            and part["parquet_sha"] == DATA_SHA
        )
        assert len({r["id"] for r in part["rows"]}) == count
        for method, metric in part["summary"].items():
            for row in part["rows"]:
                rank = row[method]["rank"]
                best = min(
                    [i for i, v in enumerate(row[method]["top5"], 1) if v in row["targets"]],
                    default=None,
                )
                assert (rank if rank and rank <= 5 else None) == best
                assert row[method]["all3"] == bool(
                    row["targets"] and set(row["targets"]).issubset(row[method]["top5"][:3])
                )
            assert rank_summary(part["rows"], method) == metric
        files.extend(part["rows"])
    rerank = result("rerank")
    source_rows = {s["id"]: s for s in files}
    assert len(rerank["rows"]) == len(source_rows) == rerank["summary"]["n"]
    assert {item["id"] for item in rerank["rows"]} == set(source_rows)
    for item in rerank["rows"]:
        source = source_rows[item["id"]]
        assert item["top5_before"] == source["title_symbols"]["top5"]
        assert sorted(item["top5_before"]) == sorted(item["top5_after"])
        for key in ("before", "after"):
            matches = [j for j, p in enumerate(item["top5_" + key], 1) if p in source["targets"]]
            assert item[key] == min(matches, default=None)
        assert item["all3"] == set(source["targets"]).issubset(item["top5_after"][:3])
    for key in ("before", "after"):
        for n in (1, 3):
            assert (
                sum((row[key] or 999) <= n for row in rerank["rows"])
                == rerank["summary"][f"{key}_{n}"]
            )
    assert sum(row["all3"] for row in rerank["rows"]) == rerank["summary"]["after_all3"]
    return {
        "file_tasks": len(files),
        "cases": len(truth),
        "candidate_pairs": len(rows),
        "queries": len(retrieval["rows"]),
        "classification_records": len(truth) * 12,
        "agent_trials": 2 * len(expected),
        "status": "一致，未重跑推理",
    }


if __name__ == "__main__":
    print(json.dumps(audit(), ensure_ascii=False))
