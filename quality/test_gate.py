from __future__ import annotations

import shutil
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from pydantic import ValidationError

from codepilot.file_review import inspect_file
from codepilot.gate import Manifest, check
from codepilot.store import Conflict


@pytest.fixture
def shop(tmp_path):
    source = Path(__file__).resolve().parents[1] / "examples/gate"
    dest = tmp_path / "examples/gate"
    shutil.copytree(source, dest)
    return tmp_path, dest / "review.toml", dest / "pricing.py"


def test_full_gate_cli_and_patch_roundtrip(shop):
    from subprocess import run

    root, manifest, path = shop
    assert check(manifest, root, None)["exit"] == 0
    original = path.read_text()
    path.write_text(original.replace("< 4_900", "<= 4_900"))
    out = root / "result.xml"
    result = check(manifest, root, out)
    assert result["exit"] == 1
    suite = ET.parse(out).getroot()
    assert suite.get("failures") == "1"
    assert suite.find("testcase/failure").get("message") == "IMPLEMENTATION_MISMATCH"
    assert result["targets"][1]["status"] == "PASSED"

    def inspect(**kw):
        return inspect_file(
            path.relative_to(root),
            "standard",
            "standard_delivery",
            root=root,
            manifest=manifest,
            **kw,
        )

    ready = inspect()
    assert ready["witness"]["amount"] == 4900
    done = inspect(approval=ready["proposal_id"], output=Path("fee.patch"))
    assert done["state"] == "EXPORTED"
    assert "<= 4_900" in path.read_text()
    with pytest.raises(FileExistsError):
        inspect(approval=ready["proposal_id"], output=Path("fee.patch"))
    if shutil.which("git"):
        run(["git", "apply", "fee.patch"], cwd=root, check=True)
        assert path.read_text() == original
        assert check(manifest, root, None)["exit"] == 0


def test_lost_target_never_shows_green(shop):
    root, manifest, path = shop
    path.unlink()
    result = check(manifest, root, None)
    assert result["exit"] == 2 and result["errors"] == 2


def test_wrong_manifest_or_unreviewed_inputs(shop):
    root, manifest, path = shop
    manifest.write_text(
        manifest.read_text().replace('function = "standard_delivery"', 'function = "other"')
    )
    with pytest.raises(ValueError, match="清单目标"):
        inspect_file(
            path.relative_to(root), "standard", "standard_delivery", root=root, manifest=manifest
        )
    manifest.write_text(manifest.read_text().replace('id = "welcome"', 'id = "standard"'))
    with pytest.raises(ValidationError, match="重复"):
        Manifest.load(manifest)


def test_unknown_or_drifted_business_rules(shop):
    root, manifest, path = shop
    path.write_text(path.read_text().replace("< 4_900", "<= 4_900"))
    target = path.relative_to(root)
    summary = inspect_file(target, "standard", "standard_delivery", root=root, manifest=manifest)
    manifest.write_text(manifest.read_text().replace("2026.12", "2026.12b"))
    with pytest.raises(Conflict):
        inspect_file(
            target,
            "standard",
            "standard_delivery",
            manifest=manifest,
            root=root,
            approval=summary["proposal_id"],
            output=Path("stale.patch"),
        )
    assert not (root / "stale.patch").exists()
