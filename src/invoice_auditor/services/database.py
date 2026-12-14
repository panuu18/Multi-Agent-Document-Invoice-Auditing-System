"""SQLite persistence, PO/GRN 3-way matching, duplicate detection, and audit logging."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator

from rapidfuzz import fuzz

from invoice_auditor.schemas import (
    AuditReport,
    DuplicateCheckResult,
    POMatchResult,
)

_LEGAL_SUFFIXES = {
    "inc",
    "incorporated",
    "llc",
    "ltd",
    "limited",
    "corp",
    "corporation",
    "co",
    "company",
    "lp",
    "llp",
    "plc",
    "gmbh",
}


def normalize_vendor_name(name: str) -> str:
    """Normalize a vendor name for deterministic & fuzzy comparisons."""
    if not name:
        return ""
    cleaned = re.sub(r"[^a-zA-Z0-9\s]", " ", name).lower()
    tokens = [t for t in cleaned.split() if t and t not in _LEGAL_SUFFIXES]
    return " ".join(tokens)


@contextmanager
def _connect(db_path: Path) -> Iterator[sqlite3.Connection]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        with conn:
            yield conn
    finally:
        conn.close()


def init_database(db_path: Path, seed_if_empty: bool = True) -> None:
    """Create schema tables and optionally seed mock POs, vendors, and history."""
    with _connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS approved_vendors (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                vendor_name TEXT NOT NULL UNIQUE,
                normalized_name TEXT NOT NULL,
                aliases_json TEXT NOT NULL DEFAULT '[]',
                category TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'APPROVED'
            );

            CREATE TABLE IF NOT EXISTS purchase_orders (
                po_number TEXT PRIMARY KEY,
                vendor_name TEXT NOT NULL,
                normalized_vendor TEXT NOT NULL,
                approved_amount TEXT NOT NULL,
                currency TEXT NOT NULL DEFAULT 'USD',
                status TEXT NOT NULL DEFAULT 'OPEN',
                vp_approved INTEGER NOT NULL DEFAULT 0,
                category TEXT NOT NULL DEFAULT 'General'
            );

            CREATE TABLE IF NOT EXISTS goods_receipts (
                grn_number TEXT PRIMARY KEY,
                po_number TEXT NOT NULL REFERENCES purchase_orders(po_number),
                received_amount TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'RECEIVED',
                received_date TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS processed_invoices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                invoice_id TEXT NOT NULL,
                vendor_name TEXT NOT NULL,
                normalized_vendor TEXT NOT NULL,
                po_number TEXT,
                total_amount TEXT NOT NULL,
                currency TEXT NOT NULL DEFAULT 'USD',
                status TEXT NOT NULL,
                file_hash TEXT NOT NULL,
                thread_id TEXT,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_processed_vendor_inv
                ON processed_invoices (normalized_vendor, invoice_id);
            CREATE INDEX IF NOT EXISTS idx_processed_file_hash
                ON processed_invoices (file_hash);

            CREATE TABLE IF NOT EXISTS audit_runs (
                thread_id TEXT PRIMARY KEY,
                filename TEXT NOT NULL,
                file_hash TEXT NOT NULL,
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
            """
        )

        if seed_if_empty:
            existing_pos = conn.execute("SELECT COUNT(*) FROM purchase_orders").fetchone()[0]
            if existing_pos == 0:
                seed_mock_data(conn)


