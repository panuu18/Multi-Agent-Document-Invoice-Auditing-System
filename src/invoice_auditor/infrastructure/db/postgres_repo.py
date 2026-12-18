"""PostgreSQL 16 + pgvector implementation of AuditRepositoryPort with SELECT FOR UPDATE & RLS."""

from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Iterator

from invoice_auditor.domain.models import (
    AuditReport,
    DuplicateCheckResult,
    FinalDecision,
    POMatchResult,
    from_minor_units,
    to_minor_units,
)
from invoice_auditor.domain.policy_rules import normalize_vendor_name
from invoice_auditor.infrastructure.db.sqlite_repo import _best_vendor_similarity


class PostgresAuditRepository:
    """Production PostgreSQL AuditRepositoryPort using psycopg3, row-level locking, and RLS."""

    def __init__(self, database_url: str, default_tenant_id: str) -> None:
        self.database_url = database_url
        self.default_tenant_id = default_tenant_id

    @contextmanager
    def _connect(self, tenant_id: str | None = None) -> Iterator[Any]:
        import psycopg
        from psycopg.rows import dict_row

        conn = psycopg.connect(self.database_url, row_factory=dict_row)
        try:
            with conn.transaction():
                if tenant_id:
                    conn.execute("SELECT set_config('app.current_tenant_id', %s, true)", (tenant_id,))
                yield conn
        finally:
            conn.close()

    def check_duplicate_invoice(
        self,
        tenant_id: str,
        file_hash: str,
        vendor_name: str,
        invoice_id: str,
        current_thread_id: str | None = None,
    ) -> DuplicateCheckResult:
        norm_vendor = normalize_vendor_name(vendor_name)
        norm_inv_id = (invoice_id or "").strip().upper()
        with self._connect(tenant_id) as conn:
            if file_hash:
                row = conn.execute(
                    """
                    SELECT invoice_id, vendor_name, status, thread_id
                    FROM processed_invoices
                    WHERE tenant_id = %s AND file_sha256 = %s
                      AND (%s::text IS NULL OR thread_id != %s)
                    LIMIT 1
                    """,
                    (tenant_id, file_hash, current_thread_id, current_thread_id),
                ).fetchone()
                if row:
                    return DuplicateCheckResult(
                        is_duplicate=True,
                        match_type="FILE_HASH",
                        existing_audit_id=row["thread_id"],
                        existing_status=row["status"],
                        message=f"Identical PDF file (SHA-256 match) already processed as {row['invoice_id']}.",
                    )

            if norm_vendor and norm_inv_id:
                row = conn.execute(
                    """
                    SELECT invoice_id, vendor_name, status, thread_id
                    FROM processed_invoices
                    WHERE tenant_id = %s AND normalized_vendor = %s
                      AND UPPER(TRIM(invoice_id)) = %s
                      AND (%s::text IS NULL OR thread_id != %s)
                    LIMIT 1
                    """,
                    (tenant_id, norm_vendor, norm_inv_id, current_thread_id, current_thread_id),
                ).fetchone()
                if row:
                    return DuplicateCheckResult(
                        is_duplicate=True,
                        match_type="VENDOR_AND_INVOICE_ID",
                        existing_audit_id=row["thread_id"],
                        existing_status=row["status"],
                        message=f"Duplicate invoice ID '{row['invoice_id']}' for '{row['vendor_name']}'.",
                    )
        return DuplicateCheckResult(is_duplicate=False)

    def lookup_purchase_order_and_vendor(
        self,
        tenant_id: str,
        vendor_name: str,
        po_number: str | None,
        invoice_total: Decimal,
        currency: str = "USD",
        tolerance_pct: float = 0.02,
        tolerance_abs: float = 50.00,
    ) -> POMatchResult:
        findings: list[str] = []
        non_po_limit = Decimal("500.00")
        with self._connect(tenant_id) as conn:
            vendors = conn.execute(
                "SELECT vendor_name, aliases_json FROM approved_vendors WHERE tenant_id = %s AND status = 'APPROVED'",
                (tenant_id,),
            ).fetchall()
            best_vendor: str | None = None
            best_sim = 0.0
            for v in vendors:
                aliases = v["aliases_json"] if isinstance(v["aliases_json"], list) else json.loads(v["aliases_json"] or "[]")
                sim = _best_vendor_similarity(vendor_name, v["vendor_name"], aliases)
                if sim > best_sim:
                    best_sim = sim
                    best_vendor = v["vendor_name"]

            is_approved_vendor = best_sim >= 85.0
            if not is_approved_vendor:
                findings.append(f"Vendor '{vendor_name or 'UNKNOWN'}' is NOT in Approved Vendor Registry.")

            clean_po = (po_number or "").strip().upper()
            if not clean_po or clean_po in {"NONE", "N/A", "NULL", "-"}:
                if invoice_total > non_po_limit:
                    findings.append(f"Invoice total ${invoice_total:.2f} exceeds ${non_po_limit:.2f} non-PO limit (POL-002).")
                    return POMatchResult(
                        po_provided=False,
                        match_status="NO_PO_ABOVE_LIMIT",
                        approved_vendor=is_approved_vendor,
                        vendor_similarity=round(best_sim, 1),
                        matched_vendor_name=best_vendor if is_approved_vendor else None,
                        findings=findings,
                    )
                return POMatchResult(
                    po_provided=False,
                    match_status="NOT_REQUIRED",
                    approved_vendor=is_approved_vendor,
                    vendor_similarity=round(best_sim, 1),
                    matched_vendor_name=best_vendor if is_approved_vendor else None,
                    findings=findings,
                )

            po_row = conn.execute(
                """
                SELECT p.*, v.vendor_name AS po_vendor_name
                FROM purchase_orders p
                JOIN approved_vendors v ON v.id = p.vendor_id
                WHERE p.tenant_id = %s AND UPPER(TRIM(p.po_number)) = %s
                """,
                (tenant_id, clean_po),
            ).fetchone()
            if not po_row:
                findings.append(f"Referenced PO '{clean_po}' not found.")
                return POMatchResult(
                    po_provided=True,
                    po_number=clean_po,
                    match_status="PO_NOT_FOUND",
                    approved_vendor=is_approved_vendor,
                    vendor_similarity=round(best_sim, 1),
                    findings=findings,
                )

            po_amt = from_minor_units(int(po_row["approved_amount_minor"]), po_row["currency"])
            prior_minor = conn.execute(
                """
                SELECT COALESCE(SUM(total_amount_minor), 0) AS total_minor
                FROM processed_invoices
                WHERE tenant_id = %s AND po_id = %s AND status IN ('APPROVED', 'AUTO_APPROVED', 'HUMAN_APPROVED')
                """,
                (tenant_id, po_row["id"]),
            ).fetchone()["total_minor"]
            prior_dec = from_minor_units(int(prior_minor), po_row["currency"])
            cumulative = prior_dec + invoice_total

            grn_row = conn.execute(
                """
                SELECT COUNT(*) AS cnt, COALESCE(SUM(received_amount_minor), 0) AS rec_minor
                FROM goods_receipts
                WHERE tenant_id = %s AND po_id = %s AND status = 'RECEIVED'
                """,
                (tenant_id, po_row["id"]),
            ).fetchone()
            grn_total = from_minor_units(int(grn_row["rec_minor"]), po_row["currency"]) if grn_row["cnt"] > 0 else None

            po_vendor_sim = _best_vendor_similarity(vendor_name, po_row["po_vendor_name"])
            if po_row["status"] != "OPEN":
                findings.append(f"PO '{clean_po}' status is {po_row['status']} (POL-012).")
                match_status: Any = "PO_CLOSED_OR_CANCELLED"
            elif po_vendor_sim < 75.0:
                findings.append(f"Vendor mismatch against PO '{clean_po}' ({po_vendor_sim:.1f}%).")
                match_status = "VENDOR_MISMATCH"
            else:
                tol = min(po_amt * Decimal(str(tolerance_pct)), Decimal(str(tolerance_abs)))
                if cumulative > po_amt + tol:
                    findings.append(f"Cumulative ${cumulative:.2f} exceeds PO budget ${po_amt:.2f} (POL-006).")
                    match_status = "OVER_BUDGET"
                elif grn_total is not None and cumulative > grn_total + tol:
                    findings.append(f"Cumulative ${cumulative:.2f} exceeds GRN ${grn_total:.2f} (POL-006).")
                    match_status = "GRN_MISMATCH"
                else:
                    match_status = "MATCHED" if po_vendor_sim >= 90.0 else "PARTIAL_VENDOR_MATCH"
                    findings.append(f"3-way match passed for PO '{clean_po}'.")

            return POMatchResult(
                po_provided=True,
                po_number=clean_po,
                match_status=match_status,
                approved_vendor=is_approved_vendor,
                vendor_similarity=round(po_vendor_sim, 1),
                matched_vendor_name=po_row["po_vendor_name"],
                po_approved_amount=f"{po_amt:.2f}",
                prior_invoiced_amount=f"{prior_dec:.2f}",
                cumulative_invoiced_amount=f"{cumulative:.2f}",
                grn_received_amount=f"{grn_total:.2f}" if grn_total is not None else None,
                vp_approved_on_po=bool(po_row["vp_approved"]),
                findings=findings,
            )

    def _upsert_audit_run_conn(self, conn: Any, report: AuditReport) -> None:
        ext = report.extracted_invoice or {}
        now = datetime.now(timezone.utc)
        currency = str(ext.get("currency") or "USD")
        total_minor = to_minor_units(ext.get("total", "0.00"), currency)
        conn.execute(
            """
            INSERT INTO audit_runs (
                thread_id, tenant_id, created_by, filename, file_sha256, object_key,
                extracted_vendor_name, invoice_id, total_amount_minor, currency,
                risk_level, final_decision, summary, hard_stop_triggers_json,
                report_json, token_usage_json, created_at, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s, %s)
            ON CONFLICT (thread_id) DO UPDATE SET
                extracted_vendor_name = EXCLUDED.extracted_vendor_name,
                invoice_id = EXCLUDED.invoice_id,
                total_amount_minor = EXCLUDED.total_amount_minor,
                risk_level = EXCLUDED.risk_level,
                final_decision = EXCLUDED.final_decision,
                summary = EXCLUDED.summary,
                hard_stop_triggers_json = EXCLUDED.hard_stop_triggers_json,
                report_json = EXCLUDED.report_json,
                token_usage_json = EXCLUDED.token_usage_json,
                updated_at = EXCLUDED.updated_at
            """,
            (
                report.thread_id,
                report.tenant_id,
                report.created_by,
                report.filename,
                report.file_hash,
                report.object_key,
                ext.get("vendor_name") or "",
                ext.get("invoice_id") or "",
                total_minor,
                currency,
                report.risk_level.value,
                report.final_decision.value,
                report.summary,
                json.dumps(report.hard_stop_triggers),
                report.model_dump_json(),
                json.dumps(report.token_usage),
                report.created_at,
                now,
            ),
        )

    def upsert_audit_run(self, report: AuditReport) -> None:
        with self._connect(report.tenant_id) as conn:
            self._upsert_audit_run_conn(conn, report)

    def append_audit_event(
        self,
        tenant_id: str,
        thread_id: str,
        node_name: str,
        event_type: str,
        actor_id: str,
        payload: dict[str, Any],
    ) -> None:
        with self._connect(tenant_id) as conn:
            conn.execute(
                """
                INSERT INTO audit_events (id, tenant_id, thread_id, node_name, event_type, actor_id, payload_json, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s)
                """,
                (
                    str(uuid.uuid4()),
                    tenant_id,
                    thread_id,
                    node_name,
                    event_type,
                    actor_id,
                    json.dumps(payload, default=str),
                    datetime.now(timezone.utc),
                ),
            )

    def record_human_decision(
        self,
        tenant_id: str,
        thread_id: str,
        reviewer_id: str,
        decision: str,
        notes: str,
        reviewer_role: str,
    ) -> None:
        with self._connect(tenant_id) as conn:
            conn.execute(
                """
                INSERT INTO human_decisions (id, tenant_id, thread_id, reviewer_id, reviewer_role, decision, notes, decided_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    str(uuid.uuid4()),
                    tenant_id,
                    thread_id,
                    reviewer_id,
                    reviewer_role,
                    decision,
                    notes,
                    datetime.now(timezone.utc),
                ),
            )

    def finalize_approved_invoice_atomic(
        self,
        report: AuditReport,
        tolerance_pct: float = 0.02,
        tolerance_abs: float = 50.00,
    ) -> tuple[bool, str | None]:
        """Atomically lock PO row via SELECT FOR UPDATE, verify budget, save invoice & outbox."""
        import psycopg

        ext = report.extracted_invoice or {}
        now = datetime.now(timezone.utc)
        with self._connect(report.tenant_id) as conn:
            if report.final_decision in {FinalDecision.AUTO_APPROVED, FinalDecision.HUMAN_APPROVED} and ext:
                currency = str(ext.get("currency") or "USD")
                inv_minor = to_minor_units(ext.get("total", "0.00"), currency)
                po_num = (ext.get("po_number") or "").strip().upper()
                po_id = None
                if po_num:
                    po_row = conn.execute(
                        """
                        SELECT id, approved_amount_minor, currency
                        FROM purchase_orders
                        WHERE tenant_id = %s AND UPPER(TRIM(po_number)) = %s
                        FOR UPDATE
                        """,
                        (report.tenant_id, po_num),
                    ).fetchone()
                    if po_row:
                        po_id = po_row["id"]
                        if report.final_decision == FinalDecision.AUTO_APPROVED:
                            prior_minor = conn.execute(
                                """
                                SELECT COALESCE(SUM(total_amount_minor), 0) AS s
                                FROM processed_invoices
                                WHERE tenant_id = %s AND po_id = %s
                                  AND status IN ('APPROVED', 'AUTO_APPROVED', 'HUMAN_APPROVED')
                                """,
                                (report.tenant_id, po_id),
                            ).fetchone()["s"]
                            po_amt = from_minor_units(int(po_row["approved_amount_minor"]), po_row["currency"])
                            tol_minor = to_minor_units(
                                min(po_amt * Decimal(str(tolerance_pct)), Decimal(str(tolerance_abs))),
                                po_row["currency"],
                            )
                            if int(prior_minor) + inv_minor > int(po_row["approved_amount_minor"]) + tol_minor:
                                return False, "Concurrent PO budget exhausted under row lock."

                try:
                    conn.execute(
                        """
                        INSERT INTO processed_invoices
                            (id, tenant_id, thread_id, invoice_id, vendor_name, normalized_vendor,
                             po_id, total_amount_minor, currency, status, file_sha256, created_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (thread_id) DO NOTHING
                        """,
                        (
                            str(uuid.uuid4()),
                            report.tenant_id,
                            report.thread_id,
                            str(ext.get("invoice_id") or ""),
                            str(ext.get("vendor_name") or ""),
                            normalize_vendor_name(str(ext.get("vendor_name") or "")),
                            po_id,
                            inv_minor,
                            currency,
                            report.final_decision.value,
                            report.file_hash,
                            now,
                        ),
                    )
                except psycopg.errors.UniqueViolation:
                    if report.final_decision == FinalDecision.AUTO_APPROVED:
                        return False, "Concurrent duplicate invoice prevented by unique constraint."

                conn.execute(
                    """
                    INSERT INTO outbox_events (id, tenant_id, aggregate_id, event_type, payload_json, status, created_at)
                    VALUES (%s, %s, %s, 'invoice.approved', %s::jsonb, 'PENDING', %s)
                    """,
                    (
                        str(uuid.uuid4()),
                        report.tenant_id,
                        report.thread_id,
                        json.dumps({"thread_id": report.thread_id, "invoice_id": ext.get("invoice_id")}),
                        now,
                    ),
                )

            self._upsert_audit_run_conn(conn, report)
            conn.execute(
                """
                INSERT INTO audit_events (id, tenant_id, thread_id, node_name, event_type, actor_id, payload_json, created_at)
                VALUES (%s, %s, %s, 'finalize_report_node', 'FINALIZED', %s, %s::jsonb, %s)
                """,
                (
                    str(uuid.uuid4()),
                    report.tenant_id,
                    report.thread_id,
                    report.human_decision.reviewer_id if report.human_decision else report.created_by,
                    json.dumps({"final_decision": report.final_decision.value}),
                    now,
                ),
            )
        return True, None

    def list_audit_runs(
        self, tenant_id: str, status_filter: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        with self._connect(tenant_id) as conn:
            if status_filter:
                rows = conn.execute(
                    """
                    SELECT thread_id, tenant_id, created_by, filename, extracted_vendor_name AS vendor_name,
                           invoice_id, total_amount_minor, currency, risk_level, final_decision, summary,
                           created_at, updated_at
                    FROM audit_runs
                    WHERE tenant_id = %s AND final_decision = %s
                    ORDER BY updated_at DESC
                    LIMIT %s
                    """,
                    (tenant_id, status_filter, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT thread_id, tenant_id, created_by, filename, extracted_vendor_name AS vendor_name,
                           invoice_id, total_amount_minor, currency, risk_level, final_decision, summary,
                           created_at, updated_at
                    FROM audit_runs
                    WHERE tenant_id = %s
                    ORDER BY updated_at DESC
                    LIMIT %s
                    """,
                    (tenant_id, limit),
                ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            cur = d.pop("currency", "USD")
            d["total_amount"] = f"{from_minor_units(int(d.pop('total_amount_minor', 0)), cur):.2f}"
            out.append(d)
        return out

    def get_audit_run(self, tenant_id: str, thread_id: str) -> dict[str, Any] | None:
        with self._connect(tenant_id) as conn:
            row = conn.execute(
                "SELECT * FROM audit_runs WHERE tenant_id = %s AND thread_id = %s LIMIT 1",
                (tenant_id, thread_id),
            ).fetchone()
        if not row:
            return None
        data = dict(row)
        data["report"] = data.pop("report_json")
        return data

    def list_purchase_orders(self, tenant_id: str) -> list[dict[str, Any]]:
        with self._connect(tenant_id) as conn:
            rows = conn.execute(
                """
                SELECT p.po_number, v.vendor_name, p.approved_amount_minor, p.currency,
                       p.status, p.vp_approved, p.category,
                       COALESCE((
                           SELECT SUM(pi.total_amount_minor) FROM processed_invoices pi
                           WHERE pi.tenant_id = p.tenant_id AND pi.po_id = p.id
                             AND pi.status IN ('APPROVED', 'AUTO_APPROVED', 'HUMAN_APPROVED')
                       ), 0) AS invoiced_minor,
                       COALESCE((
                           SELECT SUM(gr.received_amount_minor) FROM goods_receipts gr
                           WHERE gr.tenant_id = p.tenant_id AND gr.po_id = p.id AND gr.status = 'RECEIVED'
                       ), 0) AS received_minor
                FROM purchase_orders p
                JOIN approved_vendors v ON v.id = p.vendor_id
                WHERE p.tenant_id = %s
                ORDER BY p.po_number
                """,
                (tenant_id,),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            cur = d["currency"]
            d["approved_amount"] = f"{from_minor_units(int(d.pop('approved_amount_minor')), cur):.2f}"
            d["invoiced_so_far"] = float(from_minor_units(int(d.pop("invoiced_minor")), cur))
            d["received_amount"] = float(from_minor_units(int(d.pop("received_minor")), cur))
            out.append(d)
        return out
