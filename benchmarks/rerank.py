"""在固定文件候选内评测跨编码器，绝不把评测标签或开发者改动发给模型。"""

import argparse
import hashlib
import json
import statistics
import time
from pathlib import Path

from codepilot.catalog import digest
from codepilot.locate import source_text, tokens

from .localization import DATA_SHA, REPOS, score, units
from .retrieve import HERE


def passage(path: str, source: str, query: str) -> str:
    keys = set(tokens(query))
    lines = source.splitlines()
    windows = ["\n".join(lines[i : i + 18]) for i in range(0, len(lines), 9)]
    return path + "\n" + max(windows, key=lambda text: len(set(tokens(text)) & keys), default="")


class Reranker:
    def __init__(self, directory: Path):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        meta = json.loads((HERE.parent / "scripts" / "models.json").read_text(encoding="utf-8"))[
            "cross"
        ]
        for file in ("onnx/model.onnx", "tokenizer.json"):
            with (directory / file).open("rb") as src:
                if (
                    hashlib.file_digest(src, "sha256").hexdigest()
                    != meta["files"][file]["sha256"]
                ):
                    raise ValueError("重排器版本不符")
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        self.model = ort.InferenceSession(
            str(directory / "onnx/model.onnx"),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        self.tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=384)
        self.tokenizer.enable_padding()
        self.revision = meta["revision"]

    def predict(self, query: str, docs: list[str]) -> list[float]:
        import numpy as np

        if not docs:
            return []
        batch = self.tokenizer.encode_batch([(query, d) for d in docs])
        data = {
            "input_ids": np.array([x.ids for x in batch], dtype=np.int64),
            "attention_mask": np.array([x.attention_mask for x in batch], dtype=np.int64),
            "token_type_ids": np.array([x.type_ids for x in batch], dtype=np.int64),
        }
        return [
            float(row[0])
            for row in self.model.run(
                None, {k.name: data[k.name] for k in self.model.get_inputs()}
            )[0]
        ]


def evaluate(cache: Path, weights: Path) -> dict:
    import duckdb

    model = Reranker(weights)
    data = cache / "verified.parquet"
    if hashlib.sha256(data.read_bytes()).hexdigest() != DATA_SHA:
        raise ValueError("版本不同")
    tasks = dict(
        duckdb.execute(
            "select instance_id,problem_statement from read_parquet(?)", [str(data)]
        ).fetchall()
    )
    rows = []
    for project, (repo, _) in REPOS.items():
        name = "localization" + ("" if project == "pytest" else "-" + project)
        part = json.loads((HERE / "results" / (name + ".json")).read_text("utf-8"))
        for sample in part["rows"]:
            ident = sample["id"]
            query = tasks[ident].splitlines()[0]
            paths = sample["title_symbols"]["top5"]
            commit = sample["commit"]
            source = {
                s.path: s.raw
                for s in units(
                    cache / (project + "-archives") / (commit + ".tar.gz"), commit, project
                )
            }
            hashes = {k: hashlib.sha256(v).hexdigest() for k, v in source.items()}
            if digest(hashes) != sample["source_sha"]:
                raise ValueError("修复前版本不符")
            then = time.perf_counter()
            scores = model.predict(
                query, [passage(f, source_text(source[f]), query) for f in paths]
            )
            ranked = [
                path for _, path in sorted(zip(scores, paths, strict=True), key=lambda p: -p[0])
            ]
            ms = round((time.perf_counter() - then) * 1000, 3)
            gold = sample["targets"]
            rows.append(
                {
                    "id": ident,
                    "repo": repo,
                    "top5_before": paths,
                    "top5_after": ranked,
                    "logits": [round(s, 5) for s in scores],
                    "before": score(paths, gold)["rank"],
                    "after": score(ranked, gold)["rank"],
                    "all3": score(ranked, gold)["all3"],
                    "elapsed_ms": ms,
                }
            )

    def hit(r, key, n):
        return 0 < (r[key] or 0) <= n

    def summarize(subset):
        return {
            "n": len(subset),
            "before_1": sum(hit(r, "before", 1) for r in subset),
            "after_1": sum(hit(r, "after", 1) for r in subset),
            "before_3": sum(hit(r, "before", 3) for r in subset),
            "after_3": sum(hit(r, "after", 3) for r in subset),
            "after_all3": sum(r["all3"] for r in subset),
            "lost": sum(hit(r, "before", 3) and not hit(r, "after", 3) for r in subset),
            "gained": sum(not hit(r, "before", 3) and hit(r, "after", 3) for r in subset),
            "p50_ms": round(statistics.median(r["elapsed_ms"] for r in subset), 2),
        }

    return {
        "model_revision": model.revision,
        "summary": summarize(rows),
        "by_repo": {
            r: summarize([item for item in rows if item["repo"] == r]) for r, _n in REPOS.values()
        },
        "rows": rows,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--cache", type=Path, required=True)
    p.add_argument("--weights", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    result = evaluate(args.cache, args.weights)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(result["summary"], result["by_repo"])
