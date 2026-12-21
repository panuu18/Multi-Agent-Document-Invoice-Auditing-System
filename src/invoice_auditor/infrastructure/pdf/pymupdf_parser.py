"""Hardened PyMuPDF document parser with magic-byte validation, pixel-bomb guards, and preview rendering."""

from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

import pymupdf

from invoice_auditor.domain.models import InvoiceData, LineItem

SUPPORTED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}


@dataclass
class ParsedDocument:
    is_valid: bool
    file_hash: str
    page_count: int = 0
    pages_rendered: int = 0
    truncated: bool = False
    extracted_text: str = ""
    page_images_b64: list[str] = field(default_factory=list)
    image_mime_type: str = "image/jpeg"
    error: str | None = None


def compute_bytes_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def validate_magic_bytes(data: bytes, ext: str) -> str:
    """Verify uploaded file header matches expected PDF/image magic bytes (rejects spoofed extensions)."""
    ext = ext.lower()
    if ext == ".pdf":
        if not data[:1024].lstrip().startswith(b"%PDF-"):
            raise ValueError("Invalid PDF signature: file header does not start with %PDF-.")
        return "application/pdf"
    if ext == ".png":
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("Invalid PNG signature.")
        return "image/png"
    if ext in {".jpg", ".jpeg"}:
        if not data.startswith(b"\xff\xd8\xff"):
            raise ValueError("Invalid JPEG signature.")
        return "image/jpeg"
    if ext == ".webp":
        if not (data.startswith(b"RIFF") and data[8:12] == b"WEBP"):
            raise ValueError("Invalid WEBP signature.")
        return "image/webp"
    raise ValueError(f"Unsupported file extension: {ext}")


def inspect_and_render_bytes(
    data: bytes,
    ext: str = ".pdf",
    max_pages: int = 10,
    dpi: int = 180,
    max_image_pixels: int = 40_000_000,
) -> ParsedDocument:
    """Validate magic bytes, hash, extract text, and rasterize pages safely from raw bytes."""
    file_hash = compute_bytes_sha256(data)
    ext = ext.lower()
    try:
        mime = validate_magic_bytes(data, ext)
    except ValueError as exc:
        return ParsedDocument(is_valid=False, file_hash=file_hash, error=str(exc))

    if ext in SUPPORTED_IMAGE_EXTS:
        try:
            with pymupdf.open(stream=data, filetype=ext.lstrip(".")) as doc:
                if doc.page_count == 0:
                    return ParsedDocument(is_valid=False, file_hash=file_hash, error="Empty image.")
                rect = doc[0].rect
                if rect.width * rect.height > max_image_pixels:
                    return ParsedDocument(
                        is_valid=False,
                        file_hash=file_hash,
                        error="Image dimensions exceed safety pixel limit.",
                    )
        except Exception as exc:
            return ParsedDocument(
                is_valid=False, file_hash=file_hash, error=f"Unreadable image: {exc}"
            )
        return ParsedDocument(
            is_valid=True,
            file_hash=file_hash,
            page_count=1,
            pages_rendered=1,
            truncated=False,
            extracted_text="",
            page_images_b64=[base64.b64encode(data).decode("ascii")],
            image_mime_type=mime,
        )

    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        return ParsedDocument(
            is_valid=False,
            file_hash=file_hash,
            error=f"Corrupted or unreadable PDF: {exc}",
        )

    try:
        if doc.needs_pass:
            return ParsedDocument(
                is_valid=False,
                file_hash=file_hash,
                error="PDF is password-protected / encrypted and cannot be audited automatically.",
            )
        if doc.page_count == 0:
            return ParsedDocument(
                is_valid=False,
                file_hash=file_hash,
                error="PDF contains zero pages.",
            )

        page_count = doc.page_count
        render_limit = min(page_count, max_pages)
        truncated = page_count > max_pages

        text_parts: list[str] = []
        images_b64: list[str] = []
        scale = dpi / 72.0
        matrix = pymupdf.Matrix(scale, scale)

        for idx in range(render_limit):
            page = doc[idx]
            pix = page.get_pixmap(matrix=matrix, alpha=False)
            if pix.width * pix.height > max_image_pixels:
                return ParsedDocument(
                    is_valid=False,
                    file_hash=file_hash,
                    error=f"Rendered page {idx + 1} exceeds maximum pixel budget.",
                )
            page_txt = page.get_text("text").strip()
            text_parts.append(f"--- PAGE {idx + 1} ---\n{page_txt}")
            img_bytes = pix.tobytes("jpeg", jpg_quality=88)
            images_b64.append(base64.b64encode(img_bytes).decode("ascii"))

        full_text = "\n\n".join(text_parts).strip()
        return ParsedDocument(
            is_valid=True,
            file_hash=file_hash,
            page_count=page_count,
            pages_rendered=render_limit,
            truncated=truncated,
            extracted_text=full_text,
            page_images_b64=images_b64,
            image_mime_type="image/jpeg",
        )
    finally:
        doc.close()


def inspect_and_render_document(
    file_path: Path,
    max_pages: int = 10,
    dpi: int = 180,
) -> ParsedDocument:
    if not file_path.exists():
        return ParsedDocument(is_valid=False, file_hash="", error=f"File not found: {file_path}")
    return inspect_and_render_bytes(
        file_path.read_bytes(),
        ext=file_path.suffix.lower() or ".pdf",
        max_pages=max_pages,
        dpi=dpi,
    )


def render_page_png_from_bytes(
    data: bytes, ext: str = ".pdf", page_index: int = 0, dpi: int = 160
) -> bytes:
    ext = ext.lower()
    if ext in SUPPORTED_IMAGE_EXTS:
        return data
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        if doc.page_count == 0:
            raise ValueError("Document has no pages.")
        safe_idx = max(0, min(page_index, doc.page_count - 1))
        scale = dpi / 72.0
        pix = doc[safe_idx].get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
        return bytes(pix.tobytes("png"))


