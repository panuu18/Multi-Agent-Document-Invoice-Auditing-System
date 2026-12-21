"""SQLite implementation of AuditRepositoryPort with WAL mode, minor-unit storage, and atomic PO locking."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator, Literal

from rapidfuzz import fuzz

from invoice_auditor.domain.models import (
    AuditReport,
    DuplicateCheckResult,
    FinalDecision,
    POMatchResult,
    from_minor_units,
    to_minor_units,
)
from invoice_auditor.domain.policy_rules import normalize_vendor_name

DEFAULT_TENANT_ID = "00000000-0000-0000-0000-000000000001"


@contextmanager
def _connect(db_path: Path, immediate: bool = False) -> Iterator[sqlite3.Connection]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("BEGIN IMMEDIATE;" if immediate else "BEGIN;")
        yield conn
        if conn.in_transaction:
            conn.execute("COMMIT;")
    except Exception:
        try:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
        except Exception:
            pass
        raise
    finally:
        conn.close()


def _best_vendor_similarity(candidate: str, target: str, aliases: list[str] | None = None) -> float:
    norm_cand = normalize_vendor_name(candidate)
    if not norm_cand:
        return 0.0
    targets = [normalize_vendor_name(target)]
    if aliases:
        targets.extend(normalize_vendor_name(a) for a in aliases)
    return float(max((fuzz.token_sort_ratio(norm_cand, t) for t in targets if t), default=0.0))


class SqliteAuditRepository:
    """Zero-config local AuditRepositoryPort supporting multi-tenant schemas & atomic PO checks."""

    def __init__(self, db_path: Path, default_tenant_id: str = DEFAULT_TENANT_ID) -> None:
        self.db_path = db_path
        self.default_tenant_id = default_tenant_id

    def init_schema(self, seed_if_empty: bool = True) -> None:
        with _connect(self.db_path, immediate=True) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tenants (
                    id TEXT PRIMARY KEY,
                    slug TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS approved_vendors (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id TEXT NOT NULL DEFAULT '00000000-0000-0000-0000-000000000001',
                    vendor_name TEXT NOT NULL,
                    normalized_name TEXT NOT NULL,
                    aliases_json TEXT NOT NULL DEFAULT '[]',
                    category TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'APPROVED',
                    UNIQUE (tenant_id, vendor_name)
                );

                CREATE TABLE IF NOT EXISTS purchase_orders (
                    po_number TEXT NOT NULL,
                    tenant_id TEXT NOT NULL DEFAULT '00000000-0000-0000-0000-000000000001',
                    vendor_name TEXT NOT NULL,
                    normalized_vendor TEXT NOT NULL,
                    approved_amount_minor INTEGER NOT NULL,
                    currency TEXT NOT NULL DEFAULT 'USD',
                    status TEXT NOT NULL DEFAULT 'OPEN',
                    vp_approved INTEGER NOT NULL DEFAULT 0,
                    category TEXT NOT NULL DEFAULT 'General',
                    version INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (tenant_id, po_number)
                );

                CREATE TABLE IF NOT EXISTS goods_receipts (
                    grn_number TEXT NOT NULL,
                    tenant_id TEXT NOT NULL DEFAULT '00000000-0000-0000-0000-000000000001',
                    po_number TEXT NOT NULL,
                    received_amount_minor INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'RECEIVED',
                    received_date TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, grn_number),
                    FOREIGN KEY (tenant_id, po_number) REFERENCES purchase_orders(tenant_id, po_number)
                );

                CREATE TABLE IF NOT EXISTS processed_invoices (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id TEXT NOT NULL DEFAULT '00000000-0000-0000-0000-000000000001',
                    invoice_id TEXT NOT NULL,
                    vendor_name TEXT NOT NULL,
                    normalized_vendor TEXT NOT NULL,
                    po_number TEXT,
                    total_amount_minor INTEGER NOT NULL,
                    currency TEXT NOT NULL DEFAULT 'USD',
                    status TEXT NOT NULL,
                    file_hash TEXT NOT NULL,
                    thread_id TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE UNIQUE INDEX IF NOT EXISTS uq_processed_tenant_hash
                    ON processed_invoices (tenant_id, file_hash);
                CREATE UNIQUE INDEX IF NOT EXISTS uq_processed_tenant_vendor_inv
                    ON processed_invoices (tenant_id, normalized_vendor, invoice_id);

                CREATE TABLE IF NOT EXISTS audit_runs (
                    thread_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL DEFAULT '00000000-0000-0000-0000-000000000001',
                    created_by TEXT NOT NULL DEFAULT 'system',
                    filename TEXT NOT NULL,
                    file_hash TEXT NOT NULL,
                    object_key TEXT NOT NULL DEFAULT '',
                    vendor_name TEXT,
                    invoice_id TEXT,
                    po_number TEXT,
                    total_amount TEXT,
                    risk_level TEXT NOT NULL,
                    final_decision TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    report_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS human_decisions (
                    id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    reviewer_id TEXT NOT NULL,
                    reviewer_role TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    notes TEXT NOT NULL,
                    decided_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS audit_events (
                    id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    node_name TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS outbox_events (
                    id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    aggregate_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    created_at TEXT NOT NULL
                );
                """
            )
            conn.execute(
                "INSERT OR IGNORE INTO tenants (id, slug, name, created_at) VALUES (?, ?, ?, ?)",
                (
                    self.default_tenant_id,
                    "acme-corp",
                    "Acme Enterprise Corp",
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            if seed_if_empty:
                count = conn.execute("SELECT COUNT(*) FROM purchase_orders").fetchone()[0]
                if count == 0:
                    self._seed(conn)

    def _seed(self, conn: sqlite3.Connection) -> None:
        tid = self.default_tenant_id
        vendors = [
            (tid, "Acme Cloud Services Inc", normalize_vendor_name("Acme Cloud Services Inc"), json.dumps(["Acme Cloud", "Acme Cloud Services"]), "Software/Cloud", "APPROVED"),
            (tid, "Vertex Office Supplies LLC", normalize_vendor_name("Vertex Office Supplies LLC"), json.dumps(["Vertex Office", "Vertex Supplies"]), "Office Supplies", "APPROVED"),
            (tid, "Northstar Logistics Corp", normalize_vendor_name("Northstar Logistics Corp"), json.dumps(["Northstar Logistics"]), "Logistics", "APPROVED"),
            (tid, "Apex Hardware Partners", normalize_vendor_name("Apex Hardware Partners"), json.dumps(["Apex Hardware"]), "IT Hardware", "APPROVED"),
            (tid, "BlueWave Advisory Group", normalize_vendor_name("BlueWave Advisory Group"), json.dumps(["BlueWave Advisory"]), "Consulting", "APPROVED"),
        ]
        conn.executemany(
            """
            INSERT OR IGNORE INTO approved_vendors
                (tenant_id, vendor_name, normalized_name, aliases_json, category, status)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            vendors,
        )

        pos = [
            ("PO-2026-101", tid, "Acme Cloud Services Inc", normalize_vendor_name("Acme Cloud Services Inc"), 90000, "USD", "OPEN", 0, "Software/Cloud"),
            ("PO-2026-102", tid, "Vertex Office Supplies LLC", normalize_vendor_name("Vertex Office Supplies LLC"), 150000, "USD", "OPEN", 0, "Office Supplies"),
            ("PO-2026-103", tid, "Acme Cloud Services Inc", normalize_vendor_name("Acme Cloud Services Inc"), 240000, "USD", "OPEN", 0, "Software/Cloud"),
            ("PO-2026-104", tid, "Northstar Logistics Corp", normalize_vendor_name("Northstar Logistics Corp"), 300000, "USD", "OPEN", 1, "Logistics"),
            ("PO-2026-105", tid, "Apex Hardware Partners", normalize_vendor_name("Apex Hardware Partners"), 200000, "USD", "OPEN", 1, "IT Hardware"),
            ("PO-2026-106", tid, "BlueWave Advisory Group", normalize_vendor_name("BlueWave Advisory Group"), 120000, "USD", "CLOSED", 1, "Consulting"),
        ]
        conn.executemany(
            """
            INSERT OR IGNORE INTO purchase_orders
                (po_number, tenant_id, vendor_name, normalized_vendor, approved_amount_minor, currency, status, vp_approved, category)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            pos,
        )

        grns = [
            ("GRN-101", tid, "PO-2026-101", 90000, "RECEIVED", "2026-11-28"),
            ("GRN-102", tid, "PO-2026-102", 150000, "RECEIVED", "2026-11-29"),
            ("GRN-103", tid, "PO-2026-103", 240000, "RECEIVED", "2026-12-01"),
            ("GRN-104", tid, "PO-2026-104", 300000, "RECEIVED", "2026-12-02"),
            ("GRN-105", tid, "PO-2026-105", 200000, "RECEIVED", "2026-12-03"),
        ]
        conn.executemany(
            """
            INSERT OR IGNORE INTO goods_receipts
                (grn_number, tenant_id, po_number, received_amount_minor, status, received_date)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            grns,
        )

        now = datetime.now(timezone.utc).isoformat()
        historical = [
            (tid, "INV-2026-0042", "Vertex Office Supplies LLC", normalize_vendor_name("Vertex Office Supplies LLC"), "PO-2026-102", 42000, "USD", "APPROVED", "seeded-hash-0042", "seed-thread-0042", now),
            (tid, "INV-2026-0088", "Apex Hardware Partners", normalize_vendor_name("Apex Hardware Partners"), "PO-2026-105", 140000, "USD", "APPROVED", "seeded-hash-0088", "seed-thread-0088", now),
        ]
        conn.executemany(
            """
            INSERT OR IGNORE INTO processed_invoices
                (tenant_id, invoice_id, vendor_name, normalized_vendor, po_number, total_amount_minor, currency, status, file_hash, thread_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            historical,
        )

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

        with _connect(self.db_path) as conn:
            if file_hash:
                row = conn.execute(
                    """
                    SELECT invoice_id, vendor_name, status, thread_id
                    FROM processed_invoices
                    WHERE tenant_id = ? AND file_hash = ? AND (? IS NULL OR thread_id != ?)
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
                        message=(
                            f"Identical PDF file (SHA-256 match) was already processed as "
                            f"{row['invoice_id']} for {row['vendor_name']} ({row['status']})."
                        ),
                    )

            if norm_vendor and norm_inv_id:
                row = conn.execute(
                    """
                    SELECT invoice_id, vendor_name, status, thread_id
                    FROM processed_invoices
                    WHERE tenant_id = ? AND normalized_vendor = ? AND UPPER(TRIM(invoice_id)) = ?
                      AND (? IS NULL OR thread_id != ?)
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
                        message=(
                            f"Duplicate invoice ID '{row['invoice_id']}' for vendor "
                            f"'{row['vendor_name']}' already processed ({row['status']})."
                        ),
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

        with _connect(self.db_path) as conn:
            vendors = conn.execute(
                "SELECT vendor_name, aliases_json FROM approved_vendors WHERE tenant_id = ? AND status = 'APPROVED'",
                (tenant_id,),
            ).fetchall()

            best_vendor: str | None = None
            best_sim = 0.0
            for v in vendors:
                aliases = json.loads(v["aliases_json"] or "[]")
                sim = _best_vendor_similarity(vendor_name, v["vendor_name"], aliases)
                if sim > best_sim:
                    best_sim = sim
                    best_vendor = v["vendor_name"]

            is_approved_vendor = best_sim >= 85.0
            if not is_approved_vendor:
                findings.append(
                    f"Vendor '{vendor_name or 'UNKNOWN'}' is NOT in the Approved Vendor Registry "
                    f"(highest similarity: {best_sim:.1f}%)."
                )
            elif best_sim < 95.0 and best_vendor:
                findings.append(
                    f"Vendor '{vendor_name}' matched approved vendor '{best_vendor}' via alias/fuzzy "
                    f"similarity ({best_sim:.1f}%)."
                )

            clean_po = (po_number or "").strip().upper()
            if not clean_po or clean_po in {"NONE", "N/A", "NULL", "-"}:
                if invoice_total > non_po_limit:
                    findings.append(
                        f"Invoice total ${invoice_total:.2f} exceeds ${non_po_limit:.2f} non-PO limit without a PO number (POL-002)."
                    )
                    return POMatchResult(
                        po_provided=False,
                        po_number=None,
                        match_status="NO_PO_ABOVE_LIMIT",
                        approved_vendor=is_approved_vendor,
                        vendor_similarity=round(best_sim, 1),
                        matched_vendor_name=best_vendor if is_approved_vendor else None,
                        findings=findings,
                    )
                findings.append(
                    f"No PO referenced; total ${invoice_total:.2f} is within ${non_po_limit:.2f} non-PO threshold."
                )
                return POMatchResult(
                    po_provided=False,
                    po_number=None,
                    match_status="NOT_REQUIRED",
                    approved_vendor=is_approved_vendor,
                    vendor_similarity=round(best_sim, 1),
                    matched_vendor_name=best_vendor if is_approved_vendor else None,
                    findings=findings,
                )

            po_row = conn.execute(
                "SELECT * FROM purchase_orders WHERE tenant_id = ? AND UPPER(TRIM(po_number)) = ?",
                (tenant_id, clean_po),
            ).fetchone()
            if not po_row:
                findings.append(f"Referenced PO '{clean_po}' does not exist in the PO database.")
                return POMatchResult(
                    po_provided=True,
                    po_number=clean_po,
                    match_status="PO_NOT_FOUND",
                    approved_vendor=is_approved_vendor,
                    vendor_similarity=round(best_sim, 1),
                    matched_vendor_name=best_vendor if is_approved_vendor else None,
                    findings=findings,
                )

            po_approved_amt = from_minor_units(int(po_row["approved_amount_minor"]), po_row["currency"])
            vp_approved = bool(po_row["vp_approved"])

            prior_sum_minor = conn.execute(
                """
                SELECT COALESCE(SUM(total_amount_minor), 0) AS total_minor
                FROM processed_invoices
                WHERE tenant_id = ? AND UPPER(TRIM(po_number)) = ?
                  AND status IN ('APPROVED', 'AUTO_APPROVED', 'HUMAN_APPROVED')
                """,
                (tenant_id, clean_po),
            ).fetchone()["total_minor"]
            prior_invoiced = from_minor_units(int(prior_sum_minor), po_row["currency"])
            cumulative = prior_invoiced + invoice_total

            grn_row = conn.execute(
                """
                SELECT COUNT(*) AS cnt, COALESCE(SUM(received_amount_minor), 0) AS rec_minor
                FROM goods_receipts
                WHERE tenant_id = ? AND UPPER(TRIM(po_number)) = ? AND status = 'RECEIVED'
                """,
                (tenant_id, clean_po),
            ).fetchone()
            grn_total = (
                from_minor_units(int(grn_row["rec_minor"]), po_row["currency"])
                if grn_row["cnt"] > 0
                else None
            )

            po_vendor_sim = _best_vendor_similarity(vendor_name, po_row["vendor_name"])
            if po_row["status"] != "OPEN":
                findings.append(
                    f"PO '{clean_po}' has status '{po_row['status']}' (expected OPEN) (POL-012)."
                )
                return POMatchResult(
                    po_provided=True,
                    po_number=clean_po,
                    match_status="PO_CLOSED_OR_CANCELLED",
                    approved_vendor=is_approved_vendor,
                    vendor_similarity=round(po_vendor_sim, 1),
                    matched_vendor_name=po_row["vendor_name"],
                    po_approved_amount=f"{po_approved_amt:.2f}",
                    prior_invoiced_amount=f"{prior_invoiced:.2f}",
                    cumulative_invoiced_amount=f"{cumulative:.2f}",
                    grn_received_amount=f"{grn_total:.2f}" if grn_total is not None else None,
                    vp_approved_on_po=vp_approved,
                    findings=findings,
                )

            if po_vendor_sim < 75.0:
                findings.append(
                    f"Invoice vendor '{vendor_name}' does not match PO '{clean_po}' vendor "
                    f"'{po_row['vendor_name']}' (similarity {po_vendor_sim:.1f}%)."
                )
                return POMatchResult(
                    po_provided=True,
                    po_number=clean_po,
                    match_status="VENDOR_MISMATCH",
                    approved_vendor=is_approved_vendor,
                    vendor_similarity=round(po_vendor_sim, 1),
                    matched_vendor_name=po_row["vendor_name"],
                    po_approved_amount=f"{po_approved_amt:.2f}",
                    prior_invoiced_amount=f"{prior_invoiced:.2f}",
                    cumulative_invoiced_amount=f"{cumulative:.2f}",
                    grn_received_amount=f"{grn_total:.2f}" if grn_total is not None else None,
                    vp_approved_on_po=vp_approved,
                    findings=findings,
                )

            if currency != po_row["currency"]:
                findings.append(
                    f"Currency mismatch: invoice is {currency}, PO '{clean_po}' is {po_row['currency']}."
                )

            allowed_tol = min(
                po_approved_amt * Decimal(str(tolerance_pct)),
                Decimal(str(tolerance_abs)),
            )
            if cumulative > po_approved_amt + allowed_tol:
                findings.append(
                    f"Cumulative billed ${cumulative:.2f} (prior ${prior_invoiced:.2f} + current "
                    f"${invoice_total:.2f}) exceeds PO '{clean_po}' budget ${po_approved_amt:.2f} "
                    f"(tolerance ${allowed_tol:.2f}) (POL-006)."
                )
                return POMatchResult(
                    po_provided=True,
                    po_number=clean_po,
                    match_status="OVER_BUDGET",
                    approved_vendor=is_approved_vendor,
                    vendor_similarity=round(po_vendor_sim, 1),
                    matched_vendor_name=po_row["vendor_name"],
                    po_approved_amount=f"{po_approved_amt:.2f}",
                    prior_invoiced_amount=f"{prior_invoiced:.2f}",
                    cumulative_invoiced_amount=f"{cumulative:.2f}",
                    grn_received_amount=f"{grn_total:.2f}" if grn_total is not None else None,
                    vp_approved_on_po=vp_approved,
                    findings=findings,
                )

            if grn_total is not None and cumulative > grn_total + allowed_tol:
                findings.append(
                    f"3-way match failed: cumulative billed ${cumulative:.2f} exceeds Goods Receipt "
                    f"received amount ${grn_total:.2f} for PO '{clean_po}' (POL-006)."
                )
                return POMatchResult(
                    po_provided=True,
                    po_number=clean_po,
                    match_status="GRN_MISMATCH",
                    approved_vendor=is_approved_vendor,
                    vendor_similarity=round(po_vendor_sim, 1),
                    matched_vendor_name=po_row["vendor_name"],
                    po_approved_amount=f"{po_approved_amt:.2f}",
                    prior_invoiced_amount=f"{prior_invoiced:.2f}",
                    cumulative_invoiced_amount=f"{cumulative:.2f}",
                    grn_received_amount=f"{grn_total:.2f}",
                    vp_approved_on_po=vp_approved,
                    findings=findings,
                )

            status: Literal["MATCHED", "PARTIAL_VENDOR_MATCH"] = (
                "MATCHED" if po_vendor_sim >= 90.0 else "PARTIAL_VENDOR_MATCH"
            )
            findings.append(
                f"3-way match passed for PO '{clean_po}' (cumulative ${cumulative:.2f} / "
                f"PO ${po_approved_amt:.2f}, GRN ${grn_total if grn_total is not None else 'N/A'})."
            )
            return POMatchResult(
                po_provided=True,
                po_number=clean_po,
                match_status=status,
                approved_vendor=is_approved_vendor,
                vendor_similarity=round(po_vendor_sim, 1),
                matched_vendor_name=po_row["vendor_name"],
                po_approved_amount=f"{po_approved_amt:.2f}",
                prior_invoiced_amount=f"{prior_invoiced:.2f}",
                cumulative_invoiced_amount=f"{cumulative:.2f}",
                grn_received_amount=f"{grn_total:.2f}" if grn_total is not None else None,
                vp_approved_on_po=vp_approved,
                findings=findings,
            )

    def _upsert_audit_run_conn(self, conn: sqlite3.Connection, report: AuditReport) -> None:
        ext = report.extracted_invoice or {}
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """
            INSERT INTO audit_runs (
                thread_id, tenant_id, created_by, filename, file_hash, object_key,
                vendor_name, invoice_id, po_number, total_amount, risk_level,
                final_decision, summary, report_json, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(thread_id) DO UPDATE SET
                vendor_name = excluded.vendor_name,
                invoice_id = excluded.invoice_id,
                po_number = excluded.po_number,
                total_amount = excluded.total_amount,
                risk_level = excluded.risk_level,
                final_decision = excluded.final_decision,
                summary = excluded.summary,
                report_json = excluded.report_json,
                updated_at = excluded.updated_at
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
                ext.get("po_number"),
                str(ext.get("total", "0.00")),
                report.risk_level.value,
                report.final_decision.value,
                report.summary,
                report.model_dump_json(),
                report.created_at,
                now,
            ),
        )

    def upsert_audit_run(self, report: AuditReport) -> None:
        with _connect(self.db_path, immediate=True) as conn:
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
        with _connect(self.db_path, immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO audit_events (id, tenant_id, thread_id, node_name, event_type, actor_id, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    uuid.uuid4().hex,
                    tenant_id,
                    thread_id,
                    node_name,
                    event_type,
                    actor_id,
                    json.dumps(payload, default=str),
                    datetime.now(timezone.utc).isoformat(),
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
        with _connect(self.db_path, immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO human_decisions (id, tenant_id, thread_id, reviewer_id, reviewer_role, decision, notes, decided_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    uuid.uuid4().hex,
                    tenant_id,
                    thread_id,
                    reviewer_id,
                    reviewer_role,
                    decision,
                    notes,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

    def finalize_approved_invoice_atomic(
        self,
        report: AuditReport,
        tolerance_pct: float = 0.02,
        tolerance_abs: float = 50.00,
    ) -> tuple[bool, str | None]:
        """Atomically re-verify PO budget & duplicates under write lock, then persist invoice + outbox."""
        ext = report.extracted_invoice or {}
        now = datetime.now(timezone.utc).isoformat()
        with _connect(self.db_path, immediate=True) as conn:
            if (
                report.final_decision in {FinalDecision.AUTO_APPROVED, FinalDecision.HUMAN_APPROVED}
                and ext
                and (ext.get("invoice_id") or report.file_hash)
            ):
                currency = str(ext.get("currency") or "USD")
                inv_minor = to_minor_units(ext.get("total", "0.00"), currency)
                po_num = (ext.get("po_number") or "").strip().upper()
                vendor_name = str(ext.get("vendor_name") or "")
                invoice_id = str(ext.get("invoice_id") or "")

                # Re-check PO budget under BEGIN IMMEDIATE write lock ONLY for AUTO_APPROVED
                # (human overrides in HUMAN_APPROVED are explicitly authorized)
                if po_num and report.final_decision == FinalDecision.AUTO_APPROVED:
                    po_row = conn.execute(
                        "SELECT approved_amount_minor, currency FROM purchase_orders WHERE tenant_id = ? AND UPPER(TRIM(po_number)) = ?",
                        (report.tenant_id, po_num),
                    ).fetchone()
                    if po_row:
                        prior_minor = conn.execute(
                            """
                            SELECT COALESCE(SUM(total_amount_minor), 0) AS s
                            FROM processed_invoices
                            WHERE tenant_id = ? AND UPPER(TRIM(po_number)) = ?
                              AND status IN ('APPROVED', 'AUTO_APPROVED', 'HUMAN_APPROVED')
                            """,
                            (report.tenant_id, po_num),
                        ).fetchone()["s"]
                        po_amt = from_minor_units(int(po_row["approved_amount_minor"]), po_row["currency"])
                        tol_dec = min(po_amt * Decimal(str(tolerance_pct)), Decimal(str(tolerance_abs)))
                        tol_minor = to_minor_units(tol_dec, po_row["currency"])
                        if int(prior_minor) + inv_minor > int(po_row["approved_amount_minor"]) + tol_minor:
                            return False, "Concurrent PO budget exhausted before finalization."

                existing = conn.execute(
                    "SELECT id FROM processed_invoices WHERE thread_id = ? LIMIT 1",
                    (report.thread_id,),
                ).fetchone()
                if not existing:
                    try:
                        conn.execute(
                            """
                            INSERT INTO processed_invoices
                                (tenant_id, invoice_id, vendor_name, normalized_vendor, po_number,
                                 total_amount_minor, currency, status, file_hash, thread_id, created_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                report.tenant_id,
                                invoice_id,
                                vendor_name,
                                normalize_vendor_name(vendor_name),
                                ext.get("po_number"),
                                inv_minor,
                                currency,
                                report.final_decision.value,
                                report.file_hash,
                                report.thread_id,
                                now,
                            ),
                        )
                    except sqlite3.IntegrityError:
                        if report.final_decision == FinalDecision.AUTO_APPROVED:
                            return False, "Concurrent duplicate invoice commit blocked by DB unique constraint."

                conn.execute(
                    """
                    INSERT INTO outbox_events (id, tenant_id, aggregate_id, event_type, payload_json, status, created_at)
                    VALUES (?, ?, ?, ?, ?, 'PENDING', ?)
                    """,
                    (
                        uuid.uuid4().hex,
                        report.tenant_id,
                        report.thread_id,
                        "invoice.approved",
                        json.dumps({"thread_id": report.thread_id, "invoice_id": invoice_id, "total": str(ext.get("total", "0.00"))}),
                        now,
                    ),
                )

            self._upsert_audit_run_conn(conn, report)
            conn.execute(
                """
                INSERT INTO audit_events (id, tenant_id, thread_id, node_name, event_type, actor_id, payload_json, created_at)
                VALUES (?, ?, ?, 'finalize_report_node', 'FINALIZED', ?, ?, ?)
                """,
                (
                    uuid.uuid4().hex,
                    report.tenant_id,
                    report.thread_id,
                    report.human_decision.reviewer_id if report.human_decision else report.created_by,
                    json.dumps({"final_decision": report.final_decision.value, "risk_level": report.risk_level.value}),
                    now,
                ),
            )
        return True, None

    def list_audit_runs(
        self, tenant_id: str, status_filter: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        with _connect(self.db_path) as conn:
            if status_filter:
                rows = conn.execute(
                    """
                    SELECT thread_id, tenant_id, created_by, filename, vendor_name, invoice_id,
                           po_number, total_amount, risk_level, final_decision, summary, created_at, updated_at
                    FROM audit_runs
                    WHERE tenant_id = ? AND final_decision = ?
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (tenant_id, status_filter, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT thread_id, tenant_id, created_by, filename, vendor_name, invoice_id,
                           po_number, total_amount, risk_level, final_decision, summary, created_at, updated_at
                    FROM audit_runs
                    WHERE tenant_id = ?
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (tenant_id, limit),
                ).fetchall()
        return [dict(r) for r in rows]

    def get_audit_run(self, tenant_id: str, thread_id: str) -> dict[str, Any] | None:
        with _connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM audit_runs WHERE tenant_id = ? AND thread_id = ? LIMIT 1",
                (tenant_id, thread_id),
            ).fetchone()
        if not row:
            return None
        data = dict(row)
        data["report"] = json.loads(data.pop("report_json"))
        return data

    def list_purchase_orders(self, tenant_id: str) -> list[dict[str, Any]]:
        with _connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT p.po_number, p.vendor_name, p.approved_amount_minor, p.currency, p.status,
                       p.vp_approved, p.category,
                       COALESCE((
                           SELECT SUM(pi.total_amount_minor)
                           FROM processed_invoices pi
                           WHERE pi.tenant_id = p.tenant_id
                             AND UPPER(TRIM(pi.po_number)) = UPPER(TRIM(p.po_number))
                             AND pi.status IN ('APPROVED', 'AUTO_APPROVED', 'HUMAN_APPROVED')
                       ), 0) AS invoiced_minor,
                       COALESCE((
                           SELECT SUM(gr.received_amount_minor)
                           FROM goods_receipts gr
                           WHERE gr.tenant_id = p.tenant_id
                             AND UPPER(TRIM(gr.po_number)) = UPPER(TRIM(p.po_number))
                             AND gr.status = 'RECEIVED'
                       ), 0) AS received_minor
                FROM purchase_orders p
                WHERE p.tenant_id = ?
                ORDER BY p.po_number
                """,
                (tenant_id,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            cur = d["currency"]
            d["approved_amount"] = f"{from_minor_units(int(d.pop('approved_amount_minor')), cur):.2f}"
            d["invoiced_so_far"] = float(from_minor_units(int(d.pop("invoiced_minor")), cur))
            d["received_amount"] = float(from_minor_units(int(d.pop("received_minor")), cur))
            out.append(d)
        return out
