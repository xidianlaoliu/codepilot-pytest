import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from codepilot.pytest_probe import explain


def record(tmp_path, source):
    target = tmp_path / "test_shop.py"
    target.write_text(source, encoding="utf-8")
    report = tmp_path / "run.json"
    env = {
        "PATH": os.environ["PATH"],
        "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "PYTHONUTF8": "1",
    }
    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "pytest",
            "-q",
            "--tb=no",
            "-p",
            "no:cacheprovider",
            "-p",
            "codepilot.pytest_probe",
            "--cp-source=test_shop.py",
            "--cp-report=run.json",
            "test_shop.py",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env=env,
        timeout=20,
        check=False,
    )
    assert report.exists(), proc.stderr
    proof = hashlib.sha256(report.read_bytes()).hexdigest()
    assert proof in proc.stdout
    assert json.loads(report.read_text())["exit_code"] == proc.returncode
    return report, proof


@pytest.mark.parametrize(
    "body,expected,phase",
    [
        ("def test_problem(): assert 1==2", "ASSERTION", "call"),
        (
            "def test_problem(): raise ValueError('AssertionError: PRIVATE_INFO')",
            "RUNTIME",
            "call",
        ),
        ("import missing_demo_shop_package", "DEPENDENCY", "collect"),
        (
            "import pytest\n@pytest.fixture\ndef sample(): raise ValueError('PRIVATE_INFO')\ndef test_example(sample): pass",
            "FIXTURE",
            "setup",
        ),
        ("def test_problem():\n   ?", "COLLECTION", "collect"),
        (
            "import pytest\n@pytest.fixture\ndef sample():\n    yield 1\n    raise ValueError('PRIVATE_INFO')\ndef test_example(sample): pass",
            "FIXTURE",
            "teardown",
        ),
    ],
)
def test_structured_exception_route(tmp_path, body, expected, phase):
    path, proof = record(tmp_path, body)
    result = explain(path, proof, tmp_path)
    assert result["status"] == "ISSUES"
    assert result["findings"][0]["route"] == expected
    assert result["findings"][0]["stage"] == phase
    assert "PRIVATE_INFO" not in path.read_text()
    assert str(tmp_path) not in path.read_text()


@pytest.mark.parametrize(
    "body,status",
    [
        ("def test_ok():pass", "PASSED"),
        (
            "def test_ok():pass\ndef test_tmp():\n    import pytest\n    pytest.skip()",
            "INCOMPLETE",
        ),
        ("x=1", "INCOMPLETE"),
    ],
)
def test_no_tests_or_skips_are_incomplete(tmp_path, body, status):
    path, proof = record(tmp_path, body)
    assert explain(path, proof, tmp_path)["status"] == status


def test_stale_source_and_changed_record(tmp_path):
    path, proof = record(tmp_path, "def test_ok():pass")
    (tmp_path / "test_shop.py").write_text("x=1")
    with pytest.raises(ValueError, match="文件已经变化"):
        explain(path, proof, tmp_path)
    path.write_text("{}")
    with pytest.raises(ValueError, match="摘要不一致"):
        explain(path, proof, tmp_path)
