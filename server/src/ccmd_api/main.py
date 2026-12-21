"""CCMD API entry point."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import os
from collections.abc import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.routing import Route

from . import __version__, handoffs, links, memory, oauth, remote_mcp, usage
from .config import Settings
from .db import apply_schema, make_pool
from .mirror import Mirror
from .outbox import relay_forever


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.check()
    mcp_manager: list = []  # filled below; the lifespan runs it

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
            async with mcp_manager[0].run():
                yield
        finally:
            if relay:
                relay.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await relay
            await pool.close()

    app = FastAPI(title="CCMD API", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    # Seams for tests: the two calls that leave the machine.
    app.state.fetch_client_metadata = oauth.fetch_client_metadata
    app.state.exchange_google_code = oauth.exchange_google_code

    @app.middleware("http")
    async def auth(request: Request, call_next):
        path = request.url.path
        if path.startswith("/h/"):
            # Handoff links carry their own secret; see links.py.
            return await call_next(request)
        sent = request.headers.get("authorization", "")
        sent = sent[7:].strip() if sent[:7].lower() == "bearer " else ""
        static_ok = bool(settings.api_token) and hmac.compare_digest(sent, settings.api_token)
        if not settings.public:
            # Local: optional static token, OAuth routes off.
            if path.startswith(("/oauth/", "/.well-known/")):
                return JSONResponse({"detail": "not found"}, status_code=404)
            if settings.api_token and path != "/healthz" and not static_ok:
                return JSONResponse({"detail": "missing or bad bearer token"}, status_code=401)
            return await call_next(request)
        # Public (reachable from the internet): sign-in pages are open, /mcp
        # takes OAuth tokens, everything else needs the static token. Without
        # Google settings there is no sign-in: only links and /healthz.
        if path.startswith(("/oauth/", "/.well-known/")):
            if not settings.oauth:
                return JSONResponse({"detail": "not found"}, status_code=404)
            return await call_next(request)
        if path == "/healthz":
            return await call_next(request)
        if path == "/mcp" and settings.oauth:
            ident = await oauth.verify_access_token(request, sent) if sent else None
            if ident:
                token = remote_mcp.caller.set((ident.agent, ident.email))
                try:
                    return await call_next(request)
                finally:
                    remote_mcp.caller.reset(token)
            if not static_ok:
                return oauth.unauthorized(settings, invalid=bool(sent))
            return await call_next(request)
        if not static_ok:
            return JSONResponse({"detail": "missing or bad bearer token"}, status_code=401)
        return await call_next(request)

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"ok": True, "version": __version__}

    app.include_router(links.router)  # before handoffs: /{hid}/links
    app.include_router(links.public_router)
    app.include_router(handoffs.router)
    app.include_router(memory.router)
    app.include_router(usage.router)
    app.include_router(oauth.router)
    _, manager = remote_mcp.build(app, settings)
    mcp_manager.append(manager)
    app.router.routes.append(
        Route("/mcp", remote_mcp.MCPEndpoint(manager), methods=["GET", "POST", "DELETE"]))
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
