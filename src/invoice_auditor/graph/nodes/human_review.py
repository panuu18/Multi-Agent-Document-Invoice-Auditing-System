"""Side-effect-free Human-in-the-Loop (HITL) interrupt gate node."""

from __future__ import annotations

import time
from typing import Any

from langgraph.types import interrupt

from invoice_auditor.graph.state import AuditState
from invoice_auditor.schemas import HumanDecision, NodeTraceEntry


async def human_review_node(state: AuditState) -> dict[str, Any]:
    """Pause execution for HIGH-risk invoices via LangGraph interrupt().

    CRITICAL: interrupt() MUST be the first operation with zero side effects before it,
    because LangGraph re-executes this node from the top upon Command(resume=...).
    """
    extracted = state.get("extracted_invoice") or {}
    risk = state.get("risk_assessment") or {}

    payload = {
        "thread_id": state.get("thread_id"),
        "filename": state.get("filename"),
        "vendor_name": extracted.get("vendor_name", "UNKNOWN"),
        "invoice_id": extracted.get("invoice_id", "UNKNOWN"),
        "po_number": extracted.get("po_number"),
        "total": str(extracted.get("total", "0.00")),
        "risk_level": risk.get("risk_level", "HIGH"),
        "hard_stop_triggers": risk.get("hard_stop_triggers", []),
        "rationale": risk.get("rationale", "High-risk invoice requires human approval."),
        "question": "Approve or reject this high-risk invoice to continue finalization.",
    }

    t0 = time.perf_counter()
    resume_payload = interrupt(payload)
    duration_ms = round((time.perf_counter() - t0) * 1000, 2)

    if isinstance(resume_payload, dict):
        decision = HumanDecision.model_validate(resume_payload)
    else:
        raw_choice = str(resume_payload).strip().upper()
        normalized = "APPROVE" if raw_choice in {"APPROVE", "APPROVED", "YES"} else "REJECT"
        decision = HumanDecision(
            decision=normalized,
            reviewer="Finance Reviewer",
            notes=f"Resumed with payload: {resume_payload}",
        )

    trace = NodeTraceEntry(
        node="human_review_node",
        status="completed",
        duration_ms=duration_ms,
        summary=f"Human reviewer decision: {decision.decision} by {decision.reviewer}",
    ).model_dump(mode="json")

    return {
        "human_decision": decision.model_dump(mode="json"),
        "node_trace": [trace],
    }
