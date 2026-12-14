# Multi-Agent Document & Invoice Auditing System

A production-oriented, stateful **Multi-Agent Document & Invoice Auditing System** built with **LangGraph 1.x**, **Pydantic v2**, **Gemini Vision & Embeddings**, **PyMuPDF**, **FAISS**, **SQLite (`AsyncSqliteSaver`)**, **FastAPI**, and **Streamlit**.

---

## Architecture

Instead of a single monolithic prompt or unreliable LLM math, the audit pipeline separates document extraction, deterministic verification, vector RAG compliance, risk triage, and Human-in-the-Loop (HITL) governance into specialized nodes:

```mermaid
flowchart TD
    START([START]) --> EXT["extract_node<br/>PyMuPDF + Gemini Vision Structured Output"]
    EXT -->|Valid Invoice| MATH["math_check_node<br/>Deterministic Python Decimal Arithmetic"]
    EXT -->|Corrupt / Encrypted / Invalid| AUD
    MATH --> COMP["compliance_node<br/>SQLite 3-Way PO/GRN + Duplicate Check + Policy RAG"]
    COMP --> AUD["auditor_node<br/>Hard-Stop Rules + Risk Triage"]
    AUD -->|HIGH Risk| HITL["human_review_node<br/>Side-Effect-Free LangGraph interrupt()"]
    AUD -->|LOW or MEDIUM Risk| FIN["finalize_report_node<br/>JSON Audit Trail + Processed Invoices DB"]
    HITL -->|Command resume APPROVE or REJECT| FIN
    FIN --> END([END])
```

### Key Production Safeguards
- **Zero LLM Arithmetic:** `math_check_node` uses `decimal.Decimal` for line-item (`qty * unit_price == line_total`) and header (`subtotal + tax + shipping - discount == total`) verification within a `$0.02` rounding tolerance.
- **Deterministic SQLite Tools + 3-Way Matching:** Duplicate detection keys on both `SHA-256` file hash and `(normalized_vendor, invoice_id)` so identical invoice numbers across *different* vendors do not false-positive. Purchase Order matching validates PO status (`OPEN`/`CLOSED`), fuzzy vendor similarity (`rapidfuzz`), cumulative spend across prior invoices, and Goods Receipt Notes (`goods_receipts`).
- **Idempotent HITL Checkpointing:** `human_review_node` isolates `interrupt()` as its first statement with zero side effects before it, preventing duplicate DB writes or LLM re-execution when LangGraph replays the node on `Command(resume=...)`. Checkpoints persist in `data/db/checkpoints.db` via `AsyncSqliteSaver`, separate from `data/db/audit_system.db` (WAL mode).
- **Platform-Resilient Policy RAG:** Uses `PolicyVectorStore` backed by `faiss-cpu` (`IndexFlatIP`) with automatic SHA-256 cache invalidation when `company_procurement_policy.pdf` changes, plus an automatic NumPy exact `FlatIP` cosine fallback if native `_swigfaiss` DLL loading is restricted by Windows Application Control.

---

## Project Structure

```text
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
├── requirements.txt
├── .env.example
├── scripts/
│   └── generate_synthetic_data.py
├── data/
│   ├── policy/company_procurement_policy.pdf
│   └── sample_invoices/
│       ├── inv_01_clean.pdf
│       ├── inv_02_math_error.pdf
│       ├── inv_03_policy_violation.pdf
│       ├── inv_04_duplicate_id.pdf
│       ├── inv_05_unknown_vendor.pdf
│       ├── inv_06_multipage_clean.pdf
│       ├── inv_07_po_over_budget.pdf
│       └── ground_truth.json
├── src/invoice_auditor/
│   ├── config.py
│   ├── schemas.py
│   ├── graph/
│   │   ├── state.py
│   │   ├── workflow.py
│   │   └── nodes/{extract,math_check,compliance,auditor,human_review,finalize}.py
│   ├── services/{database,pdf_parser,policy_rag}.py
│   ├── api/{main,routes}.py
│   └── ui/app.py
└── tests/
    ├── conftest.py
    ├── unit/{test_schemas_and_pdf,test_math_check,test_rag_and_sqlite}.py
    ├── integration/{test_graph_hitl,test_api_routes}.py
    └── eval/{run_eval,test_live_smoke}.py
```

---

## Quickstart & Run Commands

