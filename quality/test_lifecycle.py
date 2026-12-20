import json
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import patch

import pytest

from codepilot.catalog import DATA
from codepilot.export import markdown
from codepilot.service import ReviewService
from codepilot.store import Conflict


@pytest.mark.parametrize(
    "case,target",
    list(
        json.loads(
            (Path(__file__).resolve().parents[1] / "benchmarks/truth.json").read_text()
        ).items()
    ),
)
def test_14_routes(service, case, target):
    row = service.start("alice", case)
    d = row["data"]
    assert row["state"] == ("AWAITING_APPROVAL" if target == "FIX_CODE" else target)
    assert d["report"]["verdict"] == target
    assert bool(d["options"]) == (target == "FIX_CODE")
    assert d["case"]["id"] == case
    assert "probes" not in d["case"] and "test_probe" not in json.dumps(d)
    if case == "green-drift":
        assert d["report"]["witness"]["amount"] == 10000
    assert not list(service.home.rglob("*.xml"))
    assert d["runs"][0]["rounds"] == 0


def vote(s, row, index=0, accept=True):
    return s.decide(
        row["owner"], row["id"], row["revision"], row["data"]["options"][index]["id"], accept
    )


@pytest.mark.parametrize(
    "case,index,state,reason",
    [
        ("coupon", 0, "VERIFIED", "VERIFIED"),
        ("coupon", 1, "REJECTED", "REGRESSION"),
        ("sparse", 1, "REJECTED", "PROBE_FAILED"),
        ("shipping", 0, "VERIFIED", "VERIFIED"),
    ],
)
def test_proposals(service, case, index, state, reason):
    row = service.start("charlie", case)
    done = vote(service, row, index)
    assert done["state"] == state
    d = done["data"]
    assert d["grade"]["reason"] == reason
    assert d["grade"]["f2p"] == [1, 1]
    if case == "sparse":
        assert d["grade"]["p2p"] == [2, 2]
        assert d["grade"]["witness"]["amount"] == 9999
    assert len({m["run_id"] for m in d["runs"]}) == 2
    assert d["grade"]["after"]["attempt_id"] != d["report"]["baseline"]["attempt_id"]
    assert d["report"]["baseline"]["source_hash"] != d["grade"]["after"]["source_hash"]
    assert [e["seq"] for e in d["events"]] == [1, 2, 3, 4]
    assert vote(service, row, index) == done
    with pytest.raises(Conflict):
        vote(service, row, index, False)
    assert "F2P" in markdown(done) and "test_probe" in markdown(done)


def test_request_ids_and_ownership(service):
    request_id = "req-duplicate-1"
    row = service.start("req-user", "coupon", request_id=request_id)
    assert row == service.start("req-user", "coupon", request_id=request_id)
    with pytest.raises(Conflict):
        service.start("req-user", "shipping", request_id=request_id)
    with pytest.raises(Conflict):
        service.start("req-user", "coupon", request_id=request_id, session_id="other")
    with pytest.raises(KeyError):
        service.read("different", row["id"])
    with pytest.raises(KeyError):
        service.cancel("different", row["id"])
    with pytest.raises(KeyError):
        service.decide("different", row["id"], row["revision"], "x", True)
    with pytest.raises(Conflict):
        service.decide("req-user", row["id"], row["revision"], "0" * 64, True)
    with pytest.raises(Conflict):
        service.decide("req-user", row["id"], 1, row["data"]["options"][0]["id"], True)
    assert vote(service, row, accept=False)["state"] == "DECLINED"
    with pytest.raises(Conflict):
        vote(service, row)


def test_four_approvals_start_one_verification(service):
    row = service.start("race", "sparse")
    barrier = Barrier(4, timeout=10)

    def click(_):
        barrier.wait()
        return vote(service, row)

    with patch.object(service, "_verify", wraps=service._verify) as verify:
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(click, range(4)))
        assert verify.call_count == 1
    assert {r["state"] for r in results} <= {"VERIFYING", "VERIFIED"}
    assert service.read("race", row["id"])["state"] == "VERIFIED"


