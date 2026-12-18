# Architectural Decision Records (ADRs) — Multi-Agent Document & Invoice Auditing System

This log captures all foundational architectural decisions made for the production evolution of the Multi-Agent Document & Invoice Auditing System. Each decision is grounded in product correctness, security, reliability, and operational simplicity rather than technology hype.

---

## ADR-001: Deterministic Python & SQL for Math, PO Matching, and Duplicate Checks (vs. ReAct LLM Loops)
- **Status:** Accepted
- **Context:** In an enterprise AP auditing system, skipping a duplicate invoice check, hallucinating a PO match, or making an IEEE-754 / LLM rounding mistake causes direct financial loss.
- **Options Considered:**
  1. Single ReAct/tool-calling agent (`create_agent`) that decides when to call math, PO, and duplicate tools.
  2. Hybrid `StateGraph`: Vision LLM extracts structured fields; deterministic Python/SQL unconditionally executes math, duplicate checks, 3-way PO/GRN matching, and hard-stop rules; LLM only assists with unstructured semantic policy review (`POL-009`) and executive rationale.
- **Decision:** **Option 2 (Hybrid `StateGraph` with mandatory deterministic gates).**
- **Consequences:**
  - *Positive:* `100%` deterministic auditability on math and PO rules; immune to prompt injection trying to skip tools or downgrade `floor_risk`.
  - *Negative:* Threshold changes (`>$1,000` software, `>$500` non-PO) require synchronized policy data/config updates rather than editing only a PDF prompt.
- **Revisit Trigger:** When policy rules become tenant-authored dynamically at runtime (add a declarative rule engine JSON table alongside `policy_documents`).

---

## ADR-002: LangGraph `StateGraph` with Isolated `human_review_node` `interrupt()` Gate
- **Status:** Accepted
- **Context:** `HIGH`-risk invoices must pause indefinitely for human approval (hours or days) and survive server restarts. When LangGraph resumes via `Command(resume=...)`, it re-executes the interrupted node from line 1.
- **Options Considered:**
  1. Custom status state machine in SQL with polling cron jobs.
  2. Temporal workflow engine.
  3. LangGraph `StateGraph` with a dedicated, side-effect-free `human_review_node` calling `interrupt()` as its first operation, followed by `finalize_report_node`.
- **Decision:** **Option 3 (LangGraph `StateGraph` + dedicated side-effect-free `human_review_node`).**
- **Consequences:**
  - *Positive:* Re-running `human_review_node` on resume causes zero LLM re-calls and zero duplicate SQL writes; clean separation from `auditor_node`.
  - *Negative:* Graph state schema evolution across in-flight paused threads requires checkpoint backward compatibility or draining pending queues during breaking schema migrations.
- **Revisit Trigger:** If workflows require complex multi-day SLA timers, escalation reminders, and sub-workflows across 10+ microservices (evaluate Temporal).

---

## ADR-003: PostgreSQL 16 + `pgvector` + `AsyncPostgresSaver` (Prod) & SQLite + NumPy/FAISS (Local Dev)
- **Status:** Accepted (Target Prod Upgrade from current SQLite-only MVP)
- **Context:** The current MVP uses SQLite (`audit_system.db` + `checkpoints.db`) and local FAISS/NumPy files. Multi-replica deployments cannot share local SQLite files across pods without write-lock contention (`database is locked`) and split-brain state. Additionally, Windows Application Control (`WDAC`) blocked `_swigfaiss.pyd` locally.
- **Options Considered:**
  1. Keep SQLite + local FAISS files in production (single vertical server).
  2. Add a separate vector DB cluster (Qdrant / Pinecone / Milvus) + PostgreSQL.
  3. Consolidate business data, `AsyncPostgresSaver` checkpoints, and `pgvector` policy embeddings into **one managed PostgreSQL 16 instance** (retaining SQLite + FAISS/NumPy as the zero-config local dev profile behind repository ports).
