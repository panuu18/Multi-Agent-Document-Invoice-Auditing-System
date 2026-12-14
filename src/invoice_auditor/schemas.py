"""Pydantic v2 schemas for invoice extraction, deterministic checks, RAG, and APIs."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _to_decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if value is None or value == "":
        return Decimal("0.00")
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    cleaned = str(value).strip().replace(",", "").replace("$", "")
    try:
        return Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid monetary value: {value!r}") from exc


class RiskLevel(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class FinalDecision(str, Enum):
    PENDING_REVIEW = "PENDING_REVIEW"
    AUTO_APPROVED = "AUTO_APPROVED"
    HUMAN_APPROVED = "HUMAN_APPROVED"
    REJECTED = "REJECTED"


class LineItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    description: str = Field(..., min_length=1, description="Line item description")
    category: str = Field(
        default="General",
        description="Expense category (e.g., Software/Cloud, Office Supplies, Hardware, Travel, Hospitality/Alcohol, Consulting)",
    )
    quantity: Decimal = Field(default=Decimal("1"))
    unit_price: Decimal = Field(default=Decimal("0.00"))
    line_total: Decimal = Field(default=Decimal("0.00"))

    @field_validator("quantity", "unit_price", "line_total", mode="before")
    @classmethod
    def parse_decimal(cls, v: Any) -> Decimal:
        return _to_decimal(v)


class InvoiceData(BaseModel):
    """Structured extraction output produced by the Extractor Agent."""

    model_config = ConfigDict(extra="ignore")

    is_valid_invoice: bool = Field(
        default=True,
        description="False if the uploaded PDF is blank, unreadable, or clearly not an invoice/bill.",
    )
    rejection_reason: str | None = Field(
        default=None,
        description="Explanation if is_valid_invoice is False.",
    )
    vendor_name: str = Field(default="", description="Legal or display vendor name")
    invoice_id: str = Field(default="", description="Unique invoice identifier/number")
    invoice_date: str = Field(
        default="", description="Invoice issue date normalized to YYYY-MM-DD if possible"
    )
    po_number: str | None = Field(
        default=None, description="Referenced Purchase Order ID, or null if absent"
    )
    currency: str = Field(default="USD", description="3-letter ISO currency code")
    vp_approval_ref: str | None = Field(
        default=None,
        description="Explicit executive/VP approval code or note on the invoice if present",
    )
    tax_exempt_note: str | None = Field(
        default=None,
        description="Tax exemption reference if tax is zero",
    )
    line_items: list[LineItem] = Field(default_factory=list)
    subtotal: Decimal = Field(default=Decimal("0.00"))
    tax: Decimal = Field(default=Decimal("0.00"))
    shipping: Decimal = Field(default=Decimal("0.00"))
    discount: Decimal = Field(default=Decimal("0.00"))
    total: Decimal = Field(default=Decimal("0.00"))
    is_credit_memo: bool = Field(default=False)
    extraction_notes: list[str] = Field(default_factory=list)

    @field_validator("subtotal", "tax", "shipping", "discount", "total", mode="before")
    @classmethod
    def parse_decimal_fields(cls, v: Any) -> Decimal:
        return _to_decimal(v)

    @field_validator("currency", mode="before")
    @classmethod
    def normalize_currency(cls, v: Any) -> str:
        if not v:
            return "USD"
        return str(v).strip().upper()[:10]


class MathDiscrepancy(BaseModel):
    scope: Literal["line_item", "header", "structure"]
    message: str
    expected: str
    actual: str
    difference: str


class MathCheckResult(BaseModel):
    passed: bool
    computed_subtotal: str
    stated_subtotal: str
    computed_total: str
    stated_total: str
    rounding_notice: str | None = None
    discrepancies: list[MathDiscrepancy] = Field(default_factory=list)


class DuplicateCheckResult(BaseModel):
    is_duplicate: bool
    match_type: Literal["NONE", "FILE_HASH", "VENDOR_AND_INVOICE_ID"] = "NONE"
    existing_audit_id: str | None = None
    existing_status: str | None = None
    message: str = "No duplicate invoice found."


class POMatchResult(BaseModel):
    po_provided: bool
    po_number: str | None = None
    match_status: Literal[
        "MATCHED",
        "PARTIAL_VENDOR_MATCH",
        "NOT_REQUIRED",
        "NO_PO_ABOVE_LIMIT",
        "PO_NOT_FOUND",
        "PO_CLOSED_OR_CANCELLED",
        "VENDOR_MISMATCH",
        "OVER_BUDGET",
        "GRN_MISMATCH",
    ]
    approved_vendor: bool = False
    vendor_similarity: float = 0.0
    matched_vendor_name: str | None = None
    po_approved_amount: str | None = None
    prior_invoiced_amount: str = "0.00"
    cumulative_invoiced_amount: str = "0.00"
    grn_received_amount: str | None = None
    vp_approved_on_po: bool = False
    findings: list[str] = Field(default_factory=list)


class PolicyRuleViolation(BaseModel):
    rule_id: str
    rule_title: str
    severity: RiskLevel
    reason: str
    source_excerpt: str = ""


class PolicyCheckResult(BaseModel):
    passed: bool
    violations: list[PolicyRuleViolation] = Field(default_factory=list)
    retrieved_clauses: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class RiskAssessment(BaseModel):
    risk_level: RiskLevel
    hard_stop_triggers: list[str] = Field(default_factory=list)
    rationale: str
    recommended_action: str
    requires_human_review: bool


class HumanDecision(BaseModel):
    decision: Literal["APPROVE", "REJECT"]
    reviewer: str = Field(..., min_length=1)
    notes: str = Field(..., min_length=1)
    decided_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class NodeTraceEntry(BaseModel):
    node: str
    status: Literal["completed", "paused", "failed", "skipped"]
    duration_ms: float
    summary: str
    timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class AuditReport(BaseModel):
    thread_id: str
    filename: str
    file_hash: str
    final_decision: FinalDecision
    risk_level: RiskLevel
    summary: str
    hard_stop_triggers: list[str] = Field(default_factory=list)
    math_check: MathCheckResult | None = None
    duplicate_check: DuplicateCheckResult | None = None
    po_match: POMatchResult | None = None
    policy_check: PolicyCheckResult | None = None
    human_decision: HumanDecision | None = None
    extracted_invoice: dict[str, Any] | None = None
    node_trace: list[dict[str, Any]] = Field(default_factory=list)
    token_usage: dict[str, int] = Field(default_factory=dict)
    created_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class ResumeRequest(BaseModel):
    decision: Literal["APPROVE", "REJECT"]
    reviewer: str = Field(default="Finance Reviewer", min_length=1, max_length=120)
    notes: str = Field(
        default="Reviewed in HITL dashboard.", min_length=1, max_length=2000
    )
