"""Application configuration loaded from environment variables and .env."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_project_root() -> Path:
    return Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Runtime settings for both local dev and production multi-tenant profiles."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    project_root: Path = Field(default_factory=_default_project_root)

    # AI / Gemini Configuration
    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")
    google_api_key: str = Field(default="", alias="GOOGLE_API_KEY")
    demo_mode: bool = Field(default=False, alias="DEMO_MODE")
    gemini_model: str = Field(default="gemini-3.5-flash-lite", alias="GEMINI_MODEL")
    gemini_embedding_model: str = Field(
        default="gemini-embedding-001", alias="GEMINI_EMBEDDING_MODEL"
    )
    gemini_embedding_dim: int = Field(default=768, alias="GEMINI_EMBEDDING_DIM")

    # Infrastructure Backend Profiles
    storage_backend: Literal["sqlite", "postgres"] = Field(
        default="sqlite", alias="STORAGE_BACKEND"
    )
    database_url: str = Field(
        default="postgresql://auditor:auditor@localhost:5432/invoice_auditor",
        alias="DATABASE_URL",
    )
    object_storage_backend: Literal["local", "s3"] = Field(
        default="local", alias="OBJECT_STORAGE_BACKEND"
    )
    s3_bucket: str = Field(default="invoice-auditor-docs", alias="S3_BUCKET")
    s3_endpoint_url: str = Field(default="", alias="S3_ENDPOINT_URL")
    s3_region: str = Field(default="us-east-1", alias="S3_REGION")
    s3_access_key: str = Field(default="", alias="S3_ACCESS_KEY")
    s3_secret_key: str = Field(default="", alias="S3_SECRET_KEY")

    queue_backend: Literal["inline", "arq"] = Field(
        default="inline", alias="QUEUE_BACKEND"
    )
    redis_url: str = Field(default="redis://127.0.0.1:6379/0", alias="REDIS_URL")

    # Authentication & Governance
    auth_mode: Literal["dev_local", "oidc_jwks"] = Field(
        default="dev_local", alias="AUTH_MODE"
    )
    auth_required: bool = Field(default=True, alias="AUTH_REQUIRED")
    jwt_secret: str = Field(
        default="dev-only-change-in-production-32-bytes-minimum",
        alias="JWT_SECRET",
    )
    jwt_algorithm: str = Field(default="HS256", alias="JWT_ALGORITHM")
    jwt_ttl_seconds: int = Field(default=3600, alias="JWT_TTL_SECONDS")
    oidc_jwks_url: str = Field(default="", alias="OIDC_JWKS_URL")
    oidc_issuer: str = Field(default="", alias="OIDC_ISSUER")
    oidc_audience: str = Field(default="invoice-auditor-api", alias="OIDC_AUDIENCE")
    enforce_sod: bool = Field(default=True, alias="ENFORCE_SOD")
    default_tenant_id: str = Field(
        default="00000000-0000-0000-0000-000000000001", alias="DEFAULT_TENANT_ID"
    )

    # Observability
    otel_enabled: bool = Field(default=False, alias="OTEL_ENABLED")
    otel_service_name: str = Field(default="invoice-auditor", alias="OTEL_SERVICE_NAME")
    langsmith_tracing: bool = Field(default=False, alias="LANGSMITH_TRACING")
    langsmith_api_key: str = Field(default="", alias="LANGSMITH_API_KEY")
    langsmith_project: str = Field(default="invoice-auditor", alias="LANGSMITH_PROJECT")

    # Local persistence paths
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
    cors_origins: str = Field(
        default="http://127.0.0.1:3000,http://localhost:3000,http://127.0.0.1:8501,http://localhost:8501",
        alias="CORS_ORIGINS",
    )

    # Domain tolerances & ingestion safety limits
    math_tolerance: float = 0.02
    po_tolerance_pct: float = 0.02
    po_tolerance_abs: float = 50.00
    max_pdf_pages: int = 10
    max_upload_mb: int = 20
    pdf_render_dpi: int = 180
    max_image_pixels: int = 40_000_000

    @property
    def resolved_api_key(self) -> str:
        return (self.gemini_api_key or self.google_api_key or "").strip()

    @property
    def is_live_llm_enabled(self) -> bool:
        return bool(self.resolved_api_key) and not self.demo_mode

    @property
    def parsed_cors_origins(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.cors_origins.split(",") if o.strip()]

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
