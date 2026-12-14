"""Terminal report generation & SQLite persistence node."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from invoice_auditor.graph.state import AuditState
from invoice_auditor.schemas import (
    AuditReport,
    DuplicateCheckResult,
    FinalDecision,
    HumanDecision,
    MathCheckResult,
    NodeTraceEntry,
    POMatchResult,
    PolicyCheckResult,
    RiskLevel,
)
from invoice_auditor.services.database import record_processed_invoice, upsert_audit_run


def make_finalize_node(db_path: Path):
    """Create the finalize_report_node that writes final audit reports and approved invoices."""

    async def finalize_report_node(state: AuditState) -> dict[str, Any]:
        t0 = time.perf_counter()
        risk_dict = state.get("risk_assessment") or {}
        risk_level = RiskLevel(risk_dict.get("risk_level", "HIGH"))

        human_raw = state.get("human_decision")
        human_decision = HumanDecision.model_validate(human_raw) if human_raw else None

        if human_decision is not None:
            final_decision = (
                FinalDecision.HUMAN_APPROVED
                if human_decision.decision == "APPROVE"
                else FinalDecision.REJECTED
            )
        else:
            final_decision = FinalDecision.AUTO_APPROVED

        duration_ms = round((time.perf_counter() - t0) * 1000, 2)
        trace = NodeTraceEntry(
            node="finalize_report_node",
            status="completed",
            duration_ms=duration_ms,
            summary=f"Finalized decision: {final_decision.value} (risk={risk_level.value})",
        ).model_dump(mode="json")

        full_trace = list(state.get("node_trace", [])) + [trace]
        report = AuditReport(
            thread_id=state["thread_id"],
            filename=state.get("filename", "unknown.pdf"),
            file_hash=state.get("file_hash", ""),
            final_decision=final_decision,
            risk_level=risk_level,
            summary=risk_dict.get("rationale", "Audit completed."),
            hard_stop_triggers=risk_dict.get("hard_stop_triggers", []),
            math_check=(
                MathCheckResult.model_validate(state["math_result"])
                if state.get("math_result")
                else None
            ),
            duplicate_check=(
                DuplicateCheckResult.model_validate(state["duplicate_result"])
                if state.get("duplicate_result")
                else None
            ),
            po_match=(
                POMatchResult.model_validate(state["po_match_result"])
                if state.get("po_match_result")
                else None
            ),
            policy_check=(
                PolicyCheckResult.model_validate(state["policy_result"])
                if state.get("policy_result")
                else None
            ),
            human_decision=human_decision,
            extracted_invoice=state.get("extracted_invoice"),
            node_trace=full_trace,
            token_usage=state.get("token_usage", {}),
        )

        await asyncio.to_thread(upsert_audit_run, db_path, report)

        extracted = state.get("extracted_invoice")
        if (
            final_decision in {FinalDecision.AUTO_APPROVED, FinalDecision.HUMAN_APPROVED}
            and extracted
            and not state.get("extraction_error")
        ):
            await asyncio.to_thread(
                record_processed_invoice,
                db_path,
                state["thread_id"],
                extracted,
                state.get("file_hash", ""),
                final_decision.value,
            )

        return {
            "final_decision": final_decision.value,
            "audit_report": report.model_dump(mode="json"),
            "node_trace": [trace],
        }

    return finalize_report_node
