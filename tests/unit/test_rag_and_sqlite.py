"""Unit tests for policy vector store, SQLite repository, atomic PO locking, and RBAC/SoD."""

from __future__ import annotations

import shutil
import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path

import pytest

from invoice_auditor.domain.models import AuditReport, FinalDecision, RiskLevel, Role, UserClaims
from invoice_auditor.domain.risk_engine import AuthorizationViolation, authorize_hitl_decision
from invoice_auditor.infrastructure.db.sqlite_repo import DEFAULT_TENANT_ID, SqliteAuditRepository
from invoice_auditor.infrastructure.vector.policy_stores import LocalPolicyVectorStore
from tests.conftest import POLICY_PDF


def test_policy_rag_chunks_and_retrieval(policy_store: LocalPolicyVectorStore) -> None:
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

    store1 = LocalPolicyVectorStore(pdf_copy, idx_dir)
    store1.ensure_loaded()
    manifest1 = (idx_dir / "manifest.json").read_text(encoding="utf-8")

    pdf_copy.write_bytes(pdf_copy.read_bytes() + b"\n% updated\n")
    store2 = LocalPolicyVectorStore(pdf_copy, idx_dir)
    store2.ensure_loaded()
    manifest2 = (idx_dir / "manifest.json").read_text(encoding="utf-8")
    assert manifest1 != manifest2


def test_duplicate_detection_vendor_scoped_and_hash(seeded_repo: SqliteAuditRepository) -> None:
    tid = DEFAULT_TENANT_ID
    dup_same = seeded_repo.check_duplicate_invoice(
        tid, "new-hash", "Vertex Office Supplies", "INV-2026-0042"
    )
    assert dup_same.is_duplicate is True
    assert dup_same.match_type == "VENDOR_AND_INVOICE_ID"

    diff_vendor = seeded_repo.check_duplicate_invoice(
        tid, "new-hash-2", "Acme Cloud Services Inc", "INV-2026-0042"
    )
    assert diff_vendor.is_duplicate is False

    dup_hash = seeded_repo.check_duplicate_invoice(
        tid, "seeded-hash-0042", "Completely Different Vendor", "INV-9999"
    )
    assert dup_hash.is_duplicate is True
    assert dup_hash.match_type == "FILE_HASH"

    # Cross-tenant isolation: tenant B does not collide with tenant A
    other_tenant = seeded_repo.check_duplicate_invoice(
        "tenant-b", "seeded-hash-0042", "Vertex Office Supplies LLC", "INV-2026-0042"
    )
    assert other_tenant.is_duplicate is False


def test_po_matching_all_edge_cases_and_atomic_race_lock(seeded_repo: SqliteAuditRepository) -> None:
    tid = DEFAULT_TENANT_ID
    ok = seeded_repo.lookup_purchase_order_and_vendor(
        tid, "Acme Cloud Services", "PO-2026-101", Decimal("810.00")
    )
    assert ok.match_status == "MATCHED"
    assert ok.approved_vendor is True

    assert (
        seeded_repo.lookup_purchase_order_and_vendor(
            tid, "Acme Cloud Services Inc", None, Decimal("250.00")
        ).match_status
        == "NOT_REQUIRED"
    )
    assert (
        seeded_repo.lookup_purchase_order_and_vendor(
            tid, "ShadowByte Consulting Group", None, Decimal("1200.00")
        ).match_status
        == "NO_PO_ABOVE_LIMIT"
    )
    assert (
        seeded_repo.lookup_purchase_order_and_vendor(
            tid, "BlueWave Advisory Group", "PO-2026-106", Decimal("500.00")
        ).match_status
        == "PO_CLOSED_OR_CANCELLED"
    )
    assert (
        seeded_repo.lookup_purchase_order_and_vendor(
            tid, "Apex Hardware Partners", "PO-2026-105", Decimal("864.00")
        ).match_status
        == "OVER_BUDGET"
    )

    # Atomic concurrent PO protection: PO-2026-105 ($2000 limit, $1400 prior -> $600 remaining)
    # Two concurrent $500 invoices: first commits cleanly, second is blocked atomically!
    r1 = AuditReport(
        thread_id="race-1",
        tenant_id=tid,
        filename="r1.pdf",
        file_hash="hash-r1",
        final_decision=FinalDecision.AUTO_APPROVED,
        risk_level=RiskLevel.LOW,
        summary="ok",
        extracted_invoice={
            "vendor_name": "Apex Hardware Partners",
            "invoice_id": "INV-RACE-1",
            "po_number": "PO-2026-105",
            "total": "500.00",
            "currency": "USD",
        },
    )
    r2 = AuditReport(
        thread_id="race-2",
        tenant_id=tid,
        filename="r2.pdf",
        file_hash="hash-r2",
        final_decision=FinalDecision.AUTO_APPROVED,
        risk_level=RiskLevel.LOW,
        summary="ok",
        extracted_invoice={
            "vendor_name": "Apex Hardware Partners",
            "invoice_id": "INV-RACE-2",
            "po_number": "PO-2026-105",
            "total": "500.00",
            "currency": "USD",
        },
    )
    ok1, err1 = seeded_repo.finalize_approved_invoice_atomic(r1)
    assert ok1 is True and err1 is None
    ok2, err2 = seeded_repo.finalize_approved_invoice_atomic(r2)
    assert ok2 is False and "budget" in (err2 or "").lower()

    # Verify outbox event created only once for r1
    with closing(sqlite3.connect(seeded_repo.db_path)) as conn:
        outbox_cnt = conn.execute("SELECT COUNT(*) FROM outbox_events").fetchone()[0]
    assert outbox_cnt == 1


def test_rbac_abac_and_separation_of_duties() -> None:
    clerk = UserClaims(user_id="u-clerk", tenant_id="t1", email="c@acme", role=Role.AP_CLERK)
    reviewer = UserClaims(
        user_id="u-rev", tenant_id="t1", email="r@acme", role=Role.FINANCE_REVIEWER, approval_limit_minor=1_000_000
    )
    vp = UserClaims(user_id="u-vp", tenant_id="t1", email="vp@acme", role=Role.VP_FINANCE)

    state = {
        "tenant_id": "t1",
        "created_by": "u-clerk",
        "extracted_invoice": {"total": "896.00", "currency": "USD"},
        "policy_result": {"violations": []},
    }
    # Clerk cannot approve
    with pytest.raises(AuthorizationViolation):
        authorize_hitl_decision(clerk, state, "APPROVE")

    # Reviewer cannot self-approve
    with pytest.raises(AuthorizationViolation):
        authorize_hitl_decision(reviewer, {**state, "created_by": "u-rev"}, "APPROVE")

    # Reviewer cannot approve > $10k or POL-003 VP software threshold
    high_val_state = {**state, "extracted_invoice": {"total": "15000.00", "currency": "USD"}}
    with pytest.raises(AuthorizationViolation):
        authorize_hitl_decision(reviewer, high_val_state, "APPROVE")

    pol3_state = {**state, "policy_result": {"violations": [{"rule_id": "POL-003"}]}}
    with pytest.raises(AuthorizationViolation):
        authorize_hitl_decision(reviewer, pol3_state, "APPROVE")

    # VP can approve high-value & POL-003
    authorize_hitl_decision(vp, high_val_state, "APPROVE")
    authorize_hitl_decision(vp, pol3_state, "APPROVE")
