"use client";

import React from "react";
import { formatMoney, PurchaseOrderSummary } from "@/lib/api";

interface PurchaseOrdersPanelProps {
  purchaseOrders: PurchaseOrderSummary[];
}

const KEY_POLICY_RULES = [
  {
    id: "POL-001",
    title: "Approved Vendor Registry",
    desc: "Invoices from unlisted vendors escalate to HIGH risk.",
  },
  {
    id: "POL-002",
    title: "PO Requirement (> $500)",
    desc: "Non-PO invoices above $500.00 require an OPEN PO-YYYY-NNN.",
  },
  {
    id: "POL-003",
    title: "Software & SaaS Cap (> $1,000)",
    desc: "Cloud/SaaS invoices above $1,000 require VP approval.",
  },
  {
    id: "POL-004",
    title: "IT Hardware Threshold (> $2,500)",
    desc: "Hardware & IT purchases over $2,500 require IT Security & Director sign-off.",
  },
  {
    id: "POL-005",
    title: "Executive Threshold (> $10,000)",
    desc: "Only VP Finance can approve single invoices above $10,000.",
  },
  {
    id: "POL-006",
    title: "3-Way PO & GRN Matching",
    desc: "Cumulative billed spend cannot exceed PO budget or Goods Receipt by >2% or $50.",
  },
  {
    id: "POL-007",
    title: "Decimal Arithmetic (±$0.02)",
    desc: "Line items, subtotal, tax, shipping & discount must balance within $0.02.",
  },
  {
    id: "POL-008",
    title: "Duplicate Prevention",
    desc: "Matching PDF SHA-256 hash or vendor + invoice ID is blocked.",
  },
  {
    id: "POL-009",
    title: "Banned Categories",
    desc: "Alcohol, tobacco, gambling, crypto, and luxury gifts (>$100) trigger HIGH risk.",
  },
  {
    id: "POL-010",
    title: "Tax Rate Compliance (> 15%)",
    desc: "Effective tax above 15% of subtotal triggers MEDIUM risk tax review.",
  },
  {
    id: "POL-011",
    title: "Currency & Foreign Exchange",
    desc: "Non-USD invoices trigger FX check, or HIGH risk above $1,000 equivalent.",
  },
  {
    id: "POL-012",
    title: "Closed / Cancelled POs",
    desc: "Invoices against CLOSED or CANCELLED Purchase Orders are escalated to HIGH risk.",
  },
];

export function PurchaseOrdersPanel({ purchaseOrders }: PurchaseOrdersPanelProps) {
  return (
    <div style={{ display: "grid", gridTemplateColumns: "minmax(0, 1fr)", gap: "1.25rem" }}>
      <section className="card">
        <div style={{ marginBottom: "0.85rem" }}>
          <h2 style={{ margin: 0, fontSize: "1.1rem" }}>
            Active Purchase Orders &amp; 3-Way Match Registry ({purchaseOrders.length})
          </h2>
          <p style={{ margin: "0.3rem 0 0", color: "var(--muted)", fontSize: "0.86rem" }}>
            Reference these Purchase Orders when testing invoices. The compliance agent validates billed
            totals against Approved Budget, Prior Billed Spend, and Goods Receipt Note (GRN) amounts.
          </p>
        </div>

        <div style={{ overflowX: "auto" }}>
          <table className="data-table">
            <thead>
              <tr>
                <th>PO Number</th>
                <th>Approved Vendor</th>
                <th>Category</th>
                <th>Approved Budget</th>
                <th>Invoiced / GRN</th>
                <th>Utilization</th>
                <th>VP Sign-off</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {purchaseOrders.map((po) => {
                const approvedNum = Number(po.approved_amount) || 0;
                const pct = approvedNum > 0 ? Math.min(100, Math.round((po.invoiced_so_far / approvedNum) * 100)) : 0;
                const fillColor = pct >= 90 ? "var(--crimson)" : pct >= 65 ? "var(--amber)" : "var(--emerald)";

                return (
                  <tr key={po.po_number}>
                    <td className="mono" style={{ fontWeight: 700 }}>
                      {po.po_number}
                    </td>
                    <td>{po.vendor_name}</td>
                    <td>
                      <span className="badge badge-INFO">{po.category}</span>
                    </td>
                    <td className="mono">{formatMoney(po.approved_amount, po.currency)}</td>
                    <td className="mono" style={{ fontSize: "0.82rem" }}>
                      {formatMoney(po.invoiced_so_far, po.currency)} /{" "}
                      <span style={{ color: "var(--muted)" }}>
                        GRN {formatMoney(po.received_amount, po.currency)}
                      </span>
                    </td>
                    <td style={{ minWidth: "130px" }}>
                      <div className="progress-track">
                        <div
                          className="progress-fill"
                          style={{ width: `${pct}%`, background: fillColor }}
                        />
                      </div>
                      <div className="mono" style={{ fontSize: "0.72rem", color: "var(--muted)", marginTop: "0.2rem" }}>
                        {pct}% billed
                      </div>
                    </td>
                    <td>{po.vp_approved ? "VP Approved" : "Standard"}</td>
                    <td>
                      <span className={`badge ${po.status === "OPEN" ? "badge-PASS" : "badge-FAIL"}`}>
                        {po.status}
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>

      <section className="card">
        <h2 style={{ margin: "0 0 0.35rem", fontSize: "1.1rem" }}>
          Company Procurement Rules Checked by Policy RAG
        </h2>
        <p style={{ margin: "0 0 0.9rem", color: "var(--muted)", fontSize: "0.86rem" }}>
          Indexed from <code>company_procurement_policy.pdf</code> and enforced via deterministic thresholds plus semantic LLM review.
        </p>
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))",
            gap: "0.75rem",
          }}
        >
          {KEY_POLICY_RULES.map((rule) => (
            <div key={rule.id} className="card-subtle">
              <div style={{ fontWeight: 700, fontSize: "0.86rem", color: "#93c5fd" }}>
                {rule.id}: {rule.title}
              </div>
              <div style={{ fontSize: "0.8rem", color: "var(--muted)", marginTop: "0.25rem", lineHeight: 1.4 }}>
                {rule.desc}
              </div>
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}
