"""对公共 CLI 输入输出做黑盒式测试。每个命令都重新打开数据库。"""

import json
import sys

import pytest

from benchmarks.audit import audit
from codepilot.__main__ import main
from codepilot.service import ReviewService
from codepilot.store import Conflict


@pytest.fixture
def command(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("CODEPILOT_DATABASE_URL", raising=False)

    def call(*args, exit_code=None):
        monkeypatch.setattr(sys, "argv", ["codepilot", "--home", str(tmp_path), *args])
        if exit_code is not None:
            with pytest.raises(SystemExit) as exc:
                main()
            assert exc.value.code == exit_code
        else:
            main()
        return capsys.readouterr().out

    return call


def test_cli_approval_across_invocations(command):
    assert "green-drift" in command("cases")
    row = json.loads(command("analyze", "coupon"))
    assert row["state"] == "AWAITING_APPROVAL"
    query = command("show", row["id"])
    assert json.loads(query) == row
    assert json.loads(command("list"))[0]["id"] == row["id"]
    opt = row["data"]["options"][0]
    approved = json.loads(
        command("approve", row["id"], "--revision", str(row["revision"]), "--proposal", opt["id"])
    )
    assert approved["state"] == "VERIFIED"
    assert "VERIFIED" in command("export", row["id"])
    assert "REVIEW_TEST" in command("analyze", "stale-test", exit_code=2)


def test_cli_file_and_ci(command, tmp_path):
    preview = json.loads(command("file", "examples/coupon/pricing.py", "--case", "coupon"))
    assert preview["line"] == 5
    assert "EXPORTED" in command(
        "file",
        "examples/coupon/pricing.py",
        "--case",
        "coupon",
        "--approve",
        preview["proposal_id"],
        "--out",
        str(tmp_path / "valid.patch"),
    )
    result = command(
        "ci", "examples/gate/review.toml", "--junit", str(tmp_path / "report.xml"), exit_code=0
    )
    assert json.loads(result)["failures"] == 0


def test_manual_crash_recovery(tmp_path, command):
    engine = ReviewService(tmp_path)
    try:
        simulated, _ = engine.store.create(
            "cli",
            "interrupted",
            "d" * 32,
            "coupon",
            {"case": engine.catalog().get("coupon").public(), "mode": "rules"},
        )
        with pytest.raises(Conflict):
            engine.store.recover("cli", simulated["id"], 4)
    finally:
        engine.close()
    recovered = json.loads(command("recover", simulated["id"], "--revision", "1", exit_code=2))
    assert recovered["state"] == "FAILED"
    assert recovered["data"]["error"] == "PROCESS_INTERRUPTED"


def test_benchmark_evidence():
    assert audit()["agent_trials"] == 14
