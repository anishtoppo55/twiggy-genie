"""ASGI entry point: REST API + MCP server (mounted at /mcp) in one FastAPI app."""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded

from app.config import get_settings
from app.policy import ErrorCode, PolicyError
from app.ratelimit import limiter

log = logging.getLogger("twiggy")

_STATUS_FOR_CODE = {
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.UNAUTHORIZED: 401,
    ErrorCode.INVALID_QUANTITY: 422,
    ErrorCode.VALIDATION_ERROR: 422,
}


def error_body(code: str, message: str, details: dict | None = None) -> dict:
    return {"ok": False, "error_code": code, "message": message, "details": details or {}}


def create_app() -> FastAPI:
    settings = get_settings()
    if len(settings.jwt_secret.encode()) < 32:
        log.warning("JWT_SECRET is shorter than 32 bytes; generate one with "
                    "`python -c \"import secrets; print(secrets.token_hex(32))\"`")

    from app.mcp_server import build_mcp_server, mcp_asgi_app

    mcp = build_mcp_server()
    mcp_app = mcp_asgi_app(mcp)  # must be built before session_manager is touched

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        from app.services.orders import ticker

        task = asyncio.create_task(ticker.run(), name="order-status-ticker")
        try:
            async with mcp.session_manager.run():
                yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    app = FastAPI(title="Twiggy Commerce API", version="0.1.0", lifespan=lifespan)
    app.state.mcp = mcp

    def default_genie():
        from app.agent.llm import LLMUnavailable, build_llm
        from app.agent.loop import Genie

        try:
            llm = build_llm()
        except LLMUnavailable:
            llm = None
        return Genie(llm, settings.mcp_url, settings.agent_max_tool_calls, settings.agent_turn_timeout_seconds)

    app.state.genie_factory = default_genie
    app.state.limiter = limiter

    @app.exception_handler(PolicyError)
    async def _policy_error(_: Request, exc: PolicyError) -> JSONResponse:
        return JSONResponse(error_body(exc.code, exc.message, exc.details),
                            status_code=_STATUS_FOR_CODE.get(exc.code, 409))

    @app.exception_handler(HTTPException)
    async def _http_error(_: Request, exc: HTTPException) -> JSONResponse:
        if isinstance(exc.detail, dict) and "error_code" in exc.detail:
            body = error_body(exc.detail["error_code"], exc.detail.get("message", ""), exc.detail.get("details"))
        else:
            body = error_body("HTTP_ERROR", str(exc.detail))
        return JSONResponse(body, status_code=exc.status_code, headers=getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [{"loc": list(e.get("loc", [])), "msg": e.get("msg", "")} for e in exc.errors()]
        return JSONResponse(error_body("VALIDATION_ERROR", "Invalid request", {"errors": errors}), status_code=422)

    @app.exception_handler(RateLimitExceeded)
    async def _rate_limited(_: Request, exc: RateLimitExceeded) -> JSONResponse:
        return JSONResponse(error_body("RATE_LIMITED", f"Rate limit exceeded: {exc.detail}"), status_code=429)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in settings.web_origin.split(",") if o.strip()],
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Last-Event-ID", "Mcp-Method", "Mcp-Name",
                       "Mcp-Protocol-Version", "Mcp-Session-Id"],
        expose_headers=["Mcp-Session-Id"],
    )

    from app.api import auth as auth_api
    from app.api import cart as cart_api
    from app.api import catalog as catalog_api
    from app.api import genie as genie_api
    from app.api import groups as groups_api
    from app.api import orders as orders_api

    app.include_router(auth_api.router)
    app.include_router(catalog_api.router)
    app.include_router(cart_api.router)
    app.include_router(orders_api.router)
    app.include_router(genie_api.router)
    app.include_router(groups_api.router)

    @app.get("/healthz", tags=["ops"])
    def healthz() -> dict:
        return {"status": "ok"}

    # Must be last: Mount("/") matches every path. Serves /mcp and the OAuth protected-resource metadata.
    app.mount("/", mcp_app)
    return app


app = create_app()