- **Decision:** **Option 3 (Unified PostgreSQL 16 + `pgvector` in Prod; SQLite + FAISS/NumPy locally).**
- **Consequences:**
  - *Positive:* Single transactional backup/PITR boundary; atomic `SELECT ... FOR UPDATE` PO budget locking; eliminates separate vector DB ops & native `_swigfaiss` DLL issues in prod; `pgvector` HNSW is fast for `<100k` policy chunks.
  - *Negative:* Requires Alembic migrations and an abstraction layer (`AuditRepository`, `PolicyVectorStorePort`) between domain logic and SQL backends.
- **Revisit Trigger:** If vector corpus exceeds `5M+` multi-tenant embeddings requiring dedicated ANN sharding (swap `PolicyVectorStorePort` to Qdrant).

---

## ADR-004: Integer Minor-Unit Storage (`BIGINT` Cents) + Python `decimal.Decimal`
- **Status:** Accepted
- **Context:** The current SQLite prototype stores monetary amounts as `TEXT` strings (`"810.00"`), and standard JSON/SQL floats (`0.1 + 0.2`) introduce precision drift.
- **Options Considered:**
  1. SQL `FLOAT` / `DOUBLE PRECISION`.
  2. SQL `NUMERIC(18, 4)` everywhere.
  3. SQL `BIGINT` minor units (cents, or currency-exponent scaled integer) + explicit `currency` column, converted to `decimal.Decimal` in Python domain models.
- **Decision:** **Option 3 (`BIGINT` minor units in SQL + `Decimal` in Python; `NUMERIC(18, 4)` acceptable if sub-cent unit pricing is needed).**
- **Consequences:**
  - *Positive:* Fast integer indexing/SUM aggregations (`SUM(total_amount_minor)`) with zero floating-point drift.
  - *Negative:* Requires explicit currency minor-unit exponent mapping (e.g., `USD`=2, `JPY`=0) at the domain/DB mapper boundary.
- **Revisit Trigger:** If invoices frequently carry 4–6 decimal fractional unit prices (e.g., per-API-call micro-billing), use `NUMERIC(18, 6)` in PostgreSQL.

---

## ADR-005: JSON-Safe Dict `AuditState` + `LANGGRAPH_STRICT_MSGPACK=true`
- **Status:** Accepted
- **Context:** LangGraph `JsonPlusSerializer` added strict `msgpack` deserialization allowlisting (`CVE-2026-28277`). Storing custom Pydantic model instances directly in checkpointed state triggers `InvalidModuleError` under strict mode or risks breaking checkpoint recovery when classes move modules.
- **Options Considered:**
  1. Store custom Pydantic instances in state and maintain `allowed_msgpack_modules` tuples.
  2. Store plain JSON-safe `dict`s (`model.model_dump(mode="json")`) in `AuditState` and re-validate with Pydantic inside nodes; **never** store raw PDF bytes or base64 page images in `AuditState` (store `object_key` + `file_sha256` only).
- **Decision:** **Option 2.**
- **Consequences:**
  - *Positive:* Works cleanly with `LANGGRAPH_STRICT_MSGPACK=true`, keeps checkpoints small (`<50 KB`), and decouples checkpoint persistence from Python module refactoring.
  - *Negative:* Nodes pay negligible `model_validate(...)` overhead at entry.

---

## ADR-006: FastAPI REST + Server-Sent Events (SSE) + ARQ (Redis) Async Worker Queue
- **Status:** Accepted (Target Prod Upgrade from synchronous `POST /audit` in MVP)
- **Context:** Live Gemini Vision extraction takes `~4–10s` on 1–2 pages and `~15–25s` on dense 10-page invoices. Running extraction inline in API request handlers ties up HTTP workers under concurrent load and breaks horizontal scaling if SSE runs in-process.
- **Options Considered:**
  1. Keep synchronous `POST /audit` and inline `StreamingResponse` inside FastAPI workers.
  2. Use WebSockets for bidirectional UI updates.
  3. Use FastAPI `POST /api/v1/audits` (`202 Accepted` enqueue to Redis/ARQ worker) + SSE `GET /api/v1/audits/{thread_id}/events` backed by Redis Pub/Sub (retaining inline mode flag for single-process local dev).
- **Decision:** **Option 3.**
- **Consequences:**
  - *Positive:* Non-blocking API tier (`p95 < 150ms` for reads/uploads), horizontal worker scaling on queue depth, clean HTTP/2 SSE reconnect via `Last-Event-ID`, distributed Redis lock (`lock:resume:{thread_id}`) against double-click HITL approvals.
  - *Negative:* Introduces Redis as a required component in the production profile.

