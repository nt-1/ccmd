"""CCMD API entry point."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import os
from collections.abc import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import __version__, handoffs, memory, usage
from .config import Settings
from .db import apply_schema, make_pool
from .mirror import Mirror
from .outbox import relay_forever


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        pool = make_pool(settings.database_url)
        await pool.open(wait=True, timeout=30)
        await apply_schema(pool)
        app.state.pool = pool
        app.state.mirror = Mirror(settings.memory_dir)
        relay = (
            asyncio.create_task(relay_forever(pool, settings.kafka_bootstrap))
            if settings.kafka_bootstrap else None
        )
        try:
            yield
        finally:
            if relay:
                relay.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await relay
            await pool.close()

    app = FastAPI(title="CCMD API", version=__version__, lifespan=lifespan)

    @app.middleware("http")
    async def auth(request: Request, call_next):
        # Optional bearer token. Local use can run without one; anything
        # reachable from outside the machine must set CCMD_API_TOKEN.
        if settings.api_token and request.url.path != "/healthz":
            sent = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
            if not hmac.compare_digest(sent, settings.api_token):
                return JSONResponse({"detail": "missing or bad bearer token"}, status_code=401)
        return await call_next(request)

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"ok": True, "version": __version__}

    app.include_router(handoffs.router)
    app.include_router(memory.router)
    app.include_router(usage.router)
    return app


def run() -> None:
    import uvicorn

    uvicorn.run(
        "ccmd_api.main:create_app",
        factory=True,
        host=os.environ.get("CCMD_HOST", "127.0.0.1"),
        # CCMD_PORT inside the container; CCMD_API_PORT (from .env) when run
        # from source with `make api`.
        port=int(os.environ.get("CCMD_PORT") or os.environ.get("CCMD_API_PORT") or "8787"),
    )
