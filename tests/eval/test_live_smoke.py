"""Live Gemini Vision + Embeddings end-to-end smoke test (runs when GEMINI_API_KEY is set)."""

from __future__ import annotations

from pathlib import Path

import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from invoice_auditor.config import get_settings
from invoice_auditor.graph.workflow import build_audit_graph
from invoice_auditor.services.database import init_database
from invoice_auditor.services.policy_rag import PolicyVectorStore
from tests.conftest import POLICY_PDF, SAMPLE_DIR


@pytest.mark.live
@pytest.mark.skipif(
    not get_settings().resolved_api_key,
    reason="GEMINI_API_KEY not set in environment or .env",
)
async def test_live_gemini_smoke_clean_invoice(tmp_path: Path) -> None:
    settings = get_settings()
    db_path = tmp_path / "live_audit.db"
    ckpt_path = tmp_path / "live_ckpt.db"
    init_database(db_path, seed_if_empty=True)

    store = PolicyVectorStore(
        policy_pdf_path=POLICY_PDF,
        index_dir=tmp_path / "live_faiss",
        api_key=settings.resolved_api_key,
        embedding_model=settings.gemini_embedding_model,
        embedding_dim=settings.gemini_embedding_dim,
        use_live_embeddings=True,
    )
    store.ensure_loaded()

    async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as saver:
        graph = build_audit_graph(
            settings=settings,
            db_path=db_path,
            policy_store=store,
            checkpointer=saver,
            demo_mode=False,
        )
        result = await graph.ainvoke(
            {
                "thread_id": "live-smoke-1",
                "filename": "inv_01_clean.pdf",
                "file_path": str(SAMPLE_DIR / "inv_01_clean.pdf"),
            },
            config={"configurable": {"thread_id": "live-smoke-1"}},
        )
        assert result["extracted_invoice"]["invoice_id"] == "INV-2026-1001"
        assert result["final_decision"] == "AUTO_APPROVED"
