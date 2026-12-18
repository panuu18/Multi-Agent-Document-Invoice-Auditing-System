"""ARQ Redis background worker executing queued LangGraph invoice audits."""

from __future__ import annotations

from contextlib import AsyncExitStack
from typing import Any

from arq.connections import RedisSettings

from invoice_auditor.application.services.audit_service import AuditService
from invoice_auditor.config import get_settings
from invoice_auditor.infrastructure.runtime import runtime_context


async def startup(ctx: dict[str, Any]) -> None:
    settings = get_settings()
    stack = AsyncExitStack()
    rt = await stack.enter_async_context(runtime_context(settings=settings))
    ctx["exit_stack"] = stack
    ctx["audit_service"] = AuditService(
        settings=rt["settings"],
        repo=rt["repo"],
        storage=rt["storage"],
        graph=rt["graph"],
        lock_mgr=rt["lock_mgr"],
        event_bus=rt["event_bus"],
        arq_pool=rt["arq_pool"],
    )


async def shutdown(ctx: dict[str, Any]) -> None:
    stack: AsyncExitStack | None = ctx.get("exit_stack")
    if stack is not None:
        await stack.aclose()


async def process_audit_job(ctx: dict[str, Any], initial_state: dict[str, Any]) -> str:
    svc: AuditService = ctx["audit_service"]
    await svc.stream_audit_execution(initial_state)
    return str(initial_state["thread_id"])


class WorkerSettings:
    functions = [process_audit_job]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_jobs = 10
    job_timeout = 180
