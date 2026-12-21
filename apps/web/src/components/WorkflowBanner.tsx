"use client";

import React from "react";
import { AuditStreamEvent, NodeTraceEntry } from "@/lib/api";

interface WorkflowBannerProps {
  events: AuditStreamEvent[];
  busy: boolean;
  detailStatus?: string;
  detailTraces?: NodeTraceEntry[];
}

const STAGES = [
  {
    id: "extract_node",
    step: "1",
    name: "Document Extractor",
    desc: "Gemini Vision reads vendor, invoice #, PO, tax & line items into strict schema.",
  },
  {
    id: "math_check_node",
    step: "2",
    name: "Deterministic Math",
    desc: "Pure Python Decimal verifies every line item, subtotal, tax & total (±$0.02).",
  },
  {
    id: "compliance_node",
    step: "3",
    name: "3-Way PO & RAG",
    desc: "Checks duplicates, vendor registry, PO/GRN budget & procurement policy PDF.",
  },
  {
    id: "auditor_node",
    step: "4",
    name: "Risk & Triage",
    desc: "Combines deterministic hard-stops with LLM rationale to assign LOW / MED / HIGH.",
  },
  {
    id: "final_gate",
    step: "5",
    name: "Approval / Ledger",
    desc: "LOW auto-approves; HIGH pauses at LangGraph interrupt for Finance sign-off.",
  },
] as const;

export function WorkflowBanner({
  events,
  busy,
  detailStatus,
  detailTraces = [],
}: WorkflowBannerProps) {
  const completedNodes = new Set<string>();
  const durations = new Map<string, number>();

  for (const t of detailTraces) {
    if (t.status === "completed") {
      completedNodes.add(t.node);
      durations.set(t.node, t.duration_ms);
    }
  }
  for (const e of events) {
    if (e.event === "node_update" && e.node) {
      completedNodes.add(e.node);
      const last = e.trace?.[e.trace.length - 1];
      if (last?.duration_ms !== undefined) {
        durations.set(e.node, last.duration_ms);
      }
    }
  }

  const hasPaused =
    detailStatus === "paused" ||
    (!detailStatus && events.some((e) => e.event === "paused"));
  const hasCompleted =
    detailStatus === "completed" ||
    completedNodes.has("finalize_report_node") ||
    (!detailStatus && events.some((e) => e.event === "completed"));
  const hasError = !detailStatus && events.some((e) => e.event === "error");

  function stageClass(id: string, index: number): string {
    if (id === "final_gate") {
      if (hasPaused) return "pipeline-step step-paused";
      if (hasCompleted) return "pipeline-step step-done";
      if (hasError) return "pipeline-step step-failed";
      if (busy && completedNodes.has("auditor_node")) return "pipeline-step step-active";
      return "pipeline-step";
    }
    if (completedNodes.has(id)) return "pipeline-step step-done";
    if (hasError && !completedNodes.has(id)) return "pipeline-step";
    if (busy) {
      const prevId = index > 0 ? STAGES[index - 1].id : null;
      if (index === 0 || (prevId && completedNodes.has(prevId))) {
        return "pipeline-step step-active";
      }
    }
    return "pipeline-step";
  }

  function stageStatusLabel(id: string, index: number): string {
    if (id === "final_gate") {
      if (hasPaused) return "Awaiting Review";
      if (hasCompleted) return "Finalized";
      if (hasError) return "Halted";
      return busy && completedNodes.has("auditor_node") ? "Routing..." : "Standby";
    }
    if (completedNodes.has(id)) {
      const ms = durations.get(id);
      return ms !== undefined ? `${Math.round(ms)} ms` : "Done";
    }
    if (busy) {
      const prevId = index > 0 ? STAGES[index - 1].id : null;
      if (index === 0 || (prevId && completedNodes.has(prevId))) return "Running...";
    }
    return "Queued";
  }

  return (
    <div className="pipeline-steps" aria-label="Multi-Agent Audit Pipeline Stages">
      {STAGES.map((stage, idx) => (
        <div key={stage.id} className={stageClass(stage.id, idx)}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.4rem" }}>
            <span style={{ fontSize: "0.72rem", fontWeight: 700, color: "#93c5fd" }}>
              AGENT {stage.step}
            </span>
            <span className="mono" style={{ fontSize: "0.7rem", color: "var(--muted)" }}>
              {stageStatusLabel(stage.id, idx)}
            </span>
          </div>
          <div style={{ fontWeight: 700, fontSize: "0.85rem" }}>{stage.name}</div>
          <div style={{ fontSize: "0.75rem", color: "var(--muted)", lineHeight: 1.35 }}>
            {stage.desc}
          </div>
        </div>
      ))}
    </div>
  );
}
