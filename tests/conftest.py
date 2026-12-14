"""Shared pytest fixtures for isolated SQLite DBs, mock LLMs, and FastAPI app testing."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage

from invoice_auditor.config import Settings
from invoice_auditor.services.database import init_database
from invoice_auditor.services.policy_rag import PolicyVectorStore

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_DIR = PROJECT_ROOT / "data" / "sample_invoices"
POLICY_PDF = PROJECT_ROOT / "data" / "policy" / "company_procurement_policy.pdf"


@pytest.fixture
def isolated_settings(tmp_path: Path) -> Settings:
    settings = Settings(
        project_root=PROJECT_ROOT,
        gemini_api_key="",
        demo_mode=True,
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
def seeded_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "audit_system.db"
    init_database(db_path, seed_if_empty=True)
    return db_path


@pytest.fixture
def policy_store(tmp_path: Path) -> PolicyVectorStore:
    store = PolicyVectorStore(
        policy_pdf_path=POLICY_PDF,
        index_dir=tmp_path / "faiss_idx",
        use_live_embeddings=False,
    )
    store.ensure_loaded()
    return store


class MockStructuredRunner:
    """Mimics `llm.with_structured_output(schema, include_raw=True)` with deterministic responses."""

    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self._responses = list(responses)
        self.calls: list[Any] = []

    async def ainvoke(self, messages: Any) -> dict[str, Any]:
        self.calls.append(messages)
        if not self._responses:
            raise RuntimeError("No mock responses left")
        return self._responses.pop(0)


class MockChatLLM:
    """Mock ChatGoogleGenerativeAI returning predetermined structured outputs."""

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
