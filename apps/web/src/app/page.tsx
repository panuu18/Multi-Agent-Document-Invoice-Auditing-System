"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AuditDetailPanel } from "@/components/AuditDetailPanel";
import { PurchaseOrdersPanel } from "@/components/PurchaseOrdersPanel";
import { WorkflowBanner } from "@/components/WorkflowBanner";
import {
  AuditDetailResponse,
  AuditRunSummary,
  AuditStreamEvent,
  fetchAuditDetail,
  fetchAuditHistory,
  fetchHealth,
  fetchPageBlobUrl,
  fetchPurchaseOrders,
  formatDecisionLabel,
  formatMoney,
  HealthReady,
  issueDevToken,
  PurchaseOrderSummary,
  resumeAudit,
  Role,
  ROLE_CATALOG,
  SAMPLE_INVOICES,
  streamAuditUpload,
} from "@/lib/api";

type MainTab = "desk" | "history" | "pos";

export default function InvoiceAuditorPage() {
  const [role, setRole] = useState<Role>("AP_CLERK");
  const [email, setEmail] = useState<string>("clerk@acme.local");
  const [token, setToken] = useState<string>("");
  const [health, setHealth] = useState<HealthReady | null>(null);
  const [connState, setConnState] = useState<"connecting" | "online" | "error">("connecting");
  const [authError, setAuthError] = useState<string>("");

  const [mainTab, setMainTab] = useState<MainTab>("desk");
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [isDragging, setIsDragging] = useState<boolean>(false);
  const [events, setEvents] = useState<AuditStreamEvent[]>([]);
  const [activeThreadId, setActiveThreadId] = useState<string>("");
  const [detail, setDetail] = useState<AuditDetailResponse | null>(null);
  const [pageNum, setPageNum] = useState<number>(1);
  const [previewUrl, setPreviewUrl] = useState<string>("");
  const [history, setHistory] = useState<AuditRunSummary[]>([]);
  const [purchaseOrders, setPurchaseOrders] = useState<PurchaseOrderSummary[]>([]);
  const [statusFilter, setStatusFilter] = useState<string>("ALL");
  const [searchQuery, setSearchQuery] = useState<string>("");
  const [notes, setNotes] = useState<string>(
    "Verified invoice details, PO balance, and supporting documents."
  );
  const [actionError, setActionError] = useState<string>("");
  const [busy, setBusy] = useState<boolean>(false);

  const previewUrlRef = useRef<string>("");
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const updatePreviewUrl = useCallback((nextUrl: string) => {
    if (previewUrlRef.current && previewUrlRef.current.startsWith("blob:")) {
      URL.revokeObjectURL(previewUrlRef.current);
    }
    previewUrlRef.current = nextUrl;
    setPreviewUrl(nextUrl);
  }, []);

  useEffect(() => {
    return () => {
      if (previewUrlRef.current && previewUrlRef.current.startsWith("blob:")) {
        URL.revokeObjectURL(previewUrlRef.current);
      }
    };
  }, []);

  const refreshSession = useCallback(async (nextRole: Role, nextEmail: string) => {
    setConnState("connecting");
    setAuthError("");
    try {
      const [h, jwt] = await Promise.all([
        fetchHealth().catch(() => null),
        issueDevToken(nextRole, nextEmail),
      ]);
      if (h) setHealth(h);
      setToken(jwt);
      setConnState("online");
      const [runs, pos] = await Promise.all([
        fetchAuditHistory(jwt),
        fetchPurchaseOrders(jwt).catch(() => []),
      ]);
      setHistory(runs);
      setPurchaseOrders(pos);
      return jwt;
    } catch (err) {
      setConnState("error");
      setAuthError(
        err instanceof Error
          ? err.message
          : "Backend API unreachable — if hosted on Render free tier, wait ~30s and click Retry."
      );
      return "";
    }
  }, []);

  useEffect(() => {
    void refreshSession(role, email);
    // Initial session bootstrap only
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const loadThread = useCallback(
    async (threadId: string, activeToken: string, requestedPage = 1) => {
      setActionError("");
      const d = await fetchAuditDetail(activeToken, threadId);
      setDetail(d);
      setActiveThreadId(threadId);
      setPageNum(requestedPage);
      try {
        const url = await fetchPageBlobUrl(activeToken, threadId, requestedPage);
        updatePreviewUrl(url);
      } catch {
        updatePreviewUrl("");
      }
      const [runs, pos] = await Promise.all([
        fetchAuditHistory(activeToken),
        fetchPurchaseOrders(activeToken).catch(() => []),
      ]);
      setHistory(runs);
      setPurchaseOrders(pos);
    },
    [updatePreviewUrl]
  );

  async function runAuditWithFile(fileToAudit: File) {
    if (!token) return;
    setSelectedFile(fileToAudit);
    setMainTab("desk");
    setBusy(true);
    setActionError("");
    setEvents([]);
    try {
      const terminal = await streamAuditUpload(token, fileToAudit, (ev) => {
        setEvents((prev) => [...prev, ev]);
      });
      if (terminal?.event === "error") {
        setActionError(terminal.detail || "Audit execution failed.");
      } else if (terminal?.thread_id) {
        await loadThread(terminal.thread_id, token, 1);
      }
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Upload failed");
    } finally {
      setBusy(false);
    }
  }

  async function handleSampleRun(sampleFilename: string) {
    if (busy || !token) return;
    setActionError("");
    try {
      const resp = await fetch(`/samples/${encodeURIComponent(sampleFilename)}`);
      if (!resp.ok) throw new Error(`Could not load sample ${sampleFilename}`);
      const blob = await resp.blob();
      const sampleFile = new File([blob], sampleFilename, { type: "application/pdf" });
      await runAuditWithFile(sampleFile);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Sample load failed");
    }
  }

  async function handlePageChange(nextPage: number) {
    if (!activeThreadId || !token) return;
    setPageNum(nextPage);
    try {
      const url = await fetchPageBlobUrl(token, activeThreadId, nextPage);
      updatePreviewUrl(url);
    } catch {
      updatePreviewUrl("");
    }
  }

  async function handleDecision(decision: "APPROVE" | "REJECT") {
    if (!activeThreadId || !token) return;
    setBusy(true);
    setActionError("");
    try {
      await resumeAudit(token, activeThreadId, decision, notes.trim() || decision);
      await loadThread(activeThreadId, token, pageNum);
      const pos = await fetchPurchaseOrders(token).catch(() => []);
      setPurchaseOrders(pos);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Resume failed");
    } finally {
      setBusy(false);
    }
  }

  function handleRoleChange(nextRole: Role, customEmail?: string) {
    const meta = ROLE_CATALOG.find((r) => r.value === nextRole) ?? ROLE_CATALOG[0];
    const nextEmail = customEmail ?? meta.defaultEmail;
    setRole(nextRole);
    setEmail(nextEmail);
    setActionError("");
    void refreshSession(nextRole, nextEmail);
  }

  const activeRoleMeta = ROLE_CATALOG.find((r) => r.value === role) ?? ROLE_CATALOG[0];

  const kpis = useMemo(() => {
    const total = history.length;
    const pending = history.filter((r) => r.final_decision === "PENDING_REVIEW").length;
    const approved = history.filter(
      (r) => r.final_decision === "AUTO_APPROVED" || r.final_decision === "HUMAN_APPROVED"
    ).length;
    const rejected = history.filter((r) => r.final_decision === "REJECTED").length;
    return { total, pending, approved, rejected };
  }, [history]);

  const filteredHistory = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return history.filter((r) => {
      if (statusFilter !== "ALL" && r.final_decision !== statusFilter) return false;
      if (!q) return true;
      return (
        r.filename.toLowerCase().includes(q) ||
        (r.vendor_name ?? "").toLowerCase().includes(q) ||
        (r.invoice_id ?? "").toLowerCase().includes(q) ||
        (r.po_number ?? "").toLowerCase().includes(q) ||
        r.thread_id.toLowerCase().includes(q)
      );
    });
  }, [history, statusFilter, searchQuery]);

  return (
    <main className="container">
      {/* Top Application Header */}
      <header className="card" style={{ marginBottom: "1.15rem" }}>
        <div className="topbar">
          <div className="brand-row">
            <div className="brand-icon" aria-hidden="true">
              IG
            </div>
            <div>
              <div style={{ display: "flex", alignItems: "center", gap: "0.65rem", flexWrap: "wrap" }}>
                <h1 style={{ margin: 0, fontSize: "1.35rem", letterSpacing: "-0.01em" }}>
                  InvoiceGuard AI — Multi-Agent AP Auditing
                </h1>
                <span className="status-pill">
                  <span
                    className={`status-dot ${
                      connState === "online"
                        ? "dot-ok"
                        : connState === "connecting"
                          ? "dot-warn"
                          : "dot-err"
                    }`}
                  />
                  {connState === "online" && health
                    ? `${health.mode === "live" ? "Live Gemini Vision" : "Demo Mode"} · ${health.index_engine.toUpperCase()} (${health.policy_chunks} rules)`
                    : connState === "connecting"
                      ? "Connecting to Audit API..."
                      : "API Unreachable"}
                </span>
              </div>
              <p style={{ margin: "0.28rem 0 0", color: "var(--muted)", fontSize: "0.86rem" }}>
                Automated Vision extraction, deterministic Python math, 3-way PO/GRN matching, Policy
                RAG, and Human-in-the-Loop governance.
              </p>
            </div>
          </div>

          {/* Role Switcher with Plain-English Explanation */}
          <div style={{ display: "flex", flexDirection: "column", alignItems: "flex-end", gap: "0.35rem" }}>
            <div style={{ display: "flex", gap: "0.5rem", alignItems: "center", flexWrap: "wrap" }}>
              <label htmlFor="role-select" style={{ fontSize: "0.78rem", color: "var(--muted)", fontWeight: 600 }}>
                Role:
              </label>
              <select
                id="role-select"
                aria-label="Active Governance Role"
                value={role}
                onChange={(e) => handleRoleChange(e.target.value as Role)}
              >
                {ROLE_CATALOG.map((r) => (
                  <option key={r.value} value={r.value}>
                    {r.label} ({r.value})
                  </option>
                ))}
              </select>
              <input
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                onBlur={() => void refreshSession(role, email)}
                aria-label="Actor Email"
                style={{ width: "175px" }}
              />
            </div>
            <div style={{ fontSize: "0.75rem", color: "var(--muted)" }}>
              <strong style={{ color: "#93c5fd" }}>{activeRoleMeta.limitLabel}</strong> — {activeRoleMeta.summary}
            </div>
          </div>
        </div>

        {authError && (
          <div
            className="alert alert-err"
            style={{
              marginTop: "0.85rem",
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              gap: "0.75rem",
              flexWrap: "wrap",
            }}
          >
            <span>{authError}</span>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => void refreshSession(role, email)}
            >
              Retry Connection
            </button>
          </div>
        )}
      </header>

      {/* Executive KPI Strip */}
      <section className="kpi-grid" aria-label="Audit Summary Metrics">
        <div
          className="kpi-card clickable"
          onClick={() => {
            setStatusFilter("ALL");
            setMainTab("history");
          }}
        >
          <span className="kpi-label">Total Audited</span>
          <span className="kpi-value">{kpis.total}</span>
          <span className="kpi-hint">All processed documents</span>
        </div>
        <div
          className="kpi-card clickable"
          onClick={() => {
            setStatusFilter("PENDING_REVIEW");
            setMainTab("history");
          }}
          style={kpis.pending > 0 ? { borderColor: "rgba(245, 158, 11, 0.45)" } : undefined}
        >
          <span className="kpi-label">Needs Human Review</span>
          <span className="kpi-value" style={{ color: kpis.pending > 0 ? "#fcd34d" : undefined }}>
            {kpis.pending}
          </span>
          <span className="kpi-hint">Paused HIGH-risk exceptions</span>
        </div>
        <div
          className="kpi-card clickable"
          onClick={() => {
            setStatusFilter("AUTO_APPROVED");
            setMainTab("history");
          }}
        >
          <span className="kpi-label">Approved for Payment</span>
          <span className="kpi-value" style={{ color: "#6ee7b7" }}>
            {kpis.approved}
          </span>
          <span className="kpi-hint">Auto + Finance approved</span>
        </div>
        <div
          className="kpi-card clickable"
          onClick={() => {
            setStatusFilter("REJECTED");
            setMainTab("history");
          }}
        >
          <span className="kpi-label">Rejected / Blocked</span>
          <span className="kpi-value" style={{ color: kpis.rejected > 0 ? "#fca5a5" : undefined }}>
            {kpis.rejected}
          </span>
          <span className="kpi-hint">Held by reviewer decision</span>
        </div>
      </section>

      {/* Main Navigation Tabs */}
      <nav className="nav-tabs" aria-label="Primary Workspace Sections">
        <button
          type="button"
          className={`nav-tab ${mainTab === "desk" ? "active" : ""}`}
          onClick={() => setMainTab("desk")}
        >
          Audit Desk
        </button>
        <button
          type="button"
          className={`nav-tab ${mainTab === "history" ? "active" : ""}`}
          onClick={() => setMainTab("history")}
        >
          Review Queue &amp; Ledger ({history.length})
          {kpis.pending > 0 && (
            <span className="badge badge-PENDING_REVIEW">{kpis.pending} Pending</span>
          )}
        </button>
        <button
          type="button"
          className={`nav-tab ${mainTab === "pos" ? "active" : ""}`}
          onClick={() => setMainTab("pos")}
        >
          Approved POs &amp; Policy Rules ({purchaseOrders.length})
        </button>
      </nav>

      {/* Tab 1: Audit Desk */}
      {mainTab === "desk" && (
        <>
          <section className="card" style={{ marginBottom: "1.25rem" }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.75rem", flexWrap: "wrap", marginBottom: "0.85rem" }}>
              <div>
                <h2 style={{ margin: 0, fontSize: "1.08rem" }}>
                  1. Submit Invoice or Test a Sample Document
                </h2>
                <p style={{ margin: "0.2rem 0 0", fontSize: "0.84rem", color: "var(--muted)" }}>
                  Upload any PDF or image invoice (up to 20 MB), or launch a sample scenario below to watch
                  each agent evaluate it live.
                </p>
              </div>
              {!activeRoleMeta.canUpload && (
                <span className="badge badge-WARN">Read-Only Role Cannot Upload</span>
              )}
            </div>

            <div
              className={`dropzone ${isDragging ? "dragging" : ""}`}
              onDragOver={(e) => {
                e.preventDefault();
                setIsDragging(true);
              }}
              onDragLeave={() => setIsDragging(false)}
              onDrop={(e) => {
                e.preventDefault();
                setIsDragging(false);
                const dropped = e.dataTransfer.files?.[0];
                if (dropped) setSelectedFile(dropped);
              }}
            >
              <div style={{ display: "flex", gap: "0.85rem", alignItems: "center", flexWrap: "wrap" }}>
                <input
                  ref={fileInputRef}
                  type="file"
                  accept=".pdf,.png,.jpg,.jpeg,.webp"
                  onChange={(e) => setSelectedFile(e.target.files?.[0] ?? null)}
                  style={{ display: "none" }}
                />
                <button
                  type="button"
                  className="btn"
                  disabled={!activeRoleMeta.canUpload || busy}
                  onClick={() => fileInputRef.current?.click()}
                >
                  Choose PDF / Image
                </button>
                <div>
                  <div style={{ fontWeight: 600, fontSize: "0.9rem" }}>
                    {selectedFile ? selectedFile.name : "Drag & drop an invoice PDF, PNG, JPG, or WEBP here"}
                  </div>
                  <div style={{ fontSize: "0.78rem", color: "var(--muted)" }}>
                    {selectedFile
                      ? `${(selectedFile.size / 1024).toFixed(1)} KB ready to audit`
                      : "Verified via magic-byte header inspection (blocks spoofed executables)"}
                  </div>
                </div>
              </div>

              <button
                type="button"
                className="btn btn-primary"
                disabled={!selectedFile || !token || busy || !activeRoleMeta.canUpload}
                onClick={() => selectedFile && void runAuditWithFile(selectedFile)}
              >
                {busy ? "Running 4-Agent Audit..." : "Run Multi-Agent Audit"}
              </button>
            </div>

            {/* One-Click Sample Invoices */}
            <div style={{ marginTop: "0.9rem" }}>
              <div style={{ fontSize: "0.76rem", fontWeight: 700, color: "var(--muted)", textTransform: "uppercase", letterSpacing: "0.04em" }}>
                One-Click Test Scenarios (Runs Live Pipeline)
              </div>
              <div className="sample-grid">
                {SAMPLE_INVOICES.map((s) => (
                  <button
                    key={s.filename}
                    type="button"
                    className="sample-chip"
                    title={s.hint}
                    disabled={!token || busy || !activeRoleMeta.canUpload}
                    onClick={() => void handleSampleRun(s.filename)}
                  >
                    <span
                      className={`badge badge-${s.expectedBadge}`}
                      style={{ padding: "0.1rem 0.42rem", fontSize: "0.66rem" }}
                    >
                      {s.expectedBadge}
                    </span>
                    <span>{s.label}</span>
                  </button>
                ))}
              </div>
            </div>

            {/* Live Multi-Agent Pipeline Tracker */}
            <div style={{ marginTop: "1rem" }}>
              <WorkflowBanner
                events={events}
                busy={busy}
                detailStatus={detail?.status}
                detailTraces={detail?.state?.node_trace}
              />
            </div>

            {actionError && !detail && (
              <div className="alert alert-err" style={{ marginTop: "0.85rem" }}>
                {actionError}
              </div>
            )}
          </section>

          {detail ? (
            <AuditDetailPanel
              detail={detail}
              previewUrl={previewUrl}
              pageNum={pageNum}
              onPageChange={(nextPage) => void handlePageChange(nextPage)}
              activeRole={role}
              activeEmail={email}
              busy={busy}
              notes={notes}
              onNotesChange={setNotes}
              onDecision={(dec) => void handleDecision(dec)}
              onQuickSwitchRole={(nextRole, nextEmail) => handleRoleChange(nextRole, nextEmail)}
              actionError={actionError}
            />
          ) : (
            <section className="card" style={{ textAlign: "center", padding: "2rem 1.25rem" }}>
              <h3 style={{ margin: "0 0 0.4rem", fontSize: "1.05rem" }}>
                Ready to Audit Your First Document
              </h3>
              <p style={{ margin: "0 auto", maxWidth: "600px", color: "var(--muted)", fontSize: "0.88rem", lineHeight: 1.5 }}>
                Pick one of the sample scenarios above (such as <strong>Clean Cloud Invoice</strong> or{" "}
                <strong>Math Overcharge</strong>), upload your own invoice PDF, or click any past audit in{" "}
                <strong>Review Queue &amp; Ledger</strong> to inspect its extracted line items, math proof,
                3-way PO check, and Human-in-the-Loop approval controls.
              </p>
            </section>
          )}
        </>
      )}

      {/* Tab 2: Review Queue & History */}
      {mainTab === "history" && (
        <section className="card">
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              gap: "0.75rem",
              flexWrap: "wrap",
              marginBottom: "1rem",
            }}
          >
            <div>
              <h2 style={{ margin: 0, fontSize: "1.1rem" }}>
                Review Queue &amp; Audit Ledger ({filteredHistory.length})
              </h2>
              <p style={{ margin: "0.25rem 0 0", color: "var(--muted)", fontSize: "0.84rem" }}>
                Click any row to open its full side-by-side document preview, math proof, and approval gate.
              </p>
            </div>
            <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap" }}>
              <input
                placeholder="Search vendor, invoice #, PO, file..."
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                style={{ minWidth: "220px" }}
              />
              <select
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value)}
                aria-label="Filter by audit status"
              >
                <option value="ALL">All Decisions</option>
                <option value="PENDING_REVIEW">Needs Human Review</option>
                <option value="AUTO_APPROVED">Auto-Approved</option>
                <option value="HUMAN_APPROVED">Approved by Reviewer</option>
                <option value="REJECTED">Rejected</option>
              </select>
            </div>
          </div>

          <div style={{ overflowX: "auto" }}>
            <table className="data-table">
              <thead>
                <tr>
                  <th>Invoice / Vendor</th>
                  <th>Document</th>
                  <th>PO #</th>
                  <th style={{ textAlign: "right" }}>Amount</th>
                  <th>Risk</th>
                  <th>Status</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {filteredHistory.length === 0 ? (
                  <tr>
                    <td colSpan={7} style={{ textAlign: "center", padding: "2rem", color: "var(--muted)" }}>
                      No matching audit runs yet. Submit an invoice on the Audit Desk tab.
                    </td>
                  </tr>
                ) : (
                  filteredHistory.map((run) => (
                    <tr
                      key={run.thread_id}
                      className={`clickable-row ${run.thread_id === activeThreadId ? "selected-row" : ""}`}
                      onClick={() => {
                        setMainTab("desk");
                        void loadThread(run.thread_id, token, 1);
                      }}
                    >
                      <td>
                        <div style={{ fontWeight: 700 }}>{run.vendor_name || "Unverified Vendor"}</div>
                        <div className="mono" style={{ fontSize: "0.75rem", color: "var(--muted)", whiteSpace: "nowrap" }}>
                          {run.invoice_id || run.thread_id}
                        </div>
                      </td>
                      <td>
                        <div>{run.filename}</div>
                        <div className="mono" style={{ fontSize: "0.72rem", color: "var(--muted)" }}>
                          by {run.created_by || "system"}
                        </div>
                      </td>
                      <td className="mono">{run.po_number || "—"}</td>
                      <td className="mono" style={{ textAlign: "right", fontWeight: 700 }}>
                        {run.total_amount ? formatMoney(run.total_amount) : "—"}
                      </td>
                      <td>
                        <span className={`badge badge-${run.risk_level}`}>{run.risk_level}</span>
                      </td>
                      <td>
                        <span className={`badge badge-${run.final_decision}`}>
                          {formatDecisionLabel(run.final_decision)}
                        </span>
                      </td>
                      <td>
                        <button
                          type="button"
                          className={`btn btn-sm ${
                            run.final_decision === "PENDING_REVIEW" ? "btn-primary" : ""
                          }`}
                        >
                          {run.final_decision === "PENDING_REVIEW" ? "Review & Decide" : "Inspect"}
                        </button>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {/* Tab 3: POs & Policy Rules */}
      {mainTab === "pos" && <PurchaseOrdersPanel purchaseOrders={purchaseOrders} />}
    </main>
  );
}
