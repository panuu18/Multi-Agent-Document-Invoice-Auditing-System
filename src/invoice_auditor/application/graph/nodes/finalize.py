"""Terminal report finalization node using atomic repository PO locking & outbox persistence."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from invoice_auditor.application.graph.state import AuditState
from invoice_auditor.config import Settings
from invoice_auditor.domain.models import (
    AuditReport,
    DuplicateCheckResult,
    FinalDecision,
    HumanDecision,
    MathCheckResult,
    NodeTraceEntry,
    PolicyCheckResult,
    POMatchResult,
    RiskLevel,
)
from invoice_auditor.domain.ports import AuditRepositoryPort


def make_finalize_node(settings: Settings, repo: AuditRepositoryPort):
    async def finalize_report_node(state: AuditState) -> dict[str, Any]:
        t0 = time.perf_counter()
        tenant_id = state.get("tenant_id") or settings.default_tenant_id
        created_by = state.get("created_by") or "system"
        risk_dict = dict(state.get("risk_assessment") or {})
        risk_level = RiskLevel(risk_dict.get("risk_level", "HIGH"))
        triggers = list(risk_dict.get("hard_stop_triggers", []))
        summary = risk_dict.get("rationale", "Audit completed.")

        human_raw = state.get("human_decision")
        human_decision = HumanDecision.model_validate(human_raw) if human_raw else None

        if human_decision is not None:
            final_decision = (
                FinalDecision.HUMAN_APPROVED
                if human_decision.decision == "APPROVE"
                else FinalDecision.REJECTED
            )
            await asyncio.to_thread(
                repo.record_human_decision,
                tenant_id,
                state["thread_id"],
                human_decision.reviewer_id or human_decision.reviewer,
                human_decision.decision,
                human_decision.notes,
                human_decision.reviewer_role or "FINANCE_REVIEWER",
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
            tenant_id=tenant_id,
            created_by=created_by,
            filename=state.get("filename", "unknown.pdf"),
            file_hash=state.get("file_hash", ""),
            object_key=state.get("object_key", ""),
            final_decision=final_decision,
            risk_level=risk_level,
            summary=summary,
            hard_stop_triggers=triggers,
            math_check=MathCheckResult.model_validate(state["math_result"]) if state.get("math_result") else None,
            duplicate_check=DuplicateCheckResult.model_validate(state["duplicate_result"]) if state.get("duplicate_result") else None,
            po_match=POMatchResult.model_validate(state["po_match_result"]) if state.get("po_match_result") else None,
            policy_check=PolicyCheckResult.model_validate(state["policy_result"]) if state.get("policy_result") else None,
            human_decision=human_decision,
            extracted_invoice=state.get("extracted_invoice"),
            node_trace=full_trace,
            token_usage=state.get("token_usage", {}),
        )

        ok, conflict_reason = await asyncio.to_thread(
            repo.finalize_approved_invoice_atomic,
            report,
            settings.po_tolerance_pct,
            settings.po_tolerance_abs,
        )
        if not ok:
            # Concurrent PO race or duplicate detected under lock -> escalate safely instead of double-paying
            report.risk_level = RiskLevel.HIGH
            report.final_decision = FinalDecision.REJECTED
            report.hard_stop_triggers = list(dict.fromkeys(report.hard_stop_triggers + ["CONCURRENT_CONFLICT"]))
            report.summary = f"Blocked by transactional integrity check: {conflict_reason}"
            await asyncio.to_thread(repo.upsert_audit_run, report)
            final_decision = FinalDecision.REJECTED

        return {
            "final_decision": final_decision.value,
            "audit_report": report.model_dump(mode="json"),
            "node_trace": [trace],
        }

    return finalize_report_node
