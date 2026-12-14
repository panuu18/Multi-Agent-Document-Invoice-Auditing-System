"""Compliance & PO Matcher node: deterministic SQLite tools + FAISS RAG policy cross-check."""

from __future__ import annotations

import asyncio
import json
import re
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from invoice_auditor.config import Settings
from invoice_auditor.graph.state import AuditState
from invoice_auditor.schemas import (
    DuplicateCheckResult,
    InvoiceData,
    NodeTraceEntry,
    POMatchResult,
    PolicyCheckResult,
    PolicyRuleViolation,
    RiskLevel,
)
from invoice_auditor.services.database import (
    check_duplicate_invoice,
    lookup_purchase_order_and_vendor,
)
from invoice_auditor.services.policy_rag import PolicyVectorStore

_BANNED_KEYWORDS = re.compile(
    r"\b(alcohol|whiskey|whisky|bourbon|vodka|tequila|gin|rum|beer|wine|cocktail|spirits|"
    r"bar tab|tobacco|cigar|cigarette|vape|gambling|casino|betting|cryptocurrency|crypto|"
    r"bitcoin|ethereum|personal entertainment|nightclub)\b",
    re.IGNORECASE,
)

_SOFTWARE_KEYWORDS = re.compile(
    r"\b(software|saas|cloud|subscription|license|hosting|analytics|api)\b",
    re.IGNORECASE,
)

_HARDWARE_KEYWORDS = re.compile(
    r"\b(hardware|laptop|macbook|server|switch|router|monitor|workstation|equipment)\b",
    re.IGNORECASE,
)


class SemanticPolicyFindings(BaseModel):
    additional_violations: list[PolicyRuleViolation] = Field(
        default_factory=list,
        description="Leave EMPTY [] unless a genuine unlisted violation exists (e.g., disguised banned expense under POL-009). Never report compliant items here.",
    )
    warnings: list[str] = Field(
        default_factory=list,
        description="Leave EMPTY [] unless there is an actual risk warning requiring attention. Never output 'compliant' or 'no violations found' statements.",
    )


def evaluate_deterministic_policy_rules(
    invoice: InvoiceData,
    po_match: POMatchResult,
    dup_result: DuplicateCheckResult,
) -> tuple[list[PolicyRuleViolation], list[str]]:
    """Evaluate crisp threshold, banned-category, tax, and currency policy rules in Python."""
    violations: list[PolicyRuleViolation] = []
    warnings: list[str] = []

    if dup_result.is_duplicate:
        violations.append(
            PolicyRuleViolation(
                rule_id="POL-008",
                rule_title="Duplicate Invoice Prevention",
                severity=RiskLevel.HIGH,
                reason=dup_result.message,
            )
        )

    if not po_match.approved_vendor:
        violations.append(
            PolicyRuleViolation(
                rule_id="POL-001",
                rule_title="Approved Vendor Registry",
                severity=RiskLevel.HIGH,
                reason=f"Vendor '{invoice.vendor_name or 'UNKNOWN'}' is not in the Approved Vendor Registry.",
            )
        )

    if po_match.match_status == "NO_PO_ABOVE_LIMIT":
        violations.append(
            PolicyRuleViolation(
                rule_id="POL-002",
                rule_title="Purchase Order Requirement",
                severity=RiskLevel.HIGH,
                reason=f"Invoice total ${invoice.total:.2f} exceeds $500.00 non-PO threshold without a valid PO.",
            )
        )
    elif po_match.match_status == "PO_CLOSED_OR_CANCELLED":
        violations.append(
            PolicyRuleViolation(
                rule_id="POL-012",
                rule_title="Closed or Cancelled Purchase Orders",
                severity=RiskLevel.HIGH,
                reason=f"Referenced PO '{po_match.po_number}' is CLOSED or CANCELLED.",
            )
        )
    elif po_match.match_status in {"OVER_BUDGET", "GRN_MISMATCH", "PO_NOT_FOUND", "VENDOR_MISMATCH"}:
        violations.append(
            PolicyRuleViolation(
                rule_id="POL-006",
                rule_title="Three-Way Matching & Cumulative PO Budget",
                severity=RiskLevel.HIGH,
                reason=" ".join(po_match.findings),
            )
        )
    elif po_match.match_status == "PARTIAL_VENDOR_MATCH":
        warnings.append(" ".join(po_match.findings))

    # Category-based thresholds & banned items
    software_total = Decimal("0.00")
    hardware_total = Decimal("0.00")
    for item in invoice.line_items:
        text_blob = f"{item.description} {item.category}"
        if _BANNED_KEYWORDS.search(text_blob) or "alcohol" in item.category.lower():
            violations.append(
                PolicyRuleViolation(
                    rule_id="POL-009",
                    rule_title="Banned Expense Categories",
                    severity=RiskLevel.HIGH,
                    reason=(
                        f"Line item '{item.description}' (${item.line_total:.2f}) falls under a "
                        f"banned expense category ({item.category})."
                    ),
                )
            )
        if "luxury gift" in text_blob.lower() and item.line_total > Decimal("100.00"):
            violations.append(
                PolicyRuleViolation(
                    rule_id="POL-009",
                    rule_title="Banned Expense Categories",
                    severity=RiskLevel.HIGH,
                    reason=f"Luxury gift '{item.description}' (${item.line_total:.2f}) exceeds $100.00 limit.",
                )
            )
        if _SOFTWARE_KEYWORDS.search(text_blob):
            software_total += item.line_total
        if _HARDWARE_KEYWORDS.search(text_blob):
            hardware_total += item.line_total

    has_vp_approval = bool(po_match.vp_approved_on_po or invoice.vp_approval_ref)
    if software_total > Decimal("1000.00") and not has_vp_approval:
        violations.append(
            PolicyRuleViolation(
                rule_id="POL-003",
                rule_title="Software & SaaS Approval Threshold",
                severity=RiskLevel.HIGH,
                reason=(
                    f"Software/SaaS spend of ${software_total:.2f} exceeds $1,000.00 without "
                    f"VP of Engineering/CTO approval."
                ),
            )
        )

    if hardware_total > Decimal("2500.00") and not has_vp_approval:
        violations.append(
            PolicyRuleViolation(
                rule_id="POL-004",
                rule_title="IT Hardware & Equipment Threshold",
                severity=RiskLevel.HIGH,
                reason=(
                    f"Hardware/IT spend of ${hardware_total:.2f} exceeds $2,500.00 without "
                    f"IT Security & Finance Director sign-off."
                ),
            )
        )

    if invoice.total > Decimal("10000.00"):
        violations.append(
            PolicyRuleViolation(
                rule_id="POL-005",
                rule_title="Executive Threshold",
                severity=RiskLevel.HIGH,
                reason=f"Invoice total ${invoice.total:.2f} exceeds $10,000.00 CFO approval threshold.",
            )
        )

    # Tax rate check (POL-010)
    if invoice.subtotal > Decimal("0.00") and invoice.tax > Decimal("0.00"):
        tax_rate = invoice.tax / invoice.subtotal
        if tax_rate > Decimal("0.15"):
            violations.append(
                PolicyRuleViolation(
                    rule_id="POL-010",
                    rule_title="Tax Compliance",
                    severity=RiskLevel.MEDIUM,
                    reason=f"Effective tax rate ({tax_rate * 100:.1f}%) exceeds 15% threshold.",
                )
            )
    elif invoice.subtotal > Decimal("500.00") and invoice.tax == Decimal("0.00") and not invoice.tax_exempt_note:
        warnings.append("Zero tax on invoice > $500.00 without explicit tax-exempt note (POL-010).")

    # Foreign currency check (POL-011)
    if invoice.currency != "USD":
        sev = RiskLevel.HIGH if invoice.total > Decimal("1000.00") else RiskLevel.MEDIUM
        violations.append(
            PolicyRuleViolation(
                rule_id="POL-011",
                rule_title="Currency & Foreign Exchange",
                severity=sev,
                reason=f"Non-USD currency '{invoice.currency}' requires FX compliance check.",
            )
        )

    return violations, warnings


