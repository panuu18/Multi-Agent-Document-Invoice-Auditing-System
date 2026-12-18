"""Infrastructure runtime assembly wiring concrete adapters from Settings."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from invoice_auditor.application.graph.workflow import build_audit_graph
from invoice_auditor.config import Settings
from invoice_auditor.domain.ports import (
    AuditRepositoryPort,
    DistributedLockPort,
    DocumentStoragePort,
    EventBusPort,
    PolicyVectorStorePort,
)
from invoice_auditor.infrastructure.db.postgres_repo import PostgresAuditRepository
from invoice_auditor.infrastructure.db.sqlite_repo import SqliteAuditRepository
from invoice_auditor.infrastructure.llm.gemini_adapter import GeminiExtractorAdapter
from invoice_auditor.infrastructure.queue.redis_bus import (
    InMemoryDistributedLock,
    InMemoryEventBus,
    RedisDistributedLock,
    RedisEventBus,
)
from invoice_auditor.infrastructure.storage.object_store import (
    LocalDocumentStorage,
    S3DocumentStorage,
)
from invoice_auditor.infrastructure.telemetry.otel import configure_telemetry
from invoice_auditor.infrastructure.vector.policy_stores import (
    LocalPolicyVectorStore,
    PgVectorPolicyStore,
)


def build_repository(settings: Settings) -> AuditRepositoryPort:
    if settings.storage_backend == "postgres":
        return PostgresAuditRepository(
            database_url=settings.database_url,
            default_tenant_id=settings.default_tenant_id,
        )
    repo = SqliteAuditRepository(
        db_path=settings.resolve_path(settings.audit_db_path),
        default_tenant_id=settings.default_tenant_id,
    )
    repo.init_schema(seed_if_empty=True)
    return repo


def build_storage(settings: Settings) -> DocumentStoragePort:
    if settings.object_storage_backend == "s3":
        return S3DocumentStorage(
            bucket=settings.s3_bucket,
            endpoint_url=settings.s3_endpoint_url,
            region_name=settings.s3_region,
            access_key=settings.s3_access_key,
            secret_key=settings.s3_secret_key,
        )
    return LocalDocumentStorage(settings.resolve_path(settings.upload_dir))


def build_policy_store(settings: Settings, use_live_embeddings: bool) -> PolicyVectorStorePort:
    policy_pdf = settings.resolve_path(settings.policy_pdf_path)
    if settings.storage_backend == "postgres":
        return PgVectorPolicyStore(
            database_url=settings.database_url,
            default_tenant_id=settings.default_tenant_id,
            policy_pdf_path=policy_pdf,
            api_key=settings.resolved_api_key,
            embedding_model=settings.gemini_embedding_model,
            embedding_dim=settings.gemini_embedding_dim,
            use_live_embeddings=use_live_embeddings,
        )
    return LocalPolicyVectorStore(
        policy_pdf_path=policy_pdf,
        index_dir=settings.resolve_path(settings.faiss_index_dir),
        api_key=settings.resolved_api_key,
        embedding_model=settings.gemini_embedding_model,
        embedding_dim=settings.gemini_embedding_dim,
        use_live_embeddings=use_live_embeddings,
    )


@asynccontextmanager
async def open_checkpointer(settings: Settings) -> AsyncIterator[Any]:
    if settings.storage_backend == "postgres":
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

        async with AsyncPostgresSaver.from_conn_string(settings.database_url) as saver:
            await saver.setup()
            yield saver
    else:
        from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

        ckpt_path = settings.resolve_path(settings.checkpoint_db_path)
        async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as saver:
            yield saver


@asynccontextmanager
async def runtime_context(
    settings: Settings,
    extract_llm: Any | None = None,
    compliance_llm: Any | None = None,
    auditor_llm: Any | None = None,
    demo_mode: bool | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Create and cleanly shut down all infrastructure adapters, graph, and Redis connections."""
    settings.ensure_directories()
    settings.configure_langsmith_env()
    configure_telemetry(settings.otel_service_name, settings.otel_enabled)

    use_demo = settings.demo_mode if demo_mode is None else demo_mode
    use_live = (not use_demo) and bool(settings.resolved_api_key)

    repo = await asyncio.to_thread(build_repository, settings)
    storage = build_storage(settings)
    policy_store = build_policy_store(settings, use_live_embeddings=use_live)
    await asyncio.to_thread(policy_store.ensure_loaded)

    extractor = GeminiExtractorAdapter(
        model_name=settings.gemini_model,
        api_key=settings.resolved_api_key,
        demo_mode=use_demo,
        llm_override=extract_llm,
    )

    redis_client = None
    arq_pool = None
    if settings.queue_backend == "arq":
        import redis.asyncio as aioredis
        from arq import create_pool
        from arq.connections import RedisSettings

        redis_client = aioredis.from_url(settings.redis_url, decode_responses=True)
        arq_pool = await create_pool(RedisSettings.from_dsn(settings.redis_url))
        lock_mgr: DistributedLockPort = RedisDistributedLock(redis_client)
        event_bus: EventBusPort = RedisEventBus(redis_client)
    else:
        lock_mgr = InMemoryDistributedLock()
        event_bus = InMemoryEventBus()

    try:
        async with open_checkpointer(settings) as checkpointer:
            graph = build_audit_graph(
                settings=settings,
                repo=repo,
                policy_store=policy_store,
                extractor=extractor,
                checkpointer=checkpointer,
                storage=storage,
                compliance_llm=compliance_llm,
                auditor_llm=auditor_llm,
                demo_mode=use_demo,
            )
            yield {
                "settings": settings,
                "repo": repo,
                "storage": storage,
                "policy_store": policy_store,
                "extractor": extractor,
                "checkpointer": checkpointer,
                "graph": graph,
                "lock_mgr": lock_mgr,
                "event_bus": event_bus,
                "arq_pool": arq_pool,
                "redis_client": redis_client,
            }
    finally:
        if arq_pool is not None:
            await arq_pool.close()
        if redis_client is not None:
            await redis_client.aclose()
