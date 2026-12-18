"use client";

import React, { useEffect, useState } from "react";
import {
  AuditRunSummary,
  AuditStreamEvent,
  fetchAuditDetail,
  fetchAuditHistory,
  fetchPageBlobUrl,
  issueDevToken,
  resumeAudit,
  Role,
  streamAuditUpload,
} from "@/lib/api";

export default function InvoiceAuditorPage() {
  const [role, setRole] = useState<Role>("AP_CLERK");
  const [email, setEmail] = useState<string>("clerk@acme.local");
  const [token, setToken] = useState<string>("");
  const [authError, setAuthError] = useState<string>("");

  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [events, setEvents] = useState<AuditStreamEvent[]>([]);
  const [activeThreadId, setActiveThreadId] = useState<string>("");
  const [detail, setDetail] = useState<Record<string, unknown> | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string>("");
  const [history, setHistory] = useState<AuditRunSummary[]>([]);
  const [notes, setNotes] = useState<string>("Verified supporting documentation.");
  const [actionError, setActionError] = useState<string>("");
  const [busy, setBusy] = useState<boolean>(false);

  async function refreshSession(nextRole: Role, nextEmail: string) {
    try {
      setAuthError("");
      const jwt = await issueDevToken(nextRole, nextEmail);
      setToken(jwt);
      const runs = await fetchAuditHistory(jwt);
      setHistory(runs);
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : "Failed to connect to backend API");
    }
  }

  useEffect(() => {
    void refreshSession(role, email);
  }, []);

  async function loadThread(threadId: string, activeToken: string) {
    const d = await fetchAuditDetail(activeToken, threadId);
    setDetail(d);
    try {
      const url = await fetchPageBlobUrl(activeToken, threadId, 1);
      setPreviewUrl(url);
    } catch {
      setPreviewUrl("");
    }
    setHistory(await fetchAuditHistory(activeToken));
  }

  async function handleUploadAudit() {
    if (!selectedFile || !token) return;
    setBusy(true);
    setActionError("");
    setEvents([]);
    try {
      const terminal = await streamAuditUpload(token, selectedFile, (ev) => {
        setEvents((prev) => [...prev, ev]);
      });
      if (terminal?.thread_id) {
        setActiveThreadId(terminal.thread_id);
        await loadThread(terminal.thread_id, token);
      }
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Upload failed");
    } finally {
      setBusy(false);
    }
  }

  async function handleDecision(decision: "APPROVE" | "REJECT") {
    if (!activeThreadId || !token) return;
    setBusy(true);
    setActionError("");
    try {
      await resumeAudit(token, activeThreadId, decision, notes);
      await loadThread(activeThreadId, token);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Resume failed");
    } finally {
      setBusy(false);
    }
  }

  const stateObj = (detail?.state as Record<string, unknown> | undefined) ?? {};
  const riskObj = (stateObj.risk_assessment as Record<string, unknown> | undefined) ?? {};
  const reportObj = (stateObj.audit_report as Record<string, unknown> | undefined) ?? {};
  const detailStatus = String(detail?.status ?? "");
  const riskLevel = String(riskObj.risk_level ?? reportObj.risk_level ?? "HIGH");
  const finalDecision = String(
    stateObj.final_decision ??
      reportObj.final_decision ??
      (detailStatus === "paused" ? "PENDING_REVIEW" : "AUTO_APPROVED")
  );
  const triggers = (riskObj.hard_stop_triggers as string[] | undefined) ?? [];

  return (
    <main className="container">
      <header className="card" style={{ marginBottom: "1.25rem" }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "1rem", flexWrap: "wrap" }}>
          <div>
            <h1 style={{ margin: 0, fontSize: "1.5rem" }}>Multi-Agent Invoice Auditor</h1>
            <p style={{ margin: "0.3rem 0 0", color: "var(--muted)", fontSize: "0.9rem" }}>
              LangGraph Stateful Orchestration · Decimal Math · 3-Way PO/GRN Match · RBAC + Separation of Duties
            </p>
          </div>
          <div style={{ display: "flex", gap: "0.5rem", alignItems: "center" }}>
            <select
              value={role}
              onChange={(e) => {
                const nextRole = e.target.value as Role;
                const nextEmail = `${nextRole.toLowerCase()}@acme.local`;
                setRole(nextRole);
                setEmail(nextEmail);
                void refreshSession(nextRole, nextEmail);
              }}
            >
              <option value="AP_CLERK">AP_CLERK</option>
              <option value="FINANCE_REVIEWER">FINANCE_REVIEWER</option>
              <option value="VP_FINANCE">VP_FINANCE</option>
              <option value="AUDITOR_READONLY">AUDITOR_READONLY</option>
            </select>
            <input
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              onBlur={() => void refreshSession(role, email)}
              aria-label="Actor Email"
            />
          </div>
        </div>
        {authError && <p style={{ color: "#fca5a5", marginTop: "0.75rem" }}>{authError}</p>}
      </header>

      <section className="card" style={{ marginBottom: "1.25rem" }}>
        <h2 style={{ marginTop: 0, fontSize: "1.1rem" }}>Upload Invoice for Audit</h2>
        <div style={{ display: "flex", gap: "0.75rem", alignItems: "center", flexWrap: "wrap" }}>
          <input
            type="file"
            accept=".pdf,.png,.jpg,.jpeg,.webp"
            onChange={(e) => setSelectedFile(e.target.files?.[0] ?? null)}
          />
          <button
            className="btn btn-primary"
            disabled={!selectedFile || !token || busy || role === "AUDITOR_READONLY"}
            onClick={() => void handleUploadAudit()}
          >
            {busy ? "Auditing..." : "Run Multi-Agent Audit"}
          </button>
        </div>
        {events.length > 0 && (
          <ul style={{ marginTop: "0.85rem", fontSize: "0.88rem", color: "var(--muted)" }}>
            {events.map((ev, idx) => (
              <li key={idx}>
                <strong>{ev.event}</strong> {ev.node ? `(${ev.node})` : ""}{" "}
                {ev.trace?.[0]?.summary ?? ev.detail ?? ev.final_decision ?? ""}
              </li>
            ))}
          </ul>
        )}
        {actionError && <p style={{ color: "#fca5a5", marginTop: "0.75rem" }}>{actionError}</p>}
      </section>

      {detail && (
        <section className="grid-2" style={{ marginBottom: "1.25rem" }}>
          <div className="card">
            <h3 style={{ marginTop: 0 }}>Document Preview</h3>
            {previewUrl ? (
              <img src={previewUrl} alt="Invoice page 1" style={{ width: "100%", borderRadius: "8px" }} />
            ) : (
              <p style={{ color: "var(--muted)" }}>Preview unavailable.</p>
            )}
          </div>
          <div className="card">
            <h3 style={{ marginTop: 0 }}>Audit Verdict</h3>
            <div style={{ display: "flex", gap: "0.5rem", marginBottom: "0.75rem" }}>
              <span className={`badge badge-${riskLevel}`}>RISK: {riskLevel}</span>
              <span className={`badge badge-${finalDecision}`}>{finalDecision}</span>
            </div>
            <p>{String(riskObj.rationale ?? reportObj.summary ?? "")}</p>
            {triggers.length > 0 && (
              <p style={{ color: "#fca5a5" }}>
                <strong>Hard-Stop Triggers:</strong> {triggers.join(", ")}
              </p>
            )}
            {detailStatus === "paused" && (
              <div style={{ marginTop: "1rem", borderTop: "1px solid var(--border)", paddingTop: "1rem" }}>
                <p style={{ fontSize: "0.88rem", color: "#fcd34d" }}>
                  Paused at Human-in-the-Loop gate. Note Separation of Duties: uploader (
                  <code>{String(stateObj.created_by ?? "")}</code>) cannot self-approve.
                </p>
                <textarea
                  rows={2}
                  style={{ width: "100%", marginBottom: "0.75rem" }}
                  value={notes}
                  onChange={(e) => setNotes(e.target.value)}
                />
                <div style={{ display: "flex", gap: "0.75rem" }}>
                  <button
                    className="btn btn-primary"
                    disabled={busy}
                    onClick={() => void handleDecision("APPROVE")}
                  >
                    Approve Invoice
                  </button>
                  <button
                    className="btn btn-danger"
                    disabled={busy}
                    onClick={() => void handleDecision("REJECT")}
                  >
                    Reject Invoice
                  </button>
                </div>
              </div>
            )}
          </div>
        </section>
      )}

      <section className="card">
        <h2 style={{ marginTop: 0, fontSize: "1.1rem" }}>Tenant Audit Trail ({history.length})</h2>
        <div style={{ overflowX: "auto" }}>
          <table style={{ width: "100%", borderCollapse: "collapse", fontSize: "0.88rem" }}>
            <thead>
              <tr style={{ textAlign: "left", borderBottom: "1px solid var(--border)" }}>
                <th style={{ padding: "0.5rem" }}>Thread</th>
                <th style={{ padding: "0.5rem" }}>File</th>
                <th style={{ padding: "0.5rem" }}>Vendor</th>
                <th style={{ padding: "0.5rem" }}>Risk</th>
                <th style={{ padding: "0.5rem" }}>Decision</th>
              </tr>
            </thead>
            <tbody>
              {history.map((run) => (
                <tr
                  key={run.thread_id}
                  style={{ borderBottom: "1px solid var(--border)", cursor: "pointer" }}
                  onClick={() => {
                    setActiveThreadId(run.thread_id);
                    void loadThread(run.thread_id, token);
                  }}
                >
                  <td style={{ padding: "0.5rem" }}>
                    <code>{run.thread_id}</code>
                  </td>
                  <td style={{ padding: "0.5rem" }}>{run.filename}</td>
                  <td style={{ padding: "0.5rem" }}>{run.vendor_name || "—"}</td>
                  <td style={{ padding: "0.5rem" }}>
                    <span className={`badge badge-${run.risk_level}`}>{run.risk_level}</span>
                  </td>
                  <td style={{ padding: "0.5rem" }}>
                    <span className={`badge badge-${run.final_decision}`}>{run.final_decision}</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </main>
  );
}
