"""Deterministic risk engine, hard-stop escalation rules, and HITL RBAC/ABAC/SoD checks."""

from __future__ import annotations

from typing import Any, Mapping

from invoice_auditor.domain.models import RiskLevel, Role, UserClaims, to_minor_units


class AuthorizationViolation(PermissionError):
    """Raised when RBAC, ABAC approval limits, or Separation of Duties fail."""


def compute_deterministic_triggers(
    state: Mapping[str, Any],
) -> tuple[RiskLevel, list[str], list[str]]:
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


def authorize_hitl_decision(
    user: UserClaims,
    audit_state: Mapping[str, Any],
    decision: str,
    enforce_sod: bool = True,
) -> None:
    """Enforce RBAC, Separation of Duties (SoD), and ABAC monetary/executive ceilings."""
    if user.role not in {Role.FINANCE_REVIEWER, Role.VP_FINANCE}:
        raise AuthorizationViolation(
            f"Role '{user.role.value}' is not permitted to approve or reject invoices."
        )

    audit_tenant = audit_state.get("tenant_id")
    if audit_tenant and audit_tenant != user.tenant_id:
        raise AuthorizationViolation("Cross-tenant access denied.")

    uploader_id = audit_state.get("created_by")
    if enforce_sod and uploader_id and uploader_id == user.user_id:
        raise AuthorizationViolation(
            "Separation of Duties violation: the invoice uploader cannot approve or reject their own submission."
        )

    if decision.upper() == "REJECT":
        return  # Any authorized reviewer can reject; approvals are threshold-gated

    extracted = audit_state.get("extracted_invoice") or {}
    currency = str(extracted.get("currency") or "USD")
    total_minor = to_minor_units(extracted.get("total", "0.00"), currency=currency)

    if user.role == Role.FINANCE_REVIEWER and total_minor > user.approval_limit_minor:
        raise AuthorizationViolation(
            "Invoice total exceeds FINANCE_REVIEWER approval ceiling; VP_FINANCE approval required."
        )

    # Check executive-only rules (POL-003 VP software, POL-004 IT Director, POL-005 CFO >$10k)
    policy_res = audit_state.get("policy_result") or {}
    vp_only_rules = {"POL-003", "POL-004", "POL-005"}
    triggered_rules = {v.get("rule_id") for v in policy_res.get("violations", [])}
    if user.role == Role.FINANCE_REVIEWER and (triggered_rules & vp_only_rules):
        raise AuthorizationViolation(
            f"Executive policy violation ({sorted(triggered_rules & vp_only_rules)}) requires VP_FINANCE approval."
        )
