"use client";

import React, { useEffect, useState } from "react";
import {
  AuditDetailResponse,
  DuplicateCheckResult,
  ExtractedInvoice,
  formatDecisionLabel,
  formatMoney,
  formatNodeMeta,
  formatTrigger,
  getActorId,
  HumanDecision,
  MathCheckResult,
  NodeTraceEntry,
  PolicyCheckResult,
  POMatchResult,
  RiskAssessment,
  Role,
  ROLE_CATALOG,
} from "@/lib/api";

interface AuditDetailPanelProps {
  detail: AuditDetailResponse;
  previewUrl: string;
  pageNum: number;
  onPageChange: (nextPage: number) => void;
  activeRole: Role;
  activeEmail: string;
  busy: boolean;
  notes: string;
  onNotesChange: (next: string) => void;
  onDecision: (decision: "APPROVE" | "REJECT") => void;
  onQuickSwitchRole: (role: Role, email: string) => void;
  actionError: string;
}

type DetailTab = "overview" | "math" | "compliance" | "trace";

export function AuditDetailPanel({
  detail,
  previewUrl,
  pageNum,
  onPageChange,
  activeRole,
  activeEmail,
  busy,
  notes,
  onNotesChange,
  onDecision,
  onQuickSwitchRole,
  actionError,
}: AuditDetailPanelProps) {
  const [subTab, setSubTab] = useState<DetailTab>("overview");

  useEffect(() => {
    setSubTab("overview");
  }, [detail.thread_id]);

  const stateObj = detail.state ?? {};
  const recordObj = detail.record ?? {};
  const reportObj = (stateObj.audit_report ?? recordObj.report ?? {}) as Record<string, unknown>;

  const extracted = (stateObj.extracted_invoice ??
    reportObj.extracted_invoice ??
    null) as ExtractedInvoice | null;
  const mathRes = (stateObj.math_result ??
    reportObj.math_check ??
    null) as MathCheckResult | null;
  const dupRes = (stateObj.duplicate_result ??
    reportObj.duplicate_check ??
    null) as DuplicateCheckResult | null;
  const poRes = (stateObj.po_match_result ??
    reportObj.po_match ??
    null) as POMatchResult | null;
  const policyRes = (stateObj.policy_result ??
    reportObj.policy_check ??
    null) as PolicyCheckResult | null;
  const riskObj = (stateObj.risk_assessment ?? {}) as RiskAssessment;
  const humanDecision = (stateObj.human_decision ??
    reportObj.human_decision ??
    null) as HumanDecision | null;
  const traces = (stateObj.node_trace ??
    (reportObj.node_trace as NodeTraceEntry[] | undefined) ??
    []) as NodeTraceEntry[];
  const usage = (stateObj.token_usage ??
    (reportObj.token_usage as Record<string, number> | undefined) ??
    {}) as Record<string, number>;

  const riskLevel = String(
    riskObj.risk_level ?? reportObj.risk_level ?? recordObj.risk_level ?? "HIGH"
  );
  const finalDecision = String(
    stateObj.final_decision ??
      reportObj.final_decision ??
      recordObj.final_decision ??
      (detail.status === "paused" ? "PENDING_REVIEW" : "AUTO_APPROVED")
  );
  const triggers =
    riskObj.hard_stop_triggers ??
    (reportObj.hard_stop_triggers as string[] | undefined) ??
    [];
  const rationale = String(
    riskObj.rationale ?? reportObj.summary ?? recordObj.summary ?? ""
  );
  const pageCount = Math.max(1, Number(stateObj.page_count ?? 1));
  const createdBy = String(stateObj.created_by ?? recordObj.created_by ?? "unknown");
  const filename = String(stateObj.filename ?? recordObj.filename ?? "invoice.pdf");
  const currency = extracted?.currency || "USD";
  const invoiceTotalNum = Number(String(extracted?.total ?? "0").replace(/[^0-9.-]/g, "")) || 0;

  const activeRoleMeta = ROLE_CATALOG.find((r) => r.value === activeRole) ?? ROLE_CATALOG[0];
  const actorId = getActorId(activeRole, activeEmail);
  const isSameUploader = actorId === createdBy;
  const exceedsReviewerLimit = activeRole === "FINANCE_REVIEWER" && invoiceTotalNum > 10000;
  const canSubmitDecision =
    activeRoleMeta.canReview && !isSameUploader && !exceedsReviewerLimit;

  const suggestedReviewerRole: Role = invoiceTotalNum > 10000 ? "VP_FINANCE" : "FINANCE_REVIEWER";
  const suggestedReviewerEmail =
    suggestedReviewerRole === "VP_FINANCE"
      ? "vp@acme.local"
      : isSameUploader && createdBy.includes("reviewer")
        ? "reviewer2@acme.local"
        : "reviewer@acme.local";

  return (
    <section className="workspace-split" style={{ marginBottom: "1.35rem" }}>
      {/* Left: Document Preview */}
      <div className="card">
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            gap: "0.75rem",
            marginBottom: "0.85rem",
            flexWrap: "wrap",
          }}
        >
          <div>
            <h3 style={{ margin: 0, fontSize: "1.02rem" }}>Invoice preview</h3>
            <div className="mono" style={{ fontSize: "0.76rem", color: "var(--muted)", marginTop: "0.2rem" }}>
              {filename} · Uploaded by {createdBy}
            </div>
          </div>
          {pageCount > 1 && (
            <div style={{ display: "flex", alignItems: "center", gap: "0.45rem" }}>
              <button
                className="btn btn-sm"
                disabled={pageNum <= 1}
                onClick={() => onPageChange(pageNum - 1)}
              >
                Prev
              </button>
              <span className="mono" style={{ fontSize: "0.78rem", color: "var(--text-soft)" }}>
                Page {pageNum} / {pageCount}
              </span>
              <button
                className="btn btn-sm"
                disabled={pageNum >= pageCount}
                onClick={() => onPageChange(pageNum + 1)}
              >
                Next
              </button>
            </div>
          )}
        </div>

        <div
          style={{
            background: "var(--bg)",
            border: "1px solid var(--border)",
            borderRadius: "10px",
            overflow: "hidden",
            minHeight: "360px",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
          }}
        >
          {previewUrl ? (
            <img
              src={previewUrl}
              alt={`${filename} page ${pageNum}`}
              style={{ width: "100%", height: "auto", display: "block" }}
            />
          ) : (
            <p style={{ color: "var(--muted)", padding: "2rem", textAlign: "center", fontSize: "0.88rem" }}>
              A preview is unavailable for this invoice.
            </p>
          )}
        </div>
        {stateObj.truncated && (
          <p style={{ fontSize: "0.76rem", color: "var(--amber)", marginTop: "0.55rem", marginBottom: 0 }}>
            Note: Large document truncated to {stateObj.pages_rendered} pages for Vision extraction.
          </p>
        )}
      </div>

      {/* Right: Executive Verdict + Verification Details */}
      <div className="card">
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "flex-start",
            gap: "0.75rem",
            flexWrap: "wrap",
            marginBottom: "0.85rem",
          }}
        >
          <div>
            <div style={{ display: "flex", gap: "0.5rem", alignItems: "center", flexWrap: "wrap" }}>
              <span className={`badge badge-${riskLevel}`}>{riskLevel} RISK</span>
              <span className={`badge badge-${finalDecision}`}>{formatDecisionLabel(finalDecision)}</span>
            </div>
            <h3 style={{ margin: "0.55rem 0 0", fontSize: "1.12rem" }}>
              {extracted?.vendor_name || "Unverified Document"}{" "}
              {extracted?.invoice_id ? (
                <span className="mono" style={{ color: "var(--muted)", fontWeight: 500, fontSize: "0.92rem" }}>
                  · {extracted.invoice_id}
                </span>
              ) : null}
            </h3>
          </div>
          <div style={{ textAlign: "right" }}>
            <div style={{ fontSize: "0.72rem", color: "var(--muted)", textTransform: "uppercase" }}>
              Invoice Total
            </div>
            <div className="mono" style={{ fontSize: "1.35rem", fontWeight: 800 }}>
              {extracted ? formatMoney(extracted.total, currency) : "—"}
            </div>
          </div>
        </div>

        {/* Verdict Rationale */}
        <div
          className={
            riskLevel === "HIGH"
              ? "alert alert-err"
              : riskLevel === "MEDIUM"
                ? "alert alert-warn"
                : "alert alert-ok"
          }
          style={{ marginBottom: "0.9rem" }}
        >
          <strong>Auditor Assessment:</strong> {rationale || "Audit completed."}
          {riskObj.recommended_action && (
            <div style={{ marginTop: "0.35rem", fontSize: "0.82rem", opacity: 0.92 }}>
              <strong>Recommended Action:</strong> {riskObj.recommended_action}
            </div>
          )}
        </div>

        {/* Hard-Stop Triggers Explained */}
        {triggers.length > 0 && (
          <div style={{ marginBottom: "1rem" }}>
            <div style={{ fontSize: "0.76rem", fontWeight: 700, color: "var(--muted)", textTransform: "uppercase", marginBottom: "0.45rem" }}>
              Why This Invoice Was Flagged ({triggers.length})
            </div>
            <div style={{ display: "grid", gap: "0.45rem" }}>
              {triggers.map((code) => {
                const info = formatTrigger(code);
                return (
                  <div
                    key={code}
                    className="card-subtle"
                    style={{
                      borderColor: "rgba(239, 68, 68, 0.32)",
                      padding: "0.55rem 0.75rem",
                      display: "flex",
                      justifyContent: "space-between",
                      alignItems: "center",
                      gap: "0.75rem",
                      flexWrap: "wrap",
                    }}
                  >
                    <div>
                      <div style={{ fontWeight: 700, fontSize: "0.85rem", color: "var(--crimson)" }}>
                        {info.label}
                      </div>
                      <div style={{ fontSize: "0.78rem", color: "var(--muted)" }}>{info.help}</div>
                    </div>
                    <code style={{ fontSize: "0.72rem", color: "var(--crimson)" }}>{code}</code>
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {/* Human-in-the-Loop Governance Gate */}
        {detail.status === "paused" && (
          <div
            className="card-subtle"
            style={{
              marginBottom: "1rem",
              borderColor: "rgba(245, 158, 11, 0.45)",
              background: "rgba(245, 158, 11, 0.06)",
            }}
          >
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.5rem", flexWrap: "wrap" }}>
              <strong style={{ color: "var(--amber)", fontSize: "0.94rem" }}>
                Reviewer approval required
              </strong>
              <span className="badge badge-PENDING_REVIEW">Awaiting decision</span>
            </div>
            <p style={{ margin: "0.4rem 0 0.75rem", fontSize: "0.83rem", color: "var(--text-soft)", lineHeight: 1.45 }}>
              Payment is on hold until someone other than the uploader approves this invoice.
            </p>

            {!canSubmitDecision ? (
              <div className="alert alert-info" style={{ marginBottom: "0.75rem" }}>
                <div style={{ marginBottom: "0.55rem" }}>
                  {!activeRoleMeta.canReview
                    ? `Current role (${activeRoleMeta.label}) cannot approve or reject exceptions.`
                    : isSameUploader
                      ? `Separation of Duties blocked self-approval because ${activeEmail} (${activeRoleMeta.label}) uploaded this invoice.`
                      : `Invoice exceeds Finance Reviewer's $10,000 approval cap — VP Finance authority required.`}
                </div>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  onClick={() => onQuickSwitchRole(suggestedReviewerRole, suggestedReviewerEmail)}
                >
                  Switch to {suggestedReviewerRole === "VP_FINANCE" ? "VP Finance" : "Finance Reviewer"} ({suggestedReviewerEmail}) to Review
                </button>
              </div>
            ) : null}

            <label
              htmlFor="hitl-notes"
              style={{ display: "block", fontSize: "0.78rem", color: "var(--muted)", marginBottom: "0.35rem" }}
            >
              Review notes (saved to the audit record)
            </label>
            <textarea
              id="hitl-notes"
              rows={2}
              style={{ width: "100%", marginBottom: "0.7rem" }}
              value={notes}
              onChange={(e) => onNotesChange(e.target.value)}
            />
            <div style={{ display: "flex", gap: "0.65rem", flexWrap: "wrap", alignItems: "center" }}>
              <button
                type="button"
                className="btn btn-success"
                disabled={busy || !canSubmitDecision}
                onClick={() => onDecision("APPROVE")}
              >
                {busy ? "Recording..." : "Approve & Release"}
              </button>
              <button
                type="button"
                className="btn btn-danger"
                disabled={busy || !activeRoleMeta.canReview || isSameUploader}
                onClick={() => onDecision("REJECT")}
              >
                Reject Invoice
              </button>
              <span style={{ fontSize: "0.76rem", color: "var(--muted)" }}>
                Acting as <strong>{activeRoleMeta.label}</strong> ({activeEmail})
              </span>
            </div>
            {actionError && (
              <p style={{ color: "var(--crimson)", margin: "0.6rem 0 0", fontSize: "0.83rem" }}>
                {actionError}
              </p>
            )}
          </div>
        )}

        {/* Completed Human Sign-off Stamp */}
        {humanDecision && (
          <div className="alert alert-info" style={{ marginBottom: "1rem" }}>
            <strong>Human Decision Recorded:</strong> {humanDecision.decision} by{" "}
            <strong>{humanDecision.reviewer}</strong>{" "}
            {humanDecision.reviewer_role ? `(${humanDecision.reviewer_role})` : ""} — &ldquo;
            {humanDecision.notes}&rdquo;
          </div>
        )}

        {/* Sub-Navigation Tabs */}
        <div className="sub-tabs" role="group" aria-label="Audit details">
          <button
            type="button"
            className={`sub-tab ${subTab === "overview" ? "active" : ""}`}
            aria-pressed={subTab === "overview"}
            onClick={() => setSubTab("overview")}
          >
            Overview &amp; Line Items
          </button>
          <button
            type="button"
            className={`sub-tab ${subTab === "math" ? "active" : ""}`}
            aria-pressed={subTab === "math"}
            onClick={() => setSubTab("math")}
          >
            Math Check{" "}
            {mathRes ? (mathRes.passed ? "✓" : "✕") : ""}
          </button>
          <button
            type="button"
            className={`sub-tab ${subTab === "compliance" ? "active" : ""}`}
            aria-pressed={subTab === "compliance"}
            onClick={() => setSubTab("compliance")}
          >
            Compliance checks
          </button>
          <button
            type="button"
            className={`sub-tab ${subTab === "trace" ? "active" : ""}`}
            aria-pressed={subTab === "trace"}
            onClick={() => setSubTab("trace")}
          >
            Audit steps ({traces.length})
          </button>
        </div>

        {/* Sub-Tab 1: Overview & Line Items */}
        {subTab === "overview" && (
          <div>
            {stateObj.extraction_error && (
              <div className="alert alert-err" style={{ marginBottom: "0.85rem" }}>
                {stateObj.extraction_error}
              </div>
            )}
            {extracted ? (
              <>
                <div className="metric-grid" style={{ marginBottom: "0.95rem" }}>
                  <div className="metric-box">
                    <div className="metric-box-label">Vendor Name</div>
                    <div className="metric-box-val">{extracted.vendor_name || "—"}</div>
                  </div>
                  <div className="metric-box">
                    <div className="metric-box-label">Purchase Order</div>
                    <div className="metric-box-val mono">{extracted.po_number || "No PO Provided"}</div>
                  </div>
                  <div className="metric-box">
                    <div className="metric-box-label">Invoice Date</div>
                    <div className="metric-box-val mono">{extracted.invoice_date || "—"}</div>
                  </div>
                  <div className="metric-box">
                    <div className="metric-box-label">Subtotal / Tax / Ship / Disc</div>
                    <div className="metric-box-val mono" style={{ fontSize: "0.85rem" }}>
                      {formatMoney(extracted.subtotal, currency)} · Tax {formatMoney(extracted.tax, currency)}
                      {Number(extracted.shipping ?? 0) !== 0
                        ? ` · Ship ${formatMoney(extracted.shipping, currency)}`
                        : ""}
                      {Number(extracted.discount ?? 0) !== 0
                        ? ` · Disc -${formatMoney(extracted.discount, currency)}`
                        : ""}
                    </div>
                  </div>
                </div>

                {extracted.line_items && extracted.line_items.length > 0 ? (
                  <div style={{ overflowX: "auto" }}>
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>Line Item Description</th>
                          <th>Category</th>
                          <th style={{ textAlign: "right" }}>Qty</th>
                          <th style={{ textAlign: "right" }}>Unit Price</th>
                          <th style={{ textAlign: "right" }}>Line Total</th>
                        </tr>
                      </thead>
                      <tbody>
                        {extracted.line_items.map((item, i) => (
                          <tr key={i}>
                            <td>{item.description}</td>
                            <td>
                              <span className="badge badge-INFO">{item.category}</span>
                            </td>
                            <td className="mono" style={{ textAlign: "right" }}>
                              {item.quantity}
                            </td>
                            <td className="mono" style={{ textAlign: "right" }}>
                              {formatMoney(item.unit_price, currency)}
                            </td>
                            <td className="mono" style={{ textAlign: "right", fontWeight: 700 }}>
                              {formatMoney(item.line_total, currency)}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <p style={{ color: "var(--muted)", fontSize: "0.86rem" }}>
                    No line items extracted from this document.
                  </p>
                )}
              </>
            ) : (
              <p style={{ color: "var(--muted)", fontSize: "0.86rem" }}>
                No structured invoice fields available for this run.
              </p>
            )}
          </div>
        )}

        {/* Sub-Tab 2: Deterministic Math Check */}
        {subTab === "math" && (
          <div>
            {mathRes ? (
              <>
                <div
                  className={mathRes.passed ? "alert alert-ok" : "alert alert-err"}
                  style={{ marginBottom: "0.85rem" }}
                >
                  <strong>
                    {mathRes.passed
                      ? "Invoice calculations match"
                      : "Invoice calculations differ"}
                  </strong>
                  <div style={{ marginTop: "0.3rem", fontSize: "0.84rem" }}>
                    All arithmetic is verified in pure Python <code>Decimal</code> (never by an LLM).
                  </div>
                </div>
                <div className="metric-grid" style={{ marginBottom: "0.85rem" }}>
                  <div className="metric-box">
                    <div className="metric-box-label">Computed Line Subtotal</div>
                    <div className="metric-box-val mono">
                      {formatMoney(mathRes.computed_subtotal, currency)}
                    </div>
                  </div>
                  <div className="metric-box">
                    <div className="metric-box-label">Stated Subtotal</div>
                    <div className="metric-box-val mono">
                      {formatMoney(mathRes.stated_subtotal, currency)}
                    </div>
                  </div>
                  <div className="metric-box">
                    <div className="metric-box-label">Computed Total</div>
                    <div className="metric-box-val mono">
                      {formatMoney(mathRes.computed_total, currency)}
                    </div>
                  </div>
                  <div className="metric-box">
                    <div className="metric-box-label">Stated Invoice Total</div>
                    <div className="metric-box-val mono">
                      {formatMoney(mathRes.stated_total, currency)}
                    </div>
                  </div>
                </div>
                {mathRes.rounding_notice && (
                  <p style={{ fontSize: "0.82rem", color: "var(--text-soft)" }}>{mathRes.rounding_notice}</p>
                )}
                {mathRes.discrepancies && mathRes.discrepancies.length > 0 && (
                  <div style={{ display: "grid", gap: "0.5rem" }}>
                    {mathRes.discrepancies.map((d, i) => (
                      <div key={i} className="alert alert-err">
                        <strong>[{d.scope}]</strong> {d.message} — Expected{" "}
                        <code>{d.expected}</code>, Billed <code>{d.actual}</code> (Diff:{" "}
                        <code>{d.difference}</code>)
                      </div>
                    ))}
                  </div>
                )}
              </>
            ) : (
              <p style={{ color: "var(--muted)", fontSize: "0.86rem" }}>
                Math check was skipped because invoice extraction failed.
              </p>
            )}
          </div>
        )}

        {/* Sub-Tab 3: PO, Vendor & Policy RAG */}
        {subTab === "compliance" && (
          <div style={{ display: "grid", gap: "0.85rem" }}>
            {dupRes && (
              <div className={dupRes.is_duplicate ? "alert alert-err" : "alert alert-ok"}>
                <strong>Duplicate Detection ({dupRes.match_type}):</strong> {dupRes.message}
              </div>
            )}

            {poRes && (
              <div className="card-subtle">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.5rem", marginBottom: "0.6rem", flexWrap: "wrap" }}>
                  <strong>Vendor &amp; 3-Way PO/GRN Match</strong>
                  <span
                    className={`badge ${
                      poRes.match_status === "MATCHED" || poRes.match_status === "NOT_REQUIRED"
                        ? "badge-PASS"
                        : "badge-FAIL"
                    }`}
                  >
                    {poRes.match_status}
                  </span>
                </div>
                <div className="metric-grid" style={{ marginBottom: "0.6rem" }}>
                  <div className="metric-box">
                    <div className="metric-box-label">Approved Vendor Match</div>
                    <div className="metric-box-val">
                      {poRes.approved_vendor ? "Approved" : "Unregistered"} ({poRes.vendor_similarity}%)
                    </div>
                  </div>
                  <div className="metric-box">
                    <div className="metric-box-label">PO Approved / Cumulative</div>
                    <div className="metric-box-val mono" style={{ fontSize: "0.85rem" }}>
                      {poRes.po_approved_amount ? `$${poRes.po_approved_amount}` : "—"} / $
                      {poRes.cumulative_invoiced_amount ?? "0.00"}
                    </div>
                  </div>
                  {poRes.grn_received_amount !== null && poRes.grn_received_amount !== undefined && (
                    <div className="metric-box">
                      <div className="metric-box-label">Goods Receipt (GRN)</div>
                      <div className="metric-box-val mono">${poRes.grn_received_amount}</div>
                    </div>
                  )}
                  <div className="metric-box">
                    <div className="metric-box-label">VP Approved on PO</div>
                    <div className="metric-box-val">{poRes.vp_approved_on_po ? "Yes" : "No"}</div>
                  </div>
                </div>
                {poRes.findings && poRes.findings.length > 0 && (
                  <ul style={{ margin: "0.4rem 0 0", paddingLeft: "1.1rem", fontSize: "0.84rem", color: "var(--text-soft)" }}>
                    {poRes.findings.map((f, idx) => (
                      <li key={idx} style={{ marginBottom: "0.25rem" }}>
                        {f}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}

            {policyRes && (
              <div className="card-subtle">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.6rem" }}>
                  <strong>Company Policy Rules Check</strong>
                  <span className={`badge ${policyRes.passed ? "badge-PASS" : "badge-FAIL"}`}>
                    {policyRes.passed
                      ? "Compliant"
                      : `${policyRes.violations?.length ?? 0} Violation(s)`}
                  </span>
                </div>
                {policyRes.violations && policyRes.violations.length > 0 ? (
                  <div style={{ display: "grid", gap: "0.45rem", marginBottom: "0.7rem" }}>
                    {policyRes.violations.map((v, i) => (
                      <div key={i} className="alert alert-err">
                        <strong>
                          {v.rule_id}: {v.rule_title} ({v.severity})
                        </strong>
                        <div style={{ marginTop: "0.2rem" }}>{v.reason}</div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <p style={{ margin: "0 0 0.65rem", fontSize: "0.84rem", color: "var(--emerald)" }}>
                    No procurement policy violations found.
                  </p>
                )}

                {policyRes.retrieved_clauses && policyRes.retrieved_clauses.length > 0 && (
                  <details>
                    <summary style={{ cursor: "pointer", fontSize: "0.83rem", color: "var(--text-soft)", fontWeight: 600 }}>
                      View relevant policy clauses ({policyRes.retrieved_clauses.length})
                    </summary>
                    <div style={{ display: "grid", gap: "0.45rem", marginTop: "0.6rem" }}>
                      {policyRes.retrieved_clauses.map((c, idx) => (
                        <div
                          key={idx}
                          style={{
                            fontSize: "0.8rem",
                            padding: "0.55rem 0.7rem",
                            borderRadius: "8px",
                            background: "transparent",
                            border: "1px solid var(--border)",
                          }}
                        >
                          <div style={{ fontWeight: 700, marginBottom: "0.2rem" }}>
                            {c.rule_id} — {c.title}{" "}
                            <span className="mono" style={{ color: "var(--muted)", fontWeight: 400 }}>
                              (p.{c.page} · sim {c.score})
                            </span>
                          </div>
                          <div style={{ color: "var(--muted)" }}>{c.text || c.content}</div>
                        </div>
                      ))}
                    </div>
                  </details>
                )}
              </div>
            )}
          </div>
        )}

        {/* Sub-Tab 4: Agent Execution Trace */}
        {subTab === "trace" && (
          <div>
            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                flexWrap: "wrap",
                gap: "0.5rem",
                marginBottom: "0.75rem",
              }}
            >
              <span className="mono" style={{ fontSize: "0.78rem", color: "var(--muted)" }}>
                Thread ID: {detail.thread_id}
              </span>
              {Object.keys(usage).length > 0 && (
                <span className="mono" style={{ fontSize: "0.78rem", color: "var(--text-soft)" }}>
                  Tokens — Input: {usage.input_tokens ?? 0} · Output: {usage.output_tokens ?? 0} · Total:{" "}
                  {usage.total_tokens ?? 0}
                </span>
              )}
            </div>
            <div style={{ overflowX: "auto" }}>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Agent Node</th>
                    <th>Status</th>
                    <th style={{ textAlign: "right" }}>Latency</th>
                    <th>Execution Summary</th>
                  </tr>
                </thead>
                <tbody>
                  {traces.map((t, i) => {
                    const meta = formatNodeMeta(t.node);
                    return (
                      <tr key={i}>
                        <td>
                          <strong>
                            {meta.step}. {meta.title}
                          </strong>
                          <div className="mono" style={{ fontSize: "0.72rem", color: "var(--muted)" }}>
                            {t.node}
                          </div>
                        </td>
                        <td>
                          <span
                            className={`badge ${
                              t.status === "completed"
                                ? "badge-PASS"
                                : t.status === "paused"
                                  ? "badge-WARN"
                                  : "badge-FAIL"
                            }`}
                          >
                            {t.status}
                          </span>
                        </td>
                        <td className="mono" style={{ textAlign: "right" }}>
                          {Math.round(t.duration_ms)} ms
                        </td>
                        <td style={{ fontSize: "0.82rem", color: "var(--text-soft)" }}>{t.summary}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
