"""Integration tests for refactored Hexagonal LangGraph workflow, checkpoints, HITL, and repair retries."""

from __future__ import annotations

from pathlib import Path

import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from invoice_auditor.application.graph.nodes.auditor import AuditorNarrative
from invoice_auditor.application.graph.nodes.compliance import SemanticPolicyFindings
from invoice_auditor.application.graph.workflow import build_audit_graph
from invoice_auditor.config import Settings
from invoice_auditor.domain.models import InvoiceData, LineItem
from invoice_auditor.infrastructure.db.sqlite_repo import SqliteAuditRepository
from invoice_auditor.infrastructure.llm.gemini_adapter import GeminiExtractorAdapter
from invoice_auditor.infrastructure.vector.policy_stores import LocalPolicyVectorStore
from tests.conftest import SAMPLE_DIR, MockChatLLM, make_mock_raw_msg


@pytest.mark.parametrize(
    "filename,expected_risk,expected_trigger,resume_choice,expected_final",
    [
        ("inv_01_clean.pdf", "LOW", None, None, "AUTO_APPROVED"),
        ("inv_02_math_error.pdf", "HIGH", "MATH_MISMATCH", "APPROVE", "HUMAN_APPROVED"),
        ("inv_03_policy_violation.pdf", "HIGH", "POLICY_VIOLATION", "REJECT", "REJECTED"),
        ("inv_04_duplicate_id.pdf", "HIGH", "DUPLICATE_INVOICE", "REJECT", "REJECTED"),
        ("inv_05_unknown_vendor.pdf", "HIGH", "UNAPPROVED_VENDOR", "REJECT", "REJECTED"),
        ("inv_06_multipage_clean.pdf", "LOW", None, None, "AUTO_APPROVED"),
        ("inv_07_po_over_budget.pdf", "HIGH", "PO_OVER_BUDGET", "APPROVE", "HUMAN_APPROVED"),
    ],
)
async def test_all_synthetic_invoices_end_to_end(
    tmp_path: Path,
    isolated_settings: Settings,
    policy_store: LocalPolicyVectorStore,
    filename: str,
    expected_risk: str,
    expected_trigger: str | None,
    resume_choice: str | None,
    expected_final: str,
) -> None:
    repo = SqliteAuditRepository(tmp_path / "case_audit.db", isolated_settings.default_tenant_id)
    repo.init_schema(seed_if_empty=True)
    ckpt_path = tmp_path / "case_checkpoints.db"
    extractor = GeminiExtractorAdapter(
        model_name=isolated_settings.gemini_model, api_key="", demo_mode=True
    )

    async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as saver:
        graph = build_audit_graph(
            settings=isolated_settings,
            repo=repo,
            policy_store=policy_store,
            extractor=extractor,
            checkpointer=saver,
            demo_mode=True,
        )
        thread_id = f"thread-{filename}"
        config = {"configurable": {"thread_id": thread_id}}
        pdf_path = SAMPLE_DIR / filename

        state = await graph.ainvoke(
            {
                "thread_id": thread_id,
                "tenant_id": isolated_settings.default_tenant_id,
                "created_by": "user-ap_clerk-test",
                "filename": filename,
                "file_path": str(pdf_path),
            },
            config=config,
        )
        snapshot = await graph.aget_state(config)
        assert state["risk_assessment"]["risk_level"] == expected_risk

        if expected_risk == "HIGH":
            assert snapshot.next == ("human_review_node",)
            assert expected_trigger in state["risk_assessment"]["hard_stop_triggers"]
            db_pending = repo.get_audit_run(isolated_settings.default_tenant_id, thread_id)
            assert db_pending is not None
            assert db_pending["final_decision"] == "PENDING_REVIEW"

            resumed = await graph.ainvoke(
                Command(
                    resume={
                        "decision": resume_choice,
                        "reviewer": "vp@acme.local",
                        "reviewer_id": "u-vp",
                        "reviewer_role": "VP_FINANCE",
                        "notes": f"Decision {resume_choice}",
                    }
                ),
                config=config,
            )
            final_snap = await graph.aget_state(config)
            assert not final_snap.next
            assert resumed["final_decision"] == expected_final
        else:
            assert not snapshot.next
            assert state["final_decision"] == expected_final

        db_done = repo.get_audit_run(isolated_settings.default_tenant_id, thread_id)
        assert db_done is not None
        assert db_done["final_decision"] == expected_final


