"""Unit tests for deterministic Decimal math verification node."""

from __future__ import annotations

from decimal import Decimal

from invoice_auditor.graph.nodes.math_check import verify_invoice_math
from invoice_auditor.schemas import InvoiceData, LineItem


def test_clean_decimal_precision_no_float_bug() -> None:
    # Classic float trap: 0.10 + 0.20 == 0.30000000000000004 in IEEE-754
    inv = InvoiceData(
        vendor_name="Acme",
        invoice_id="INV-1",
        line_items=[
            LineItem(description="A", quantity="1", unit_price="0.10", line_total="0.10"),
            LineItem(description="B", quantity="1", unit_price="0.20", line_total="0.20"),
        ],
        subtotal="0.30",
        tax="0.00",
        total="0.30",
    )
    res = verify_invoice_math(inv)
    assert res.passed is True
    assert res.computed_total == "0.30"


def test_header_total_mismatch_flagged() -> None:
    inv = InvoiceData(
        vendor_name="Vertex Office Supplies LLC",
        invoice_id="INV-2026-1002",
        line_items=[
            LineItem(description="Chairs", quantity="2", unit_price="200.00", line_total="400.00"),
            LineItem(description="Desks", quantity="2", unit_price="150.00", line_total="300.00"),
        ],
        subtotal="700.00",
        tax="56.00",
        total="896.00",
    )
    res = verify_invoice_math(inv)
    assert res.passed is False
    assert any(d.scope == "header" and d.difference == "+140.00" for d in res.discrepancies)


def test_line_item_multiplication_error_flagged() -> None:
    inv = InvoiceData(
        vendor_name="Acme",
        invoice_id="INV-2",
        line_items=[
            LineItem(description="Widget", quantity="3", unit_price="50.00", line_total="180.00"),
        ],
        subtotal="180.00",
        tax="0.00",
        total="180.00",
    )
    res = verify_invoice_math(inv)
    assert res.passed is False
    assert any(d.scope == "line_item" for d in res.discrepancies)


def test_rounding_tolerance_boundary() -> None:
    ok_inv = InvoiceData(
        vendor_name="Acme",
        invoice_id="INV-TOL-OK",
        line_items=[LineItem(description="Item", quantity="3", unit_price="33.33", line_total="100.00")],
        subtotal="100.00",
        tax="0.00",
        total="100.00",
    )
    res_ok = verify_invoice_math(ok_inv, tolerance=Decimal("0.02"))
    assert res_ok.passed is True
    assert res_ok.rounding_notice is not None

    bad_inv = InvoiceData(
        vendor_name="Acme",
        invoice_id="INV-TOL-BAD",
        line_items=[LineItem(description="Item", quantity="3", unit_price="33.33", line_total="100.03")],
        subtotal="100.03",
        tax="0.00",
        total="100.03",
    )
    res_bad = verify_invoice_math(bad_inv, tolerance=Decimal("0.02"))
    assert res_bad.passed is False


def test_omitted_subtotal_and_credit_memo_handling() -> None:
    omitted_sub = InvoiceData(
        vendor_name="Acme",
        invoice_id="INV-NOSUB",
        line_items=[LineItem(description="Fee", quantity="1", unit_price="100.00", line_total="100.00")],
        subtotal="0.00",
        tax="8.00",
        total="108.00",
    )
    assert verify_invoice_math(omitted_sub).passed is True

    neg_non_credit = InvoiceData(
        vendor_name="Acme",
        invoice_id="INV-NEG",
        line_items=[LineItem(description="Adj", quantity="1", unit_price="-50.00", line_total="-50.00")],
        subtotal="-50.00",
        tax="0.00",
        total="-50.00",
        is_credit_memo=False,
    )
    assert verify_invoice_math(neg_non_credit).passed is False
    neg_credit = neg_non_credit.model_copy(update={"is_credit_memo": True})
    assert verify_invoice_math(neg_credit).passed is True
