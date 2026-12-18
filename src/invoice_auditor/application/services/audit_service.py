"""AuditService: orchestrates upload validation, graph execution, SSE publishing, and HITL resume."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from langgraph.types import Command

from invoice_auditor.config import Settings
from invoice_auditor.domain.models import (
    AuditReport,
    FinalDecision,
    ResumeRequest,
    RiskLevel,
    UserClaims,
)
from invoice_auditor.domain.ports import (
    AuditRepositoryPort,
    DistributedLockPort,
    DocumentStoragePort,
    EventBusPort,
)
from invoice_auditor.domain.risk_engine import (
    AuthorizationViolation,
    authorize_hitl_decision,
)
from invoice_auditor.infrastructure.pdf.pymupdf_parser import (
    compute_bytes_sha256,
    render_page_png_from_bytes,
    validate_magic_bytes,
)

ALLOWED_EXTS = {".pdf", ".png", ".jpg", ".jpeg", ".webp"}


def extract_interrupt_payload(snapshot: Any) -> dict[str, Any] | None:
    tasks = getattr(snapshot, "tasks", None) or []
    for task in tasks:
        interrupts = getattr(task, "interrupts", None) or []
        if interrupts:
            val = getattr(interrupts[0], "value", interrupts[0])
            return val if isinstance(val, dict) else {"payload": val}
    return None


class AuditService:
    """Application use-case service bridging HTTP/Workers and LangGraph/Ports."""

    def __init__(
        self,
        settings: Settings,
        repo: AuditRepositoryPort,
        storage: DocumentStoragePort,
        graph: Any,
        lock_mgr: DistributedLockPort,
        event_bus: EventBusPort,
        arq_pool: Any | None = None,
    ) -> None:
        self.settings = settings
        self.repo = repo
        self.storage = storage
        self.graph = graph
        self.lock_mgr = lock_mgr
        self.event_bus = event_bus
        self.arq_pool = arq_pool

    def validate_and_stage_upload(
        self, user: UserClaims, filename: str | None, raw_bytes: bytes
    ) -> dict[str, str]:
        safe_name = (Path(filename or "invoice.pdf").name)[:180] or "invoice.pdf"
        ext = Path(safe_name).suffix.lower()
        if ext not in ALLOWED_EXTS:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported file type '{ext}'. Allowed: {sorted(ALLOWED_EXTS)}",
            )
        if not raw_bytes:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")
        max_bytes = self.settings.max_upload_mb * 1024 * 1024
        if len(raw_bytes) > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"Uploaded file exceeds {self.settings.max_upload_mb} MB limit.",
            )
        try:
            content_type = validate_magic_bytes(raw_bytes, ext)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        thread_id = f"audit-{uuid.uuid4().hex[:12]}"
        object_key = f"{user.tenant_id}/{thread_id}{ext}"
        self.storage.put_bytes(object_key, raw_bytes, content_type=content_type)
        file_hash = compute_bytes_sha256(raw_bytes)
        return {
            "thread_id": thread_id,
            "tenant_id": user.tenant_id,
            "created_by": user.user_id,
            "filename": safe_name,
            "object_key": object_key,
            "file_ext": ext,
            "file_hash": file_hash,
        }

    def build_initial_state(self, staged: dict[str, str]) -> dict[str, Any]:
        return {
            "thread_id": staged["thread_id"],
            "tenant_id": staged["tenant_id"],
            "created_by": staged["created_by"],
            "filename": staged["filename"],
            "object_key": staged["object_key"],
            "file_ext": staged["file_ext"],
            "file_hash": staged["file_hash"],
        }

    async def enqueue_audit(self, staged: dict[str, str]) -> dict[str, Any]:
        if self.arq_pool is None:
            raise HTTPException(status_code=503, detail="Async worker queue is not configured.")
        queued_report = AuditReport(
            thread_id=staged["thread_id"],
            tenant_id=staged["tenant_id"],
            created_by=staged["created_by"],
            filename=staged["filename"],
            file_hash=staged["file_hash"],
            object_key=staged["object_key"],
            final_decision=FinalDecision.QUEUED,
            risk_level=RiskLevel.MEDIUM,
            summary="Queued for asynchronous multi-agent extraction and auditing.",
        )
        await asyncio.to_thread(self.repo.upsert_audit_run, queued_report)
        await self.arq_pool.enqueue_job("process_audit_job", self.build_initial_state(staged))
        return {
            "status": "queued",
            "thread_id": staged["thread_id"],
            "filename": staged["filename"],
            "stream_url": f"/api/v1/audits/{staged['thread_id']}/events",
        }

    async def run_audit_sync(self, staged: dict[str, str]) -> dict[str, Any]:
        thread_id = staged["thread_id"]
        config = {"configurable": {"thread_id": thread_id}}
        await self.graph.ainvoke(self.build_initial_state(staged), config=config)
        snapshot = await self.graph.aget_state(config)
        values = dict(snapshot.values or {})

        if snapshot.next:
            return {
                "status": "paused",
                "thread_id": thread_id,
                "filename": staged["filename"],
                "next_nodes": list(snapshot.next),
                "interrupt_payload": extract_interrupt_payload(snapshot),
                "state": values,
            }
        return {
            "status": "completed",
            "thread_id": thread_id,
            "filename": staged["filename"],
            "final_decision": values.get("final_decision"),
            "audit_report": values.get("audit_report"),
            "state": values,
        }

    async def stream_audit_execution(self, initial_state: dict[str, Any]) -> None:
        thread_id = initial_state["thread_id"]
        filename = initial_state["filename"]
        config = {"configurable": {"thread_id": thread_id}}

        await self.event_bus.publish(
            thread_id, {"event": "started", "thread_id": thread_id, "filename": filename}
        )
        try:
            async for chunk in self.graph.astream(initial_state, config=config, stream_mode="updates"):
                for node_name, update in chunk.items():
                    if node_name == "__interrupt__":
                        continue
                    await self.event_bus.publish(
                        thread_id,
                        {
                            "event": "node_update",
                            "thread_id": thread_id,
                            "node": node_name,
                            "trace": (update or {}).get("node_trace", [])
                            if isinstance(update, dict)
                            else [],
                        },
                    )
            snapshot = await self.graph.aget_state(config)
            values = dict(snapshot.values or {})
            if snapshot.next:
                await self.event_bus.publish(
                    thread_id,
                    {
                        "event": "paused",
                        "status": "paused",
                        "thread_id": thread_id,
                        "filename": filename,
                        "next_nodes": list(snapshot.next),
                        "interrupt_payload": extract_interrupt_payload(snapshot),
                        "state": values,
                    },
                )
            else:
                await self.event_bus.publish(
                    thread_id,
                    {
                        "event": "completed",
                        "status": "completed",
                        "thread_id": thread_id,
                        "filename": filename,
                        "final_decision": values.get("final_decision"),
                        "audit_report": values.get("audit_report"),
                        "state": values,
                    },
                )
        except Exception as exc:
            await self.event_bus.publish(
                thread_id, {"event": "error", "thread_id": thread_id, "detail": str(exc)}
            )

    async def resume_audit(
        self, user: UserClaims, thread_id: str, req: ResumeRequest
    ) -> dict[str, Any]:
        async with self.lock_mgr.acquire(f"lock:resume:{thread_id}", ttl_seconds=30) as acquired:
            if not acquired:
                raise HTTPException(
                    status_code=409,
                    detail=f"Resume already in progress for audit thread '{thread_id}'.",
                )

            config = {"configurable": {"thread_id": thread_id}}
            snapshot = await self.graph.aget_state(config)
            if not snapshot or (not snapshot.values and not snapshot.next):
                raise HTTPException(status_code=404, detail=f"Audit thread '{thread_id}' not found.")

            values = dict(snapshot.values or {})
            if values.get("tenant_id") and values["tenant_id"] != user.tenant_id:
                raise HTTPException(status_code=403, detail="Cross-tenant access denied.")
            if not snapshot.next:
                raise HTTPException(
                    status_code=409,
                    detail=f"Audit thread '{thread_id}' is not paused for human review.",
                )

            try:
                authorize_hitl_decision(
                    user=user,
                    audit_state=values,
                    decision=req.decision,
                    enforce_sod=self.settings.enforce_sod,
                )
            except AuthorizationViolation as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc

            resume_payload = {
                "decision": req.decision,
                "reviewer": user.email,
                "reviewer_id": user.user_id,
                "reviewer_role": user.role.value,
                "notes": req.notes,
            }
            await self.graph.ainvoke(Command(resume=resume_payload), config=config)
            final_snapshot = await self.graph.aget_state(config)
            final_values = dict(final_snapshot.values or {})

            if final_snapshot.next:
                return {
                    "status": "paused",
                    "thread_id": thread_id,
                    "next_nodes": list(final_snapshot.next),
                    "interrupt_payload": extract_interrupt_payload(final_snapshot),
                    "state": final_values,
                }
            return {
                "status": "completed",
                "thread_id": thread_id,
                "final_decision": final_values.get("final_decision"),
                "audit_report": final_values.get("audit_report"),
                "state": final_values,
            }

    async def get_audit_detail(self, user: UserClaims, thread_id: str) -> dict[str, Any]:
        config = {"configurable": {"thread_id": thread_id}}
        snapshot = await self.graph.aget_state(config)
        db_record = await asyncio.to_thread(self.repo.get_audit_run, user.tenant_id, thread_id)

        if (not snapshot or (not snapshot.values and not snapshot.next)) and not db_record:
            raise HTTPException(status_code=404, detail=f"Audit thread '{thread_id}' not found.")

        values = dict(snapshot.values or {}) if snapshot else {}
        if values.get("tenant_id") and values["tenant_id"] != user.tenant_id:
            raise HTTPException(status_code=403, detail="Cross-tenant access denied.")

        is_paused = bool(snapshot and snapshot.next)
        status = (
            "queued"
            if (db_record and db_record.get("final_decision") == FinalDecision.QUEUED.value and not values)
            else ("paused" if is_paused else "completed")
        )
        return {
            "thread_id": thread_id,
            "status": status,
            "next_nodes": list(snapshot.next) if snapshot else [],
            "interrupt_payload": extract_interrupt_payload(snapshot) if is_paused else None,
            "state": values,
            "record": db_record,
        }

    async def get_page_preview_png(
        self, user: UserClaims, thread_id: str, page_num: int
    ) -> bytes:
        config = {"configurable": {"thread_id": thread_id}}
        snapshot = await self.graph.aget_state(config)
        values = dict(snapshot.values or {}) if snapshot else {}
        if values.get("tenant_id") and values["tenant_id"] != user.tenant_id:
            raise HTTPException(status_code=403, detail="Cross-tenant access denied.")

        object_key = values.get("object_key")
        ext = values.get("file_ext") or ".pdf"
        if not object_key:
            db_record = await asyncio.to_thread(self.repo.get_audit_run, user.tenant_id, thread_id)
            if db_record:
                object_key = db_record.get("object_key")
        if not object_key or not await asyncio.to_thread(self.storage.exists, object_key):
            raise HTTPException(status_code=404, detail="Uploaded document not found in storage.")

        raw_bytes = await asyncio.to_thread(self.storage.get_bytes, object_key)
        return await asyncio.to_thread(
            render_page_png_from_bytes, raw_bytes, ext, max(0, page_num - 1)
        )
