"""Math check node delegating to pure domain Decimal verifier."""

from __future__ import annotations

import time
from decimal import Decimal
from typing import Any

from invoice_auditor.application.graph.state import AuditState
from invoice_auditor.config import get_settings
from invoice_auditor.domain.math_verifier import verify_invoice_math
from invoice_auditor.domain.models import (
    InvoiceData,
    MathCheckResult,
    MathDiscrepancy,
    NodeTraceEntry,
)


async def math_check_node(state: AuditState) -> dict[str, Any]:
    t0 = time.perf_counter()
    tolerance = Decimal(str(get_settings().math_tolerance))
    raw_inv = state.get("extracted_invoice")

    if not raw_inv:
        result = MathCheckResult(
            passed=False,
            computed_subtotal="0.00",
            stated_subtotal="0.00",
            computed_total="0.00",
            stated_total="0.00",
            discrepancies=[
                MathDiscrepancy(
                    scope="structure",
                    message="No extracted invoice payload available for math check.",
                    expected="InvoiceData",
                    actual="None",
                    difference="N/A",
                )
            ],
        )
    else:
        invoice = InvoiceData.model_validate(raw_inv)
        result = verify_invoice_math(invoice, tolerance=tolerance)

    duration_ms = round((time.perf_counter() - t0) * 1000, 2)
    summary = (
        f"Math passed (total=${result.stated_total})"
        if result.passed
        else f"Math failed ({len(result.discrepancies)} discrepancy/ies)"
    )
    trace = NodeTraceEntry(
        node="math_check_node", status="completed", duration_ms=duration_ms, summary=summary
    ).model_dump(mode="json")

    return {"math_result": result.model_dump(mode="json"), "node_trace": [trace]}
