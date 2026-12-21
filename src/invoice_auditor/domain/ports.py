"""Hexagonal architecture Ports (Protocol interfaces) decoupled from concrete adapters."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager
from decimal import Decimal
from typing import Any, Protocol, runtime_checkable

from invoice_auditor.domain.models import (
    AuditReport,
    DuplicateCheckResult,
    InvoiceData,
    POMatchResult,
)


@runtime_checkable
class AuditRepositoryPort(Protocol):
    """Persistence contract for business tables, transactional PO locking, and audit history."""

    def check_duplicate_invoice(
        self,
        tenant_id: str,
        file_hash: str,
        vendor_name: str,
        invoice_id: str,
        current_thread_id: str | None = None,
    ) -> DuplicateCheckResult: ...

    def lookup_purchase_order_and_vendor(
        self,
        tenant_id: str,
        vendor_name: str,
        po_number: str | None,
        invoice_total: Decimal,
        currency: str = "USD",
        tolerance_pct: float = 0.02,
        tolerance_abs: float = 50.00,
    ) -> POMatchResult: ...

    def upsert_audit_run(self, report: AuditReport) -> None: ...

    def append_audit_event(
        self,
        tenant_id: str,
        thread_id: str,
        node_name: str,
        event_type: str,
        actor_id: str,
        payload: dict[str, Any],
    ) -> None: ...

    def finalize_approved_invoice_atomic(
        self,
        report: AuditReport,
        tolerance_pct: float = 0.02,
        tolerance_abs: float = 50.00,
    ) -> tuple[bool, str | None]:
        """Atomically verify PO remaining budget under lock, save invoice, audit log & outbox event."""
        ...

    def record_human_decision(
        self,
        tenant_id: str,
        thread_id: str,
        reviewer_id: str,
        decision: str,
        notes: str,
        reviewer_role: str,
    ) -> None: ...

    def list_audit_runs(
        self, tenant_id: str, status_filter: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]: ...

    def get_audit_run(self, tenant_id: str, thread_id: str) -> dict[str, Any] | None: ...

    def list_purchase_orders(self, tenant_id: str) -> list[dict[str, Any]]: ...


@runtime_checkable
class PolicyVectorStorePort(Protocol):
    """Vector retrieval contract for company procurement policy clauses."""

    index_engine: str
    embed_backend: str
    chunks: list[Any]

    def ensure_loaded(self) -> None: ...

    def search(self, query: str, k: int = 5, tenant_id: str | None = None) -> list[dict[str, Any]]: ...


@runtime_checkable
class DocumentStoragePort(Protocol):
    """Binary object storage contract (S3/MinIO or local filesystem)."""

    def put_bytes(self, object_key: str, data: bytes, content_type: str = "application/pdf") -> str: ...

    def get_bytes(self, object_key: str) -> bytes: ...

    def exists(self, object_key: str) -> bool: ...


@runtime_checkable
class LLMExtractorPort(Protocol):
    """Provider-agnostic multimodal extraction & semantic reasoning port."""

    async def extract_invoice(
        self,
        extracted_text: str,
        page_images_b64: list[str],
        image_mime_type: str,
        pages_rendered: int,
        page_count: int,
    ) -> tuple[InvoiceData, dict[str, int]]: ...


@runtime_checkable
class DistributedLockPort(Protocol):
    """Lock contract preventing double-resume / concurrent HITL race conditions."""

    def acquire(self, lock_key: str, ttl_seconds: int = 30) -> AbstractAsyncContextManager[bool]: ...


@runtime_checkable
class EventBusPort(Protocol):
    """Pub/Sub contract relaying live LangGraph node updates to SSE subscribers."""

    async def publish(self, thread_id: str, event: dict[str, Any]) -> None: ...

    def subscribe(self, thread_id: str) -> AsyncIterator[dict[str, Any]]: ...
