"""只评估修复前源码内的文件召回，不运行上游仓库。不提供 hints、测试 diff 或补丁给索引。"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import tarfile
from contextlib import closing
from pathlib import Path, PurePosixPath

from codepilot.catalog import digest
from codepilot.locate import MAX_FILE, FileIndex, Source

REVISION = "c104f840cc67f8b6eec6f759ebc8b2693d585d4a"
DATA_SHA = "a45b1fe4e2f0c8390b2b2938ac83e92ed5979000856808f3679c07812e9e6dcd"
DATA_URL = f"https://huggingface.co/datasets/princeton-nlp/SWE-bench_Verified/resolve/{REVISION}/data/test-00000-of-00001.parquet"
REPOS = {
    "pytest": ("pytest-dev/pytest", 19),
    "xarray": ("pydata/xarray", 22),
    "sphinx": ("sphinx-doc/sphinx", 44),
}


def download(path: Path, url: str, allow: bool) -> None:
    if path.exists():
        return
    if not allow:
        raise ValueError("本地缺少材料。显式添加 --download 获取公开数据。")
    import httpx

    with httpx.stream("GET", url, timeout=45, follow_redirects=True) as r:
        r.raise_for_status()
        raw = bytearray()
        for chunk in r.iter_bytes():
            raw.extend(chunk)
            if len(raw) > 25_000_000:
                raise ValueError("归档过大")
    with path.open("xb") as out:
        out.write(raw)


def units(archive: Path, commit: str, project: str):
    folder = "src" if project == "pytest" else project
    total = 0
    with tarfile.open(archive, mode="r:gz") as tar:
        for member in tar:
            path = PurePosixPath(member.name)
            if (
                not member.isfile()
                or ".." in path.parts
                or path.is_absolute()
                or len(path.parts) < 3
                or path.parts[:2] != (f"{project}-{commit}", folder)
                or (project == "xarray" and "tests" in path.parts)
                or path.suffix != ".py"
            ):
                continue
            total += member.size
            if total > 40_000_000 or member.size > MAX_FILE:
                raise ValueError("索引输入过大")
            stream = tar.extractfile(member)
            if stream is None:
                raise ValueError("无法读取源文件")
            yield Source(str(PurePosixPath(*path.parts[1:])), stream.read())


def score(paths: list[str], targets: list[str]) -> dict:
    pos = [paths.index(path) + 1 if path in paths else None for path in targets]
    first = min((i for i in pos if i is not None), default=None)
    return {
        "rank": first,
        "all3": bool(targets) and all(i is not None and i <= 3 for i in pos),
        "top5": paths[:5],
    }


def summary(rows: list[dict], key: str) -> dict:
    ranked = [r[key] for r in rows]
    ranks = [r["rank"] or 0 for r in ranked]
    return {
        "n": len(rows),
        **{f"hit{k}": sum(0 < i <= k for i in ranks) for k in (1, 3, 5)},
        "all3": sum(r["all3"] for r in ranked),
        "mrr": round(sum(1 / i for i in ranks if i) / len(rows), 4),
    }


def evaluate(cache: Path, allow: bool, project: str) -> dict:
    repo, n = REPOS[project]
    import duckdb

    cache.mkdir(exist_ok=True, parents=True)
    dataset = cache / "verified.parquet"
    download(dataset, DATA_URL, allow)
    if hashlib.sha256(dataset.read_bytes()).hexdigest() != DATA_SHA:
        raise ValueError("公开数据集版本不匹配")
    db = duckdb.connect()
    tasks = db.execute(
        """SELECT instance_id,base_commit,problem_statement FROM read_parquet(?)
                       WHERE repo=? ORDER BY instance_id""",
        [str(dataset), repo],
    ).fetchall()
    assert len(tasks) == n
    folders = cache / f"{project}-archives"
    folders.mkdir(exist_ok=True)
    rows = []
    for name, commit, question in tasks:
        if not re.fullmatch("[0-9a-f]{40}", commit):
            raise ValueError("提交编号不合法")
        archive = folders / f"{commit}.tar.gz"
        download(archive, f"https://codeload.github.com/{repo}/tar.gz/{commit}", allow)
        with closing(FileIndex(units(archive, commit, project))) as index:
            if not index.hashes:
                raise ValueError("未找到 src 源码")
            rankings = {
                key: [v["path"] for v in ordered]
                for key, ordered in index.rankings(question).items()
            }
            # 排序完成后才读取参考补丁路径。文件命中是定位代理指标，不要求唯一正确修复。
            patch_row = db.execute(
                "select patch from read_parquet(?) where instance_id=?", [str(dataset), name]
            ).fetchone()
            if not patch_row:
                raise ValueError("缺少参考补丁")
            patch = patch_row[0]
            gold = sorted(set(re.findall(r"^diff --git a/([^\n]+?\.py) b/", patch, re.MULTILINE)))
            rows.append(
                {
                    "id": name,
                    "commit": commit,
                    "question_sha": digest(question),
                    "source_sha": digest(index.hashes),
                    "indexed": len(index.hashes),
                    "ast_fallback": len(index.issues),
                    "targets": gold,
                    **{k: score(v, gold) for k, v in rankings.items()},
                }
            )
    db.close()
    return {
        "revision": REVISION,
        "parquet_sha": DATA_SHA,
        "repo": repo,
        "summary": {
            key: summary(rows, key)
            for key in ("body_plain", "body_symbols", "title_plain", "title_symbols", "fusion")
        },
        "rows": rows,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--cache", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--download", action="store_true")
    p.add_argument("--project", choices=list(REPOS), default="pytest")
    args = p.parse_args()
    result = evaluate(args.cache, args.download, args.project)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(result["summary"])