async def test_mock_llm_schema_repair_and_no_node_rerun_on_resume(
    tmp_path: Path,
    isolated_settings: Settings,
    policy_store: LocalPolicyVectorStore,
) -> None:
    repo = SqliteAuditRepository(tmp_path / "repair_audit.db", isolated_settings.default_tenant_id)
    repo.init_schema(seed_if_empty=True)
    ckpt_path = tmp_path / "repair_ckpt.db"

    valid_invoice = InvoiceData(
        vendor_name="Vertex Office Supplies LLC",
        invoice_id="INV-MOCK-REPAIR",
        invoice_date="2026-12-10",
        po_number="PO-2026-102",
        currency="USD",
        line_items=[
            LineItem(
                description="Chairs",
                category="Office Supplies",
                quantity="2",
                unit_price="200.00",
                line_total="400.00",
            )
        ],
        subtotal="400.00",
        tax="32.00",
        total="499.00",
    )

    extract_llm = MockChatLLM(
        [
            {"parsed": None, "raw": make_mock_raw_msg(100, 20), "parsing_error": "Missing total field"},
            {"parsed": valid_invoice, "raw": make_mock_raw_msg(110, 50), "parsing_error": None},
        ]
    )
    compliance_llm = MockChatLLM(
        [{"parsed": SemanticPolicyFindings(), "raw": make_mock_raw_msg(80, 25), "parsing_error": None}]
    )
    auditor_llm = MockChatLLM(
        [
            {
                "parsed": AuditorNarrative(
                    suggested_risk_level="LOW",
                    rationale="Math mismatch detected; escalated to HITL.",
                    recommended_action="Require finance manager review.",
                ),
                "raw": make_mock_raw_msg(90, 30),
                "parsing_error": None,
            }
        ]
    )
    extractor = GeminiExtractorAdapter(
        model_name=isolated_settings.gemini_model,
        api_key="mock-key",
        demo_mode=False,
        llm_override=extract_llm,
    )

    async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as saver:
        graph = build_audit_graph(
            settings=isolated_settings,
            repo=repo,
            policy_store=policy_store,
            extractor=extractor,
            checkpointer=saver,
            compliance_llm=compliance_llm,
            auditor_llm=auditor_llm,
            demo_mode=False,
        )
        cfg = {"configurable": {"thread_id": "mock-hitl-1"}}
        paused = await graph.ainvoke(
            {
                "thread_id": "mock-hitl-1",
                "tenant_id": isolated_settings.default_tenant_id,
                "created_by": "u-clerk",
                "filename": "inv_02_math_error.pdf",
                "file_path": str(SAMPLE_DIR / "inv_02_math_error.pdf"),
            },
            config=cfg,
        )
        assert extract_llm.call_count == 2
        assert auditor_llm.call_count == 1
        assert paused["risk_assessment"]["risk_level"] == "HIGH"
        assert paused["token_usage"]["total_tokens"] > 0

        resumed = await graph.ainvoke(
            Command(
                resume={
                    "decision": "APPROVE",
                    "reviewer": "ctrl@acme.local",
                    "reviewer_id": "u-ctrl",
                    "reviewer_role": "VP_FINANCE",
                    "notes": "OK",
                }
            ),
            config=cfg,
        )
        assert resumed["final_decision"] == "HUMAN_APPROVED"
        assert extract_llm.call_count == 2
        assert compliance_llm.call_count == 1
        assert auditor_llm.call_count == 1


async def test_corrupt_pdf_routes_to_hitl_skipping_math_and_compliance(
    tmp_path: Path,
    isolated_settings: Settings,
    policy_store: LocalPolicyVectorStore,
) -> None:
    repo = SqliteAuditRepository(tmp_path / "corrupt_audit.db", isolated_settings.default_tenant_id)
    repo.init_schema(seed_if_empty=True)
    ckpt_path = tmp_path / "corrupt_ckpt.db"
    bad_pdf = tmp_path / "broken.pdf"
    bad_pdf.write_bytes(b"%PDF-corrupt")
    extractor = GeminiExtractorAdapter(
        model_name=isolated_settings.gemini_model, api_key="", demo_mode=True
    )

    async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as saver:
        graph = build_audit_graph(
            settings=isolated_settings,
            repo=repo,
            policy_store=policy_store,
            extractor=extractor,
            checkpointer=saver,
            demo_mode=True,
        )
        cfg = {"configurable": {"thread_id": "corrupt-1"}}
        res = await graph.ainvoke(
            {
                "thread_id": "corrupt-1",
                "tenant_id": isolated_settings.default_tenant_id,
                "created_by": "u-clerk",
                "filename": "broken.pdf",
                "file_path": str(bad_pdf),
            },
            config=cfg,
        )
        executed_nodes = [t["node"] for t in res["node_trace"]]
        assert executed_nodes == ["extract_node", "auditor_node"]
        assert res["risk_assessment"]["hard_stop_triggers"] == ["EXTRACTION_FAILED"]
