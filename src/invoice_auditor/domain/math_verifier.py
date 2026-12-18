"""Pure Python Decimal arithmetic verification (zero LLM arithmetic)."""

from __future__ import annotations

from decimal import Decimal

from invoice_auditor.domain.models import (
    InvoiceData,
    MathCheckResult,
    MathDiscrepancy,
)


def verify_invoice_math(
    invoice: InvoiceData,
    tolerance: Decimal = Decimal("0.02"),
) -> MathCheckResult:
    """Verify per-line arithmetic and header total arithmetic using pure Decimal math."""
    discrepancies: list[MathDiscrepancy] = []
    rounding_notices: list[str] = []

    if not invoice.line_items:
        discrepancies.append(
            MathDiscrepancy(
                scope="structure",
                message="No line items were extracted from the invoice.",
                expected=">= 1 line item",
                actual="0 line items",
                difference="N/A",
            )
        )

    computed_subtotal = Decimal("0.00")
    for idx, item in enumerate(invoice.line_items, start=1):
        expected_line = (item.quantity * item.unit_price).quantize(Decimal("0.01"))
        actual_line = item.line_total.quantize(Decimal("0.01"))
        diff = abs(expected_line - actual_line)
        computed_subtotal += actual_line

        if diff > tolerance:
            discrepancies.append(
                MathDiscrepancy(
                    scope="line_item",
                    message=(
                        f"Line {idx} ('{item.description}'): {item.quantity} x "
                        f"${item.unit_price:.2f} = ${expected_line:.2f}, but billed ${actual_line:.2f}."
                    ),
                    expected=f"{expected_line:.2f}",
                    actual=f"{actual_line:.2f}",
                    difference=f"{(actual_line - expected_line):+.2f}",
                )
            )
        elif diff > Decimal("0.00"):
            rounding_notices.append(
                f"Line {idx} minor rounding variance of ${diff:.2f} within ${tolerance:.2f} tolerance."
            )

    computed_subtotal = computed_subtotal.quantize(Decimal("0.01"))
    stated_subtotal = invoice.subtotal.quantize(Decimal("0.01"))
    stated_tax = invoice.tax.quantize(Decimal("0.01"))
    stated_shipping = invoice.shipping.quantize(Decimal("0.01"))
    stated_discount = invoice.discount.quantize(Decimal("0.01"))
    stated_total = invoice.total.quantize(Decimal("0.01"))

    if stated_subtotal == Decimal("0.00") and computed_subtotal > Decimal("0.00"):
        rounding_notices.append("Subtotal not explicitly printed; verified from line-item sum.")
        effective_subtotal = computed_subtotal
    else:
        sub_diff = abs(computed_subtotal - stated_subtotal)
        if sub_diff > tolerance:
            discrepancies.append(
                MathDiscrepancy(
                    scope="header",
                    message=(
                        f"Sum of line items (${computed_subtotal:.2f}) does not match "
                        f"stated subtotal (${stated_subtotal:.2f})."
                    ),
                    expected=f"{computed_subtotal:.2f}",
                    actual=f"{stated_subtotal:.2f}",
                    difference=f"{(stated_subtotal - computed_subtotal):+.2f}",
                )
            )
        elif sub_diff > Decimal("0.00"):
            rounding_notices.append(
                f"Subtotal rounding variance of ${sub_diff:.2f} within ${tolerance:.2f} tolerance."
            )
        effective_subtotal = computed_subtotal

    computed_total = (
        effective_subtotal + stated_tax + stated_shipping - stated_discount
    ).quantize(Decimal("0.01"))
    total_diff = abs(computed_total - stated_total)
    if total_diff > tolerance:
        discrepancies.append(
            MathDiscrepancy(
                scope="header",
                message=(
                    f"Computed total (${computed_subtotal:.2f} + ${stated_tax:.2f} tax + "
                    f"${stated_shipping:.2f} shipping - ${stated_discount:.2f} discount = "
                    f"${computed_total:.2f}) does not match stated total (${stated_total:.2f})."
                ),
                expected=f"{computed_total:.2f}",
                actual=f"{stated_total:.2f}",
                difference=f"{(stated_total - computed_total):+.2f}",
            )
        )
    elif total_diff > Decimal("0.00"):
        rounding_notices.append(
            f"Grand total rounding variance of ${total_diff:.2f} within ${tolerance:.2f} tolerance."
        )

    if stated_total < Decimal("0.00") and not invoice.is_credit_memo:
        discrepancies.append(
            MathDiscrepancy(
                scope="structure",
                message="Negative total on non-credit-memo invoice.",
                expected=">= 0.00",
                actual=f"{stated_total:.2f}",
                difference="N/A",
            )
        )

    return MathCheckResult(
        passed=len(discrepancies) == 0,
        computed_subtotal=f"{computed_subtotal:.2f}",
        stated_subtotal=f"{stated_subtotal:.2f}",
        computed_total=f"{computed_total:.2f}",
        stated_total=f"{stated_total:.2f}",
        rounding_notice="; ".join(rounding_notices) if rounding_notices else None,
        discrepancies=discrepancies,
    )
