"""JSON-safe AuditState TypedDict (no raw bytes/base64 or custom classes stored in checkpoints)."""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict


def merge_token_usage(
    left: dict[str, int] | None, right: dict[str, int] | None
) -> dict[str, int]:
    merged = dict(left or {})
    for key, val in (right or {}).items():
        merged[key] = int(merged.get(key, 0)) + int(val or 0)
    return merged


class AuditState(TypedDict, total=False):
    thread_id: str
    tenant_id: str
    created_by: str
    filename: str
    object_key: str
    file_ext: str
    file_path: str  # Optional local path fallback for direct graph tests
    file_hash: str
    page_count: int
    pages_rendered: int
    truncated: bool

    extracted_invoice: dict[str, Any] | None
    extraction_error: str | None

    math_result: dict[str, Any] | None
    duplicate_result: dict[str, Any] | None
    po_match_result: dict[str, Any] | None
    policy_result: dict[str, Any] | None
    risk_assessment: dict[str, Any] | None

    human_decision: dict[str, Any] | None
    final_decision: str
    audit_report: dict[str, Any] | None

    node_trace: Annotated[list[dict[str, Any]], operator.add]
    token_usage: Annotated[dict[str, int], merge_token_usage]
