# Multi-Agent Document & Invoice Auditing System (v0.2.0)

**[Open the InvoiceGuard live demo](https://invoice-auditor-web.vercel.app/)**

InvoiceGuard helps accounts payable teams check invoice totals, match purchases to orders and receipts, and flag policy violations for human review.

## Try a sample audit

On the **Audit desk**, select **Incorrect total** under **Sample invoices** to run an audit. Open the calculation details to see where the numbers differ. Use the built-in samples in the public demo and keep confidential invoices private.

![Audit desk with invoice upload, sample scenarios and counts for seven audits](docs/screenshots/audit-desk.png)

## Review flagged invoices

Select **Needs review** on the dashboard to open a filtered **Audit history**. Choose **Review & Decide** to inspect the invoice and its checks. Only an authorized reviewer who did not submit the invoice can approve it.

![Audit history showing two automatically approved invoices and five awaiting review](docs/screenshots/audit-history.png)

Both screenshots use the [seven synthetic invoices](data/sample_invoices/ground_truth.json). The live demo may show different results.

---

## Architecture Highlights

See the [system architecture](architecture.md) and [design decisions](decision.md) for implementation details.

- **Hexagonal Layers (`domain/` → `application/` → `infrastructure/` → `interfaces/`):** Pure Python domain rules (`Decimal` arithmetic, deterministic thresholds, hard-stop risk engine, RBAC/ABAC & Separation of Duties) are completely decoupled from FastAPI, LangGraph, SQL, and Gemini SDKs.
- **Stateful LangGraph HITL Pipeline:** `extract_node` → `math_check_node` → `compliance_node` → `auditor_node` → conditional `human_review_node` (`interrupt()` with zero pre-interrupt side effects) → `finalize_report_node`.
- **Enterprise AuthN, AuthZ & Separation of Duties:** Bearer JWT (`dev_local` HS256 issuer or `oidc_jwks`), RBAC (`AP_CLERK`, `FINANCE_REVIEWER`, `VP_FINANCE`, `AUDITOR_READONLY`, `ADMIN`), `$10,000` / executive ABAC approval limits, server-enforced `reviewer_id != created_by` (SoD), and `tenant_id` isolation (+ PostgreSQL Row-Level Security).
- **Concurrency & Upload Security:** Magic-byte signature validation (`%PDF-`, PNG/JPEG/WEBP), decompression pixel caps, minor-unit integer (`BIGINT`) money storage, DB `UNIQUE` duplicate prevention, atomic PO budget locking (`BEGIN IMMEDIATE` in SQLite / `SELECT ... FOR UPDATE` in PostgreSQL), and Transactional Outbox events (`outbox_events`).
- **Dual Deployment Profiles:**
  - **Local / Zero-Config Profile:** SQLite (WAL) + `AsyncSqliteSaver` + Local File Storage + FAISS/NumPy FlatIP + Inline Execution + Next.js or Streamlit UI.
  - **Production Cloud Profile:** PostgreSQL 16 + `pgvector` HNSW + `AsyncPostgresSaver` + Alembic migrations + S3/MinIO + Redis/ARQ async worker + SSE Pub/Sub + Next.js SPA.

---

## Folder Structure

```text
├── architecture.md                       # Complete target architecture specification
├── decision.md                           # Architectural Decision Records (ADR-001 .. ADR-010)
├── alembic/                              # PostgreSQL 16 + pgvector + RLS + Outbox migrations
├── apps/web/                             # Production Next.js 15 TypeScript SPA
├── .github/workflows/ci.yml              # CI/CD: Ruff, Mypy, Alembic, Pytest, Next.js build
├── Dockerfile & docker-compose.yml       # Postgres (pgvector), Redis, MinIO, Migrate, API, Worker, Web
├── scripts/generate_synthetic_data.py    # Policy PDF, 7 synthetic invoices, ground_truth.json, SQLite seed
├── src/invoice_auditor/
│   ├── domain/                           # Pure Python: models, math_verifier, policy_rules, risk_engine, ports
│   ├── application/                      # LangGraph state/workflow/nodes + AuditService
│   ├── infrastructure/                   # Postgres/SQLite repos, S3/local storage, pgvector/FAISS, Gemini, JWT, Redis, OTel
│   ├── interfaces/                       # FastAPI /api/v1 REST+SSE, ARQ worker
│   └── ui/app.py                         # Developer Streamlit console
└── tests/                                # Unit, Graph HITL, API AuthZ/SoD, Live Gemini smoke, & Eval benchmark
```

---

## Quickstart & Run Commands

### 1. Local Backend + Next.js Production SPA
```powershell
# Terminal 1 — FastAPI backend (http://127.0.0.1:8000)
.\.venv\Scripts\python.exe -m uvicorn invoice_auditor.interfaces.api.main:app --host 127.0.0.1 --port 8000

# Terminal 2 — Next.js SPA (http://127.0.0.1:3000)
cd apps\web
npm run build
npm run start
```
*(Optional alternative developer UI: `.\.venv\Scripts\python.exe -m streamlit run src\invoice_auditor\ui\app.py --server.address 127.0.0.1 --server.port 8501`)*

### 2. Full Production Stack (Docker Compose: Postgres `pgvector`, Redis, MinIO, API, Worker, Next.js)
```bash
docker compose up --build
```

### 3. Split Cloud Deployment (Option A: Render + Vercel)
1. **Backend API (`render.yaml` / `Dockerfile`) on Render:** Connect the GitHub repo as a **Render Blueprint** (reads [render.yaml](render.yaml)), set `GEMINI_API_KEY`, and note the live `https://<service>.onrender.com` URL (health check: `/health/ready`).
2. **Frontend (`apps/web`) on Vercel:** Import `apps/web`, set `NEXT_PUBLIC_API_BASE_URL=https://<service>.onrender.com` before building, deploy, then add the live `https://<app>.vercel.app` URL to `CORS_ORIGINS` on Render.

---

## Test Summary & Evaluation Metrics

### Automated Verification (`ruff check` + `pytest -v -r a` + `next build`)

| Suite / Check | Scope | Result |
| :--- | :--- | :--- |
| `tests/unit/test_schemas_and_pdf.py` | Pydantic `Decimal` / minor units, multi-page truncation, magic-byte spoofing, encrypted PDF, PNG preview | **6 passed** |
| `tests/unit/test_math_check.py` | Pure `Decimal` precision, line/header errors, `$0.02` rounding tolerance, credit memos | **5 passed** |
| `tests/unit/test_rag_and_sqlite.py` | Policy RAG chunking/rebuild, vendor-scoped duplicates, 3-way PO/GRN, atomic PO race lock + outbox, RBAC/ABAC/SoD | **5 passed** |
| `tests/integration/test_graph_hitl.py` | All 7 synthetic invoices end-to-end, `AsyncSqliteSaver` HITL pause/resume, schema-repair retry, corrupt PDF path | **9 passed** |
| `tests/integration/test_api_routes.py` | `/api/v1` AuthN (`401`), RBAC & SoD (`403`), SSE streaming, PNG preview, `409` double-resume, `400` spoofed PDF | **1 passed** |
| `tests/eval/test_live_smoke.py` | Live Gemini Vision (`gemini-3.5-flash-lite`) + `gemini-embedding-001` end-to-end smoke test | **1 passed** |
| **Total Python Suite** | **27 collected tests** (`pytest -v -r a`) | **27 passed, 0 skipped** |
| **Lint & Frontend Build** | `ruff check src tests scripts` + `tsc --noEmit` + `next build` | **Passed (0 errors)** |

### Synthetic Evaluation Benchmark (`python tests/eval/run_eval.py`)

| Metric | Live Gemini (`gemini-3.5-flash-lite`) | Offline Deterministic Demo |
| :--- | :--- | :--- |
| Documents Evaluated | `7` (2 clean incl. 2-page manifest; 5 adversarial) | `7` |
| Extraction Field Accuracy | `100.0%` | `100.0%` |
| Clean-Invoice False Positive Rate | `0.0%` | `0.0%` |
| High-Risk Recall | `100.0%` | `100.0%` |
| Average End-to-End Latency | `11,401.39 ms` | `172.09 ms` |
| P95 Latency | `20,689.39 ms` | `252.67 ms` |

### Unseen Holdout Benchmark (`python tests/eval/run_holdout_eval.py`)

Evaluated across 8 unseen holdout documents in an independent layout (scanned image-only PDF, semantic disguised alcohol, rounding/shipping/discount tolerance, line-item math error, EUR + closed PO, direct `.png` upload, hidden prompt injection, and non-invoice rejection):

| Metric | Live Gemini (`gemini-3.5-flash-lite` + `gemini-embedding-001`) |
| :--- | :--- |
| Unseen Holdout Documents | `8` |
| Field Extraction Accuracy | `100.0%` |
| Overall Risk Accuracy | `100.0%` (`8/8`) |
| High-Risk Precision / Recall | `100.0%` / `100.0%` |
| Clean-Invoice False Positive Rate | `0.0%` (`0/3`) |
| Average / P95 Latency | `13,391.93 ms` / `16,391.93 ms` |
