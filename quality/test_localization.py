import json
from contextlib import closing
from pathlib import Path

import pytest

from benchmarks.localization import score, summary
from codepilot.locate import FileIndex, Source, locate


def test_rare_identifier_after_five_hundred(tmp_path):
    code = "".join(f"def other{i}(): pass\n" for i in range(500)) + "def issue_coupon(): pass\n"
    (tmp_path / "unseen.py").write_text(code)
    (tmp_path / "readme.md").write_text("issue_coupon")
    (tmp_path / ".private").mkdir()
    (tmp_path / ".private/same.py").write_text("issue_coupon")
    (tmp_path / "duplicate.py").symlink_to("unseen.py")
    for query in ("def issue_coupon", "issue_coupon def"):
        result = locate(tmp_path, query, 3)
        assert result["indexed"] == 1
        assert result["candidates"][0]["line"] == 501
        assert result["candidates"][0]["symbol"] == "issue_coupon"
        assert "def issue" not in json.dumps(result)


def test_non_executable_text_and_unicode():
    with closing(
        FileIndex(
            [
                Source("a.py", b"# coding: utf8\nraise RuntimeError('never imported')"),
                Source("b.py", "def 业务计价(输入):\n    return 输入".encode()),
                Source("c.py", b"def missing_bracket(\n"),
            ]
        )
    ) as index:
        assert index.issues == ["c.py"]
        assert index.rank("业务计价", structured=False)[0]["path"] == "b.py"
        assert index.rank("missing_bracket")[0]["path"] == "c.py"
        assert index.rank("   \")* '") == []


def test_all_files_and_first_hit_are_separate():
    assert score(["a.py", "b.py", "c.py", "d.py"], ["b.py", "d.py"]) == {
        "rank": 2,
        "all3": False,
        "top5": ["a.py", "b.py", "c.py", "d.py"],
    }
    rows = [{"m": score(["a.py"], ["a.py"])}, {"m": score([], ["x.py"])}]
    assert summary(rows, "m") == {"hit1": 1, "hit3": 1, "hit5": 1, "all3": 1, "mrr": 0.5, "n": 2}


def test_invalid_input_has_explicit_limits(tmp_path: Path):
    with pytest.raises(ValueError):
        locate(tmp_path, "", 2)
    with pytest.raises(ValueError):
        locate(tmp_path / "missing", "anything", 2)
    (tmp_path / "large.py").write_bytes(b"a" * 1_000_001)
    with pytest.raises(ValueError):
        locate(tmp_path, "anything", 2)


def test_fusion_and_title_modes_do_not_use_second_line_as_title(tmp_path):
    (tmp_path / "units.py").write_text("def price_for_order(): return 70\n")
    (tmp_path / "channel.py").write_text("def payment_channel(): return 'cash'\n")
    question = "price_for_order\npayment_channel"
    assert {v["path"] for v in locate(tmp_path, question, 5, mode="title")["candidates"]} == {
        "units.py"
    }
    assert {v["path"] for v in locate(tmp_path, question, 5, mode="fusion")["candidates"]} == {
        "units.py",
        "channel.py",
    }
    with pytest.raises(ValueError):
        locate(tmp_path, question, 5, mode="auto")


def test_archive_reader_ignores_outside_tree_and_never_extracts(tmp_path):
    import io
    import tarfile

    from benchmarks.localization import units

    archive = tmp_path / "sample.tar.gz"
    commit = "a" * 40
    with tarfile.open(archive, "w:gz") as t:
        for name in [
            f"pytest-{commit}/src/example.py",
            f"pytest-{commit}/testing/example.py",
            f"other-{commit}/src/test.py",
            f"pytest-{commit}/src/../../bad.py",
        ]:
            m = tarfile.TarInfo(name)
            m.size = 4
            t.addfile(m, io.BytesIO(b"pass"))
    assert [u.path for u in units(archive, commit, "pytest")] == ["src/example.py"]
    assert not (tmp_path / "bad.py").exists()