def test_decline_prevents_execution_and_cancel_is_idempotent(service):
    row = service.start("cancel", "coupon")
    a = service.cancel("cancel", row["id"])
    b = service.cancel("cancel", row["id"])
    assert a == b and a["state"] == "CANCELLED" and len(a["data"]["runs"]) == 1
    with pytest.raises(Conflict):
        vote(service, row)


@pytest.mark.parametrize(
    "file,old,new",
    [
        ("rules.toml", "冬季满减券", "活动已修改"),
        ("cases.toml", "[9999,9999]", "[9999,9998]"),
        ("cases.toml", "[0,0]", "[1,1]"),
        ("cases.toml", '[">", 10000', '[">", 10001'),
    ],
)
def test_version_change_invalidates_approval(tmp_path, file, old, new):
    root = tmp_path / "catalog"
    shutil.copytree(DATA, root)
    s = ReviewService(tmp_path, catalog_root=root)
    try:
        row = s.start("review", "coupon")
        p = root / file
        original = p.read_text()
        assert old in original
        p.write_text(original.replace(old, new, 1))
        with patch.object(s, "_verify") as verify:
            assert vote(s, row)["state"] == "STALE"
            verify.assert_not_called()
    finally:
        s.close()


def test_restart_after_waiting(tmp_path):
    s = ReviewService(tmp_path)
    r = s.start("alice", "coupon")
    s.close()
    s = ReviewService(tmp_path)
    try:
        assert vote(s, r)["state"] == "VERIFIED"
    finally:
        s.close()


def test_cancel_in_background_never_prepares_patch(tmp_path):
    ready = Event()
    resume = Event()

    def slow(messages, schemas, budget):
        ready.set()
        assert resume.wait(8)
        return {"content": "{}"}

    s = ReviewService(tmp_path, workers=2, transport=slow, mode="fixture")
    try:
        row = s.start("alice", "coupon")
        assert ready.wait(8)
        reply = s.cancel("alice", row["id"])
        assert reply["data"]["control"] == "CANCELLING"
        resume.set()
        until = time.monotonic() + 6
        while time.monotonic() < until:
            final = s.read("alice", row["id"])
            if final["state"] == "CANCELLED":
                break
            time.sleep(0.02)
        assert final["state"] == "CANCELLED"
        assert not final["data"].get("options")
    finally:
        resume.set()
        s.close()


def test_queued_cancel_and_backpressure(tmp_path):
    ready = Event()
    release = Event()

    def busy(messages, schemas, budget):
        ready.set()
        assert release.wait(10)
        return {"content": "invalid"}

    s = ReviewService(tmp_path, workers=1, transport=busy, mode="stub")
    try:
        primary = s.start("alice", "coupon")
        assert ready.wait(10)
        second = s.start("alice", "member")
        third = s.start("alice", "points")
        overflow = s.start("alice", "strict")
        assert overflow["state"] == "FAILED" and overflow["data"]["error"] == "QUEUE_FULL"
        for row in (primary, second, third):
            s.cancel("alice", row["id"])
        release.set()
    finally:
        release.set()
        s.close()
    assert s.manager.active_count == 0
    reopened = ReviewService(tmp_path)
    try:
        assert [reopened.read("alice", r["id"])["state"] for r in (primary, second, third)] == [
            "CANCELLED"
        ] * 3
    finally:
        reopened.close()


def test_changed_diff_or_baseline_never_runs(tmp_path):
    from sqlalchemy import update

    from codepilot.store import table

    s = ReviewService(tmp_path)
    try:
        for item in ("options", "baseline"):
            row = s.start("alice", "coupon")
            if item == "options":
                row["data"]["options"][0]["diff"] += "unreviewed"
            else:
                row["data"]["report"]["baseline"]["rows"][0]["expected"] = 0
            with s.store.engine.begin() as db:
                db.execute(update(table).where(table.c.id == row["id"]).values(data=row["data"]))
            with patch.object(s, "_verify") as verify:
                assert vote(s, row)["state"] == "STALE"
                verify.assert_not_called()
    finally:
        s.close()
