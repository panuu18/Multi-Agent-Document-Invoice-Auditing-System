"""Extractor Agent node: PyMuPDF ingestion + Gemini Vision structured output + repair retry."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from invoice_auditor.config import Settings
from invoice_auditor.graph.state import AuditState
from invoice_auditor.schemas import InvoiceData, NodeTraceEntry
from invoice_auditor.services.pdf_parser import (
    ParsedDocument,
    inspect_and_render_document,
    parse_invoice_from_text_deterministic,
)

EXTRACTION_SYSTEM_PROMPT = """You are an enterprise accounts-payable Document Extraction Agent.
Extract all invoice fields accurately into the InvoiceData schema.

Rules:
1. Extract vendor_name, invoice_id, invoice_date (normalized YYYY-MM-DD), po_number (null if absent/NONE), currency (3-letter ISO), vp_approval_ref (if printed), and all line items.
2. Multi-page invoices: combine line items across ALL pages. NEVER include carry-forward page subtotals as line items.
3. Preserve exact printed monetary numbers for quantity, unit_price, line_total, subtotal, tax, shipping, discount, and total. Do NOT alter printed totals to fix math errors.
4. Set is_valid_invoice=false only if the document is blank, corrupted, or clearly not an invoice/receipt.
"""


def _extract_token_usage(raw_msg: Any) -> dict[str, int]:
    usage = getattr(raw_msg, "usage_metadata", None) or {}
    if not isinstance(usage, dict):
        return {}
    return {
        "input_tokens": int(usage.get("input_tokens", 0) or 0),
        "output_tokens": int(usage.get("output_tokens", 0) or 0),
        "total_tokens": int(usage.get("total_tokens", 0) or 0),
    }


def _build_extraction_messages(parsed: ParsedDocument) -> list[Any]:
    content_parts: list[dict[str, Any]] = []
    text_hint = (
        f"PyMuPDF text layer ({parsed.pages_rendered}/{parsed.page_count} pages):\n"
        f"{parsed.extracted_text[:12000]}"
        if parsed.extracted_text
        else "No embedded text layer found; inspect the attached page image(s) carefully."
    )
    content_parts.append(
        {
            "type": "text",
            "text": f"Extract structured invoice data from this document.\n\n{text_hint}",
        }
    )
    for b64 in parsed.page_images_b64:
        content_parts.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:{parsed.image_mime_type};base64,{b64}"},
            }
        )
    return [
        SystemMessage(content=EXTRACTION_SYSTEM_PROMPT),
        HumanMessage(content=content_parts),
    ]


@retry(
    reraise=True,
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=8),
    retry=retry_if_exception_type((TimeoutError, ConnectionError, OSError)),
)
async def _invoke_structured_with_repair(llm: Any, messages: list[Any]) -> tuple[InvoiceData, dict[str, int]]:
    structured = llm.with_structured_output(InvoiceData, include_raw=True)
    response = await structured.ainvoke(messages)

    if isinstance(response, InvoiceData):
        return response, {}

    if isinstance(response, dict):
        parsed_obj = response.get("parsed")
        raw_msg = response.get("raw")
        usage = _extract_token_usage(raw_msg)
        parsing_err = response.get("parsing_error")
        if parsed_obj is not None and parsing_err is None:
            return InvoiceData.model_validate(parsed_obj), usage

        # One repair pass with exact validation feedback
        repair_msgs = list(messages) + [
            HumanMessage(
                content=(
                    f"Your previous JSON output failed Pydantic validation with error:\n"
                    f"{parsing_err}\nReturn valid structured InvoiceData fixing only the invalid field(s)."
                )
            )
        ]
        retry_resp = await structured.ainvoke(repair_msgs)
        if isinstance(retry_resp, InvoiceData):
            return retry_resp, usage
        if isinstance(retry_resp, dict) and retry_resp.get("parsed") is not None:
            retry_usage = _extract_token_usage(retry_resp.get("raw"))
            combined_usage = {
                k: usage.get(k, 0) + retry_usage.get(k, 0)
                for k in {"input_tokens", "output_tokens", "total_tokens"}
            }
            return InvoiceData.model_validate(retry_resp["parsed"]), combined_usage

        raise ValueError(f"Structured extraction failed validation: {parsing_err}")

    return InvoiceData.model_validate(response), {}


def make_extract_node(settings: Settings, llm: Any | None = None, demo_mode: bool | None = None):
    """Create the extract_node closure bound to runtime settings and optional mock/live LLM."""

    async def extract_node(state: AuditState) -> dict[str, Any]:
        t0 = time.perf_counter()
        file_path = Path(state["file_path"])
        use_demo = settings.demo_mode if demo_mode is None else demo_mode

        parsed = await asyncio.to_thread(
            inspect_and_render_document,
            file_path,
            settings.max_pdf_pages,
            settings.pdf_render_dpi,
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
                "extraction_error": parsed.error or "Failed to parse PDF document.",
                "node_trace": [trace],
            }

        token_usage: dict[str, int] = {}
        try:
            active_llm = llm
            if active_llm is not None:
                messages = _build_extraction_messages(parsed)
                invoice_data, token_usage = await _invoke_structured_with_repair(active_llm, messages)
            elif use_demo or not settings.resolved_api_key:
                if not use_demo and not settings.resolved_api_key:
                    raise RuntimeError(
                        "GEMINI_API_KEY is missing and DEMO_MODE is false. "
                        "Set GEMINI_API_KEY in .env or enable DEMO_MODE=true."
                    )
                invoice_data = parse_invoice_from_text_deterministic(parsed.extracted_text)
            else:
                from langchain_google_genai import ChatGoogleGenerativeAI

                live_llm = ChatGoogleGenerativeAI(
                    model=settings.gemini_model,
                    google_api_key=settings.resolved_api_key,
                    temperature=0,
                )
                messages = _build_extraction_messages(parsed)
                invoice_data, token_usage = await _invoke_structured_with_repair(live_llm, messages)

            if parsed.truncated:
                invoice_data.extraction_notes.append(
                    f"Document truncated to first {parsed.pages_rendered} of {parsed.page_count} pages."
                )

            duration_ms = round((time.perf_counter() - t0) * 1000, 2)
            if not invoice_data.is_valid_invoice:
                err_msg = invoice_data.rejection_reason or "Document is not a valid invoice."
                trace = NodeTraceEntry(
                    node="extract_node",
                    status="failed",
                    duration_ms=duration_ms,
                    summary=err_msg,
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
                node="extract_node",
                status="failed",
                duration_ms=duration_ms,
                summary=err,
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
