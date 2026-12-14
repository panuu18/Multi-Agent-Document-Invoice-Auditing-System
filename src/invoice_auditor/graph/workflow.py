"""Compiled LangGraph StateGraph wiring all nodes, conditional edges, and HITL interrupt."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from langgraph.graph import END, START, StateGraph

from invoice_auditor.config import Settings
from invoice_auditor.graph.nodes.auditor import make_auditor_node
from invoice_auditor.graph.nodes.compliance import make_compliance_node
from invoice_auditor.graph.nodes.extract import make_extract_node
from invoice_auditor.graph.nodes.finalize import make_finalize_node
from invoice_auditor.graph.nodes.human_review import human_review_node
from invoice_auditor.graph.nodes.math_check import math_check_node
from invoice_auditor.graph.state import AuditState
from invoice_auditor.services.policy_rag import PolicyVectorStore


def _route_after_extract(state: AuditState) -> str:
    """Skip math & PO nodes if document extraction failed or file is invalid."""
    if state.get("extraction_error") or not state.get("extracted_invoice"):
        return "auditor_node"
    return "math_check_node"


def _route_after_auditor(state: AuditState) -> str:
    """Route HIGH-risk invoices to HITL interrupt gate; LOW/MEDIUM go straight to report."""
    risk = (state.get("risk_assessment") or {}).get("risk_level", "HIGH")
    if str(risk).upper() == "HIGH":
        return "human_review_node"
    return "finalize_report_node"


def build_audit_graph(
    settings: Settings,
    db_path: Path,
    policy_store: PolicyVectorStore,
    checkpointer: Any,
    extract_llm: Any | None = None,
    compliance_llm: Any | None = None,
    auditor_llm: Any | None = None,
    demo_mode: bool | None = None,
):
    """Build and compile the Multi-Agent Invoice Auditing StateGraph."""
    builder = StateGraph(AuditState)

    builder.add_node(
        "extract_node",
        make_extract_node(settings=settings, llm=extract_llm, demo_mode=demo_mode),
    )
    builder.add_node("math_check_node", math_check_node)
    builder.add_node(
        "compliance_node",
        make_compliance_node(
            settings=settings,
            db_path=db_path,
            policy_store=policy_store,
            llm=compliance_llm,
            demo_mode=demo_mode,
        ),
    )
    builder.add_node(
        "auditor_node",
        make_auditor_node(
            settings=settings,
            db_path=db_path,
            llm=auditor_llm,
            demo_mode=demo_mode,
        ),
    )
    builder.add_node("human_review_node", human_review_node)
    builder.add_node("finalize_report_node", make_finalize_node(db_path=db_path))

    builder.add_edge(START, "extract_node")
    builder.add_conditional_edges(
        "extract_node",
        _route_after_extract,
        {
            "math_check_node": "math_check_node",
            "auditor_node": "auditor_node",
        },
    )
    builder.add_edge("math_check_node", "compliance_node")
    builder.add_edge("compliance_node", "auditor_node")
    builder.add_conditional_edges(
        "auditor_node",
        _route_after_auditor,
        {
            "human_review_node": "human_review_node",
            "finalize_report_node": "finalize_report_node",
        },
    )
    builder.add_edge("human_review_node", "finalize_report_node")
    builder.add_edge("finalize_report_node", END)

    return builder.compile(checkpointer=checkpointer)
