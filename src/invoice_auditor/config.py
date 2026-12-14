"""Application configuration loaded from environment variables and .env."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_project_root() -> Path:
    return Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Runtime settings for the Invoice Auditing System."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    project_root: Path = Field(default_factory=_default_project_root)

    # API & Mode configuration
    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")
    google_api_key: str = Field(default="", alias="GOOGLE_API_KEY")
    demo_mode: bool = Field(default=False, alias="DEMO_MODE")

    # Models
    gemini_model: str = Field(default="gemini-3.5-flash-lite", alias="GEMINI_MODEL")
    gemini_embedding_model: str = Field(
        default="gemini-embedding-001", alias="GEMINI_EMBEDDING_MODEL"
    )
    gemini_embedding_dim: int = Field(default=768, alias="GEMINI_EMBEDDING_DIM")

    # Optional LangSmith tracing
    langsmith_tracing: bool = Field(default=False, alias="LANGSMITH_TRACING")
    langsmith_api_key: str = Field(default="", alias="LANGSMITH_API_KEY")
    langsmith_project: str = Field(default="invoice-auditor", alias="LANGSMITH_PROJECT")

    # Paths (relative to project_root if not absolute)
    data_dir: Path = Field(default=Path("data"), alias="DATA_DIR")
    policy_pdf_path: Path = Field(
        default=Path("data/policy/company_procurement_policy.pdf"),
        alias="POLICY_PDF_PATH",
    )
    audit_db_path: Path = Field(
        default=Path("data/db/audit_system.db"), alias="AUDIT_DB_PATH"
    )
    checkpoint_db_path: Path = Field(
        default=Path("data/db/checkpoints.db"), alias="CHECKPOINT_DB_PATH"
    )
    faiss_index_dir: Path = Field(
        default=Path("data/db/faiss_policy_index"), alias="FAISS_INDEX_DIR"
    )
    upload_dir: Path = Field(default=Path("data/uploads"), alias="UPLOAD_DIR")

    # API & UI
    api_host: str = Field(default="127.0.0.1", alias="API_HOST")
    api_port: int = Field(default=8000, alias="API_PORT")
    api_base_url: str = Field(default="http://127.0.0.1:8000", alias="API_BASE_URL")

    # Domain tolerances & ingestion safety limits
    math_tolerance: float = 0.02
    po_tolerance_pct: float = 0.02
    po_tolerance_abs: float = 50.00
    max_pdf_pages: int = 10
    max_upload_mb: int = 20
    pdf_render_dpi: int = 180

    @property
    def resolved_api_key(self) -> str:
        return (self.gemini_api_key or self.google_api_key or "").strip()

    @property
    def is_live_llm_enabled(self) -> bool:
        return bool(self.resolved_api_key) and not self.demo_mode

    def resolve_path(self, path: Path) -> Path:
        if path.is_absolute():
            return path
        return (self.project_root / path).resolve()

    def ensure_directories(self) -> None:
        for p in (
            self.resolve_path(self.data_dir),
            self.resolve_path(self.audit_db_path).parent,
            self.resolve_path(self.checkpoint_db_path).parent,
            self.resolve_path(self.faiss_index_dir),
            self.resolve_path(self.upload_dir),
            self.resolve_path(self.policy_pdf_path).parent,
        ):
            p.mkdir(parents=True, exist_ok=True)

    def configure_langsmith_env(self) -> None:
        """Propagate LangSmith env vars only when explicitly enabled with a key."""
        if self.langsmith_tracing and self.langsmith_api_key.strip():
            os.environ["LANGSMITH_TRACING"] = "true"
            os.environ["LANGCHAIN_TRACING_V2"] = "true"
            os.environ["LANGSMITH_API_KEY"] = self.langsmith_api_key.strip()
            os.environ["LANGSMITH_PROJECT"] = self.langsmith_project
        else:
            os.environ.pop("LANGSMITH_TRACING", None)
            os.environ.pop("LANGCHAIN_TRACING_V2", None)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_directories()
    settings.configure_langsmith_env()
    return settings
