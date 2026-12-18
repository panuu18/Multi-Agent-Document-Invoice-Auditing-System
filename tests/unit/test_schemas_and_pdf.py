"""Unit tests for Pydantic schemas, minor units, and hardened PyMuPDF parser."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pymupdf
import pytest
from pydantic import ValidationError

from invoice_auditor.domain.models import LineItem, from_minor_units, to_minor_units
from invoice_auditor.infrastructure.pdf.pymupdf_parser import (
    inspect_and_render_bytes,
    inspect_and_render_document,
    parse_invoice_from_text_deterministic,
    render_page_png_bytes,
)
from tests.conftest import SAMPLE_DIR


def test_line_item_decimal_and_minor_units() -> None:
    item = LineItem(
        description="Cloud Seat",
        category="Software/Cloud",
        quantity="2",
        unit_price="$1,250.50",
        line_total="2,501.00",
    )
    assert item.quantity == Decimal("2")
    assert item.unit_price == Decimal("1250.50")
    assert item.line_total == Decimal("2501.00")
    assert to_minor_units("2501.00", "USD") == 250100
    assert from_minor_units(250100, "USD") == Decimal("2501.00")
    assert to_minor_units("1000", "JPY") == 1000


def test_line_item_invalid_money_raises() -> None:
    with pytest.raises(ValidationError):
        LineItem(description="Bad", unit_price="not-a-number")


def test_multipage_pdf_inspection_and_truncation() -> None:
    pdf_path = SAMPLE_DIR / "inv_06_multipage_clean.pdf"
    parsed = inspect_and_render_document(pdf_path, max_pages=10)
    assert parsed.is_valid is True
    assert parsed.page_count == 2
    assert parsed.pages_rendered == 2
    assert parsed.truncated is False
    assert len(parsed.page_images_b64) == 2

    truncated = inspect_and_render_document(pdf_path, max_pages=1)
    assert truncated.is_valid is True
    assert truncated.page_count == 2
    assert truncated.pages_rendered == 1
    assert truncated.truncated is True

    inv = parse_invoice_from_text_deterministic(parsed.extracted_text)
    assert inv.invoice_id == "INV-2026-1006"
    assert len(inv.line_items) == 10
    assert inv.total == Decimal("2160.00")


def test_magic_byte_spoofing_and_corrupted_pdf_rejected(tmp_path: Path) -> None:
    spoofed = inspect_and_render_bytes(b"MZ_FAKE_EXE_BYTES", ext=".pdf")
    assert spoofed.is_valid is False
    assert "signature" in (spoofed.error or "").lower()

    bad_pdf = tmp_path / "corrupt.pdf"
    bad_pdf.write_bytes(b"%PDF-1.4\ncorrupted-body")
    parsed = inspect_and_render_document(bad_pdf)
    assert parsed.is_valid is False
    assert parsed.error is not None


def test_encrypted_pdf_rejected_cleanly(tmp_path: Path) -> None:
    enc_pdf = tmp_path / "encrypted.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Secret Invoice")
    doc.save(
        str(enc_pdf),
        encryption=pymupdf.PDF_ENCRYPT_AES_256,
        user_pw="user123",
        owner_pw="owner123",
    )
    doc.close()

    parsed = inspect_and_render_document(enc_pdf)
    assert parsed.is_valid is False
    assert "encrypted" in (parsed.error or "").lower()


def test_png_preview_rendering() -> None:
    png = render_page_png_bytes(SAMPLE_DIR / "inv_01_clean.pdf", page_index=0)
    assert png.startswith(b"\x89PNG")
