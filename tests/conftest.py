"""Shared pytest fixtures for isolated SQLite repos, mock LLMs, and authenticated API tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage

from invoice_auditor.config import Settings
from invoice_auditor.domain.models import Role
from invoice_auditor.infrastructure.auth.oidc_jwt import create_dev_token
from invoice_auditor.infrastructure.db.sqlite_repo import SqliteAuditRepository
from invoice_auditor.infrastructure.vector.policy_stores import LocalPolicyVectorStore

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_DIR = PROJECT_ROOT / "data" / "sample_invoices"
POLICY_PDF = PROJECT_ROOT / "data" / "policy" / "company_procurement_policy.pdf"


@pytest.fixture
def isolated_settings(tmp_path: Path) -> Settings:
    settings = Settings(
        project_root=PROJECT_ROOT,
        gemini_api_key="",
        demo_mode=True,
        storage_backend="sqlite",
        object_storage_backend="local",
        queue_backend="inline",
        auth_mode="dev_local",
        auth_required=True,
        enforce_sod=True,
        data_dir=tmp_path / "data",
        policy_pdf_path=POLICY_PDF,
        audit_db_path=tmp_path / "db" / "audit_system.db",
        checkpoint_db_path=tmp_path / "db" / "checkpoints.db",
        faiss_index_dir=tmp_path / "db" / "faiss_policy_index",
        upload_dir=tmp_path / "uploads",
    )
    settings.ensure_directories()
    return settings


@pytest.fixture
def seeded_repo(tmp_path: Path, isolated_settings: Settings) -> SqliteAuditRepository:
    repo = SqliteAuditRepository(
        db_path=tmp_path / "audit_system.db",
        default_tenant_id=isolated_settings.default_tenant_id,
    )
    repo.init_schema(seed_if_empty=True)
    return repo


@pytest.fixture
def policy_store(tmp_path: Path) -> LocalPolicyVectorStore:
    store = LocalPolicyVectorStore(
        policy_pdf_path=POLICY_PDF,
        index_dir=tmp_path / "faiss_idx",
        use_live_embeddings=False,
    )
    store.ensure_loaded()
    return store


def auth_headers_for(
    settings: Settings,
    role: Role,
    email: str,
    tenant_id: str | None = None,
    user_id: str | None = None,
) -> dict[str, str]:
    tok = create_dev_token(
        settings=settings,
        email=email,
        role=role,
        tenant_id=tenant_id or settings.default_tenant_id,
        user_id=user_id,
    )
    return {"Authorization": f"Bearer {tok}"}


class MockStructuredRunner:
    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self._responses = list(responses)
        self.calls: list[Any] = []

    async def ainvoke(self, messages: Any) -> dict[str, Any]:
        self.calls.append(messages)
        if not self._responses:
            raise RuntimeError("No mock responses left")
        return self._responses.pop(0)


class MockChatLLM:
    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self._runner = MockStructuredRunner(responses)

    def with_structured_output(self, schema: Any, include_raw: bool = True) -> MockStructuredRunner:
        return self._runner

    @property
    def call_count(self) -> int:
        return len(self._runner.calls)


def make_mock_raw_msg(input_tokens: int = 120, output_tokens: int = 45) -> AIMessage:
    msg = AIMessage(content="ok")
    msg.usage_metadata = {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
    }
    return msg