def render_page_png_bytes(file_path: Path, page_index: int = 0, dpi: int = 160) -> bytes:
    return render_page_png_from_bytes(
        file_path.read_bytes(),
        ext=file_path.suffix.lower() or ".pdf",
        page_index=page_index,
        dpi=dpi,
    )


def parse_invoice_from_text_deterministic(extracted_text: str) -> InvoiceData:
    """Offline/DEMO_MODE deterministic parser for digitally generated PyMuPDF text invoices."""
    if not extracted_text or len(extracted_text.strip()) < 25:
        return InvoiceData(
            is_valid_invoice=False,
            rejection_reason="No readable text found in document (scanned PDF requires live Gemini Vision).",
        )

    lines = [
        ln.strip()
        for ln in extracted_text.splitlines()
        if ln.strip() and not ln.startswith("--- PAGE ")
    ]
    joined = "\n".join(lines)

    if "INVOICE" not in joined.upper() and "TOTAL" not in joined.upper():
        return InvoiceData(
            is_valid_invoice=False,
            rejection_reason="Document does not appear to be an invoice.",
        )

    def _find_after_label(label: str) -> str:
        for i, ln in enumerate(lines):
            if ln.lower() == label.lower():
                return lines[i + 1] if i + 1 < len(lines) else ""
            if ln.lower().startswith(label.lower()):
                rest = ln[len(label) :].strip(" :")
                if rest:
                    return rest
                return lines[i + 1] if i + 1 < len(lines) else ""
        return ""

    vendor_name = _find_after_label("Vendor Name:")
    if not vendor_name:
        for ln in lines:
            if ln.upper().startswith("INVOICE"):
                m = re.search(r"INVOICE\s*[—\-–:]\s*(.+)", ln, re.IGNORECASE)
                if m:
                    vendor_name = re.sub(r"\(Page\s+\d+\)$", "", m.group(1)).strip()
                    break

    invoice_id = _find_after_label("Invoice ID:")
    if not invoice_id:
        m = re.search(r"Invoice ID:\s*([A-Za-z0-9\-]+)", joined)
        invoice_id = m.group(1).strip() if m else ""

    invoice_date = _find_after_label("Invoice Date:")
    po_raw = _find_after_label("PO Number:")
    po_number = None if not po_raw or po_raw.upper() in {"NONE", "N/A", "NULL", "-"} else po_raw
    currency = _find_after_label("Currency:") or "USD"
    vp_raw = _find_after_label("VP Approval Ref:")
    vp_approval_ref = None if not vp_raw or vp_raw.upper() in {"N/A", "NONE", "-"} else vp_raw

    known_categories = (
        "Software/Cloud",
        "Office Supplies",
        "Hospitality/Alcohol",
        "Consulting",
        "Logistics",
        "IT Hardware",
        "Hardware",
        "Travel",
        "General",
    )
    skip_desc_prefixes = (
        "description",
        "category",
        "qty",
        "unit price",
        "line total",
        "invoice ",
        "vendor name:",
        "currency:",
        "vp approval ref:",
        "po number:",
        "page ",
    )
    line_items: list[LineItem] = []
    last_item_end = -1
    i = 0
    while i < len(lines):
        if lines[i] in known_categories and i >= 1 and i + 3 < len(lines):
            cat = lines[i]
            qty_str = lines[i + 1]
            unit_str = lines[i + 2]
            total_str = lines[i + 3]
            if (
                re.fullmatch(r"\d+(\.\d+)?", qty_str)
                and unit_str.startswith("$")
                and total_str.startswith("$")
            ):
                desc_start = max(last_item_end + 1, i - 4)
                desc_parts: list[str] = []
                for idx in range(desc_start, i):
                    cand = lines[idx]
                    low = cand.lower()
                    if any(low.startswith(p) for p in skip_desc_prefixes):
                        continue
                    if cand.startswith("$") or cand in {"NONE", "N/A"}:
                        continue
                    if ":" in cand and idx < i - 1:
                        desc_parts.clear()
                        continue
                    desc_parts.append(cand)
                line_items.append(
                    LineItem(
                        description=" ".join(desc_parts) or lines[i - 1],
                        category=cat,
                        quantity=Decimal(qty_str),
                        unit_price=Decimal(unit_str.replace("$", "").replace(",", "")),
                        line_total=Decimal(total_str.replace("$", "").replace(",", "")),
                    )
                )
                last_item_end = i + 3
                i += 4
                continue
        i += 1

    def _find_money_label(label: str) -> Decimal:
        val = _find_after_label(label)
        if not val:
            return Decimal("0.00")
        cleaned = val.replace("$", "").replace(",", "").strip()
        try:
            return Decimal(cleaned)
        except Exception:
            return Decimal("0.00")

    tax_exempt_note = "Tax exempt noted on invoice." if "tax exempt" in joined.lower() else None

    return InvoiceData(
        is_valid_invoice=bool(vendor_name or invoice_id or line_items),
        vendor_name=vendor_name,
        invoice_id=invoice_id,
        invoice_date=invoice_date,
        po_number=po_number,
        currency=currency,
        vp_approval_ref=vp_approval_ref,
        tax_exempt_note=tax_exempt_note,
        line_items=line_items,
        subtotal=_find_money_label("Subtotal:"),
        tax=_find_money_label("Tax:"),
        shipping=_find_money_label("Shipping:"),
        discount=_find_money_label("Discount:"),
        total=_find_money_label("Total:"),
        extraction_notes=["Extracted using offline deterministic PyMuPDF parser (DEMO_MODE)."],
    )