---

## ADR-007: OIDC JWT AuthN + RBAC/ABAC + Separation of Duties (SoD)
- **Status:** Accepted (Critical Gap in Current MVP)
- **Context:** Currently, `routes.py` exposes unauthenticated endpoints and trusts a client-supplied `reviewer` string in `ResumeRequest`. That is unacceptable for enterprise AP governance.
- **Options Considered:**
  1. Simple shared API key in headers.
  2. OIDC Bearer JWT verification (JWKS) + role permissions (`AP_CLERK`, `FINANCE_REVIEWER`, `VP_FINANCE`, `AUDITOR_READONLY`, `ADMIN`) + ABAC approval limits + Separation of Duties (`reviewer_id != created_by`) + PostgreSQL RLS.
- **Decision:** **Option 2.**
- **Consequences:**
  - *Positive:* Enterprise-ready compliance audit trail (`who` uploaded vs `who` approved, non-forgeable JWT `sub`), enforces CFO/VP escalation boundaries programmatically.
  - *Negative:* Requires local dev mock OIDC / JWT fixture for automated tests and local developer login.

---

## ADR-008: Decoupled Frontend Boundary — Next.js/React Prod Target vs. Streamlit MVP
- **Status:** Proposed (Requires Approval for Prod UI Migration Phase)
- **Context:** Streamlit (`src/invoice_auditor/ui/app.py`) enabled fast MVP delivery, but its server-side Python rerun model complicates OIDC PKCE token refresh, multi-user concurrency, granular RBAC UI hiding, and fast non-reloading PDF inspection.
- **Options Considered:**
  1. Continue scaling Streamlit in production behind an auth proxy (`oauth2-proxy`).
  2. Keep FastAPI strictly headless behind `/api/v1` and build a thin **Next.js / React (TypeScript)** frontend for production while retaining Streamlit solely as a local developer/demo console.
- **Decision:** **Option 2 (for multi-tenant prod); Option 1 acceptable only for single-org internal rollout behind `oauth2-proxy`.**
- **Consequences:**
  - *Positive:* Clean Frontend/Backend separation, fast client-side SSE rendering, proper OIDC auth, zero Python UI state loss on clicks.
  - *Negative:* Adds a TypeScript frontend build pipeline in CI/CD.

---

## ADR-009: PyMuPDF (`pymupdf`) + Object Storage (`S3` / `MinIO`)
- **Status:** Accepted
- **Context:** `pdf2image` requires OS-level Poppler binaries; storing PDFs on local container disk (`data/uploads/`) breaks horizontal scaling and container restarts.
- **Decision:** Use `pymupdf` (`fitz` successor) inside bounded worker execution (`max_pdf_pages=10`, magic-byte validation, size/pixel caps) and abstract binary reads/writes behind `DocumentStoragePort` (`S3/MinIO` in prod, local filesystem in dev).
- **Consequences:** Zero external Poppler binaries; stateless API & worker replicas can access any uploaded invoice or preview page independently.

---

## ADR-010: Provider-Agnostic AI Port (`gemini-3.5-flash-lite` + `gemini-embedding-001` Default)
- **Status:** Accepted
- **Context:** Earlier testing showed `gemini-2.5-flash` returning `404 NOT_FOUND` for newly created Google AI Studio `AQ.` keys, and deprecated `embedding-001`/`text-embedding-004` returning `404`. Tightly coupling nodes to `ChatGoogleGenerativeAI` creates vendor/model churn risk.
- **Decision:** Define `LLMExtractorPort` and `EmbeddingPort` in `domain/ports.py`, defaulting the Gemini adapter to `gemini-3.5-flash-lite` (no forced `temperature=0`) + `gemini-embedding-001` (`768` dims), with `tenacity` retries, circuit breaker fallback to `EXTRACTION_FAILED` -> HITL queue, and deterministic `DEMO_MODE` for CI/offline tests.
- **Consequences:** Model upgrades or switching to Vertex AI / OpenAI / Anthropic happen in one adapter module without modifying graph nodes or domain verification logic.
