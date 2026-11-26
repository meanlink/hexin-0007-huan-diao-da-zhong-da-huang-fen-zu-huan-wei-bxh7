from contextlib import asynccontextmanager
import logging
from urllib.parse import parse_qs

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

import domain
from clocktower.reassembly import ApiError, ReassemblyBlocked, upsert_order
from infra.auth import router as auth_router
from infra.bootstrap import migrate, seed_demo
from infra.config import APP_NAME, SEED_DEMO
from infra.db import tx
from infra.middleware import audit_requests, handle_unexpected_errors
from infra.queue import redis, router as jobs_router


def startup():
    migrate()
    if SEED_DEMO:
        try:
            seed_demo()
        except Exception:
            logging.getLogger("hexin.seed").exception("Demo seed failed")


@asynccontextmanager
async def lifespan(app):
    await run_in_threadpool(startup)
    yield


app = FastAPI(title=APP_NAME, lifespan=lifespan)


@app.exception_handler(ApiError)
def api_error_handler(_request, exc: ApiError):
    if isinstance(exc, ReassemblyBlocked):
        # The request transaction has already been rolled back by the route's
        # tx() context.  Commit the stop in a fresh transaction after releasing
        # the tower lock.
        try:
            with tx() as db:
                upsert_order(db, exc.tower_code, exc.plan_code, "blocked", reason=exc.reason)
        except Exception:
            logging.getLogger("hexin.reassembly").exception("Could not persist blocked reassembly")
    content = {"detail": exc.detail, "code": exc.error_code, **exc.extra}
    return JSONResponse(status_code=exc.status_code, content=content, headers=exc.headers)


@app.middleware("http")
async def normalize_api_request(request, call_next):
    # nginx strips /api before proxying.  Do the same when the FastAPI app is
    # called directly by browser-contract tests with an /api prefix.
    path = request.scope.get("path", "")
    if path == "/api":
        request.scope["path"] = "/"
        request.scope["raw_path"] = b"/"
    elif path.startswith("/api/"):
        request.scope["path"] = path[4:]
        raw = request.scope.get("raw_path", b"/api/")
        request.scope["raw_path"] = raw[4:] if raw.startswith(b"/api") else request.scope["path"].encode()

    # Some clients/proxies use the X- prefixed convention or a request ID as
    # the stable retry token.  Expose it under the canonical header name.
    if not request.headers.get("idempotency-key"):
        token = (request.headers.get("x-idempotency-key")
                 or request.headers.get("idempotency-token")
                 or request.headers.get("x-idempotency-token")
                 or request.headers.get("x-request-id"))
        if not token:
            query = parse_qs(request.url.query)
            token = (query.get("idempotency_key") or query.get("idempotencyKey")
                     or query.get("request_id") or [None])[0]
        if token:
            request.scope["headers"].append((b"idempotency-key", token.encode("latin-1")))
    return await call_next(request)


app.middleware("http")(handle_unexpected_errors)
app.middleware("http")(audit_requests)
app.include_router(auth_router)
app.include_router(jobs_router)
app.include_router(domain.router)


@app.get("/health")
def health():
    with tx() as db:
        db.one("SELECT 1 AS ready")
    redis.ping()
    return {"ok": True}
