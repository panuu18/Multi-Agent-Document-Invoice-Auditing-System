"""Auditor & Triage node: deterministic hard-stop triggers + non-downgradeable narrative."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from invoice_auditor.application.graph.state import AuditState
from invoice_auditor.config import Settings
from invoice_auditor.domain.models import (
    AuditReport,
    DuplicateCheckResult,
    FinalDecision,
    MathCheckResult,
    NodeTraceEntry,
    PolicyCheckResult,
    POMatchResult,
    RiskAssessment,
    RiskLevel,
)
from invoice_auditor.domain.ports import AuditRepositoryPort
from invoice_auditor.domain.risk_engine import compute_deterministic_triggers


class AuditorNarrative(BaseModel):
    suggested_risk_level: RiskLevel = Field(default=RiskLevel.LOW)
    rationale: str
    recommended_action: str


def make_auditor_node(
    settings: Settings,
    repo: AuditRepositoryPort,
    llm: Any | None = None,
    demo_mode: bool | None = None,
):
    async def auditor_node(state: AuditState) -> dict[str, Any]:
        t0 = time.perf_counter()
        tenant_id = state.get("tenant_id") or settings.default_tenant_id
        created_by = state.get("created_by") or "system"
        floor_risk, triggers, reasons = compute_deterministic_triggers(state)

        rationale = (
            " | ".join(dict.fromkeys(reasons))
            if reasons
            else (
                "All arithmetic, 3-way PO/GRN matching, duplicate screening, and company "
                "procurement policy checks passed with zero discrepancies."
            )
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
                structured_llm = active_llm.with_structured_output(AuditorNarrative, include_raw=True)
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
                pass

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

        if requires_hitl and state.get("thread_id"):
            pending_report = AuditReport(
                thread_id=state["thread_id"],
                tenant_id=tenant_id,
                created_by=created_by,
                filename=state.get("filename", "unknown.pdf"),
                file_hash=state.get("file_hash", ""),
                object_key=state.get("object_key", ""),
                final_decision=FinalDecision.PENDING_REVIEW,
                risk_level=final_risk,
                summary=rationale,
                hard_stop_triggers=triggers,
                math_check=MathCheckResult.model_validate(state["math_result"]) if state.get("math_result") else None,
                duplicate_check=DuplicateCheckResult.model_validate(state["duplicate_result"]) if state.get("duplicate_result") else None,
                po_match=POMatchResult.model_validate(state["po_match_result"]) if state.get("po_match_result") else None,
                policy_check=PolicyCheckResult.model_validate(state["policy_result"]) if state.get("policy_result") else None,
                extracted_invoice=state.get("extracted_invoice"),
                node_trace=list(state.get("node_trace", [])) + [trace],
                token_usage=state.get("token_usage", {}),
            )
            await asyncio.to_thread(repo.upsert_audit_run, pending_report)
            await asyncio.to_thread(
                repo.append_audit_event,
                tenant_id,
                state["thread_id"],
                "auditor_node",
                "PAUSED_FOR_HITL",
                created_by,
                {"risk_level": final_risk.value, "triggers": triggers},
            )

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
