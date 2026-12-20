"""评审状态持久化。数据库事务只覆盖状态提交，耗时的测试和推理在事务外。"""

from __future__ import annotations

import copy
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import (
    JSON,
    Column,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    UniqueConstraint,
    create_engine,
    event,
    insert,
    select,
    update,
)
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import IntegrityError

metadata = MetaData()
table = Table(
    "cp_reviews",
    metadata,
    Column("id", String(32), primary_key=True),
    Column("owner", String(64), nullable=False),
    Column("request_id", String(80), nullable=False),
    Column("case_id", String(50), nullable=False),
    Column("state", String(32), nullable=False),
    Column("revision", Integer, nullable=False),
    Column("created_at", String(40), nullable=False),
    Column("updated_at", String(40), nullable=False),
    Column("data", JSON, nullable=False),
    UniqueConstraint("owner", "request_id", name="uq_cp_request"),
)
Index("cp_owner_created", table.c.owner, table.c.created_at)
RUNNING = ("ANALYZING", "VERIFYING")
TERMINAL = (
    "VERIFIED",
    "REJECTED",
    "CANCELLED",
    "FAILED",
    "STALE",
    "BLOCKED",
    "REVIEW_TEST",
    "REVIEW_COVERAGE",
    "PASSED",
    "DECLINED",
)
NEXT = {
    "ANALYZING": {
        "AWAITING_APPROVAL",
        "BLOCKED",
        "REVIEW_TEST",
        "REVIEW_COVERAGE",
        "PASSED",
        "FAILED",
        "CANCELLED",
    },
    "AWAITING_APPROVAL": {"DECLINED", "CANCELLED", "STALE", "VERIFYING"},
    "VERIFYING": {"VERIFIED", "REJECTED", "FAILED", "CANCELLED", "STALE"},
}


class Conflict(RuntimeError):
    """输入版本或决策状态已变化。调用方应重新获取当前记录。"""


def timestamp() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def make_engine(base: Path, url: str | None = None) -> Engine:
    base.mkdir(mode=0o700, exist_ok=True, parents=True)
    if url:
        if not url.startswith("postgresql+psycopg://"):
            raise ValueError("外部存储仅支持 postgresql+psycopg")
        return create_engine(url, pool_pre_ping=True, hide_parameters=True)
    engine = create_engine(
        URL.create("sqlite", database=str(base / "reviews.sqlite3")),
        connect_args={"check_same_thread": False, "timeout": 10},
        hide_parameters=True,
    )

    @event.listens_for(engine, "connect")
    def pragmas(dbapi_connection, connection_record):
        dbapi_connection.execute("pragma journal_mode=WAL")
        dbapi_connection.execute("pragma foreign_keys=ON")

    return engine


class ReviewStore:
    def __init__(self, engine: Engine):
        self.engine = engine
        metadata.create_all(engine)

    def read(self, owner: str, ident: str) -> dict:
        with self.engine.connect() as db:
            row = (
                db.execute(select(table).where(table.c.id == ident, table.c.owner == owner))
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise KeyError("没有找到当前用户的评审")
            return dict(row)

    def list(self, owner: str, limit: int = 40) -> list[dict]:
        with self.engine.connect() as db:
            stmt = (
                select(
                    table.c.id,
                    table.c.case_id,
                    table.c.state,
                    table.c.revision,
                    table.c.created_at,
                    table.c.updated_at,
                )
                .where(table.c.owner == owner)
                .order_by(table.c.created_at.desc(), table.c.id.desc())
                .limit(min(200, max(1, limit)))
            )
            return [dict(r) for r in db.execute(stmt).mappings()]

    def create(
        self, owner: str, request_id: str, ident: str, case_id: str, data: dict
    ) -> tuple[dict, bool]:
        now = timestamp()
        row = {
            "owner": owner,
            "request_id": request_id,
            "id": ident,
            "case_id": case_id,
            "revision": 1,
            "state": "ANALYZING",
            "created_at": now,
            "updated_at": now,
            "data": {**data, "events": [{"state": "ANALYZING", "at": now, "seq": 1}]},
        }
        try:
            with self.engine.begin() as db:
                db.execute(insert(table).values(**row))
        except IntegrityError:
            with self.engine.connect() as db:
                previous = (
                    db.execute(
                        select(table).where(
                            table.c.owner == owner, table.c.request_id == request_id
                        )
                    )
                    .mappings()
                    .one_or_none()
                )
            if previous is None:
                raise
            if previous["case_id"] != case_id or previous["data"]["mode"] != data["mode"]:
                raise Conflict("相同请求编号对应了不同案例或模式") from None
            return dict(previous), False
        return row, True

    def transition(self, record: dict, state: str, **changes: object) -> dict:
        """比较版本和旧状态。两个客户端同时批准，只能有一个取得复验资格。"""
        if state not in NEXT.get(record["state"], set()):
            raise Conflict("当前状态不允许这项操作")
        now = timestamp()
        rev = record["revision"] + 1
        data = copy.deepcopy(record["data"])
        data.update(changes)
        data["events"].append({"state": state, "at": now, "seq": rev})
        stmt = (
            update(table)
            .where(
                table.c.id == record["id"],
                table.c.owner == record["owner"],
                table.c.revision == record["revision"],
                table.c.state == record["state"],
            )
            .values(revision=rev, updated_at=now, state=state, data=data)
        )
        with self.engine.begin() as db:
            if db.execute(stmt).rowcount != 1:
                raise Conflict("另一个请求已更新评审，请刷新")
        return {**record, "state": state, "revision": rev, "updated_at": now, "data": data}

    def recover(self, owner: str, ident: str, revision: int) -> dict:
        """仅供操作员确认原进程已退出后调用。中断的补丁不自动重放。"""
        row = self.read(owner, ident)
        if row["revision"] != revision or row["state"] not in RUNNING:
            raise Conflict("状态已变化或任务无需恢复")
        return self.transition(row, "FAILED", error="PROCESS_INTERRUPTED")


def public(record: dict) -> dict:
    return {k: v for k, v in record.items() if k not in ("owner", "request_id")}