def seed_mock_data(conn: sqlite3.Connection) -> None:
    """Populate realistic vendors, POs, goods receipts, and one historical invoice."""
    vendors = [
        (
            "Acme Cloud Services Inc",
            normalize_vendor_name("Acme Cloud Services Inc"),
            json.dumps(["Acme Cloud", "Acme Cloud Services"]),
            "Software/Cloud",
            "APPROVED",
        ),
        (
            "Vertex Office Supplies LLC",
            normalize_vendor_name("Vertex Office Supplies LLC"),
            json.dumps(["Vertex Office", "Vertex Supplies"]),
            "Office Supplies",
            "APPROVED",
        ),
        (
            "Northstar Logistics Corp",
            normalize_vendor_name("Northstar Logistics Corp"),
            json.dumps(["Northstar Logistics"]),
            "Logistics",
            "APPROVED",
        ),
        (
            "Apex Hardware Partners",
            normalize_vendor_name("Apex Hardware Partners"),
            json.dumps(["Apex Hardware"]),
            "IT Hardware",
            "APPROVED",
        ),
        (
            "BlueWave Advisory Group",
            normalize_vendor_name("BlueWave Advisory Group"),
            json.dumps(["BlueWave Advisory"]),
            "Consulting",
            "APPROVED",
        ),
    ]
    conn.executemany(
        """
        INSERT OR IGNORE INTO approved_vendors
            (vendor_name, normalized_name, aliases_json, category, status)
        VALUES (?, ?, ?, ?, ?)
        """,
        vendors,
    )

    pos = [
        ("PO-2026-101", "Acme Cloud Services Inc", normalize_vendor_name("Acme Cloud Services Inc"), "900.00", "USD", "OPEN", 0, "Software/Cloud"),
        ("PO-2026-102", "Vertex Office Supplies LLC", normalize_vendor_name("Vertex Office Supplies LLC"), "1500.00", "USD", "OPEN", 0, "Office Supplies"),
        ("PO-2026-103", "Acme Cloud Services Inc", normalize_vendor_name("Acme Cloud Services Inc"), "2400.00", "USD", "OPEN", 0, "Software/Cloud"),
        ("PO-2026-104", "Northstar Logistics Corp", normalize_vendor_name("Northstar Logistics Corp"), "3000.00", "USD", "OPEN", 1, "Logistics"),
        ("PO-2026-105", "Apex Hardware Partners", normalize_vendor_name("Apex Hardware Partners"), "2000.00", "USD", "OPEN", 1, "IT Hardware"),
        ("PO-2026-106", "BlueWave Advisory Group", normalize_vendor_name("BlueWave Advisory Group"), "1200.00", "USD", "CLOSED", 1, "Consulting"),
    ]
    conn.executemany(
        """
        INSERT OR IGNORE INTO purchase_orders
            (po_number, vendor_name, normalized_vendor, approved_amount, currency, status, vp_approved, category)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        pos,
    )

    grns = [
        ("GRN-101", "PO-2026-101", "900.00", "RECEIVED", "2026-11-28"),
        ("GRN-102", "PO-2026-102", "1500.00", "RECEIVED", "2026-11-29"),
        ("GRN-103", "PO-2026-103", "2400.00", "RECEIVED", "2026-12-01"),
        ("GRN-104", "PO-2026-104", "3000.00", "RECEIVED", "2026-12-02"),
        ("GRN-105", "PO-2026-105", "2000.00", "RECEIVED", "2026-12-03"),
    ]
    conn.executemany(
        """
        INSERT OR IGNORE INTO goods_receipts
            (grn_number, po_number, received_amount, status, received_date)
        VALUES (?, ?, ?, ?, ?)
        """,
        grns,
    )

    now = datetime.now(timezone.utc).isoformat()
    historical_invoices = [
        (
            "INV-2026-0042",
            "Vertex Office Supplies LLC",
            normalize_vendor_name("Vertex Office Supplies LLC"),
            "PO-2026-102",
            "420.00",
            "USD",
            "APPROVED",
            "seeded-hash-0042",
            "seed-thread-0042",
            now,
        ),
        (
            "INV-2026-0088",
            "Apex Hardware Partners",
            normalize_vendor_name("Apex Hardware Partners"),
            "PO-2026-105",
            "1400.00",
            "USD",
            "APPROVED",
            "seeded-hash-0088",
            "seed-thread-0088",
            now,
        ),
    ]
    conn.executemany(
        """
        INSERT INTO processed_invoices
            (invoice_id, vendor_name, normalized_vendor, po_number, total_amount, currency, status, file_hash, thread_id, created_at)
        SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
        WHERE NOT EXISTS (
            SELECT 1 FROM processed_invoices WHERE file_hash = ?
        )
        """,
        [row + (row[7],) for row in historical_invoices],
    )


def _best_vendor_similarity(candidate: str, target: str, aliases: list[str] | None = None) -> float:
    norm_cand = normalize_vendor_name(candidate)
    if not norm_cand:
        return 0.0
    targets = [normalize_vendor_name(target)]
    if aliases:
        targets.extend(normalize_vendor_name(a) for a in aliases)
    return float(max((fuzz.token_sort_ratio(norm_cand, t) for t in targets if t), default=0.0))


def check_duplicate_invoice(
    db_path: Path,
    file_hash: str,
    vendor_name: str,
    invoice_id: str,
    current_thread_id: str | None = None,
) -> DuplicateCheckResult:
    """Check if the PDF file hash or (normalized_vendor, invoice_id) already exists."""
    norm_vendor = normalize_vendor_name(vendor_name)
    norm_inv_id = (invoice_id or "").strip().upper()

    with _connect(db_path) as conn:
        if file_hash:
            row = conn.execute(
                """
                SELECT invoice_id, vendor_name, status, thread_id
                FROM processed_invoices
                WHERE file_hash = ? AND (? IS NULL OR thread_id != ?)
                LIMIT 1
                """,
                (file_hash, current_thread_id, current_thread_id),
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
                WHERE normalized_vendor = ? AND UPPER(TRIM(invoice_id)) = ?
                  AND (? IS NULL OR thread_id != ?)
                LIMIT 1
                """,
                (norm_vendor, norm_inv_id, current_thread_id, current_thread_id),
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
    db_path: Path,
    vendor_name: str,
    po_number: str | None,
    invoice_total: Decimal,
    currency: str = "USD",
    tolerance_pct: float = 0.02,
    tolerance_abs: float = 50.00,
    non_po_limit: Decimal = Decimal("500.00"),
) -> POMatchResult:
    """Deterministic vendor check + 3-way PO and GRN budget verification."""
    findings: list[str] = []
    with _connect(db_path) as conn:
        vendors = conn.execute(
            "SELECT vendor_name, aliases_json, status FROM approved_vendors WHERE status = 'APPROVED'"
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
            "SELECT * FROM purchase_orders WHERE UPPER(TRIM(po_number)) = ?",
            (clean_po,),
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

        po_approved_amt = Decimal(str(po_row["approved_amount"]))
        vp_approved = bool(po_row["vp_approved"])

        # Sum prior approved invoices on this PO
        prior_rows = conn.execute(
            """
            SELECT total_amount FROM processed_invoices
            WHERE UPPER(TRIM(po_number)) = ?
              AND status IN ('APPROVED', 'AUTO_APPROVED', 'HUMAN_APPROVED')
            """,
            (clean_po,),
        ).fetchall()
        prior_invoiced = sum((Decimal(str(r["total_amount"])) for r in prior_rows), Decimal("0.00"))
        cumulative = prior_invoiced + invoice_total

        # Goods Receipt Note 3-way check
        grn_rows = conn.execute(
            """
            SELECT received_amount FROM goods_receipts
            WHERE UPPER(TRIM(po_number)) = ? AND status = 'RECEIVED'
            """,
            (clean_po,),
        ).fetchall()
        grn_total = (
            sum((Decimal(str(r["received_amount"])) for r in grn_rows), Decimal("0.00"))
            if grn_rows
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

        status = "MATCHED" if po_vendor_sim >= 90.0 else "PARTIAL_VENDOR_MATCH"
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


def upsert_audit_run(db_path: Path, report: AuditReport) -> None:
    """Persist or update an audit run in SQLite (idempotent by thread_id)."""
    ext = report.extracted_invoice or {}
    now = datetime.now(timezone.utc).isoformat()
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO audit_runs (
                thread_id, filename, file_hash, vendor_name, invoice_id, po_number,
                total_amount, risk_level, final_decision, summary, report_json,
                created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                report.filename,
                report.file_hash,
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


def record_processed_invoice(
    db_path: Path,
    thread_id: str,
    extracted_invoice: dict[str, Any],
    file_hash: str,
    status: str,
) -> None:
    """Record an approved/processed invoice so future runs catch duplicates and cumulative spend."""
    vendor_name = extracted_invoice.get("vendor_name") or ""
    invoice_id = extracted_invoice.get("invoice_id") or ""
    if not invoice_id and not file_hash:
        return
    now = datetime.now(timezone.utc).isoformat()
    with _connect(db_path) as conn:
        existing = conn.execute(
            "SELECT id FROM processed_invoices WHERE thread_id = ? LIMIT 1",
            (thread_id,),
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE processed_invoices SET status = ? WHERE thread_id = ?",
                (status, thread_id),
            )
            return
        conn.execute(
            """
            INSERT INTO processed_invoices
                (invoice_id, vendor_name, normalized_vendor, po_number, total_amount,
                 currency, status, file_hash, thread_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                invoice_id,
                vendor_name,
                normalize_vendor_name(vendor_name),
                extracted_invoice.get("po_number"),
                str(extracted_invoice.get("total", "0.00")),
                extracted_invoice.get("currency") or "USD",
                status,
                file_hash,
                thread_id,
                now,
            ),
        )


def list_audit_runs(
    db_path: Path, status_filter: str | None = None, limit: int = 50
) -> list[dict[str, Any]]:
    with _connect(db_path) as conn:
        if status_filter:
            rows = conn.execute(
                """
                SELECT thread_id, filename, vendor_name, invoice_id, po_number, total_amount,
                       risk_level, final_decision, summary, created_at, updated_at
                FROM audit_runs
                WHERE final_decision = ?
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (status_filter, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT thread_id, filename, vendor_name, invoice_id, po_number, total_amount,
                       risk_level, final_decision, summary, created_at, updated_at
                FROM audit_runs
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
    return [dict(r) for r in rows]


def get_audit_run(db_path: Path, thread_id: str) -> dict[str, Any] | None:
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM audit_runs WHERE thread_id = ? LIMIT 1",
            (thread_id,),
        ).fetchone()
    if not row:
        return None
    data = dict(row)
    data["report"] = json.loads(data.pop("report_json"))
    return data


def list_purchase_orders(db_path: Path) -> list[dict[str, Any]]:
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT p.po_number, p.vendor_name, p.approved_amount, p.currency, p.status,
                   p.vp_approved, p.category,
                   COALESCE((
                       SELECT SUM(CAST(pi.total_amount AS REAL))
                       FROM processed_invoices pi
                       WHERE UPPER(TRIM(pi.po_number)) = UPPER(TRIM(p.po_number))
                         AND pi.status IN ('APPROVED', 'AUTO_APPROVED', 'HUMAN_APPROVED')
                   ), 0.0) AS invoiced_so_far,
                   COALESCE((
                       SELECT SUM(CAST(gr.received_amount AS REAL))
                       FROM goods_receipts gr
                       WHERE UPPER(TRIM(gr.po_number)) = UPPER(TRIM(p.po_number))
                         AND gr.status = 'RECEIVED'
                   ), 0.0) AS received_amount
            FROM purchase_orders p
            ORDER BY p.po_number
            """
        ).fetchall()
    return [dict(r) for r in rows]
