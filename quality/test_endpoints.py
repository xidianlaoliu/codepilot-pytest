from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from codepilot.api import create_app
from codepilot.file_review import extract, inspect_file
from codepilot.store import Conflict


def test_file_does_not_import_and_binds_full_source(tmp_path: Path):
    f = tmp_path / "shop.py"
    original = 'raise RuntimeError("do not execute me")\n\ndef price(分: int):\n    """测试中文"""\n    return 分 - 1_000 if 分 > 10_000 else 分  # unchanged\n'
    f.write_text(original, encoding="utf8")

    def check(**kw):
        return inspect_file(Path("shop.py"), "coupon", "price", root=tmp_path, **kw)

    ready = check()
    assert ready["state"] == "AWAITING_APPROVAL" and ready["line"] == 5
    assert ready["witness"]["amount"] == 10000
    assert "# unchanged" in ready["diff"]
    assert not list(tmp_path.glob("*.patch"))
    f.write_text(original + "# new version\n")
    with pytest.raises(Conflict):
        check(approval=ready["proposal_id"], output=Path("old.patch"))
    assert not list(tmp_path.glob("*.patch"))
    f.write_text(original)
    output = tmp_path / "candidate.patch"
    done = check(approval=ready["proposal_id"], output=output)
    assert done["state"] == "EXPORTED" and f.read_text() == original
    if shutil.which("git"):
        subprocess.run(["git", "apply", "--check", "candidate.patch"], cwd=tmp_path, check=True)
        subprocess.run(["git", "apply", "candidate.patch"], cwd=tmp_path, check=True)
        assert f.read_text() == original.replace("分 >", "分 >=")


@pytest.mark.parametrize(
    "expr",
    [
        "def f(a): return other(a)",
        "def f(a,b): return a-1 if a>1 else a",
        "def f(a): return a-1 if a>foo() else a",
        "def f(a): return a-1 if a>1 else b",
        "def f(a): return a-1 if a>True else a",
        "@hot\ndef f(a):return a-1 if a>1 else a",
        "def f(a): return a-1 if a>1 else a\ndef f(b):return b",
        "def f(a):return a",
    ],
)
def test_unsupported_ast(expr):
    with pytest.raises(ValueError):
        extract(expr, "f")


def test_relative_path_only(tmp_path: Path):
    p = tmp_path / "file.py"
    p.write_text("pass\n")
    (tmp_path / "alias.py").symlink_to(p)
    for path in (p, Path("../file.py"), Path("alias.py"), Path(".env"), Path("log.xml")):
        with pytest.raises(ValueError):
            inspect_file(path, "coupon", "f", root=tmp_path)


def test_session_and_api_flow(tmp_path, service):
    app = create_app(tmp_path, service=service)
    api = "/api/reviews"
    headers = {"X-CodePilot": "workbench"}
    req = {"case_id": "sparse", "request_id": "req-sparse-abc"}
    with TestClient(app) as browser:
        assert browser.get("/api/health").json()["ok"]
        catalog = browser.get("/api/catalog")
        assert catalog.status_code == 200
        assert len(catalog.json()["cases"]) == 14 and "probes" not in catalog.text
        assert browser.post(api, json=req).status_code == 403
        assert (
            browser.post(
                api, json=req, headers=headers | {"origin": "https://unrelated.example"}
            ).status_code
            == 403
        )
        assert (
            browser.post(api, json=req | {"path": "input.py"}, headers=headers).status_code == 422
        )
        response = browser.post(api, json=req, headers=headers)
        assert response.status_code == 202
        row = response.json()
        assert "owner" not in row
        assert browser.post(api, json=req, headers=headers).json()["id"] == row["id"]
        detail = api + "/" + row["id"]
        proposal = row["data"]["options"][1]["id"]
        decision = {"revision": row["revision"], "proposal_id": proposal, "approve": True}
        assert (
            browser.post(
                detail + "/decision", json=decision | {"revision": 1}, headers=headers
            ).status_code
            == 409
        )
        assert (
            browser.post(
                detail + "/decision", json=decision | {"approve": "yes"}, headers=headers
            ).status_code
            == 422
        )
        assert (
            browser.post(detail + "/decision", json=decision, headers=headers).json()["state"]
            == "REJECTED"
        )
        assert browser.get(detail).json()["data"]["grade"]["reason"] == "PROBE_FAILED"
        assert browser.get(api).json()[0]["state"] == "REJECTED"
        assert "PROBE_FAILED" in browser.get(detail + "/report").text
        assert (
            browser.get("/api/search?q=包邮&domain=shipping&as_of=2026-12-15").json()[0]
            == "SHP-49@2026.11"
        )
        assert browser.get("/api/benchmarks").json()["repair"]["summary"]["candidate_pairs"] == 55
        browser.cookies.clear()
        assert browser.get(api).json() == []
        assert browser.get(detail).status_code == 404
        assert browser.get(detail + "/report").status_code == 404
        assert browser.post(detail + "/cancel", headers=headers, json={}).status_code == 404
        assert (
            browser.post(detail + "/decision", headers=headers, json=decision).status_code == 404
        )


def test_same_input_different_versions(tmp_path, service):
    from codepilot.api import create_app

    with TestClient(create_app(tmp_path, service=service)) as browser:
        r = browser.post(
            "/api/reviews",
            json={"case_id": "coupon", "request_id": "compare-rule"},
            headers={"X-CodePilot": "workbench"},
        ).json()
        detail = "/api/reviews/" + r["id"]
        diff = browser.get(detail + "/versions").json()
        assert [(a["verdict"], a["value"]) for a in diff] == [
            ("REVIEW_TEST", 10000),
            ("FIX_CODE", 9000),
        ]
        assert browser.get(detail).json() == r
        with browser.stream("GET", detail + "/events") as stream:
            assert stream.headers["content-type"].startswith("text/event-stream")
            lines = list(stream.iter_lines())
            assert lines[0].startswith("id: 2-")
            assert "AWAITING_APPROVAL" in lines[1]
        browser.cookies.clear()
        assert browser.get(detail + "/versions").status_code == 404
        assert browser.get(detail + "/events").status_code == 404
