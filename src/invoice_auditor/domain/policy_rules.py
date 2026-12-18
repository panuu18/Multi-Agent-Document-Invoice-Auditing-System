"""Pure domain policy rule evaluator and vendor name normalization."""

from __future__ import annotations

import re
from decimal import Decimal

from invoice_auditor.domain.models import (
    DuplicateCheckResult,
    InvoiceData,
    PolicyRuleViolation,
    POMatchResult,
    RiskLevel,
)

_LEGAL_SUFFIXES = {
    "inc",
    "incorporated",
    "llc",
    "ltd",
    "limited",
    "corp",
    "corporation",
    "co",
    "company",
    "lp",
    "llp",
    "plc",
    "gmbh",
}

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


def normalize_vendor_name(name: str) -> str:
    """Normalize a vendor name for deterministic & fuzzy comparisons."""
    if not name:
        return ""
    cleaned = re.sub(r"[^a-zA-Z0-9\s]", " ", name).lower()
    tokens = [t for t in cleaned.split() if t and t not in _LEGAL_SUFFIXES]
    return " ".join(tokens)


def evaluate_deterministic_policy_rules(
    invoice: InvoiceData,
    po_match: POMatchResult,
    dup_result: DuplicateCheckResult,
) -> tuple[list[PolicyRuleViolation], list[str]]:
    """Evaluate threshold, banned-category, tax, and currency rules in pure Python."""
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
