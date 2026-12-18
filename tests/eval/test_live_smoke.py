"""Live Gemini Vision + Embeddings end-to-end smoke test (runs when GEMINI_API_KEY is set)."""

from __future__ import annotations

from pathlib import Path

import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from invoice_auditor.application.graph.workflow import build_audit_graph
from invoice_auditor.config import get_settings
from invoice_auditor.infrastructure.db.sqlite_repo import SqliteAuditRepository
from invoice_auditor.infrastructure.llm.gemini_adapter import GeminiExtractorAdapter
from invoice_auditor.infrastructure.vector.policy_stores import LocalPolicyVectorStore
from tests.conftest import POLICY_PDF, SAMPLE_DIR


@pytest.mark.live
@pytest.mark.skipif(
    not get_settings().resolved_api_key,
    reason="GEMINI_API_KEY not set in environment or .env",
)
async def test_live_gemini_smoke_clean_invoice(tmp_path: Path) -> None:
    settings = get_settings()
    repo = SqliteAuditRepository(tmp_path / "live_audit.db", settings.default_tenant_id)
    repo.init_schema(seed_if_empty=True)
    ckpt_path = tmp_path / "live_ckpt.db"

    store = LocalPolicyVectorStore(
        policy_pdf_path=POLICY_PDF,
        index_dir=tmp_path / "live_faiss",
        api_key=settings.resolved_api_key,
        embedding_model=settings.gemini_embedding_model,
        embedding_dim=settings.gemini_embedding_dim,
        use_live_embeddings=True,
    )
    store.ensure_loaded()
    extractor = GeminiExtractorAdapter(
        model_name=settings.gemini_model,
        api_key=settings.resolved_api_key,
        demo_mode=False,
    )

    async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as saver:
        graph = build_audit_graph(
            settings=settings,
            repo=repo,
            policy_store=store,
            extractor=extractor,
            checkpointer=saver,
            demo_mode=False,
        )
        result = await graph.ainvoke(
            {
                "thread_id": "live-smoke-1",
                "tenant_id": settings.default_tenant_id,
                "created_by": "u-live",
                "filename": "inv_01_clean.pdf",
                "file_path": str(SAMPLE_DIR / "inv_01_clean.pdf"),
            },
            config={"configurable": {"thread_id": "live-smoke-1"}},
        )
        assert result["extracted_invoice"]["invoice_id"] == "INV-2026-1001"
        assert result["final_decision"] == "AUTO_APPROVED"
