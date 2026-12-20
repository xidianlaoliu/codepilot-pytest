"""只读本地问句，比较相同生效范围内的排名。"""

import argparse
import importlib.metadata as md
import json
import time
from datetime import date
from pathlib import Path

from codepilot.catalog import Catalog, digest
from codepilot.retrieval import rank_rules
from codepilot.semantic import MODEL_SHA, Encoder, fuse

HERE = Path(__file__).resolve().parent


def main():
    p = argparse.ArgumentParser()
    p.add_argument("encoder", type=Path)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    questions = json.loads((HERE / "queries.json").read_text("utf-8"))
    rules = Catalog.load().rules
    encoder = Encoder(args.encoder)
    as_of = date(2026, 12, 15)
    documents = encoder.encode([f"{r.title}。{r.description}" for r in rules])
    rows = []
    for domain, query, target in questions:
        t = time.perf_counter()
        lex = rank_rules(rules, query, domain, as_of, limit=10)
        split = time.perf_counter()
        vector = encoder.query(query)
        matches = sorted(
            [
                (i, float(documents[i] @ vector))
                for i, r in enumerate(rules)
                if r.domain == domain and r.from_date <= as_of < r.until
            ],
            key=lambda x: -x[1],
        )
        dense = [rules[i] for i, _ in matches]
        elapsed = time.perf_counter()
        rows.append(
            {
                "query": query,
                "domain": domain,
                "target": target,
                "bm25": [r.ref for r in lex],
                "dense": [r.ref for r in dense],
                "rrf": [r.ref for r in fuse(lex, dense)],
                "bm25_ms": round((split - t) * 1000, 3),
                "dense_ms": round((elapsed - split) * 1000, 3),
            }
        )
    summary = {}
    for k in ("bm25", "dense", "rrf"):
        ranks = [r[k].index(r["target"]) + 1 if r["target"] in r[k] else 0 for r in rows]
        summary[k] = {
            "n": len(rows),
            "hit1": ranks.count(1),
            "hit3": sum(0 < i <= 3 for i in ranks),
            "mrr": round(sum(1 / i for i in ranks if i) / len(rows), 4),
            "by_domain": {
                d: [
                    sum(r["domain"] == d and r[k][:1] == [r["target"]] for r in rows),
                    sum(r["domain"] == d for r in rows),
                ]
                for d in sorted({r["domain"] for r in rows})
            },
        }
    report = {
        "questions_hash": digest(questions),
        "rules_hash": digest([r.model_dump(mode="json") for r in rules]),
        "model_sha": MODEL_SHA,
        "as_of": str(as_of),
        "runtime": md.version("onnxruntime"),
        "summary": summary,
        "rows": rows,
    }
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(summary)


if __name__ == "__main__":
    main()
