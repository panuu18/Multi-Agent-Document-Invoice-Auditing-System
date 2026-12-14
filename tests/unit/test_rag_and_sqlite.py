"""Unit tests for policy vector RAG and deterministic SQLite PO/GRN/duplicate tools."""

from __future__ import annotations

import shutil
import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from invoice_auditor.services.database import (
    check_duplicate_invoice,
    lookup_purchase_order_and_vendor,
)
from invoice_auditor.services.policy_rag import PolicyVectorStore
from tests.conftest import POLICY_PDF


def test_policy_rag_chunks_and_retrieval(policy_store: PolicyVectorStore) -> None:
    assert len(policy_store.chunks) == 12
    pol10 = next(c for c in policy_store.chunks if c.rule_id == "POL-010")
    assert "15%" in pol10.text

    saas_hits = policy_store.search("Software SaaS approval over $1000 VP Engineering", k=3)
    assert any(h["rule_id"] == "POL-003" for h in saas_hits)

    banned_hits = policy_store.search("alcohol spirits bar banned expense", k=4)
    assert any(h["rule_id"] == "POL-009" for h in banned_hits)


def test_policy_rag_rebuilds_on_pdf_change(tmp_path: Path) -> None:
    pdf_copy = tmp_path / "policy.pdf"
    shutil.copyfile(POLICY_PDF, pdf_copy)
    idx_dir = tmp_path / "idx"

    store1 = PolicyVectorStore(pdf_copy, idx_dir)
    store1.ensure_loaded()
    manifest1 = (idx_dir / "manifest.json").read_text(encoding="utf-8")

    # Append a byte so SHA-256 changes; index should rebuild cleanly
    pdf_copy.write_bytes(pdf_copy.read_bytes() + b"\n% updated\n")
    store2 = PolicyVectorStore(pdf_copy, idx_dir)
    store2.ensure_loaded()
    manifest2 = (idx_dir / "manifest.json").read_text(encoding="utf-8")
    assert manifest1 != manifest2


def test_duplicate_detection_vendor_scoped_and_hash(seeded_db: Path) -> None:
    # Seeded: Vertex Office Supplies LLC has INV-2026-0042 (seeded-hash-0042)
    dup_same = check_duplicate_invoice(
        seeded_db, "new-hash", "Vertex Office Supplies", "INV-2026-0042"
    )
    assert dup_same.is_duplicate is True
    assert dup_same.match_type == "VENDOR_AND_INVOICE_ID"

    # Different vendor using same invoice ID must NOT false-positive
    diff_vendor = check_duplicate_invoice(
        seeded_db, "new-hash-2", "Acme Cloud Services Inc", "INV-2026-0042"
    )
    assert diff_vendor.is_duplicate is False

    # Identical SHA-256 file hash must flag even if invoice_id changed
    dup_hash = check_duplicate_invoice(
        seeded_db, "seeded-hash-0042", "Completely Different Vendor", "INV-9999"
    )
    assert dup_hash.is_duplicate is True
    assert dup_hash.match_type == "FILE_HASH"


def test_po_matching_all_edge_cases(seeded_db: Path) -> None:
    # 1. Clean exact match + fuzzy vendor alias
    ok = lookup_purchase_order_and_vendor(
        seeded_db, "Acme Cloud Services", "PO-2026-101", Decimal("810.00")
    )
    assert ok.match_status == "MATCHED"
    assert ok.approved_vendor is True

    # 2. Non-PO under $500 -> NOT_REQUIRED
    non_po_ok = lookup_purchase_order_and_vendor(
        seeded_db, "Acme Cloud Services Inc", None, Decimal("250.00")
    )
    assert non_po_ok.match_status == "NOT_REQUIRED"

    # 3. Non-PO above $500 -> NO_PO_ABOVE_LIMIT
    non_po_bad = lookup_purchase_order_and_vendor(
        seeded_db, "ShadowByte Consulting Group", None, Decimal("1200.00")
    )
    assert non_po_bad.match_status == "NO_PO_ABOVE_LIMIT"
    assert non_po_bad.approved_vendor is False

    # 4. Closed PO
    closed = lookup_purchase_order_and_vendor(
        seeded_db, "BlueWave Advisory Group", "PO-2026-106", Decimal("500.00")
    )
    assert closed.match_status == "PO_CLOSED_OR_CANCELLED"

    # 5. Cumulative over-budget on PO-2026-105 ($2000 budget, $1400 prior billed)
    over = lookup_purchase_order_and_vendor(
        seeded_db, "Apex Hardware Partners", "PO-2026-105", Decimal("864.00")
    )
    assert over.match_status == "OVER_BUDGET"

    # 6. 3-way GRN mismatch (PO budget raised above GRN received)
    with closing(sqlite3.connect(seeded_db)) as conn:
        with conn:
            conn.execute(
                "UPDATE purchase_orders SET approved_amount = '5000.00' WHERE po_number = 'PO-2026-101'"
            )
    grn_bad = lookup_purchase_order_and_vendor(
        seeded_db, "Acme Cloud Services Inc", "PO-2026-101", Decimal("1200.00")
    )
    assert grn_bad.match_status == "GRN_MISMATCH"
