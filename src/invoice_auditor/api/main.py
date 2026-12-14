"""FastAPI application factory & lifespan managing AsyncSqliteSaver and PolicyVectorStore."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from invoice_auditor.api.routes import router
from invoice_auditor.config import Settings, get_settings
from invoice_auditor.graph.workflow import build_audit_graph
from invoice_auditor.services.database import init_database
from invoice_auditor.services.policy_rag import PolicyVectorStore


def create_app(
    settings_override: Settings | None = None,
    extract_llm: Any | None = None,
    compliance_llm: Any | None = None,
    auditor_llm: Any | None = None,
    demo_mode: bool | None = None,
) -> FastAPI:
    """Create a configured FastAPI application with managed LangGraph checkpointer lifespan."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings = settings_override or get_settings()
        settings.ensure_directories()
        settings.configure_langsmith_env()

        db_path = settings.resolve_path(settings.audit_db_path)
        checkpoint_path = settings.resolve_path(settings.checkpoint_db_path)
        policy_pdf_path = settings.resolve_path(settings.policy_pdf_path)
        index_dir = settings.resolve_path(settings.faiss_index_dir)

        await asyncio.to_thread(init_database, db_path, True)

        use_live_embed = (
            settings.is_live_llm_enabled if demo_mode is None else (not demo_mode and bool(settings.resolved_api_key))
        )
        policy_store = PolicyVectorStore(
            policy_pdf_path=policy_pdf_path,
            index_dir=index_dir,
            api_key=settings.resolved_api_key,
            embedding_model=settings.gemini_embedding_model,
            embedding_dim=settings.gemini_embedding_dim,
            use_live_embeddings=use_live_embed,
        )
        await asyncio.to_thread(policy_store.ensure_loaded)

        async with AsyncSqliteSaver.from_conn_string(str(checkpoint_path)) as saver:
            graph = build_audit_graph(
                settings=settings,
                db_path=db_path,
                policy_store=policy_store,
                checkpointer=saver,
                extract_llm=extract_llm,
                compliance_llm=compliance_llm,
                auditor_llm=auditor_llm,
                demo_mode=demo_mode,
            )
            app.state.settings = settings
            app.state.db_path = db_path
            app.state.policy_store = policy_store
            app.state.checkpointer = saver
            app.state.graph = graph
            yield

    app = FastAPI(
        title="Multi-Agent Document & Invoice Auditing System",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(router)
    return app


app = create_app()
