"""Generate synthetic Company Procurement Policy PDF, test invoice PDFs, ground truth JSON, and seeded SQLite DB."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import (
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from invoice_auditor.config import get_settings
from invoice_auditor.infrastructure.db.sqlite_repo import SqliteAuditRepository

POLICY_SECTIONS: list[tuple[str, str, str]] = [
    (
        "POL-001",
        "Approved Vendor Registry",
        "All vendor invoices must originate from a vendor listed in the Approved Vendor Registry or reference an active, approved Purchase Order. Invoices from unknown or unapproved vendors must be escalated to HIGH risk for VP of Finance review.",
    ),
    (
        "POL-002",
        "Purchase Order Requirement",
        "Any invoice totaling more than $500.00 USD must reference a valid OPEN Purchase Order number (format PO-YYYY-NNN). Non-PO invoices exceeding $500.00 require HIGH risk escalation and manual approval.",
    ),
    (
        "POL-003",
        "Software & SaaS Approval Threshold",
        "Software, cloud hosting, and SaaS subscription purchases exceeding $1,000.00 USD require documented VP of Engineering or CTO approval (vp_approved = true on the Purchase Order or a valid VP approval code on the invoice).",
    ),
    (
        "POL-004",
        "IT Hardware & Equipment Threshold",
        "Hardware and IT equipment purchases exceeding $2,500.00 USD require IT Security and Finance Director sign-off before payment release.",
    ),
    (
        "POL-005",
        "Executive Threshold",
        "Any single invoice with a total amount exceeding $10,000.00 USD must be routed to the CFO via the Human-in-the-Loop approval gate.",
    ),
    (
        "POL-006",
        "Three-Way Matching & Cumulative PO Budget",
        "The current invoice total plus all previously approved invoices billed against the same Purchase Order must not exceed the PO approved amount or the Goods Receipt Note (GRN) received amount by more than 2% or $50.00 (whichever is smaller).",
    ),
    (
        "POL-007",
        "Mathematical Accuracy",
        "Every line item must satisfy quantity x unit_price = line_total, and subtotal + tax + shipping - discount must equal the invoice total within a $0.02 rounding tolerance. Variances exceeding $0.02 trigger HIGH risk escalation.",
    ),
    (
        "POL-008",
        "Duplicate Invoice Prevention",
        "Duplicate invoices—matched either by identical PDF SHA-256 file hash or by the same vendor and invoice number—must be flagged as HIGH risk to prevent double payment.",
    ),
    (
        "POL-009",
        "Banned Expense Categories",
        "Company funds may never be spent on alcohol, spirits, bars, tobacco, personal entertainment, gambling, cryptocurrency, or luxury gifts exceeding $100.00. Any banned expense line item triggers immediate HIGH risk escalation.",
    ),
    (
        "POL-010",
        "Tax Compliance",
        "Taxable invoices should itemize sales tax or VAT. Effective tax rates exceeding 15% of subtotal trigger MEDIUM risk review; explicit tax-exempt notes must be documented when applicable.",
    ),
    (
        "POL-011",
        "Currency & Foreign Exchange",
        "Standard domestic invoices are billed in USD. Foreign currency invoices (EUR, GBP, etc.) require MEDIUM risk FX verification, or HIGH risk if exceeding $1,000.00 equivalent.",
    ),
    (
        "POL-012",
        "Closed or Cancelled Purchase Orders",
        "Invoices submitted against CLOSED or CANCELLED Purchase Orders are strictly prohibited from auto-approval and must be escalated to HIGH risk.",
    ),
]


def build_policy_pdf(output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=LETTER,
        leftMargin=0.75 * inch,
        rightMargin=0.75 * inch,
        topMargin=0.7 * inch,
        bottomMargin=0.7 * inch,
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "PolicyTitle",
        parent=styles["Heading1"],
        fontSize=18,
        textColor=colors.HexColor("#0f172a"),
        spaceAfter=6,
    )
    subtitle_style = ParagraphStyle(
        "PolicySubtitle",
        parent=styles["Normal"],
        fontSize=10,
        textColor=colors.HexColor("#475569"),
        spaceAfter=14,
    )
    sec_heading = ParagraphStyle(
        "SectionHeading",
        parent=styles["Heading2"],
        fontSize=11.5,
        textColor=colors.HexColor("#1d4ed8"),
        spaceBefore=8,
        spaceAfter=3,
    )
    body_style = ParagraphStyle(
        "PolicyBody",
        parent=styles["Normal"],
        fontSize=10,
        leading=14,
        textColor=colors.HexColor("#1e293b"),
        spaceAfter=6,
    )

    story: list[Any] = [
        Paragraph("ACME ENTERPRISE CORP — GLOBAL PROCUREMENT & AP POLICY", title_style),
        Paragraph(
            "Policy Document v2026.1 | Effective Date: 2026-01-01 | Owner: Office of the CFO",
            subtitle_style,
        ),
    ]
    for rule_id, title, body in POLICY_SECTIONS:
        story.append(Paragraph(f"{rule_id}: {title}", sec_heading))
        story.append(Paragraph(body, body_style))

    doc.build(story)


def _render_invoice_pdf(output_path: Path, spec: dict[str, Any]) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=LETTER,
        leftMargin=0.65 * inch,
        rightMargin=0.65 * inch,
        topMargin=0.6 * inch,
        bottomMargin=0.6 * inch,
    )
    styles = getSampleStyleSheet()
    header_style = ParagraphStyle(
        "InvHeader",
        parent=styles["Heading1"],
        fontSize=17,
        textColor=colors.HexColor("#0f172a"),
        spaceAfter=4,
    )
    meta_style = ParagraphStyle(
        "InvMeta",
        parent=styles["Normal"],
        fontSize=9.5,
        leading=13.5,
        textColor=colors.HexColor("#1e293b"),
    )
    note_style = ParagraphStyle(
        "InvNote",
        parent=styles["Normal"],
        fontSize=9,
        leading=12,
        textColor=colors.HexColor("#475569"),
    )

    story: list[Any] = [
        Paragraph(f"INVOICE — {spec['vendor_name']}", header_style),
        Spacer(1, 6),
    ]

    meta_rows = [
        ["Invoice ID:", spec["invoice_id"], "Invoice Date:", spec["invoice_date"]],
        ["Vendor Name:", spec["vendor_name"], "PO Number:", spec["po_number"] or "NONE"],
        ["Currency:", spec["currency"], "VP Approval Ref:", spec.get("vp_approval_ref") or "N/A"],
    ]
    meta_table = Table(meta_rows, colWidths=[1.1 * inch, 2.5 * inch, 1.15 * inch, 2.25 * inch])
    meta_table.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
                ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
                ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 9.5),
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
                ("BOX", (0, 0), (-1, -1), 0.75, colors.HexColor("#cbd5e1")),
                ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#e2e8f0")),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.append(meta_table)
    story.append(Spacer(1, 14))

    items = spec["line_items"]
    page_split = spec.get("page_split_after")

    def make_items_table(chunk: list[dict[str, Any]]) -> Table:
        rows: list[list[Any]] = [["Description", "Category", "Qty", "Unit Price", "Line Total"]]
        for item in chunk:
            rows.append(
                [
                    Paragraph(item["description"], meta_style),
                    item["category"],
                    f"{item['quantity']}",
                    f"${item['unit_price']}",
                    f"${item['line_total']}",
                ]
            )
        tbl = Table(rows, colWidths=[2.7 * inch, 1.45 * inch, 0.65 * inch, 1.1 * inch, 1.1 * inch])
        tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e293b")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("FONTSIZE", (0, 0), (-1, -1), 9),
                    ("ALIGN", (2, 0), (-1, -1), "RIGHT"),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                    ("BOX", (0, 0), (-1, -1), 0.75, colors.HexColor("#94a3b8")),
                    ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#e2e8f0")),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ]
            )
        )
        return tbl

    if page_split and 0 < page_split < len(items):
        first_chunk = items[:page_split]
        second_chunk = items[page_split:]
        story.append(make_items_table(first_chunk))
        story.append(Spacer(1, 10))
        carry_amt = sum(float(x["line_total"]) for x in first_chunk)
        story.append(
            Paragraph(
                f"<i>Page 1 Carry-Forward Subtotal (continued on Page 2): ${carry_amt:.2f}</i>",
                note_style,
            )
        )
        story.append(PageBreak())
        story.append(Paragraph(f"INVOICE — {spec['vendor_name']} (Page 2)", header_style))
        story.append(Paragraph(f"Invoice ID: {spec['invoice_id']} | PO Number: {spec['po_number']}", note_style))
        story.append(Spacer(1, 10))
        story.append(make_items_table(second_chunk))
    else:
        story.append(make_items_table(items))

    story.append(Spacer(1, 16))
    totals_rows = [
        ["Subtotal:", f"${spec['subtotal']}"],
        ["Tax:", f"${spec['tax']}"],
        ["Shipping:", f"${spec['shipping']}"],
        ["Discount:", f"${spec['discount']}"],
        ["Total:", f"${spec['total']}"],
    ]
    totals_tbl = Table(totals_rows, colWidths=[1.3 * inch, 1.3 * inch], hAlign="RIGHT")
    totals_tbl.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -2), "Helvetica"),
                ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 10),
                ("ALIGN", (1, 0), (1, -1), "RIGHT"),
                ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#e2e8f0")),
                ("BOX", (0, 0), (-1, -1), 0.75, colors.HexColor("#94a3b8")),
                ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.append(totals_tbl)
    if spec.get("footer_note"):
        story.append(Spacer(1, 12))
        story.append(Paragraph(f"Notes: {spec['footer_note']}", note_style))

    doc.build(story)


SYNTHETIC_INVOICES: list[dict[str, Any]] = [
    {
        "filename": "inv_01_clean.pdf",
        "scenario": "clean",
        "expected_risk": "LOW",
        "expected_decision": "AUTO_APPROVED",
        "expected_triggers": [],
        "vendor_name": "Acme Cloud Services Inc",
        "invoice_id": "INV-2026-1001",
        "invoice_date": "2026-12-05",
        "po_number": "PO-2026-101",
        "currency": "USD",
        "vp_approval_ref": None,
        "line_items": [
            {
                "description": "Cloud Monitoring Seat",
                "category": "Software/Cloud",
                "quantity": "5",
                "unit_price": "100.00",
                "line_total": "500.00",
            },
            {
                "description": "Managed Backup Add-on",
                "category": "Software/Cloud",
                "quantity": "1",
                "unit_price": "250.00",
                "line_total": "250.00",
            },
        ],
        "subtotal": "750.00",
        "tax": "60.00",
        "shipping": "0.00",
        "discount": "0.00",
        "total": "810.00",
        "footer_note": "Standard monthly cloud monitoring billing under PO-2026-101.",
    },
    {
        "filename": "inv_02_math_error.pdf",
        "scenario": "math_error",
        "expected_risk": "HIGH",
        "expected_decision": "PENDING_REVIEW",
        "expected_triggers": ["MATH_MISMATCH"],
        "vendor_name": "Vertex Office Supplies LLC",
        "invoice_id": "INV-2026-1002",
        "invoice_date": "2026-12-06",
        "po_number": "PO-2026-102",
        "currency": "USD",
        "vp_approval_ref": None,
        "line_items": [
            {
                "description": "Ergonomic Mesh Desk Chairs",
                "category": "Office Supplies",
                "quantity": "2",
                "unit_price": "200.00",
                "line_total": "400.00",
            },
            {
                "description": "Dual-Monitor Standing Desk Converters",
                "category": "Office Supplies",
                "quantity": "2",
                "unit_price": "150.00",
                "line_total": "300.00",
            },
        ],
        "subtotal": "700.00",
        "tax": "56.00",
        "shipping": "0.00",
        "discount": "0.00",
        "total": "896.00",  # Deliberate $140.00 overcharge (700 + 56 = 756)
        "footer_note": "Delivery confirmed under PO-2026-102.",
    },
    {
        "filename": "inv_03_policy_violation.pdf",
        "scenario": "policy_violation",
        "expected_risk": "HIGH",
        "expected_decision": "PENDING_REVIEW",
        "expected_triggers": ["POLICY_VIOLATION"],
        "vendor_name": "Acme Cloud Services Inc",
        "invoice_id": "INV-2026-1003",
        "invoice_date": "2026-12-07",
        "po_number": "PO-2026-103",
        "currency": "USD",
        "vp_approval_ref": None,
        "line_items": [
            {
                "description": "Enterprise SaaS Analytics Annual License",
                "category": "Software/Cloud",
                "quantity": "1",
                "unit_price": "1800.00",
                "line_total": "1800.00",
            },
            {
                "description": "Executive Cocktail Reception and Craft Whiskey Bar",
                "category": "Hospitality/Alcohol",
                "quantity": "1",
                "unit_price": "250.00",
                "line_total": "250.00",
            },
        ],
        "subtotal": "2050.00",
        "tax": "164.00",
        "shipping": "0.00",
        "discount": "0.00",
        "total": "2214.00",
        "footer_note": "Annual renewal and summit bar tab.",
    },
    {
        "filename": "inv_04_duplicate_id.pdf",
        "scenario": "duplicate_id",
        "expected_risk": "HIGH",
        "expected_decision": "PENDING_REVIEW",
        "expected_triggers": ["DUPLICATE_INVOICE"],
        "vendor_name": "Vertex Office Supplies LLC",
        "invoice_id": "INV-2026-0042",  # Matches seeded processed_invoices row
        "invoice_date": "2026-12-08",
        "po_number": "PO-2026-102",
        "currency": "USD",
        "vp_approval_ref": None,
        "line_items": [
            {
                "description": "Laser Printer Toner Cartridges (Pack)",
                "category": "Office Supplies",
                "quantity": "4",
                "unit_price": "97.22",
                "line_total": "388.88",
            },
        ],
        "subtotal": "388.88",
        "tax": "31.12",
        "shipping": "0.00",
        "discount": "0.00",
        "total": "420.00",
        "footer_note": "Re-submitted copy of monthly supplies billing.",
    },
    {
        "filename": "inv_05_unknown_vendor.pdf",
        "scenario": "unknown_vendor",
        "expected_risk": "HIGH",
        "expected_decision": "PENDING_REVIEW",
        "expected_triggers": ["UNAPPROVED_VENDOR", "NO_PO_ABOVE_LIMIT"],
        "vendor_name": "ShadowByte Consulting Group",
        "invoice_id": "INV-2026-1005",
        "invoice_date": "2026-12-09",
        "po_number": None,
        "currency": "USD",
        "vp_approval_ref": None,
        "line_items": [
            {
                "description": "Ad-hoc External Security Assessment",
                "category": "Consulting",
                "quantity": "1",
                "unit_price": "1200.00",
                "line_total": "1200.00",
            },
        ],
        "subtotal": "1200.00",
        "tax": "0.00",
        "shipping": "0.00",
        "discount": "0.00",
        "total": "1200.00",
        "footer_note": "Tax exempt consulting service; net 15.",
    },
    {
        "filename": "inv_06_multipage_clean.pdf",
        "scenario": "multipage_clean",
        "expected_risk": "LOW",
        "expected_decision": "AUTO_APPROVED",
        "expected_triggers": [],
        "vendor_name": "Northstar Logistics Corp",
        "invoice_id": "INV-2026-1006",
        "invoice_date": "2026-12-10",
        "po_number": "PO-2026-104",
        "currency": "USD",
        "vp_approval_ref": "VP-LOG-2026",
        "page_split_after": 6,
        "line_items": [
            {
                "description": f"Regional Freight Shipment Batch #{i}",
                "category": "Logistics",
                "quantity": "1",
                "unit_price": "200.00",
                "line_total": "200.00",
            }
            for i in range(1, 11)
        ],
        "subtotal": "2000.00",
        "tax": "160.00",
        "shipping": "0.00",
        "discount": "0.00",
        "total": "2160.00",
        "footer_note": "Multi-page consolidated freight manifest under PO-2026-104.",
    },
    {
        "filename": "inv_07_po_over_budget.pdf",
        "scenario": "po_over_budget",
        "expected_risk": "HIGH",
        "expected_decision": "PENDING_REVIEW",
        "expected_triggers": ["PO_OVER_BUDGET"],
        "vendor_name": "Apex Hardware Partners",
        "invoice_id": "INV-2026-1007",
        "invoice_date": "2026-12-11",
        "po_number": "PO-2026-105",  # PO $2000 already has $1400 billed -> $2264 total
        "currency": "USD",
        "vp_approval_ref": None,
        "line_items": [
            {
                "description": "Rackmount Network Switch 24-Port",
                "category": "IT Hardware",
                "quantity": "2",
                "unit_price": "400.00",
                "line_total": "800.00",
            },
        ],
        "subtotal": "800.00",
        "tax": "64.00",
        "shipping": "0.00",
        "discount": "0.00",
        "total": "864.00",
        "footer_note": "Second hardware tranche against PO-2026-105.",
    },
]


def generate_all(base_dir: Path | None = None) -> dict[str, Any]:
    """Generate policy PDF, synthetic invoice PDFs, ground truth JSON, and seed SQLite."""
    settings = get_settings()
    if base_dir is not None:
        policy_path = base_dir / "policy" / "company_procurement_policy.pdf"
        invoices_dir = base_dir / "sample_invoices"
        db_path = base_dir / "db" / "audit_system.db"
    else:
        policy_path = settings.resolve_path(settings.policy_pdf_path)
        invoices_dir = settings.resolve_path(settings.data_dir) / "sample_invoices"
        db_path = settings.resolve_path(settings.audit_db_path)

    build_policy_pdf(policy_path)
    invoices_dir.mkdir(parents=True, exist_ok=True)

    ground_truth: list[dict[str, Any]] = []
    for spec in SYNTHETIC_INVOICES:
        pdf_path = invoices_dir / spec["filename"]
        _render_invoice_pdf(pdf_path, spec)
        ground_truth.append(spec)

    gt_path = invoices_dir / "ground_truth.json"
    gt_path.write_text(json.dumps(ground_truth, indent=2), encoding="utf-8")

    SqliteAuditRepository(db_path, settings.default_tenant_id).init_schema(seed_if_empty=True)
    return {
        "policy_pdf": str(policy_path),
        "invoices_dir": str(invoices_dir),
        "ground_truth": str(gt_path),
        "db_path": str(db_path),
        "count": len(SYNTHETIC_INVOICES),
    }


if __name__ == "__main__":
    summary = generate_all()
    print(json.dumps(summary, indent=2))
