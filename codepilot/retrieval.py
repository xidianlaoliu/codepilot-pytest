"""中文规则搜索，检索结果只辅助定位，不替代按业务日精确选版。"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable
from contextlib import closing
from datetime import date

from .catalog import Rule


def _terms(text: str) -> list[str]:
    tokens = []
    for term in re.findall(r"[a-zA-Z0-9]+(?:-[0-9]+)?|[\u3400-\u9fff]+", text.lower()):
        if term[0].isascii():
            tokens.append(term)
        else:
            tokens.extend(term[i : i + 2] for i in range(len(term) - 1))
            if len(term) <= 2:
                tokens.extend(term)
    return list(dict.fromkeys(tokens))


def rank_rules(
    rules: Iterable[Rule], query: str, domain: str, as_of: date, limit: int = 3
) -> list[Rule]:
    candidates = [r for r in rules if r.domain == domain and r.from_date <= as_of < r.until]
    terms = _terms(query[:256])
    if not terms or not candidates:
        return []
    with closing(sqlite3.connect(":memory:")) as con:
        con.execute("create virtual table corpus using fts5(body)")
        con.executemany(
            "insert into corpus(rowid,body) values(?,?)",
            [
                (i + 1, " ".join(_terms(f"{r.id} {r.title} {r.description}")))
                for i, r in enumerate(candidates)
            ],
        )
        match = " OR ".join(f'"{term}"' for term in terms)
        rows = con.execute(
            "select rowid from corpus where corpus match ? order by bm25(corpus),rowid limit ?",
            (match, min(10, max(1, limit))),
        )
        return [candidates[row[0] - 1] for row in rows]
