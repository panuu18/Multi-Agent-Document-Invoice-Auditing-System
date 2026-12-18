"""Initial multi-tenant PostgreSQL 16 + pgvector + RLS + Outbox production schema.

Revision ID: 0001_initial_production_schema
Revises:
Create Date: 2026-12-18
"""

from __future__ import annotations

from alembic import op

revision = "0001_initial_production_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector;")
    op.execute("CREATE SCHEMA IF NOT EXISTS langgraph_checkpoints;")

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS tenants (
            id UUID PRIMARY KEY,
            slug TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            settings_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );

        CREATE TABLE IF NOT EXISTS users (
            id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants(id),
            oidc_subject TEXT NOT NULL UNIQUE,
            email TEXT NOT NULL,
            role TEXT NOT NULL,
            approval_limit_minor BIGINT NOT NULL DEFAULT 0,
            is_active BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );

        CREATE TABLE IF NOT EXISTS approved_vendors (
            id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants(id),
            vendor_name TEXT NOT NULL,
            normalized_name TEXT NOT NULL,
            aliases_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            category TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'APPROVED',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, vendor_name)
        );

        CREATE TABLE IF NOT EXISTS purchase_orders (
            id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants(id),
            po_number TEXT NOT NULL,
            vendor_id UUID NOT NULL REFERENCES approved_vendors(id),
            approved_amount_minor BIGINT NOT NULL,
            currency TEXT NOT NULL DEFAULT 'USD',
            status TEXT NOT NULL DEFAULT 'OPEN',
            vp_approved BOOLEAN NOT NULL DEFAULT FALSE,
            category TEXT NOT NULL DEFAULT 'General',
            version INT NOT NULL DEFAULT 1,
            UNIQUE (tenant_id, po_number)
        );

        CREATE TABLE IF NOT EXISTS goods_receipts (
            id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants(id),
            grn_number TEXT NOT NULL,
            po_id UUID NOT NULL REFERENCES purchase_orders(id),
            received_amount_minor BIGINT NOT NULL,
            status TEXT NOT NULL DEFAULT 'RECEIVED',
            received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, grn_number)
        );

        CREATE TABLE IF NOT EXISTS policy_documents (
            id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants(id),
            version INT NOT NULL DEFAULT 1,
            filename TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            object_key TEXT NOT NULL,
            is_active BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );

        CREATE TABLE IF NOT EXISTS policy_chunks (
            id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants(id),
            policy_doc_id UUID NOT NULL REFERENCES policy_documents(id) ON DELETE CASCADE,
            rule_id TEXT NOT NULL,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            page_number INT NOT NULL,
            embedding vector(768) NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_policy_chunks_hnsw
            ON policy_chunks USING hnsw (embedding vector_cosine_ops);

        CREATE TABLE IF NOT EXISTS audit_runs (
            thread_id TEXT PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants(id),
            created_by TEXT NOT NULL,
            filename TEXT NOT NULL,
            file_sha256 TEXT NOT NULL,
            object_key TEXT NOT NULL,
            extracted_vendor_name TEXT,
            invoice_id TEXT,
            total_amount_minor BIGINT NOT NULL DEFAULT 0,
            currency TEXT NOT NULL DEFAULT 'USD',
            risk_level TEXT NOT NULL,
            final_decision TEXT NOT NULL,
            summary TEXT NOT NULL,
            hard_stop_triggers_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            report_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            token_usage_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            latency_ms INT NOT NULL DEFAULT 0,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );

        CREATE INDEX IF NOT EXISTS idx_audit_runs_tenant_status
            ON audit_runs (tenant_id, final_decision, updated_at DESC);

        CREATE TABLE IF NOT EXISTS processed_invoices (
            id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants(id),
            thread_id TEXT UNIQUE REFERENCES audit_runs(thread_id),
            invoice_id TEXT NOT NULL,
            vendor_name TEXT NOT NULL,
            normalized_vendor TEXT NOT NULL,
            po_id UUID REFERENCES purchase_orders(id),
            total_amount_minor BIGINT NOT NULL,
            currency TEXT NOT NULL DEFAULT 'USD',
            status TEXT NOT NULL,
            file_sha256 TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, file_sha256),
            UNIQUE (tenant_id, normalized_vendor, invoice_id)
        );

        CREATE TABLE IF NOT EXISTS human_decisions (
            id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants(id),
            thread_id TEXT NOT NULL REFERENCES audit_runs(thread_id),
            reviewer_id TEXT NOT NULL,
            reviewer_role TEXT NOT NULL,
            decision TEXT NOT NULL,
            notes TEXT NOT NULL,
            decided_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );

        CREATE TABLE IF NOT EXISTS audit_events (
            id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants(id),
            thread_id TEXT NOT NULL REFERENCES audit_runs(thread_id),
            node_name TEXT NOT NULL,
            event_type TEXT NOT NULL,
            actor_id TEXT NOT NULL,
            payload_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );

        CREATE TABLE IF NOT EXISTS outbox_events (
            id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants(id),
            aggregate_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            payload_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            status TEXT NOT NULL DEFAULT 'PENDING',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        """
    )

    # Row-Level Security (RLS) across tenant-scoped tables
    for tbl in (
        "approved_vendors",
        "purchase_orders",
        "goods_receipts",
        "policy_documents",
        "policy_chunks",
        "audit_runs",
        "processed_invoices",
        "human_decisions",
        "audit_events",
        "outbox_events",
    ):
        op.execute(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY;")
        op.execute(
            f"""
            CREATE POLICY tenant_isolation_{tbl} ON {tbl}
            USING (
                current_setting('app.current_tenant_id', true) IS NULL
                OR tenant_id::text = current_setting('app.current_tenant_id', true)
            );
            """
        )


def downgrade() -> None:
    for tbl in (
        "outbox_events",
        "audit_events",
        "human_decisions",
        "processed_invoices",
        "audit_runs",
        "policy_chunks",
        "policy_documents",
        "goods_receipts",
        "purchase_orders",
        "approved_vendors",
        "users",
        "tenants",
    ):
        op.execute(f"DROP TABLE IF EXISTS {tbl} CASCADE;")
