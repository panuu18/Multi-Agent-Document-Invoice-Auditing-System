"""Streamlit developer/demo dashboard with JWT RBAC auth, live SSE trace, and HITL controls."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, cast

import httpx
import streamlit as st

API_BASE_URL = os.getenv("API_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
SAMPLE_INVOICES_DIR = Path(__file__).resolve().parents[3] / "data" / "sample_invoices"

st.set_page_config(
    page_title="Multi-Agent Invoice Auditor",
    page_icon="🧾",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
    <style>
    .risk-badge {
        display: inline-block;
        padding: 0.25rem 0.7rem;
        border-radius: 999px;
        font-weight: 700;
        font-size: 0.85rem;
        letter-spacing: 0.03em;
    }
    .risk-LOW { background: #dcfce7; color: #166534; border: 1px solid #86efac; }
    .risk-MEDIUM { background: #fef3c7; color: #92400e; border: 1px solid #fcd34d; }
    .risk-HIGH { background: #fee2e2; color: #991b1b; border: 1px solid #fca5a5; }
    .decision-AUTO_APPROVED, .decision-HUMAN_APPROVED {
        background: #dcfce7; color: #14532d; border: 1px solid #4ade80;
    }
    .decision-PENDING_REVIEW, .decision-QUEUED {
        background: #ffedd5; color: #9a3412; border: 1px solid #fdba74;
    }
    .decision-REJECTED {
        background: #fecdd3; color: #881337; border: 1px solid #fda4af;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


def _make_client(timeout: float = 30.0) -> httpx.Client:
    is_local = any(host in API_BASE_URL for host in ("127.0.0.1", "localhost", "://api:"))
    return httpx.Client(timeout=timeout, trust_env=not is_local)


def _auth_headers() -> dict[str, str]:
    token = st.session_state.get("jwt_token")
    return {"Authorization": f"Bearer {token}"} if token else {}


def ensure_dev_token(role: str, email: str) -> None:
    if (
        st.session_state.get("jwt_token")
        and st.session_state.get("jwt_role") == role
        and st.session_state.get("jwt_email") == email
    ):
        return
    with _make_client(timeout=15.0) as client:
        resp = client.post(
            f"{API_BASE_URL}/api/v1/auth/dev-token",
            json={"email": email, "role": role},
        )
        if resp.status_code == 200:
            st.session_state["jwt_token"] = resp.json()["access_token"]
            st.session_state["jwt_role"] = role
            st.session_state["jwt_email"] = email


def api_get(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    with _make_client(timeout=30.0) as client:
        resp = client.get(f"{API_BASE_URL}{path}", params=params, headers=_auth_headers())
        resp.raise_for_status()
        return cast(dict[str, Any], resp.json())


def api_get_bytes(path: str) -> bytes:
    with _make_client(timeout=30.0) as client:
        resp = client.get(f"{API_BASE_URL}{path}", headers=_auth_headers())
        resp.raise_for_status()
        return bytes(resp.content)


def api_post_resume(thread_id: str, decision: str, notes: str) -> dict[str, Any]:
    with _make_client(timeout=60.0) as client:
        resp = client.post(
            f"{API_BASE_URL}/api/v1/audits/{thread_id}/resume",
            json={"decision": decision, "notes": notes},
            headers=_auth_headers(),
        )
        if resp.status_code >= 400:
            detail = resp.json().get("detail", resp.text) if "json" in resp.headers.get("content-type", "") else resp.text
            raise RuntimeError(f"HTTP {resp.status_code}: {detail}")
        return cast(dict[str, Any], resp.json())


def stream_audit_upload(filename: str, file_bytes: bytes, content_type: str) -> dict[str, Any] | None:
    """Stream SSE events from POST /api/v1/audits/stream and render live node status."""
    final_payload: dict[str, Any] | None = None
    step_labels = {
        "extract_node": "1. Extractor Agent (PyMuPDF + Vision Schema)",
        "math_check_node": "2. Math & Sanity Node (Deterministic Decimal)",
        "compliance_node": "3. Compliance & PO Matcher (SQL + Policy RAG)",
        "auditor_node": "4. Auditor & Triage Agent (Risk Scoring)",
        "human_review_node": "5. Human-in-the-Loop Gate",
        "finalize_report_node": "6. Final Audit Report & Atomic Persistence",
    }

    with st.status("Running Multi-Agent Invoice Audit...", expanded=True) as status_box:
        with _make_client(timeout=180.0) as client:
            files = {"file": (filename, file_bytes, content_type or "application/pdf")}
            with client.stream(
                "POST",
                f"{API_BASE_URL}/api/v1/audits/stream",
                files=files,
                headers=_auth_headers(),
            ) as resp:
                resp.raise_for_status()
                for line in resp.iter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[len("data:") :].strip()
                    if not data_str:
                        continue
                    event = json.loads(data_str)
                    ev_type = event.get("event")
                    if ev_type == "started":
                        st.write(f"Started thread `{event.get('thread_id')}` for **{filename}**")
                    elif ev_type == "node_update":
                        node = event.get("node", "")
                        label = step_labels.get(node, node)
                        traces = event.get("trace") or []
                        summary = traces[-1].get("summary", "") if traces else "Done"
                        dur = traces[-1].get("duration_ms", "") if traces else ""
                        st.write(f"**{label}** — {summary} (`{dur} ms`)")
                    elif ev_type == "paused":
                        status_box.update(
                            label="Paused at Human-in-the-Loop Gate (HIGH Risk)",
                            state="complete",
                            expanded=True,
                        )
                        final_payload = event
                    elif ev_type == "completed":
                        status_box.update(
                            label=f"Audit Completed: {event.get('final_decision')}",
                            state="complete",
                            expanded=False,
                        )
                        final_payload = event
                    elif ev_type == "error":
                        status_box.update(label="Audit Failed", state="error", expanded=True)
                        st.error(event.get("detail", "Unknown error during audit"))
                        return None
    return final_payload


def render_audit_detail(detail: dict[str, Any]) -> None:
    thread_id = detail["thread_id"]
    status = detail.get("status", "completed")
    values = detail.get("state") or {}
    record = detail.get("record") or {}
    report = values.get("audit_report") or record.get("report") or {}

    extracted = values.get("extracted_invoice") or report.get("extracted_invoice") or {}
    math_res = values.get("math_result") or report.get("math_check") or {}
    dup_res = values.get("duplicate_result") or report.get("duplicate_check") or {}
    po_res = values.get("po_match_result") or report.get("po_match") or {}
    policy_res = values.get("policy_result") or report.get("policy_check") or {}
    risk = values.get("risk_assessment") or {}
    human_dec = values.get("human_decision") or report.get("human_decision")

    risk_level = (
        risk.get("risk_level") or report.get("risk_level") or record.get("risk_level") or "HIGH"
    )
    final_decision = (
        values.get("final_decision")
        or report.get("final_decision")
        or record.get("final_decision")
        or ("PENDING_REVIEW" if status == "paused" else "AUTO_APPROVED")
    )
    triggers = risk.get("hard_stop_triggers") or report.get("hard_stop_triggers") or []
    rationale = risk.get("rationale") or report.get("summary") or ""
    page_count = max(1, int(values.get("page_count") or 1))
    created_by = values.get("created_by") or record.get("created_by") or "unknown"

    col_preview, col_report = st.columns([1.0, 1.35], gap="large")

    with col_preview:
        st.subheader("Document Preview")
        page_key = f"page_{thread_id}"
        if page_key not in st.session_state:
            st.session_state[page_key] = 1
        curr_page = st.session_state[page_key]

        if page_count > 1:
            pcol1, pcol2, pcol3 = st.columns([1, 2, 1])
            with pcol1:
                if st.button("Prev", key=f"prev_{thread_id}", disabled=curr_page <= 1):
                    st.session_state[page_key] = curr_page - 1
                    st.rerun()
            with pcol2:
                st.caption(f"Page {curr_page} of {page_count}")
            with pcol3:
                if st.button("Next", key=f"next_{thread_id}", disabled=curr_page >= page_count):
                    st.session_state[page_key] = curr_page + 1
                    st.rerun()
        try:
            png_bytes = api_get_bytes(f"/api/v1/audits/{thread_id}/pages/{st.session_state[page_key]}")
            st.image(
                png_bytes,
                caption=f"{values.get('filename', 'Invoice')} — Page {st.session_state[page_key]}",
                width="stretch",
            )
        except Exception as exc:
            st.info(f"Preview unavailable: {exc}")

    with col_report:
        st.subheader("Audit Report & Decision")
        b1, b2, b3 = st.columns([1, 1.2, 1.5])
        with b1:
            st.markdown(
                f'<span class="risk-badge risk-{risk_level}">RISK: {risk_level}</span>',
                unsafe_allow_html=True,
            )
        with b2:
            st.markdown(
                f'<span class="risk-badge decision-{final_decision}">{final_decision}</span>',
                unsafe_allow_html=True,
            )
        with b3:
            st.caption(f"Thread: `{thread_id}` | Uploader: `{created_by}`")

        st.markdown(f"**Summary:** {rationale}")
        if triggers:
            st.error(f"**Hard-Stop Triggers:** {', '.join(triggers)}")

        if status == "paused":
            st.warning(
                "Paused at `human_review_node` (`LangGraph interrupt`). "
                "RBAC, approval ceilings, and Separation of Duties are enforced server-side via JWT."
            )
            current_actor_id = f"user-{str(st.session_state.get('jwt_role', '')).lower()}-{str(st.session_state.get('jwt_email', '')).split('@')[0]}"
            if created_by == current_actor_id:
                st.info(
                    f"Separation of Duties active: `{created_by}` uploaded this invoice. "
                    "Switch Active Role or Actor Email in the sidebar before approving, or click below to verify 403 SoD protection."
                )
            with st.form(key=f"hitl_form_{thread_id}"):
                st.caption(
                    f"Acting as **{st.session_state.get('jwt_email')}** "
                    f"(`{st.session_state.get('jwt_role')}`)"
                )
                notes = st.text_area(
                    "Decision Notes (recorded in immutable audit trail)",
                    value="Reviewed findings and verified supporting documentation.",
                )
                act1, act2 = st.columns(2)
                with act1:
                    approve_clicked = st.form_submit_button(
                        "Approve Invoice", type="primary", width="stretch"
                    )
                with act2:
                    reject_clicked = st.form_submit_button(
                        "Reject Invoice", type="secondary", width="stretch"
                    )

            if approve_clicked or reject_clicked:
                choice = "APPROVE" if approve_clicked else "REJECT"
                try:
                    api_post_resume(thread_id, choice, notes.strip() or choice)
                    st.success(f"Resumed thread `{thread_id}` with decision: {choice}")
                    st.rerun()
                except Exception as exc:
                    st.error(f"Resume blocked: {exc}")

        elif human_dec:
            st.info(
                f"**Human Decision:** {human_dec.get('decision')} by "
                f"**{human_dec.get('reviewer')}** (`{human_dec.get('reviewer_role', '')}`) — "
                f"{human_dec.get('notes')}"
            )

        t_ext, t_math, t_comp, t_trace = st.tabs(
            ["Extracted Data", "Math Check", "PO & Policy RAG", "Agent Trace"]
        )

        with t_ext:
            if values.get("extraction_error"):
                st.error(values["extraction_error"])
            if extracted:
                m1, m2, m3, m4 = st.columns(4)
                m1.metric("Vendor", extracted.get("vendor_name") or "—")
                m2.metric("Invoice ID", extracted.get("invoice_id") or "—")
                m3.metric("PO Number", extracted.get("po_number") or "NONE")
                m4.metric("Total", f"{extracted.get('currency', 'USD')} {extracted.get('total', '0.00')}")
                items = extracted.get("line_items") or []
                if items:
                    st.dataframe(items, width="stretch", hide_index=True)

        with t_math:
            if math_res:
                if math_res.get("passed"):
                    st.success(
                        f"Math verified (Decimal): Computed Total = ${math_res.get('computed_total')} "
                        f"vs Stated Total = ${math_res.get('stated_total')}"
                    )
                else:
                    st.error("Deterministic Math Check Failed:")
                    for d in math_res.get("discrepancies", []):
                        st.write(f"- **{d.get('scope')}**: {d.get('message')} (diff `{d.get('difference')}`)")
                if math_res.get("rounding_notice"):
                    st.caption(f"Notice: {math_res['rounding_notice']}")

        with t_comp:
            if dup_res:
                if dup_res.get("is_duplicate"):
                    st.error(f"Duplicate Check: {dup_res.get('message')}")
                else:
                    st.success("Duplicate Check: No duplicate file hash or vendor+invoice ID found.")
            if po_res:
                st.write(
                    f"**PO Match Status:** `{po_res.get('match_status')}` | "
                    f"Approved Vendor: `{po_res.get('approved_vendor')}` ({po_res.get('vendor_similarity')}%)"
                )
                for f in po_res.get("findings", []):
                    st.write(f"- {f}")
            if policy_res:
                violations = policy_res.get("violations") or []
                if violations:
                    st.error(f"Policy Violations ({len(violations)}):")
                    for v in violations:
                        st.write(f"- **{v.get('rule_id')} ({v.get('severity')})**: {v.get('reason')}")
                else:
                    st.success("No company policy violations detected.")
                clauses = policy_res.get("retrieved_clauses") or []
                if clauses:
                    with st.expander("Retrieved Policy Clauses (RAG)", expanded=False):
                        for c in clauses:
                            st.markdown(
                                f"- **{c.get('rule_id')} — {c.get('title')}** "
                                f"(score `{c.get('score')}`, p.{c.get('page')}): {c.get('text')}"
                            )

        with t_trace:
            traces = values.get("node_trace") or report.get("node_trace") or []
            if traces:
                st.dataframe(traces, width="stretch", hide_index=True)
            usage = values.get("token_usage") or report.get("token_usage") or {}
            if usage:
                st.caption(f"Token Usage: {usage}")


def main() -> None:
    st.title("Multi-Agent Document & Invoice Auditing System")
    st.caption(
        "Hexagonal Architecture · JWT RBAC + SoD · LangGraph HITL Checkpoints · "
        "Decimal Math · 3-Way PO Matching · Vector Policy RAG"
    )

    with st.sidebar:
        st.header("Auth & Identity (Dev RBAC)")
        role_options = ["VP_FINANCE", "FINANCE_REVIEWER", "AP_CLERK", "AUDITOR_READONLY"]
        chosen_role = st.selectbox("Active Role", options=role_options, index=0)
        default_email = f"{chosen_role.lower()}@acme.local"
        chosen_email = st.text_input("Actor Email", value=default_email)

        try:
            ensure_dev_token(chosen_role, chosen_email)
            health = api_get("/health")
            mode_label = "Live Gemini API" if not health.get("demo_mode") else "Offline Demo Mode"
            st.success(f"Backend Connected ({mode_label})")
            st.caption(
                f"Storage: `{health.get('storage_backend')}` | Queue: `{health.get('queue_backend')}`\n\n"
                f"Model: `{health.get('gemini_model')}`\n\n"
                f"Vector Engine: `{health.get('index_engine')}` (`{health.get('embed_backend')}`)\n\n"
                f"Policy Clauses: `{health.get('policy_chunks')}`"
            )
        except Exception as exc:
            st.error(f"FastAPI backend unreachable at {API_BASE_URL}: {exc}")
            st.stop()

        if st.button("Refresh Queues & History", width="stretch"):
            st.rerun()

    tab_workspace, tab_queue, tab_history = st.tabs(
        ["Audit Workspace", "Pending HITL Queue", "Audit History & PO Ledger"]
    )

    with tab_workspace:
        up_col, sample_col = st.columns([1.3, 1.0], gap="medium")
        with up_col:
            uploaded = st.file_uploader(
                "Upload Invoice PDF or Image",
                type=["pdf", "png", "jpg", "jpeg", "webp"],
                key="invoice_uploader",
            )
            run_upload = st.button(
                "Run Multi-Agent Audit",
                type="primary",
                disabled=uploaded is None,
                key="run_upload_btn",
            )

        with sample_col:
            samples = []
            try:
                samples = api_get("/api/v1/sample-invoices").get("files", [])
            except Exception:
                pass
            selected_sample = st.selectbox(
                "Or select a synthetic test invoice",
                options=samples or ["No sample invoices found"],
                key="sample_selector",
            )
            run_sample = st.button(
                "Audit Selected Sample",
                disabled=not samples,
                key="run_sample_btn",
            )

        if run_upload and uploaded is not None:
            try:
                result = stream_audit_upload(
                    uploaded.name, uploaded.getvalue(), uploaded.type or "application/pdf"
                )
                if result:
                    st.session_state["active_thread_id"] = result["thread_id"]
                    st.rerun()
            except Exception as exc:
                st.error(f"Upload failed: {exc}")

        if run_sample and samples:
            sample_path = SAMPLE_INVOICES_DIR / selected_sample
            if sample_path.exists():
                try:
                    result = stream_audit_upload(
                        sample_path.name, sample_path.read_bytes(), "application/pdf"
                    )
                    if result:
                        st.session_state["active_thread_id"] = result["thread_id"]
                        st.rerun()
                except Exception as exc:
                    st.error(f"Sample audit failed: {exc}")

        active_tid = st.session_state.get("active_thread_id")
        if active_tid:
            st.divider()
            try:
                detail = api_get(f"/api/v1/audits/{active_tid}")
                render_audit_detail(detail)
            except Exception as exc:
                st.error(f"Could not load audit `{active_tid}`: {exc}")

    with tab_queue:
        st.subheader("High-Risk Invoices Pending Human Approval")
        try:
            pending = api_get("/api/v1/audits", params={"status": "PENDING_REVIEW"}).get("runs", [])
            if not pending:
                st.success("No invoices are currently paused for human review.")
            else:
                for run in pending:
                    with st.container(border=True):
                        c1, c2, c3, c4 = st.columns([2.2, 1.3, 1.0, 1.2])
                        c1.markdown(
                            f"**{run.get('filename')}** — `{run.get('invoice_id') or 'N/A'}`\n\n"
                            f"Vendor: {run.get('vendor_name') or 'UNKNOWN'} | Total: `${run.get('total_amount')}`"
                        )
                        c2.caption(f"Thread: `{run['thread_id']}`\n\n{run.get('summary', '')[:140]}")
                        c3.markdown(
                            f'<span class="risk-badge risk-{run.get("risk_level")}">{run.get("risk_level")}</span>',
                            unsafe_allow_html=True,
                        )
                        if c4.button("Load into Workspace", key=f"open_{run['thread_id']}"):
                            st.session_state["active_thread_id"] = run["thread_id"]
                            st.info("Loaded into 'Audit Workspace' tab.")
                        with st.expander("Decide Directly Here", expanded=False):
                            q_notes = st.text_input(
                                "Notes", value="Reviewed in HITL queue.", key=f"q_notes_{run['thread_id']}"
                            )
                            qa1, qa2 = st.columns(2)
                            if qa1.button("Approve", type="primary", key=f"q_app_{run['thread_id']}"):
                                try:
                                    api_post_resume(run["thread_id"], "APPROVE", q_notes)
                                    st.session_state["active_thread_id"] = run["thread_id"]
                                    st.rerun()
                                except Exception as exc:
                                    st.error(str(exc))
                            if qa2.button("Reject", key=f"q_rej_{run['thread_id']}"):
                                try:
                                    api_post_resume(run["thread_id"], "REJECT", q_notes)
                                    st.session_state["active_thread_id"] = run["thread_id"]
                                    st.rerun()
                                except Exception as exc:
                                    st.error(str(exc))
        except Exception as exc:
            st.error(f"Failed to fetch pending queue: {exc}")

    with tab_history:
        st.subheader("Audit Trail History")
        status_filter = st.selectbox(
            "Filter by Decision",
            options=["ALL", "AUTO_APPROVED", "PENDING_REVIEW", "HUMAN_APPROVED", "REJECTED", "QUEUED"],
            key="history_filter",
        )
        try:
            params = None if status_filter == "ALL" else {"status": status_filter}
            hist = api_get("/api/v1/audits", params=params).get("runs", [])
            if hist:
                st.dataframe(hist, width="stretch", hide_index=True)
            else:
                st.info("No audit runs recorded yet.")

            st.subheader("Purchase Order & 3-Way GRN Ledger")
            pos = api_get("/api/v1/pos").get("purchase_orders", [])
            if pos:
                st.dataframe(pos, width="stretch", hide_index=True)
        except Exception as exc:
            st.error(f"Failed to load history: {exc}")


if __name__ == "__main__":
    main()
