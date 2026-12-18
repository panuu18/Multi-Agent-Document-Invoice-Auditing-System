"""FastAPI application factory with Hexagonal DI lifespan, Request-ID middleware, and RFC 7807 errors."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from invoice_auditor.application.services.audit_service import AuditService
from invoice_auditor.config import Settings, get_settings
from invoice_auditor.infrastructure.runtime import runtime_context
from invoice_auditor.interfaces.api.routes import router


def create_app(
    settings_override: Settings | None = None,
    extract_llm: Any | None = None,
    compliance_llm: Any | None = None,
    auditor_llm: Any | None = None,
    demo_mode: bool | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings = settings_override or get_settings()
        async with runtime_context(
            settings=settings,
            extract_llm=extract_llm,
            compliance_llm=compliance_llm,
            auditor_llm=auditor_llm,
            demo_mode=demo_mode,
        ) as ctx:
            app.state.settings = ctx["settings"]
            app.state.repo = ctx["repo"]
            app.state.storage = ctx["storage"]
            app.state.policy_store = ctx["policy_store"]
            app.state.checkpointer = ctx["checkpointer"]
            app.state.graph = ctx["graph"]
            app.state.lock_mgr = ctx["lock_mgr"]
            app.state.event_bus = ctx["event_bus"]
            app.state.audit_service = AuditService(
                settings=ctx["settings"],
                repo=ctx["repo"],
                storage=ctx["storage"],
                graph=ctx["graph"],
                lock_mgr=ctx["lock_mgr"],
                event_bus=ctx["event_bus"],
                arq_pool=ctx["arq_pool"],
            )
            yield

    app = FastAPI(
        title="Multi-Agent Document & Invoice Auditing System",
        version="0.2.0",
        lifespan=lifespan,
    )

    cfg = settings_override or get_settings()
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.parsed_cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def request_id_middleware(request: Request, call_next: Any):
        req_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        request.state.request_id = req_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = req_id
        return response

    @app.exception_handler(HTTPException)
    async def problem_json_handler(request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "type": f"https://httpstatuses.com/{exc.status_code}",
                "title": "Request Error",
                "status": exc.status_code,
                "detail": exc.detail,
                "instance": str(request.url.path),
                "request_id": getattr(request.state, "request_id", None),
            },
            media_type="application/problem+json",
            headers=exc.headers or {},
        )

    app.include_router(router)
    return app


app = create_app()
