"""同源本地工作台。仅允许内置案例、有限动作，浏览器无法指定仓库路径或提交任意代码。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import secrets
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__
from .catalog import Strict
from .export import markdown
from .search import RuleSearch
from .service import ReviewService
from .store import RUNNING, Conflict, public

ROOT = Path(__file__).resolve().parents[1]


class Start(Strict):
    case_id: str = Field(pattern=r"^[a-z0-9-]{1,49}$")
    request_id: str = Field(pattern=r"^[A-Za-z0-9_-]{8,80}$")


class Decide(Strict):
    revision: int = Field(gt=0, strict=True)
    proposal_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    approve: bool = Field(strict=True)


def _owner(request: Request, response: Response) -> str:
    # 随机浏览器标识只用于本机隔离。公网部署必须换成真实身份认证。
    token = request.cookies.get("cp_review", "")
    if not re.fullmatch("[a-f0-9]{64}", token):
        token = secrets.token_hex(32)
        response.set_cookie(
            "cp_review", token, httponly=True, samesite="strict", max_age=30 * 86400
        )
    return hashlib.sha256(token.encode()).hexdigest()


Owner = Annotated[str, Depends(_owner)]


def create_app(
    home: Path,
    *,
    database: str | None = None,
    frontend: Path | None = None,
    encoder: Path | None = None,
    mlx: Path | None = None,
    service: ReviewService | None = None,
) -> FastAPI:
    """新建服务。浏览器默认只用本地规则，不能启用云端付费请求。"""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        if service is None:
            engine.close()

    if service is not None:
        engine = service
    elif mlx is not None:
        # Metal 推理串行运行。同一设备不叠加多个模型推理，取消请求仍能并发进入。
        from .local_model import LocalModel

        engine = ReviewService(
            home, database=database, workers=1, transport=LocalModel(mlx), mode="mlx"
        )
    else:
        engine = ReviewService(home, database=database, workers=2)
    retrieval = RuleSearch(engine.store.engine, encoder)
    app = FastAPI(
        title="CodePilot Review",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"]
    )

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            if request.headers.get("x-codepilot") != "workbench" or (
                origin and origin != str(request.base_url).rstrip("/")
            ):
                return JSONResponse({"detail": "请从本机工作台执行操作"}, status_code=403)
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'"
        )
        return response

    @app.exception_handler(Conflict)
    async def conflicting(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(KeyError)
    async def missing(request, exc):
        return JSONResponse({"detail": "未找到当前用户的评审或案例"}, status_code=404)

    @app.get("/api/health")
    def health() -> dict:
        return {
            "ok": True,
            "version": __version__,
            "storage": engine.store.engine.dialect.name,
            "mode": engine.mode,
            "retrieval": retrieval.method,
        }

    @app.get("/api/catalog")
    def catalog(owner: Owner) -> dict:
        items = engine.catalog()
        return {
            "cases": [c.public() for c in items.cases],
            "rules": [r.model_dump(mode="json") | {"ref": r.ref} for r in items.rules],
            "mode": engine.mode,
            "retrieval": retrieval.method,
            "storage": engine.store.engine.dialect.name,
            "version": __version__,
        }

    @app.get("/api/search")
    def search(q: str, domain: Literal["coupon", "shipping", "points"], as_of: date) -> list[str]:
        return [r.ref for r in retrieval.search(engine.catalog().rules, q, domain, as_of)]

    @app.get("/api/reviews")
    def listing(owner: Owner) -> list[dict]:
        return engine.store.list(owner)

    @app.post("/api/reviews", status_code=202)
    def start(body: Start, owner: Owner) -> dict:
        return public(engine.start(owner, body.case_id, request_id=body.request_id))

    @app.get("/api/reviews/{ident}")
    def read(ident: str, owner: Owner) -> dict:
        return public(engine.read(owner, ident))

    @app.get("/api/reviews/{ident}/versions")
    def alternatives(ident: str, owner: Owner) -> list[dict]:
        return engine.compare_versions(owner, ident)

    @app.get("/api/reviews/{ident}/events")
    async def events(ident: str, owner: Owner, request: Request) -> StreamingResponse:
        # 先检查归属再建立事件流。断线只关闭订阅，工作线程仍由 RunManager 管理。
        first = await asyncio.to_thread(engine.read, owner, ident)

        async def changes():
            current = first
            previous = None
            while not await request.is_disconnected():
                payload = public(current)
                cursor = (current["revision"], len(current["data"].get("progress", [])))
                if cursor != previous:
                    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
                    yield f"id: {cursor[0]}-{cursor[1]}\ndata: {encoded}\n\n"
                    previous = cursor
                if current["state"] not in RUNNING:
                    return
                await asyncio.sleep(0.2)
                current = await asyncio.to_thread(engine.read, owner, ident)

        return StreamingResponse(
            changes(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
        )

    @app.post("/api/reviews/{ident}/decision")
    def decide(ident: str, body: Decide, owner: Owner) -> dict:
        return public(engine.decide(owner, ident, body.revision, body.proposal_id, body.approve))

    @app.post("/api/reviews/{ident}/cancel")
    def stop(ident: str, owner: Owner) -> dict:
        return public(engine.cancel(owner, ident))

    @app.get("/api/reviews/{ident}/report")
    def export(ident: str, owner: Owner) -> PlainTextResponse:
        row = engine.read(owner, ident)
        return PlainTextResponse(
            markdown(row),
            media_type="text/markdown",
            headers={
                "Content-Disposition": f'attachment; filename="codepilot-{row["id"][:10]}.md"'
            },
        )

    @app.get("/api/benchmarks")
    def benchmarks() -> dict:
        # 仅暴露收录的真实复演数据，不能读取任意路径。
        files = (
            "repair",
            "retrieval",
            "mlx-groups",
            "mlx-tools",
            "mlx-position",
            "mlx4-groups",
            "mlx4-tools",
            "mlx4-facts",
            "mlx4-freeform",
            "localization",
            "localization-xarray",
            "localization-sphinx",
        )
        result = {}
        for f in files:
            path = ROOT / "benchmarks" / "results" / (f + ".json")
            if path.is_file() and not path.is_symlink():
                data = json.loads(path.read_text(encoding="utf-8"))
                if "summary" in data:
                    result[f] = data
        if not result:
            raise HTTPException(status_code=404, detail="此版本没有随附评测记录")
        return result

    root = frontend or ROOT / "frontend" / "dist"
    if root.is_dir():
        app.mount("/", StaticFiles(directory=root, html=True), name="workbench")
    return app
