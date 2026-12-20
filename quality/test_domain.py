import json
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from codepilot.catalog import (
    Case,
    Catalog,
    Rule,
    equivalent,
    render_source,
    source_location,
    witness,
)
from codepilot.retrieval import rank_rules
from codepilot.review import grade
from codepilot.runner import execute
from codepilot.semantic import fuse
from execution_budget import ExecutionBudget
from report_validation import EvidenceError
from workspace import local_workspace

condition = st.tuples(
    st.sampled_from([">", ">=", "<", "<="]), st.integers(0, 30), st.integers(-10, 10)
)


@given(condition, condition)
@settings(max_examples=180, deadline=None, derandomize=True)
def test_minimum_counterexample_matches_bruteforce(a, b):
    def apply(c, x):
        op, n, d = c
        return x + d if {">": x > n, ">=": x >= n, "<": x < n, "<=": x <= n}[op] else x

    first = next((x for x in range(32) if apply(a, x) != apply(b, x)), None)
    assert equivalent(a, b) == (first is None)
    if first is None:
        assert witness(a, b) is None
    else:
        assert witness(a, b) == {
            "amount": first,
            "actual": apply(a, first),
            "expected": apply(b, first),
        }


def test_semantically_equal_integer_predicates():
    assert equivalent((">", 9999, -1000), (">=", 10000, -1000))
    assert witness((">=", 9999, -1000), (">=", 10000, -1000)) == {
        "amount": 9999,
        "actual": 8999,
        "expected": 9999,
    }
    assert source_location(render_source((">=", 500, 80)))["line"] == 2


def test_version_at_midnight_and_domain(catalog: Catalog):
    c = catalog.get("coupon")
    assert [
        r.version for r in catalog.resolve(c.model_copy(update={"as_of": date(2026, 10, 31)}))
    ] == ["2026.10"]
    assert [
        r.version for r in catalog.resolve(c.model_copy(update={"as_of": date(2026, 11, 1)}))
    ] == ["2026.12"]
    assert not catalog.resolve(c.model_copy(update={"domain": "points"}))
    assert len(catalog.resolve(catalog.get("conflict"))) == 2
    assert not catalog.resolve(catalog.get("expired"))


def test_contract_limits(catalog):
    c = catalog.get("coupon")
    for field, value in [
        ("condition", [">", True, 0]),
        ("condition", ["==", 0, 0]),
        ("checks", [[1, 4], [1, 3]]),
        ("probes", [[9999, 9999]]),
        ("checks", []),
    ]:
        with pytest.raises(ValidationError):
            Case.model_validate(c.model_dump() | {field: value})
    with pytest.raises(ValidationError):
        Rule.model_validate(catalog.rules[0].model_dump() | {"until": date(2020, 1, 1)})
    with pytest.raises(KeyError):
        catalog.get("../other")


def test_search_is_scoped_and_deterministic(catalog):
    c = catalog.get("coupon")
    ranked = rank_rules(catalog.rules, "满减券 100", c.domain, c.as_of)
    assert ranked[0].ref == "CPN-100@2026.12"
    assert all(r.domain == "coupon" and r.from_date <= c.as_of < r.until for r in ranked)
    assert not rank_rules(catalog.rules, '"`!"', c.domain, c.as_of)
    result = fuse(ranked, ranked[::-1])
    assert len({r.ref for r in result}) == len(ranked)
    assert fuse(ranked, ranked)[0] == ranked[0]


def test_real_evidence_contract_cannot_change(catalog):
    c = catalog.get("coupon")
    rule = catalog.resolve(c)[0]
    with local_workspace() as w:
        b = execute(c, c.condition, w, ExecutionBudget())
        a = execute(c, rule.condition, w, ExecutionBudget(), extended=True)
        assert b.attempt_id != a.attempt_id
        assert len(b.summary()["rows"]) == 3 and len(a.summary()["rows"]) == 7
        altered = json.loads(json.dumps(b.summary()))
        altered["rows"][1]["expected"] = 10000
        with pytest.raises(ValueError, match="变化"):
            grade(altered, a, rule.condition, rule)
        with pytest.raises(ValueError, match="独立"):
            grade(b.summary(), b, c.condition, rule)


def test_disagreement_between_xml_and_observed_value_is_blocked(catalog):
    from codepilot import runner

    saved = runner._execute

    def corrupt(root: Path, budget):
        rc = saved(root, budget)
        (root / "test_order_2.json").write_text("9000")
        return rc

    c = catalog.get("coupon")
    with (
        local_workspace() as w,
        patch.object(runner, "_execute", corrupt),
        pytest.raises(EvidenceError, match="CONTRADICTORY"),
    ):
        execute(c, c.condition, w, ExecutionBudget())
