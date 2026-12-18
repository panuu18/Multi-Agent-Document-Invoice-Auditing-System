"""Compliance & PO Matcher node: Repository SQL checks + PolicyVectorStore RAG + semantic synthesis."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from invoice_auditor.application.graph.state import AuditState
from invoice_auditor.config import Settings
from invoice_auditor.domain.models import (
    InvoiceData,
    NodeTraceEntry,
    PolicyCheckResult,
    PolicyRuleViolation,
)
from invoice_auditor.domain.policy_rules import evaluate_deterministic_policy_rules
from invoice_auditor.domain.ports import AuditRepositoryPort, PolicyVectorStorePort


class SemanticPolicyFindings(BaseModel):
    additional_violations: list[PolicyRuleViolation] = Field(
        default_factory=list,
        description="Leave EMPTY [] unless a genuine unlisted semantic violation exists (e.g., disguised banned expense under POL-009).",
    )
    warnings: list[str] = Field(
        default_factory=list,
        description="Leave EMPTY [] unless an actual warning requires attention.",
    )


def make_compliance_node(
    settings: Settings,
    repo: AuditRepositoryPort,
    policy_store: PolicyVectorStorePort,
    llm: Any | None = None,
    demo_mode: bool | None = None,
):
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
        tenant_id = state.get("tenant_id") or settings.default_tenant_id
        file_hash = state.get("file_hash", "")
        thread_id = state.get("thread_id")

        dup_result = await asyncio.to_thread(
            repo.check_duplicate_invoice,
            tenant_id,
            file_hash,
            invoice.vendor_name,
            invoice.invoice_id,
            thread_id,
        )
        po_match = await asyncio.to_thread(
            repo.lookup_purchase_order_and_vendor,
            tenant_id,
            invoice.vendor_name,
            invoice.po_number,
            invoice.total,
            invoice.currency,
            settings.po_tolerance_pct,
            settings.po_tolerance_abs,
        )

        item_desc = "; ".join(f"{it.description} ({it.category})" for it in invoice.line_items)
        rag_query = (
            f"Vendor {invoice.vendor_name} PO {invoice.po_number or 'NONE'} "
            f"total ${invoice.total:.2f} {invoice.currency} items: {item_desc} "
            f"match status: {po_match.match_status}"
        )
        retrieved_clauses = await asyncio.to_thread(
            policy_store.search, rag_query, 5, tenant_id
        )

        violations, warnings = evaluate_deterministic_policy_rules(invoice, po_match, dup_result)
        clause_text_by_id = {c["rule_id"]: c["text"] for c in retrieved_clauses}
        for v in violations:
            if not v.source_excerpt and v.rule_id in clause_text_by_id:
                v.source_excerpt = clause_text_by_id[v.rule_id]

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
                    "- If compliant, return `additional_violations: []` and `warnings: []`.\n"
                    "- NEVER emit 'compliant', 'passes', or 'no violations found' notes.\n\n"
                    f"Invoice JSON:\n{json.dumps(raw_inv, indent=2)}\n\n"
                    f"Deterministic PO Match:\n{po_match.model_dump_json(indent=2)}\n\n"
                    f"Already Flagged Rule IDs: {[v.rule_id for v in violations]}\n\n"
                    f"Retrieved Policy Clauses:\n{json.dumps(retrieved_clauses, indent=2)}"
                )
                resp = await structured_llm.ainvoke(
                    [
                        SystemMessage(
                            content="You are a precise Corporate Compliance Auditor. Return empty lists [] when no semantic violations exist."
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
                    deterministic_only = {"POL-006", "POL-007", "POL-008", "POL-010", "POL-011", "POL-012"}
                    benign = ("no violations", "no subtle", "is compliant", "below 15%", "does not exceed", "passes")
                    existing_keys = {(v.rule_id, v.reason[:40]) for v in violations}
                    for extra in semantic.additional_violations:
                        if extra.rule_id in deterministic_only:
                            continue
                        if any(p in extra.reason.lower() for p in benign):
                            continue
                        if (extra.rule_id, extra.reason[:40]) not in existing_keys:
                            if not extra.source_excerpt and extra.rule_id in clause_text_by_id:
                                extra.source_excerpt = clause_text_by_id[extra.rule_id]
                            violations.append(extra)
                    for w in semantic.warnings:
                        if w.strip() and not any(p in w.lower() for p in benign):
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
        summary = f"PO={po_match.match_status}, Dup={dup_result.is_duplicate}, Violations={len(violations)}"
        trace = NodeTraceEntry(
            node="compliance_node", status="completed", duration_ms=duration_ms, summary=summary
        ).model_dump(mode="json")

        return {
            "duplicate_result": dup_result.model_dump(mode="json"),
            "po_match_result": po_match.model_dump(mode="json"),
            "policy_result": policy_result.model_dump(mode="json"),
            "node_trace": [trace],
            "token_usage": token_usage,
        }

    return compliance_node