def make_compliance_node(
    settings: Settings,
    db_path: Path,
    policy_store: PolicyVectorStore,
    llm: Any | None = None,
    demo_mode: bool | None = None,
):
    """Create the compliance_node running deterministic SQLite checks + RAG policy evaluation."""

    async def compliance_node(state: AuditState) -> dict[str, Any]:
        t0 = time.perf_counter()
        raw_inv = state.get("extracted_invoice")
        if not raw_inv:
            duration_ms = round((time.perf_counter() - t0) * 1000, 2)
            trace = NodeTraceEntry(
                node="compliance_node",
                status="skipped",
                duration_ms=duration_ms,
                summary="Skipped compliance checks due to missing extracted invoice.",
            ).model_dump(mode="json")
            return {"node_trace": [trace]}

        invoice = InvoiceData.model_validate(raw_inv)
        file_hash = state.get("file_hash", "")
        thread_id = state.get("thread_id")

        # 1. Deterministic SQLite duplicate + 3-way PO checks
        dup_result = await asyncio.to_thread(
            check_duplicate_invoice,
            db_path,
            file_hash,
            invoice.vendor_name,
            invoice.invoice_id,
            thread_id,
        )
        po_match = await asyncio.to_thread(
            lookup_purchase_order_and_vendor,
            db_path,
            invoice.vendor_name,
            invoice.po_number,
            invoice.total,
            invoice.currency,
            settings.po_tolerance_pct,
            settings.po_tolerance_abs,
        )

        # 2. Vector RAG search against Company Policy PDF
        item_desc = "; ".join(f"{it.description} ({it.category})" for it in invoice.line_items)
        rag_query = (
            f"Vendor {invoice.vendor_name} PO {invoice.po_number or 'NONE'} "
            f"total ${invoice.total:.2f} {invoice.currency} items: {item_desc} "
            f"match status: {po_match.match_status}"
        )
        retrieved_clauses = await asyncio.to_thread(policy_store.search, rag_query, 5)

        # 3. Deterministic policy rules
        violations, warnings = evaluate_deterministic_policy_rules(invoice, po_match, dup_result)
        clause_text_by_id = {c["rule_id"]: c["text"] for c in retrieved_clauses}
        for v in violations:
            if not v.source_excerpt and v.rule_id in clause_text_by_id:
                v.source_excerpt = clause_text_by_id[v.rule_id]

        # 4. Optional LLM semantic check over retrieved RAG clauses
        token_usage: dict[str, int] = {}
        use_demo = settings.demo_mode if demo_mode is None else demo_mode
        active_llm = llm
        if active_llm is None and not use_demo and settings.resolved_api_key:
            from langchain_google_genai import ChatGoogleGenerativeAI

            active_llm = ChatGoogleGenerativeAI(
                model=settings.gemini_model,
                google_api_key=settings.resolved_api_key,
            )

        if active_llm is not None:
            try:
                structured_llm = active_llm.with_structured_output(
                    SemanticPolicyFindings, include_raw=True
                )
                prompt = (
                    "Review this invoice ONLY for subtle semantic policy violations not caught by "
                    "deterministic rules (e.g., disguised alcohol/entertainment/gambling/crypto/luxury "
                    "gifts under POL-009, or suspicious split-invoice structuring).\n"
                    "IMPORTANT RULES:\n"
                    "- Do NOT re-check arithmetic (POL-007), duplicates (POL-008), PO budgets (POL-006), "
                    "tax rates (POL-010), or currency (POL-011)—those are already checked deterministically.\n"
                    "- If the invoice is compliant, return `additional_violations: []` and `warnings: []`.\n"
                    "- NEVER put 'compliant', 'passes', or 'no violations found' notes into `additional_violations` or `warnings`.\n\n"
                    f"Invoice JSON:\n{json.dumps(raw_inv, indent=2)}\n\n"
                    f"Deterministic PO Match:\n{po_match.model_dump_json(indent=2)}\n\n"
                    f"Already Flagged Rule IDs: {[v.rule_id for v in violations]}\n\n"
                    f"Retrieved Policy Clauses:\n{json.dumps(retrieved_clauses, indent=2)}"
                )
                resp = await structured_llm.ainvoke(
                    [
                        SystemMessage(
                            content=(
                                "You are a precise Corporate Compliance Auditor. Return empty lists [] "
                                "when an invoice has no semantic violations. Never emit benign notes as violations or warnings."
                            )
                        ),
                        HumanMessage(content=prompt),
                    ]
                )
                semantic: SemanticPolicyFindings | None = None
                if isinstance(resp, SemanticPolicyFindings):
                    semantic = resp
                elif isinstance(resp, dict):
                    if resp.get("parsed") is not None:
                        semantic = SemanticPolicyFindings.model_validate(resp["parsed"])
                    raw_msg = resp.get("raw")
                    usage = getattr(raw_msg, "usage_metadata", None) or {}
                    if isinstance(usage, dict):
                        token_usage = {
                            "input_tokens": int(usage.get("input_tokens", 0) or 0),
                            "output_tokens": int(usage.get("output_tokens", 0) or 0),
                            "total_tokens": int(usage.get("total_tokens", 0) or 0),
                        }
                if semantic is not None:
                    deterministic_only_rules = {"POL-006", "POL-007", "POL-008", "POL-010", "POL-011", "POL-012"}
                    benign_phrases = (
                        "no violations",
                        "no subtle",
                        "is compliant",
                        "below 15%",
                        "does not exceed",
                        "passes",
                    )
                    existing_keys = {(v.rule_id, v.reason[:40]) for v in violations}
                    for extra in semantic.additional_violations:
                        if extra.rule_id in deterministic_only_rules:
                            continue
                        if any(p in extra.reason.lower() for p in benign_phrases):
                            continue
                        if (extra.rule_id, extra.reason[:40]) not in existing_keys:
                            if not extra.source_excerpt and extra.rule_id in clause_text_by_id:
                                extra.source_excerpt = clause_text_by_id[extra.rule_id]
                            violations.append(extra)
                    for w in semantic.warnings:
                        if not any(p in w.lower() for p in benign_phrases) and w.strip():
                            warnings.append(w)
            except Exception as exc:
                warnings.append(f"Semantic policy LLM enrichment skipped: {exc}")

        policy_result = PolicyCheckResult(
            passed=len(violations) == 0,
            violations=violations,
            retrieved_clauses=retrieved_clauses,
            warnings=warnings,
        )

        duration_ms = round((time.perf_counter() - t0) * 1000, 2)
        summary = (
            f"PO={po_match.match_status}, Dup={dup_result.is_duplicate}, "
            f"Violations={len(violations)}"
        )
        trace = NodeTraceEntry(
            node="compliance_node",
            status="completed",
            duration_ms=duration_ms,
            summary=summary,
        ).model_dump(mode="json")

        return {
            "duplicate_result": dup_result.model_dump(mode="json"),
            "po_match_result": po_match.model_dump(mode="json"),
            "policy_result": policy_result.model_dump(mode="json"),
            "node_trace": [trace],
            "token_usage": token_usage,
        }

    return compliance_node
