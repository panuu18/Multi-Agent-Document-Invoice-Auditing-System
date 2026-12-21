"""FastAPI /api/v1 router with JWT AuthN, RBAC, SoD, SSE streaming, and legacy aliases."""

from __future__ import annotations

import asyncio
import json
from typing import Any, cast

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse

from invoice_auditor.application.services.audit_service import AuditService
from invoice_auditor.domain.models import DevTokenRequest, ResumeRequest, Role, UserClaims
from invoice_auditor.infrastructure.auth.oidc_jwt import (
    create_dev_token,
    require_roles,
)

router = APIRouter()

_READ_ROLES = (
    Role.AP_CLERK,
    Role.FINANCE_REVIEWER,
    Role.VP_FINANCE,
    Role.AUDITOR_READONLY,
    Role.ADMIN,
)
_UPLOAD_ROLES = (Role.AP_CLERK, Role.FINANCE_REVIEWER, Role.VP_FINANCE)
_REVIEW_ROLES = (Role.FINANCE_REVIEWER, Role.VP_FINANCE)


def _svc(request: Request) -> AuditService:
    return cast(AuditService, request.app.state.audit_service)


@router.get("/health/live")
async def health_live() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health/ready")
@router.get("/health")
async def health_ready(request: Request) -> dict[str, Any]:
    settings = request.app.state.settings
    policy_store = request.app.state.policy_store
    return {
        "status": "ok",
        "mode": "live" if settings.is_live_llm_enabled else "demo",
        "demo_mode": not settings.is_live_llm_enabled,
        "storage_backend": settings.storage_backend,
        "object_storage_backend": settings.object_storage_backend,
        "queue_backend": settings.queue_backend,
        "auth_mode": settings.auth_mode,
        "auth_required": settings.auth_required,
        "gemini_model": settings.gemini_model,
        "index_engine": policy_store.index_engine,
        "embed_backend": policy_store.embed_backend,
        "policy_chunks": len(policy_store.chunks),
    }


@router.post("/api/v1/auth/dev-token")
async def issue_dev_token(req: DevTokenRequest, request: Request) -> dict[str, Any]:
    settings = request.app.state.settings
    if settings.auth_mode != "dev_local":
        raise HTTPException(
            status_code=403,
            detail="Dev token endpoint is disabled in OIDC production mode.",
        )
    token = create_dev_token(
        settings=settings,
        email=req.email,
        role=req.role,
        tenant_id=req.tenant_id,
        user_id=req.user_id,
        approval_limit_minor=req.approval_limit_minor,
    )
    return {
        "access_token": token,
        "token_type": "bearer",
        "role": req.role.value,
        "tenant_id": req.tenant_id,
    }


@router.post("/api/v1/audits")
@router.post("/audit")
async def start_audit(
    request: Request,
    file: UploadFile = File(...),
    async_mode: bool = Query(default=False),
    user: UserClaims = Depends(require_roles(*_UPLOAD_ROLES)),
) -> Response:
    svc = _svc(request)
    raw_bytes = await file.read()
    staged = await asyncio.to_thread(svc.validate_and_stage_upload, user, file.filename, raw_bytes)

    if async_mode and request.app.state.settings.queue_backend == "arq":
        body = await svc.enqueue_audit(staged)
        return Response(
            content=json.dumps(body, default=str),
            status_code=202,
            media_type="application/json",
        )

    body = await svc.run_audit_sync(staged)
    return Response(
        content=json.dumps(body, default=str),
        status_code=200,
        media_type="application/json",
    )


@router.post("/api/v1/audits/stream")
@router.post("/audit/stream")
async def start_audit_stream(
    request: Request,
    file: UploadFile = File(...),
    user: UserClaims = Depends(require_roles(*_UPLOAD_ROLES)),
) -> StreamingResponse:
    svc = _svc(request)
    raw_bytes = await file.read()
    staged = await asyncio.to_thread(svc.validate_and_stage_upload, user, file.filename, raw_bytes)
    initial_state = svc.build_initial_state(staged)

    async def event_generator():
        task = asyncio.create_task(svc.stream_audit_execution(initial_state))
        try:
            async for ev in svc.event_bus.subscribe(staged["thread_id"]):
                yield f"data: {json.dumps(ev, default=str)}\n\n"
        finally:
            await task

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@router.get("/api/v1/audits/{thread_id}/events")
async def subscribe_audit_events(
    thread_id: str,
    request: Request,
    user: UserClaims = Depends(require_roles(*_READ_ROLES)),
) -> StreamingResponse:
    svc = _svc(request)
    # Verify tenant access before subscribing
    await svc.get_audit_detail(user, thread_id)

    async def event_generator():
        async for ev in svc.event_bus.subscribe(thread_id):
            yield f"data: {json.dumps(ev, default=str)}\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@router.post("/api/v1/audits/{thread_id}/resume")
@router.post("/resume/{thread_id}")
@router.post("/audits/{thread_id}/resume")
async def resume_audit(
    thread_id: str,
    req: ResumeRequest,
    request: Request,
    user: UserClaims = Depends(require_roles(*_REVIEW_ROLES)),
) -> dict[str, Any]:
    return await _svc(request).resume_audit(user, thread_id, req)


@router.get("/api/v1/audits")
@router.get("/history")
@router.get("/audits")
async def get_history(
    request: Request,
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    user: UserClaims = Depends(require_roles(*_READ_ROLES)),
) -> dict[str, Any]:
    repo = request.app.state.repo
    runs = await asyncio.to_thread(repo.list_audit_runs, user.tenant_id, status, limit)
    pending_count = sum(1 for r in runs if r.get("final_decision") == "PENDING_REVIEW")
    return {"count": len(runs), "pending_count": pending_count, "runs": runs}


@router.get("/api/v1/audits/{thread_id}")
@router.get("/audits/{thread_id}")
async def get_audit_detail(
    thread_id: str,
    request: Request,
    user: UserClaims = Depends(require_roles(*_READ_ROLES)),
) -> dict[str, Any]:
    return await _svc(request).get_audit_detail(user, thread_id)


@router.get("/api/v1/audits/{thread_id}/pages/{page_num}")
@router.get("/audits/{thread_id}/pages/{page_num}")
async def get_invoice_page_preview(
    thread_id: str,
    page_num: int,
    request: Request,
    user: UserClaims = Depends(require_roles(*_READ_ROLES)),
) -> Response:
    png_bytes = await _svc(request).get_page_preview_png(user, thread_id, page_num)
    return Response(content=png_bytes, media_type="image/png")


@router.get("/api/v1/pos")
@router.get("/pos")
async def get_purchase_orders(
    request: Request,
    user: UserClaims = Depends(require_roles(*_READ_ROLES)),
) -> dict[str, Any]:
    pos = await asyncio.to_thread(request.app.state.repo.list_purchase_orders, user.tenant_id)
    return {"purchase_orders": pos}


@router.get("/api/v1/sample-invoices")
@router.get("/sample-invoices")
async def get_sample_invoices(
    request: Request,
    user: UserClaims = Depends(require_roles(*_READ_ROLES)),
) -> dict[str, Any]:
    settings = request.app.state.settings
    samples_dir = settings.resolve_path(settings.data_dir) / "sample_invoices"
    files = sorted(p.name for p in samples_dir.glob("*.pdf")) if samples_dir.exists() else []
    return {"files": files}
