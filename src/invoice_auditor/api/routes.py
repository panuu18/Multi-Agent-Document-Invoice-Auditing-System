"""FastAPI route handlers for auditing, SSE streaming, HITL resume, history, and previews."""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse
from langgraph.types import Command

from invoice_auditor.schemas import ResumeRequest
from invoice_auditor.services.database import (
    get_audit_run,
    list_audit_runs,
    list_purchase_orders,
)
from invoice_auditor.services.pdf_parser import render_page_png_bytes

router = APIRouter()

_ALLOWED_EXTS = {".pdf", ".png", ".jpg", ".jpeg", ".webp"}


def _sanitize_extension(filename: str | None) -> str:
    ext = Path(filename or "invoice.pdf").suffix.lower()
    if ext not in _ALLOWED_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{ext}'. Allowed: {sorted(_ALLOWED_EXTS)}",
        )
    return ext


def _sanitize_filename(filename: str | None) -> str:
    name = Path(filename or "invoice.pdf").name
    return name[:180] or "invoice.pdf"


async def _stage_upload(request: Request, file: UploadFile) -> tuple[str, str, Path]:
    settings = request.app.state.settings
    ext = _sanitize_extension(file.filename)
    safe_name = _sanitize_filename(file.filename)
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    max_bytes = settings.max_upload_mb * 1024 * 1024
    if len(raw_bytes) > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"Uploaded file exceeds {settings.max_upload_mb} MB limit.",
        )

    thread_id = f"audit-{uuid.uuid4().hex[:12]}"
    upload_dir = settings.resolve_path(settings.upload_dir)
    upload_dir.mkdir(parents=True, exist_ok=True)
    saved_path = upload_dir / f"{thread_id}{ext}"
    await asyncio.to_thread(saved_path.write_bytes, raw_bytes)
    return thread_id, safe_name, saved_path


def _extract_interrupt_payload(snapshot: Any) -> dict[str, Any] | None:
    tasks = getattr(snapshot, "tasks", None) or []
    for task in tasks:
        interrupts = getattr(task, "interrupts", None) or []
        if interrupts:
            val = getattr(interrupts[0], "value", interrupts[0])
            if isinstance(val, dict):
                return val
            return {"payload": val}
    return None


@router.get("/health")
async def health(request: Request) -> dict[str, Any]:
    settings = request.app.state.settings
    policy_store = request.app.state.policy_store
    return {
        "status": "ok",
        "mode": "live" if settings.is_live_llm_enabled else "demo",
        "demo_mode": not settings.is_live_llm_enabled,
        "gemini_model": settings.gemini_model,
        "index_engine": policy_store.index_engine,
        "embed_backend": policy_store.embed_backend,
        "policy_chunks": len(policy_store.chunks),
    }


@router.post("/audit")
async def start_audit(request: Request, file: UploadFile = File(...)) -> dict[str, Any]:
    """Upload a PDF/image invoice and execute the LangGraph workflow until completion or HITL pause."""
    thread_id, safe_name, saved_path = await _stage_upload(request, file)
    graph = request.app.state.graph
    config = {"configurable": {"thread_id": thread_id}}
    initial_input = {
        "thread_id": thread_id,
        "filename": safe_name,
        "file_path": str(saved_path),
    }

    await graph.ainvoke(initial_input, config=config)
    snapshot = await graph.aget_state(config)
    values = dict(snapshot.values or {})

    if snapshot.next:
        return {
            "status": "paused",
            "thread_id": thread_id,
            "filename": safe_name,
            "next_nodes": list(snapshot.next),
            "interrupt_payload": _extract_interrupt_payload(snapshot),
            "state": values,
        }

    return {
        "status": "completed",
        "thread_id": thread_id,
        "filename": safe_name,
        "final_decision": values.get("final_decision"),
        "audit_report": values.get("audit_report"),
        "state": values,
    }


@router.post("/audit/stream")
async def start_audit_stream(request: Request, file: UploadFile = File(...)) -> StreamingResponse:
    """Upload an invoice and stream live LangGraph node updates via Server-Sent Events (SSE)."""
    thread_id, safe_name, saved_path = await _stage_upload(request, file)
    graph = request.app.state.graph
    config = {"configurable": {"thread_id": thread_id}}
    initial_input = {
        "thread_id": thread_id,
        "filename": safe_name,
        "file_path": str(saved_path),
    }

    async def event_generator():
        yield f"data: {json.dumps({'event': 'started', 'thread_id': thread_id, 'filename': safe_name})}\n\n"
        try:
            async for chunk in graph.astream(initial_input, config=config, stream_mode="updates"):
                for node_name, update in chunk.items():
                    if node_name == "__interrupt__":
                        continue
                    safe_update = {
                        "event": "node_update",
                        "thread_id": thread_id,
                        "node": node_name,
                        "trace": (update or {}).get("node_trace", []) if isinstance(update, dict) else [],
                    }
                    yield f"data: {json.dumps(safe_update, default=str)}\n\n"

            snapshot = await graph.aget_state(config)
            values = dict(snapshot.values or {})
            if snapshot.next:
                payload = {
                    "event": "paused",
                    "status": "paused",
                    "thread_id": thread_id,
                    "filename": safe_name,
                    "next_nodes": list(snapshot.next),
                    "interrupt_payload": _extract_interrupt_payload(snapshot),
                    "state": values,
                }
                yield f"data: {json.dumps(payload, default=str)}\n\n"
            else:
                payload = {
                    "event": "completed",
                    "status": "completed",
                    "thread_id": thread_id,
                    "filename": safe_name,
                    "final_decision": values.get("final_decision"),
                    "audit_report": values.get("audit_report"),
                    "state": values,
                }
                yield f"data: {json.dumps(payload, default=str)}\n\n"
        except Exception as exc:
            yield f"data: {json.dumps({'event': 'error', 'thread_id': thread_id, 'detail': str(exc)})}\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@router.post("/resume/{thread_id}")