### 1. Create Environment & Install Dependencies
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install --no-deps -e .
```

### 2. Configure Environment & Generate Synthetic Data
```powershell
Copy-Item .env.example .env
# Add GEMINI_API_KEY=<your-key> to .env (or set DEMO_MODE=true for offline deterministic mode)
python scripts/generate_synthetic_data.py
```

### 3. Run FastAPI Backend & Streamlit Dashboard
Start the FastAPI backend (`http://127.0.0.1:8000`):
```powershell
uvicorn invoice_auditor.api.main:app --host 127.0.0.1 --port 8000
```
*(To run without an API key using the offline deterministic parser + local vector index, set `$env:DEMO_MODE="true"` before launching `uvicorn`.)*

Start the Streamlit frontend (`http://127.0.0.1:8501`) in a second terminal:
```powershell
streamlit run src/invoice_auditor/ui/app.py --server.address 127.0.0.1 --server.port 8501
```

### 4. Docker / Compose
```bash
docker compose up --build
```

---

## FastAPI Endpoints

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/health` | Service status, active mode (`live` / `demo`), vector engine, and indexed policy chunk count |
| `POST` | `/audit` | Upload PDF/image invoice and run synchronously until completion or HITL pause |
| `POST` | `/audit/stream` | Upload invoice and stream live LangGraph node updates via SSE |
| `POST` | `/resume/{thread_id}` | Resume a paused `HIGH`-risk thread via `Command(resume=...)` (`APPROVE` / `REJECT`) |
| `GET` | `/history` | List persisted audit runs (optional `?status=PENDING_REVIEW` filter) |
| `GET` | `/audits/{thread_id}` | Hydrate full graph state, interrupt payload, and SQLite audit record |
| `GET` | `/audits/{thread_id}/pages/{page_num}` | Render invoice page PNG preview via PyMuPDF |
| `GET` | `/pos` | View Purchase Orders, Goods Receipts (GRNs), and cumulative billed totals |

---

## Test Summary & Evaluation Metrics

### Automated Test Suite (`pytest -v -r a`)

| Suite | Scope | Result | Notes |
| :--- | :--- | :--- | :--- |
| `tests/unit/test_schemas_and_pdf.py` | Pydantic `Decimal` parsing, multi-page truncation, corrupt & encrypted PDF handling, PNG preview | **6 passed** | Deterministic offline |
| `tests/unit/test_math_check.py` | `Decimal` precision (`0.10 + 0.20`), line/header mismatches, `$0.02` rounding tolerance, credit memos | **5 passed** | Zero LLM arithmetic |
| `tests/unit/test_rag_and_sqlite.py` | Cross-page policy chunking (`POL-001`–`POL-012`), SHA-256 cache invalidation, vendor-scoped duplicates, 3-way PO/GRN matching | **4 passed** | Deterministic offline |
| `tests/integration/test_graph_hitl.py` | All 7 synthetic invoices end-to-end, `AsyncSqliteSaver` HITL pause/resume, mock LLM schema-repair retry, corrupt PDF routing | **9 passed** | Mocked LLM + `DEMO_MODE` |
| `tests/integration/test_api_routes.py` | `/health`, `/audit`, `/audit/stream` SSE, PNG preview, `/resume`, `409` double-resume guard, `400` bad upload | **1 passed** | ASGI integration |
| `tests/eval/test_live_smoke.py` | Live Gemini Vision + `gemini-embedding-001` end-to-end smoke test | **1 skipped** | Requires `GEMINI_API_KEY` |
| **Total** | **26 collected tests** | **25 passed, 1 skipped** | Executed via `.venv\Scripts\python.exe -m pytest -v -r a` (`3.47s`) |

### Synthetic Evaluation Benchmark (`python tests/eval/run_eval.py`)
Measured across all 7 synthetic invoices (`data/sample_invoices/ground_truth.json`) in `offline_deterministic_demo` mode:

| Metric | Measured Value |
| :--- | :--- |
| Documents Evaluated | `7` (2 clean incl. 2-page manifest; 5 adversarial: math error, policy violation, duplicate ID, unknown vendor/no PO, cumulative PO over-budget) |
| Extraction Field Accuracy | `100.0%` |
| Clean-Invoice False Positive Rate | `0.0%` |
| High-Risk Recall | `100.0%` |
| Average End-to-End Latency | `172.09 ms` (offline demo) |
| P95 Latency | `252.67 ms` (offline demo) |

> **Note:** To run the live Gemini Vision & `gemini-embedding-001` evaluation, set `GEMINI_API_KEY` in `.env` with `DEMO_MODE=false` and re-run `pytest -m live` and `python tests/eval/run_eval.py`.
