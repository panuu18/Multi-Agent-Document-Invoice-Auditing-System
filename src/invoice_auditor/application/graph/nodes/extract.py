"""Extractor node: fetches bytes via DocumentStoragePort, validates via PyMuPDF, calls LLMExtractorPort."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from invoice_auditor.application.graph.state import AuditState
from invoice_auditor.config import Settings
from invoice_auditor.domain.models import NodeTraceEntry
from invoice_auditor.domain.ports import DocumentStoragePort, LLMExtractorPort
from invoice_auditor.infrastructure.pdf.pymupdf_parser import inspect_and_render_bytes


def make_extract_node(
    settings: Settings,
    extractor: LLMExtractorPort,
    storage: DocumentStoragePort | None = None,
):
    async def extract_node(state: AuditState) -> dict[str, Any]:
        t0 = time.perf_counter()
        object_key = state.get("object_key") or ""
        file_path_str = state.get("file_path") or ""
        ext = state.get("file_ext") or (Path(state.get("filename") or "invoice.pdf").suffix.lower() or ".pdf")

        try:
            if storage is not None and object_key:
                raw_bytes = await asyncio.to_thread(storage.get_bytes, object_key)
            elif file_path_str:
                raw_bytes = await asyncio.to_thread(Path(file_path_str).read_bytes)
            else:
                raise FileNotFoundError("Neither object_key nor file_path was provided.")
        except Exception as exc:
            duration_ms = round((time.perf_counter() - t0) * 1000, 2)
            err = f"Failed to load document bytes: {exc}"
            trace = NodeTraceEntry(
                node="extract_node", status="failed", duration_ms=duration_ms, summary=err
            ).model_dump(mode="json")
            return {"extraction_error": err, "extracted_invoice": None, "node_trace": [trace]}

        parsed = await asyncio.to_thread(
            inspect_and_render_bytes,
            raw_bytes,
            ext,
            settings.max_pdf_pages,
            settings.pdf_render_dpi,
            settings.max_image_pixels,
        )

        if not parsed.is_valid:
            duration_ms = round((time.perf_counter() - t0) * 1000, 2)
            trace = NodeTraceEntry(
                node="extract_node",
                status="failed",
                duration_ms=duration_ms,
                summary=parsed.error or "Invalid document.",
            ).model_dump(mode="json")
            return {
                "file_hash": parsed.file_hash,
                "page_count": parsed.page_count,
                "pages_rendered": parsed.pages_rendered,
                "truncated": parsed.truncated,
                "extracted_invoice": None,
                "extraction_error": parsed.error or "Invalid document.",
                "node_trace": [trace],
            }

        token_usage: dict[str, int] = {}
        try:
            invoice_data, token_usage = await extractor.extract_invoice(
                extracted_text=parsed.extracted_text,
                page_images_b64=parsed.page_images_b64,
                image_mime_type=parsed.image_mime_type,
                pages_rendered=parsed.pages_rendered,
                page_count=parsed.page_count,
            )

            if parsed.truncated:
                invoice_data.extraction_notes.append(
                    f"Document truncated to first {parsed.pages_rendered} of {parsed.page_count} pages."
                )

            duration_ms = round((time.perf_counter() - t0) * 1000, 2)
            if not invoice_data.is_valid_invoice:
                err_msg = invoice_data.rejection_reason or "Document is not a valid invoice."
                trace = NodeTraceEntry(
                    node="extract_node", status="failed", duration_ms=duration_ms, summary=err_msg
                ).model_dump(mode="json")
                return {
                    "file_hash": parsed.file_hash,
                    "page_count": parsed.page_count,
                    "pages_rendered": parsed.pages_rendered,
                    "truncated": parsed.truncated,
                    "extracted_invoice": invoice_data.model_dump(mode="json"),
                    "extraction_error": err_msg,
                    "node_trace": [trace],
                    "token_usage": token_usage,
                }

            trace = NodeTraceEntry(
                node="extract_node",
                status="completed",
                duration_ms=duration_ms,
                summary=(
                    f"Extracted {invoice_data.invoice_id or 'UNKNOWN'} from "
                    f"{invoice_data.vendor_name or 'UNKNOWN'} "
                    f"({len(invoice_data.line_items)} items, total=${invoice_data.total:.2f})"
                ),
            ).model_dump(mode="json")
            return {
                "file_hash": parsed.file_hash,
                "page_count": parsed.page_count,
                "pages_rendered": parsed.pages_rendered,
                "truncated": parsed.truncated,
                "extracted_invoice": invoice_data.model_dump(mode="json"),
                "extraction_error": None,
                "node_trace": [trace],
                "token_usage": token_usage,
            }
        except Exception as exc:
            duration_ms = round((time.perf_counter() - t0) * 1000, 2)
            err = f"Extraction failed: {exc}"
            trace = NodeTraceEntry(
                node="extract_node", status="failed", duration_ms=duration_ms, summary=err
            ).model_dump(mode="json")
            return {
                "file_hash": parsed.file_hash,
                "page_count": parsed.page_count,
                "pages_rendered": parsed.pages_rendered,
                "truncated": parsed.truncated,
                "extracted_invoice": None,
                "extraction_error": err,
                "node_trace": [trace],
                "token_usage": token_usage,
            }

    return extract_node