@router.post("/audits/{thread_id}/resume")
async def resume_audit(
    thread_id: str, req: ResumeRequest, request: Request
) -> dict[str, Any]:
    """Resume a paused HIGH-risk audit thread with human APPROVE / REJECT decision."""
    graph = request.app.state.graph
    config = {"configurable": {"thread_id": thread_id}}
    snapshot = await graph.aget_state(config)

    if not snapshot or (not snapshot.values and not snapshot.next):
        raise HTTPException(status_code=404, detail=f"Audit thread '{thread_id}' not found.")
    if not snapshot.next:
        raise HTTPException(
            status_code=409,
            detail=f"Audit thread '{thread_id}' is not paused for human review.",
        )

    await graph.ainvoke(Command(resume=req.model_dump(mode="json")), config=config)
    final_snapshot = await graph.aget_state(config)
    values = dict(final_snapshot.values or {})

    if final_snapshot.next:
        return {
            "status": "paused",
            "thread_id": thread_id,
            "next_nodes": list(final_snapshot.next),
            "interrupt_payload": _extract_interrupt_payload(final_snapshot),
            "state": values,
        }

    return {
        "status": "completed",
        "thread_id": thread_id,
        "final_decision": values.get("final_decision"),
        "audit_report": values.get("audit_report"),
        "state": values,
    }


@router.get("/history")
@router.get("/audits")
async def get_history(
    request: Request,
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    db_path = request.app.state.db_path
    runs = await asyncio.to_thread(list_audit_runs, db_path, status, limit)
    pending_count = sum(1 for r in runs if r.get("final_decision") == "PENDING_REVIEW")
    return {
        "count": len(runs),
        "pending_count": pending_count,
        "runs": runs,
    }


@router.get("/audits/{thread_id}")
async def get_audit_detail(thread_id: str, request: Request) -> dict[str, Any]:
    graph = request.app.state.graph
    db_path = request.app.state.db_path
    config = {"configurable": {"thread_id": thread_id}}

    snapshot = await graph.aget_state(config)
    db_record = await asyncio.to_thread(get_audit_run, db_path, thread_id)

    if (not snapshot or (not snapshot.values and not snapshot.next)) and not db_record:
        raise HTTPException(status_code=404, detail=f"Audit thread '{thread_id}' not found.")

    values = dict(snapshot.values or {}) if snapshot else {}
    is_paused = bool(snapshot and snapshot.next)
    return {
        "thread_id": thread_id,
        "status": "paused" if is_paused else "completed",
        "next_nodes": list(snapshot.next) if snapshot else [],
        "interrupt_payload": _extract_interrupt_payload(snapshot) if is_paused else None,
        "state": values,
        "record": db_record,
    }


@router.get("/audits/{thread_id}/pages/{page_num}")
async def get_invoice_page_preview(
    thread_id: str, page_num: int, request: Request
) -> Response:
    """Render 1-indexed page preview PNG for the uploaded document."""
    graph = request.app.state.graph
    snapshot = await graph.aget_state({"configurable": {"thread_id": thread_id}})
    file_path_str = (snapshot.values or {}).get("file_path") if snapshot else None
    if not file_path_str:
        raise HTTPException(status_code=404, detail="Uploaded document path not found.")
    file_path = Path(file_path_str)
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Uploaded document file missing on disk.")

    png_bytes = await asyncio.to_thread(render_page_png_bytes, file_path, max(0, page_num - 1))
    return Response(content=png_bytes, media_type="image/png")


@router.get("/pos")
async def get_purchase_orders(request: Request) -> dict[str, Any]:
    db_path = request.app.state.db_path
    pos = await asyncio.to_thread(list_purchase_orders, db_path)
    return {"purchase_orders": pos}


@router.get("/sample-invoices")
async def get_sample_invoices(request: Request) -> dict[str, Any]:
    settings = request.app.state.settings
    samples_dir = settings.resolve_path(settings.data_dir) / "sample_invoices"
    files = sorted(p.name for p in samples_dir.glob("*.pdf")) if samples_dir.exists() else []
    return {"files": files}
