"""Auditor & Triage node: enforces deterministic hard-stop risk rules + rationale synthesis."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from invoice_auditor.config import Settings
from invoice_auditor.graph.state import AuditState
from invoice_auditor.schemas import (
    AuditReport,
    DuplicateCheckResult,
    FinalDecision,
    MathCheckResult,
    NodeTraceEntry,
    POMatchResult,
    PolicyCheckResult,
    RiskAssessment,
    RiskLevel,
)
from invoice_auditor.services.database import upsert_audit_run


class AuditorNarrative(BaseModel):
    suggested_risk_level: RiskLevel = Field(default=RiskLevel.LOW)
    rationale: str
    recommended_action: str


def compute_deterministic_triggers(state: AuditState) -> tuple[RiskLevel, list[str], list[str]]:
    """Compute non-overridable risk triggers and findings before optional LLM synthesis."""
    triggers: list[str] = []
    reasons: list[str] = []

    if state.get("extraction_error") or not state.get("extracted_invoice"):
        triggers.append("EXTRACTION_FAILED")
        reasons.append(state.get("extraction_error") or "Document extraction failed.")
        return RiskLevel.HIGH, triggers, reasons

    math_res = state.get("math_result") or {}
    if not math_res.get("passed", True):
        triggers.append("MATH_MISMATCH")
        for d in math_res.get("discrepancies", []):
            reasons.append(d.get("message", "Math discrepancy detected."))

    dup_res = state.get("duplicate_result") or {}
    if dup_res.get("is_duplicate"):
        triggers.append("DUPLICATE_INVOICE")
        reasons.append(dup_res.get("message", "Duplicate invoice detected."))

    po_res = state.get("po_match_result") or {}
    if not po_res.get("approved_vendor", False):
        triggers.append("UNAPPROVED_VENDOR")
        reasons.extend(po_res.get("findings", []))

    po_status = po_res.get("match_status")
    po_trigger_map = {
        "NO_PO_ABOVE_LIMIT": "NO_PO_ABOVE_LIMIT",
        "PO_NOT_FOUND": "PO_NOT_FOUND",
        "PO_CLOSED_OR_CANCELLED": "PO_CLOSED_OR_CANCELLED",
        "VENDOR_MISMATCH": "VENDOR_MISMATCH",
        "OVER_BUDGET": "PO_OVER_BUDGET",
        "GRN_MISMATCH": "GRN_MISMATCH",
    }
    if po_status in po_trigger_map:
        triggers.append(po_trigger_map[po_status])
        for f in po_res.get("findings", []):
            if f not in reasons:
                reasons.append(f)

    policy_res = state.get("policy_result") or {}
    medium_hits = 0
    for v in policy_res.get("violations", []):
        sev = str(v.get("severity", "HIGH")).upper()
        if sev == "HIGH":
            if "POLICY_VIOLATION" not in triggers:
                triggers.append("POLICY_VIOLATION")
            reasons.append(f"[{v.get('rule_id')}] {v.get('reason')}")
        elif sev == "MEDIUM":
            medium_hits += 1
            reasons.append(f"[{v.get('rule_id')}] {v.get('reason')}")

    if po_status == "PARTIAL_VENDOR_MATCH" or policy_res.get("warnings"):
        medium_hits += 1
        reasons.extend(policy_res.get("warnings", []))

    if triggers:
        return RiskLevel.HIGH, triggers, reasons
    if medium_hits > 0:
        return RiskLevel.MEDIUM, triggers, reasons
    return RiskLevel.LOW, triggers, reasons


def make_auditor_node(
    settings: Settings,
    db_path: Path,
    llm: Any | None = None,
    demo_mode: bool | None = None,
):
    """Create the auditor_node that triages findings and records PENDING_REVIEW for HIGH risk."""

    async def auditor_node(state: AuditState) -> dict[str, Any]:
        t0 = time.perf_counter()
        floor_risk, triggers, reasons = compute_deterministic_triggers(state)

        if reasons:
            rationale = " | ".join(dict.fromkeys(reasons))
        else:
            rationale = (
                "All arithmetic, 3-way PO/GRN matching, duplicate screening, and company "
                "procurement policy checks passed with zero discrepancies."
            )

        recommended_action = (
            "Escalate to Human-in-the-Loop Finance Reviewer for Approve/Reject decision."
            if floor_risk == RiskLevel.HIGH
            else "Auto-approve and archive audit report."
        )

        final_risk = floor_risk
        token_usage: dict[str, int] = {}
        use_demo = settings.demo_mode if demo_mode is None else demo_mode
        active_llm = llm
        if active_llm is None and not use_demo and settings.resolved_api_key and state.get("extracted_invoice"):
            from langchain_google_genai import ChatGoogleGenerativeAI

            active_llm = ChatGoogleGenerativeAI(
                model=settings.gemini_model,
                google_api_key=settings.resolved_api_key,
            )

        if active_llm is not None and state.get("extracted_invoice"):
            try:
                structured_llm = active_llm.with_structured_output(
                    AuditorNarrative, include_raw=True
                )
                prompt = (
                    "Synthesize an executive audit triage summary. You may NEVER downgrade a "
                    f"deterministic risk floor of {floor_risk.value}.\n"
                    "If deterministic findings are empty and floor_risk is LOW, keep "
                    "suggested_risk_level as LOW—do NOT escalate clean multi-page invoices or "
                    "compliant tax rates to MEDIUM.\n\n"
                    f"Deterministic Risk Floor: {floor_risk.value}\n"
                    f"Hard-stop triggers: {triggers}\n"
                    f"Deterministic findings: {reasons}\n"
                    f"Invoice: {json.dumps(state.get('extracted_invoice'), indent=2)}"
                )
                resp = await structured_llm.ainvoke(
                    [
                        SystemMessage(content="You are a Lead Enterprise Invoice Auditor."),
                        HumanMessage(content=prompt),
                    ]
                )
                narrative: AuditorNarrative | None = None
                if isinstance(resp, AuditorNarrative):
                    narrative = resp
                elif isinstance(resp, dict):
                    if resp.get("parsed") is not None:
                        narrative = AuditorNarrative.model_validate(resp["parsed"])
                    raw_msg = resp.get("raw")
                    usage = getattr(raw_msg, "usage_metadata", None) or {}
                    if isinstance(usage, dict):
                        token_usage = {
                            "input_tokens": int(usage.get("input_tokens", 0) or 0),
                            "output_tokens": int(usage.get("output_tokens", 0) or 0),
                            "total_tokens": int(usage.get("total_tokens", 0) or 0),
                        }
                if narrative is not None:
                    rank = {RiskLevel.LOW: 0, RiskLevel.MEDIUM: 1, RiskLevel.HIGH: 2}
                    if rank[narrative.suggested_risk_level] > rank[final_risk]:
                        final_risk = narrative.suggested_risk_level
                    if narrative.rationale.strip():
                        rationale = narrative.rationale.strip()
                    if narrative.recommended_action.strip():
                        recommended_action = narrative.recommended_action.strip()
            except Exception:
                pass  # Deterministic rationale remains authoritative

        requires_hitl = final_risk == RiskLevel.HIGH
        assessment = RiskAssessment(
            risk_level=final_risk,
            hard_stop_triggers=triggers,
            rationale=rationale,
            recommended_action=recommended_action,
            requires_human_review=requires_hitl,
        )

        duration_ms = round((time.perf_counter() - t0) * 1000, 2)
        trace = NodeTraceEntry(
            node="auditor_node",
            status="completed",
            duration_ms=duration_ms,
            summary=f"Assigned risk={final_risk.value} (triggers={triggers or ['NONE']})",
        ).model_dump(mode="json")

        # Persist PENDING_REVIEW record so HITL queue survives UI/server reloads before interrupt()
        if requires_hitl and state.get("thread_id"):
            pending_report = AuditReport(
                thread_id=state["thread_id"],
                filename=state.get("filename", "unknown.pdf"),
                file_hash=state.get("file_hash", ""),
                final_decision=FinalDecision.PENDING_REVIEW,
                risk_level=final_risk,
                summary=rationale,
                hard_stop_triggers=triggers,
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
                extracted_invoice=state.get("extracted_invoice"),
                node_trace=list(state.get("node_trace", [])) + [trace],
                token_usage=state.get("token_usage", {}),
            )
            await asyncio.to_thread(upsert_audit_run, db_path, pending_report)

        return {
            "risk_assessment": assessment.model_dump(mode="json"),
            "final_decision": (
                FinalDecision.PENDING_REVIEW.value
                if requires_hitl
                else FinalDecision.AUTO_APPROVED.value
            ),
            "node_trace": [trace],
            "token_usage": token_usage,
        }

    return auditor_node
