"""本地语义检索和可选 pgvector 实现。授权、活动版本与人工审批始终由业务层控制。"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from threading import Lock
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine

from .catalog import Rule, digest
from .retrieval import rank_rules
from .semantic import MODEL_SHA, Encoder, fuse


def _document(rule: Rule) -> str:
    return f"{rule.title}。{rule.description}"


class RuleSearch:
    """默认 FTS5。显式提供模型后才使用本地 BGE 与 RRF，不读取用户项目。"""

    def __init__(self, engine: Engine, model: Path | None = None):
        self.engine = engine
        self.encoder = Encoder(model) if model is not None else None
        self._index: tuple[str, Any] | None = None
        self._lock = Lock()
        self.method = "bm25"
        if self.encoder:
            self.method = "rrf"
            if self.engine.dialect.name == "postgresql":
                with self.engine.begin() as db:
                    ext = db.execute(
                        text("select extversion from pg_extension where extname='vector'")
                    ).scalar()
                    if not ext:
                        raise ValueError(
                            "选用 PostgreSQL 向量检索时，请先由库管理员启用 vector 扩展"
                        )
                    db.execute(
                        text("""create table if not exists cp_rule_vectors (
                        batch varchar(64) not null,ref varchar(96) not null,
                        domain varchar(32) not null,starts date not null,ends date not null,
                        embedding vector(512) not null,primary key (batch,ref))""")
                    )
                self.method = "rrf-pgvector"

    def _prepare(self, rules: tuple[Rule, ...]) -> tuple[str, Any]:
        if self.encoder is None:
            raise ValueError("没有配置编码器")
        batch = digest([MODEL_SHA, [r.model_dump(mode="json") for r in rules]])
        if self._index is not None and self._index[0] == batch:
            return self._index
        if self.method == "rrf-pgvector":
            with self.engine.connect() as db:
                existing = db.execute(
                    text("select count(*) from cp_rule_vectors where batch=:b"), {"b": batch}
                ).scalar()
            if existing == len(rules):
                self._index = (batch, None)
                return self._index
        vectors = self.encoder.encode([_document(r) for r in rules])
        if self.method == "rrf-pgvector":
            with self.engine.begin() as db:
                db.execute(
                    text("""insert into cp_rule_vectors(batch,ref,domain,starts,ends,embedding)
                   values(:batch,:ref,:domain,:start,:end,cast(:vec as vector))
                   on conflict (batch,ref) do nothing"""),
                    [
                        {
                            "batch": batch,
                            "ref": r.ref,
                            "domain": r.domain,
                            "start": r.from_date,
                            "end": r.until,
                            "vec": str(v.tolist()),
                        }
                        for r, v in zip(rules, vectors, strict=True)
                    ],
                )
        self._index = (batch, vectors)
        return self._index

    def search(self, rules: tuple[Rule, ...], query: str, domain: str, day: date) -> list[Rule]:
        lexical = rank_rules(rules, query, domain, day, limit=10)
        if self.encoder is None or not query.strip() or not rules:
            return lexical
        with self._lock:
            batch, vectors = self._prepare(rules)
            vector = self.encoder.query(query[:256])
        if self.method == "rrf-pgvector":
            with self.engine.connect() as db:
                refs = (
                    db.execute(
                        text("""select ref from cp_rule_vectors
                    where batch=:b and domain=:d and starts<=:day and :day<ends
                    order by embedding <=> cast(:q as vector),ref limit 10"""),
                        {"b": batch, "d": domain, "day": day, "q": str(vector.tolist())},
                    )
                    .scalars()
                    .all()
                )
            lookup = {
                r.ref: r for r in rules if r.domain == domain and r.from_date <= day < r.until
            }
            semantic = [lookup[ref] for ref in refs if ref in lookup]
        else:
            ranked = sorted(
                [
                    (float(vectors[i] @ vector), r)
                    for i, r in enumerate(rules)
                    if r.domain == domain and r.from_date <= day < r.until
                ],
                key=lambda x: (-x[0], x[1].ref),
            )
            semantic = [r for _, r in ranked[:10]]
        return fuse(lexical, semantic)[:10]
