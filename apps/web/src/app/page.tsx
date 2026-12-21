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

const paths = {
  "desk": "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
  "history": "M3 11a9 9 0 1 1 2 7 M3 5v6h6 M12 7v5l3 2",
  "pos": "M9 5H5v16h14V5h-4 M9 3h6v4H9z M9 12h6 M9 16h4",
  "file": "M5 3h9l5 5v13H5z M14 3v6h5 M9 13h6 M9 17h4",
  "clock": "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M12 7v5l3 2",
  "check": "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M8 12l3 3 5-6",
  "reject": "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M9 9l6 6 M15 9l-6 6",
  "arrow": "M9 6l6 6-6 6",
  "down": "M6 9l6 6 6-6",
  "upload": "M12 16V3 M6 9l6-6 6 6 M4 15v5h16v-5",
  "shield": "M12 2 3 6v5q0 7 9 11 9-4 9-11V6z M8 12l3 3 5-6"
};

function Icon({ name }: { name: keyof typeof paths }) {
  return (
    <svg aria-hidden="true" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <path d={paths[name]} />
    </svg>
  );
}

const tabs = { desk: "Audit desk", history: "Audit history", pos: "Purchase orders" };

export default function InvoiceAuditorPage() {
  const [role, setRole] = useState<Role>("AP_CLERK");
  const [email, setEmail] = useState<string>("clerk@acme.local");
  const [token, setToken] = useState<string>("");
  const [health, setHealth] = useState<HealthReady | null>(null);
  const [connState, setConnState] = useState<"connecting" | "online" | "error">("connecting");
  const [authError, setAuthError] = useState<string>("");

  const [showAll, setShowAll] = useState(false);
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
    setToken("");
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
    setDetail(null);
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
    setBusy(true);
    setActionError("");
    try {
      const resp = await fetch(`/samples/${encodeURIComponent(sampleFilename)}`);
      if (!resp.ok) throw new Error(`Could not load sample ${sampleFilename}`);
      const blob = await resp.blob();
      const sampleFile = new File([blob], sampleFilename, { type: "application/pdf" });
      await runAuditWithFile(sampleFile);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Sample load failed");
    } finally {
      setBusy(false);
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
      if (statusFilter === "APPROVED") {
        if (r.final_decision !== "AUTO_APPROVED" && r.final_decision !== "HUMAN_APPROVED") return false;
      } else if (statusFilter !== "ALL" && r.final_decision !== statusFilter) return false;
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

  const metrics = [
    ["Total audits", kpis.total, "ALL", "file"],
    ["Needs review", kpis.pending, "PENDING_REVIEW", "clock"],
    ["Approved", kpis.approved, "APPROVED", "check"],
    ["Rejected", kpis.rejected, "REJECTED", "reject"],
  ] as const;

  function chooseFile(file?: File) {
    if (!file || busy || !activeRoleMeta.canUpload) return;
    const valid = /\.(pdf|png|jpe?g|webp)$/i.test(file.name) && file.size <= 20 * 1024 * 1024;
    setSelectedFile(valid ? file : null);
    setActionError(valid ? "" : "Choose a PDF, PNG, JPG or WebP file up to 20 MB.");
  }

  return (
    <main>
      <header>
        <div className="container topbar">
          <div className="brand"><Icon name="shield" />InvoiceGuard</div>
          <nav aria-label="Main">
            {(Object.keys(tabs) as MainTab[]).map(key => (
              <button key={key} aria-current={mainTab === key ? "page" : undefined} onClick={() => setMainTab(key)}>
                <Icon name={key} />{tabs[key]}
              </button>
            ))}
          </nav>
          <details className="account">
            <summary><span className="avatar">{role === "AP_CLERK" ? "AP" : activeRoleMeta.label.split(" ").map(word => word[0]).join("")}</span>{activeRoleMeta.label}<Icon name="down" /></summary>
            <div className="card">
              <label>Role
                <select value={role} disabled={busy || connState === "connecting"} onChange={e => handleRoleChange(e.target.value as Role)}>
                  {ROLE_CATALOG.map(r => <option key={r.value} value={r.value}>{r.label}</option>)}
                </select>
              </label>
              <label>Email
                <input type="email" value={email} disabled={busy} onChange={e => setEmail(e.target.value)} onBlur={() => void refreshSession(role, email)} />
              </label>
              <strong>{activeRoleMeta.limitLabel}</strong>
              <p>{activeRoleMeta.summary}</p>
            </div>
          </details>
        </div>
      </header>
      <div className="container content">
        <div className="heading">
          <h1>{tabs[mainTab]}</h1>
          <div className="connection" role="status" title={authError}>
            <i className={connState} />
            {connState === "online" ? (health?.mode === "live" ? "Connected" : health ? "Demo mode" : "Online") :
              connState === "connecting" ? "Connecting…" : <>Service offline <button onClick={() => void refreshSession(role, email)}>Retry</button></>}
          </div>
        </div>
        {mainTab === "desk" && (
          <>
            <section className="metrics" aria-label="Audit totals">
              {metrics.map(([label, count, filter, icon]) => (
                <button className="card metric" key={filter} onClick={() => {
                  setStatusFilter(filter);
                  setSearchQuery("");
                  setMainTab("history");
                }}>
                  <span>{label}</span>
                  <strong>{connState === "online" ? count : "—"}</strong>
                  <span className={"tile " + icon}><Icon name={icon} /></span>
                </button>
              ))}
            </section>

            {!detail && !busy && (
              <div className="intake">
                <section className="card upload">
                  <h2>Upload invoice</h2>
                  <p>{activeRoleMeta.canUpload ? "Check totals, purchase orders and policy compliance." : "Your role is read-only. Switch roles to upload an invoice."}</p>
                  <div className={isDragging ? "dropzone dragging" : "dropzone"}
                    onDragOver={e => { e.preventDefault(); setIsDragging(true); }}
                    onDragLeave={() => setIsDragging(false)}
                    onDrop={e => { e.preventDefault(); setIsDragging(false); chooseFile(e.dataTransfer.files[0]); }}>
                    <input hidden type="file" ref={fileInputRef} accept=".pdf,.png,.jpg,.jpeg,.webp"
                      onChange={e => { chooseFile(e.target.files?.[0]); e.target.value = ""; }} />
                    <svg className="art" viewBox="0 0 148 96" aria-hidden="true">
                      <g fill="#e4dfff" stroke="#b6a8fa" strokeWidth="1.5">
                        <rect x="35" y="19" width="50" height="61" rx="6" transform="rotate(-17 60 50)" />
                        <rect x="64" y="19" width="50" height="61" rx="6" transform="rotate(17 89 50)" />
                      </g>
                      <g stroke="#8268ef" strokeWidth="2" strokeLinejoin="round" strokeLinecap="round">
                        <path fill="white" d="M52 76V14q0-5 5-5h30l15 15v52q0 5-5 5H57q-5 0-5-5Z"/>
                        <path fill="#e4dfff" d="M87 9v15h15"/>
                        <path stroke="#b6a8fa" strokeWidth="3" d="M63 32h21M63 41h28M63 50h13"/>
                        <path d="M22 21h8m-4-4v8m95 39h8m-4-4v8M117 7v10m-5-5h10"/>
                      </g>
                      <circle cx="91" cy="73" r="20" fill="#6846e8" stroke="white" strokeWidth="3"/>
                      <path d="M91 81V65m-7 7 7-7 7 7" stroke="white" strokeWidth="2.5" fill="none" strokeLinecap="round" strokeLinejoin="round"/>
                    </svg>
                    <strong>{selectedFile ? selectedFile.name : "Drag and drop your invoice here"}</strong>
                    <small>{selectedFile ? (selectedFile.size / 1024).toFixed(1) + " KB" : "PDF, PNG, JPG or WebP · Up to 20 MB"}</small>
                    <div className="actions">
                      <button className={selectedFile ? "btn" : "btn btn-primary"} disabled={!activeRoleMeta.canUpload} onClick={() => fileInputRef.current?.click()}>
                        {!selectedFile && <Icon name="upload" />}{selectedFile ? "Change file" : "Browse files"}
                      </button>
                      {selectedFile && <button className="btn btn-primary" disabled={!token || !activeRoleMeta.canUpload} onClick={() => void runAuditWithFile(selectedFile)}>Run audit</button>}
                    </div>
                  </div>
                </section>
                <section className="card samples">
                  <h2>Sample invoices</h2>
                  <p>Choose a sample to run an audit.</p>
                  {SAMPLE_INVOICES.slice(0, showAll ? undefined : 4).map((s, i) => (
                    <button className="sample" key={s.filename} title={s.hint} disabled={!token || !activeRoleMeta.canUpload}
                      onClick={() => void handleSampleRun(s.filename)}>
                      <span className="tile"><Icon name="file" /></span>
                      {["Clean invoice", "Incorrect total", "Policy violation", "Duplicate invoice", "Unknown vendor", "Two-page invoice", "Over-budget order"][i]}
                      <Icon name="arrow" />
                    </button>
                  ))}
                  <button className="expand" aria-expanded={showAll} onClick={() => setShowAll(!showAll)}>
                    {showAll ? "Show fewer" : "View all " + SAMPLE_INVOICES.length + " samples"} <Icon name="down" />
                  </button>
                </section>
              </div>
            )}
            {(busy || detail) && (
              <section className="card progress">
                <div className="heading">
                  <h2>{busy ? "Processing invoice…" : "Audit results"}</h2>
                  <button className="btn btn-primary" disabled={busy} onClick={() => {
                    setDetail(null);
                    setSelectedFile(null);
                    setActionError("");
                    setEvents([]);
                    updatePreviewUrl("");
                  }}>New audit</button>
                </div>
                <WorkflowBanner events={events} busy={busy} detailStatus={detail?.status} detailTraces={detail?.state?.node_trace} />
              </section>
            )}
            {actionError && !detail && <div role="alert" className="alert alert-err">{actionError}</div>}
            {detail && (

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
                Invoices ({filteredHistory.length})
              </h2>
              <p style={{ margin: "0.25rem 0 0", color: "var(--muted)", fontSize: "0.84rem" }}>
                Select an invoice to see the document, checks and decision.
              </p>
            </div>
            <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap" }}>
              <input
                aria-label="Search audits"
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
                <option value="APPROVED">All approved</option>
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
                      {history.length ? "No matches. Try another search or filter." : "No audits yet. Start one from the audit desk."}
                    </td>
                  </tr>
                ) : (
                  filteredHistory.map((run) => (
                    <tr
                      key={run.thread_id}
                      className={`clickable-row ${run.thread_id === activeThreadId ? "selected-row" : ""}`}
                      onClick={() => {
                        if (busy || !token) return;
                        setEvents([]);
                        setDetail(null);
                        setSelectedFile(null);
                        setMainTab("desk");
                        setBusy(true);
                        void loadThread(run.thread_id, token)
                          .catch(() => setActionError("Could not open this invoice. Try again from audit history."))
                          .finally(() => setBusy(false));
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
      </div>
    </main>
  );
}
