"""在新建临时 PostgreSQL 库内练习版本竞争、查询隔离和 pgvector，不连接个人数据库。"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

from codepilot.catalog import Catalog
from codepilot.search import RuleSearch
from codepilot.store import make_engine

from .retrieve import HERE


def main():
    import pgserver
    import psycopg

    p = argparse.ArgumentParser()
    p.add_argument("--encoder", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    rules = Catalog.load().rules
    day = date(2026, 12, 15)
    examples = json.loads((HERE / "results/retrieval.json").read_text(encoding="utf-8"))["rows"]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        server = pgserver.get_server(root / "data", cleanup_mode="delete")
        try:
            uri = server.get_uri()
            with psycopg.connect(uri) as db:
                db.execute("CREATE EXTENSION vector")
                version = db.execute("SHOW server_version").fetchall()[0][0]
                vector = db.execute(
                    "SELECT extversion FROM pg_extension WHERE extname='vector'"
                ).fetchall()[0][0]
            url = uri.replace("postgresql://", "postgresql+psycopg://", 1)
            post = make_engine(root, url)
            file = make_engine(root)
            try:
                stores = [RuleSearch(e, args.encoder) for e in (post, file)]
                out = {}
                for store in stores:
                    results = [
                        [r.ref for r in store.search(rules, s["query"], s["domain"], day)]
                        for s in examples
                    ]
                    out[store.method] = {
                        "n": len(results),
                        "matched": sum(
                            x == r["rrf"] for x, r in zip(results, examples, strict=True)
                        ),
                    }
                first = RuleSearch(post, args.encoder)
                again = first.search(rules, "冬季满减券门槛", "coupon", day)
                if not again or again[0].ref != "CPN-100@2026.12":
                    raise RuntimeError("持久向量回读异常")
            finally:
                post.dispose()
                file.dispose()
            env = {
                "CP_TEST_DATABASE": url,
                "PATH": os.environ["PATH"],
                "PYTHONUTF8": "1",
                "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            }
            cmd = [
                sys.executable,
                "-B",
                "-m",
                "pytest",
                "-q",
                "quality/test_lifecycle.py",
                "quality/test_endpoints.py::test_session_and_api_flow",
            ]
            run = subprocess.run(
                cmd, env=env, capture_output=True, text=True, timeout=180, check=False
            )
            if run.returncode:
                print(run.stdout[-1600:])
                print(run.stderr[-300:])
                raise SystemExit(run.returncode)
            stats = {
                "postgres": version,
                "pgvector": vector,
                "tests": run.stdout.splitlines()[-1],
                "retrieval": out,
            }
            args.out.write_text(
                json.dumps(stats, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print(stats)
            assert all(v["n"] == v["matched"] for v in out.values())
        finally:
            server.cleanup()


if __name__ == "__main__":
    main()
