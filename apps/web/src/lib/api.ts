export type Role =
  | "AP_CLERK"
  | "FINANCE_REVIEWER"
  | "VP_FINANCE"
  | "AUDITOR_READONLY"
  | "ADMIN";

export interface HealthReady {
  status: string;
  mode: "live" | "demo";
  demo_mode: boolean;
  storage_backend: string;
  object_storage_backend: string;
  queue_backend: string;
  auth_mode: string;
  auth_required: boolean;
  gemini_model: string;
  index_engine: string;
  embed_backend: string;
  policy_chunks: number;
}

export interface PurchaseOrderSummary {
  po_number: string;
  vendor_name: string;
  approved_amount: string;
  currency: string;
  status: string;
  vp_approved: number | boolean;
  category: string;
  invoiced_so_far: number;
  received_amount: number;
}

export interface AuditRunSummary {
  thread_id: string;
  tenant_id?: string;
  created_by?: string;
  filename: string;
  vendor_name?: string;
  invoice_id?: string;
  po_number?: string | null;
  total_amount?: string;
  risk_level: "LOW" | "MEDIUM" | "HIGH";
  final_decision: string;
  summary: string;
  created_at?: string;
  updated_at?: string;
}

export interface LineItem {
  description: string;
  category: string;
  quantity: string | number;
  unit_price: string | number;
  line_total: string | number;
}

export interface ExtractedInvoice {
  is_valid_invoice?: boolean;
  rejection_reason?: string | null;
  vendor_name?: string;
  invoice_id?: string;
  invoice_date?: string;
  po_number?: string | null;
  currency?: string;
  vp_approval_ref?: string | null;
  tax_exempt_note?: string | null;
  line_items?: LineItem[];
  subtotal?: string | number;
  tax?: string | number;
  shipping?: string | number;
  discount?: string | number;
  total?: string | number;
  is_credit_memo?: boolean;
  extraction_notes?: string[];
}

export interface MathDiscrepancy {
  scope: string;
  message: string;
  expected: string;
  actual: string;
  difference: string;
}

export interface MathCheckResult {
  passed: boolean;
  computed_subtotal: string;
  stated_subtotal: string;
  computed_total: string;
  stated_total: string;
  rounding_notice?: string | null;
  discrepancies?: MathDiscrepancy[];
}

export interface DuplicateCheckResult {
  is_duplicate: boolean;
  match_type: string;
  existing_audit_id?: string | null;
  existing_status?: string | null;
  message: string;
}

export interface POMatchResult {
  po_provided: boolean;
  po_number?: string | null;
  match_status: string;
  approved_vendor: boolean;
  vendor_similarity: number;
  matched_vendor_name?: string | null;
  po_approved_amount?: string | null;
  prior_invoiced_amount?: string;
  cumulative_invoiced_amount?: string;
  grn_received_amount?: string | null;
  vp_approved_on_po?: boolean;
  findings?: string[];
}

export interface PolicyViolation {
  rule_id: string;
  rule_title: string;
  severity: "LOW" | "MEDIUM" | "HIGH";
  reason: string;
  source_excerpt?: string;
}

export interface PolicyClause {
  rule_id?: string;
  title?: string;
  score?: number;
  page?: number;
  text?: string;
  content?: string;
}

export interface PolicyCheckResult {
  passed: boolean;
  violations?: PolicyViolation[];
  retrieved_clauses?: PolicyClause[];
  warnings?: string[];
}

export interface RiskAssessment {
  risk_level: "LOW" | "MEDIUM" | "HIGH";
  hard_stop_triggers?: string[];
  rationale?: string;
  recommended_action?: string;
  requires_human_review?: boolean;
}

export interface HumanDecision {
  decision: "APPROVE" | "REJECT";
  reviewer: string;
  reviewer_id?: string;
  reviewer_role?: string;
  notes: string;
  decided_at?: string;
}

export interface NodeTraceEntry {
  node: string;
  status: string;
  duration_ms: number;
  summary: string;
  timestamp?: string;
}

export interface AuditStreamEvent {
  event: "started" | "node_update" | "paused" | "completed" | "error";
  thread_id: string;
  node?: string;
  status?: string;
  final_decision?: string;
  detail?: string;
  trace?: NodeTraceEntry[];
}

export interface AuditDetailResponse {
  thread_id: string;
  status: "queued" | "paused" | "completed";
  next_nodes?: string[];
  interrupt_payload?: Record<string, unknown> | null;
  state?: {
    created_by?: string;
    filename?: string;
    page_count?: number;
    pages_rendered?: number;
    truncated?: boolean;
    extraction_error?: string | null;
    final_decision?: string;
    extracted_invoice?: ExtractedInvoice | null;
    math_result?: MathCheckResult | null;
    duplicate_result?: DuplicateCheckResult | null;
    po_match_result?: POMatchResult | null;
    policy_result?: PolicyCheckResult | null;
    risk_assessment?: RiskAssessment | null;
    human_decision?: HumanDecision | null;
    audit_report?: Record<string, unknown> | null;
    node_trace?: NodeTraceEntry[];
    token_usage?: Record<string, number>;
  };
  record?: Record<string, unknown> | null;
}

export interface RoleMeta {
  value: Role;
  label: string;
  defaultEmail: string;
  limitLabel: string;
  summary: string;
  canUpload: boolean;
  canReview: boolean;
}

export const ROLE_CATALOG: RoleMeta[] = [
  {
    value: "AP_CLERK",
    label: "AP Clerk",
    defaultEmail: "clerk@acme.local",
    limitLabel: "Submit Only ($0 approval limit)",
    summary: "Uploads and submits vendor invoices. Blocked from approving own uploads (SoD).",
    canUpload: true,
    canReview: false,
  },
  {
    value: "FINANCE_REVIEWER",
    label: "Finance Reviewer",
    defaultEmail: "reviewer@acme.local",
    limitLabel: "Approve up to $10,000",
    summary: "Reviews flagged invoices and approves or rejects exceptions under $10,000.",
    canUpload: true,
    canReview: true,
  },
  {
    value: "VP_FINANCE",
    label: "VP Finance",
    defaultEmail: "vp@acme.local",
    limitLabel: "Unlimited Executive Approval",
    summary: "Executive sign-off authority for high-value, over-budget, or exception invoices.",
    canUpload: true,
    canReview: true,
  },
  {
    value: "AUDITOR_READONLY",
    label: "External Auditor",
    defaultEmail: "auditor@acme.local",
    limitLabel: "Read-Only Inspection",
    summary: "Inspects completed audit trails, PO records, and RAG citations without write access.",
    canUpload: false,
    canReview: false,
  },
];

export const SAMPLE_INVOICES = [
  {
    filename: "inv_01_clean.pdf",
    label: "Clean Cloud Invoice",
    expectedBadge: "LOW",
    hint: "$648.00 under PO-2026-101 · Expected: Auto-Approve",
  },
  {
    filename: "inv_02_math_error.pdf",
    label: "Math Overcharge",
    expectedBadge: "HIGH",
    hint: "Billed $100 over line sum · Expected: Math Flag + Review",
  },
  {
    filename: "inv_03_policy_violation.pdf",
    label: "Policy Violation (Alcohol & VP Cap)",
    expectedBadge: "HIGH",
    hint: "Banned hospitality + >$1k software · Expected: Policy Flag",
  },
  {
    filename: "inv_04_duplicate_id.pdf",
    label: "Duplicate Invoice #",
    expectedBadge: "HIGH",
    hint: "Matches INV-2026-0042 · Expected: Duplicate Blocked",
  },
  {
    filename: "inv_05_unknown_vendor.pdf",
    label: "Unlisted Vendor (No PO)",
    expectedBadge: "HIGH",
    hint: "Unapproved vendor > $500 · Expected: Vendor + PO Flag",
  },
  {
    filename: "inv_06_multipage_clean.pdf",
    label: "2-Page Freight Manifest",
    expectedBadge: "LOW",
    hint: "Multi-page PO-2026-104 · Expected: Auto-Approve",
  },
  {
    filename: "inv_07_po_over_budget.pdf",
    label: "PO Over-Budget Tranche",
    expectedBadge: "HIGH",
    hint: "Cumulative > PO-2026-105 ($2,000) · Expected: Budget Stop",
  },
] as const;

const TRIGGER_LABELS: Record<string, { label: string; help: string }> = {
  MATH_MISMATCH: {
    label: "Arithmetic Discrepancy",
    help: "Line items, subtotal, tax, or shipping do not add up to the billed total.",
  },
  DUPLICATE_INVOICE: {
    label: "Duplicate Invoice",
    help: "Exact file hash or vendor + invoice number was already processed.",
  },
  POLICY_VIOLATION: {
    label: "Policy Rule Violated",
    help: "Violates company procurement rules (banned category, cap, or missing VP sign-off).",
  },
  UNKNOWN_VENDOR: {
    label: "Unapproved Vendor",
    help: "Supplier is not found in the Approved Vendor Registry.",
  },
  MISSING_PO_ABOVE_LIMIT: {
    label: "Missing PO (> $500)",
    help: "Invoices above $500 require a valid Purchase Order reference.",
  },
  PO_NOT_FOUND: {
    label: "PO Not Found",
    help: "Referenced Purchase Order does not exist in ERP records.",
  },
  PO_CLOSED_OR_CANCELLED: {
    label: "PO Closed / Cancelled",
    help: "Referenced Purchase Order is closed and cannot accept new bills.",
  },
  PO_VENDOR_MISMATCH: {
    label: "PO Vendor Mismatch",
    help: "Invoice vendor does not match the supplier assigned to the PO.",
  },
  PO_OVER_BUDGET: {
    label: "PO Budget Exceeded",
    help: "Cumulative billed amount exceeds the approved Purchase Order budget.",
  },
  GRN_VARIANCE: {
    label: "Goods Receipt (GRN) Mismatch",
    help: "Billed amount exceeds verified received goods/services.",
  },
  EXTRACTION_FAILED: {
    label: "Unreadable / Non-Invoice",
    help: "Document could not be verified as a valid invoice.",
  },
};

export function formatTrigger(code: string): { label: string; help: string } {
  return (
    TRIGGER_LABELS[code] ?? {
      label: code.replaceAll("_", " "),
      help: "Requires finance review before payment.",
    }
  );
}

export function formatDecisionLabel(decision: string): string {
  switch (decision) {
    case "AUTO_APPROVED":
      return "Auto-Approved";
    case "HUMAN_APPROVED":
      return "Approved by Reviewer";
    case "PENDING_REVIEW":
      return "Needs Human Review";
    case "REJECTED":
      return "Rejected";
    case "QUEUED":
      return "Queued";
    default:
      return decision;
  }
}

export function formatNodeMeta(node: string): { step: string; title: string } {
  switch (node) {
    case "extract_node":
      return { step: "1", title: "Document Extractor Agent" };
    case "math_check_node":
      return { step: "2", title: "Deterministic Decimal Math" };
    case "compliance_node":
      return { step: "3", title: "3-Way PO & Policy RAG Agent" };
    case "auditor_node":
      return { step: "4", title: "Risk & Triage Agent" };
    case "human_review_node":
      return { step: "5", title: "Human Approval Gate" };
    case "finalize_report_node":
      return { step: "5", title: "Atomic Ledger Commit" };
    default:
      return { step: "•", title: node };
  }
}

export function formatMoney(value: string | number | undefined | null, currency = "USD"): string {
  if (value === undefined || value === null || value === "") return "—";
  const num = typeof value === "number" ? value : Number(String(value).replace(/[^0-9.-]/g, ""));
  if (Number.isNaN(num)) return `${currency} ${String(value)}`;
  try {
    return new Intl.NumberFormat("en-US", {
      style: "currency",
      currency: currency.length === 3 ? currency : "USD",
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    }).format(num);
  } catch {
    return `${currency} ${num.toFixed(2)}`;
  }
}

export function getActorId(role: Role, email: string): string {
  const localPart = email.split("@")[0] || "user";
  return `user-${role.toLowerCase()}-${localPart}`;
}

const API_BASE =
  process.env.NEXT_PUBLIC_USE_DIRECT_API === "true" && process.env.NEXT_PUBLIC_API_BASE_URL
    ? process.env.NEXT_PUBLIC_API_BASE_URL.replace(/\/$/, "")
    : "/backend";

export async function fetchHealth(): Promise<HealthReady> {
  const resp = await fetch(`${API_BASE}/health/ready`, { cache: "no-store" });
  if (!resp.ok) {
    throw new Error(`Backend status ${resp.status}`);
  }
  return (await resp.json()) as HealthReady;
}

export async function issueDevToken(role: Role, email: string): Promise<string> {
  const resp = await fetch(`${API_BASE}/api/v1/auth/dev-token`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ role, email }),
  });
  if (!resp.ok) {
    if (resp.status >= 500) {
      throw new Error(
        `Backend API is starting or waking up (HTTP ${resp.status}). Wait a moment and click Retry Connection.`
      );
    }
    const bodyText = await resp.text();
    throw new Error(bodyText || `Auth failed (${resp.status})`);
  }
  const data = (await resp.json()) as { access_token: string };
  return data.access_token;
}

export async function fetchAuditHistory(
  token: string,
  status?: string
): Promise<AuditRunSummary[]> {
  const params = new URLSearchParams();
  if (status && status !== "ALL") params.set("status", status);
  const qs = params.toString();
  const resp = await fetch(`${API_BASE}/api/v1/audits${qs ? `?${qs}` : ""}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!resp.ok) throw new Error(`History failed (${resp.status})`);
  const data = (await resp.json()) as { runs: AuditRunSummary[] };
  return data.runs;
}

export async function fetchPurchaseOrders(token: string): Promise<PurchaseOrderSummary[]> {
  const resp = await fetch(`${API_BASE}/api/v1/pos`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!resp.ok) throw new Error(`PO registry failed (${resp.status})`);
  const data = (await resp.json()) as { purchase_orders: PurchaseOrderSummary[] };
  return data.purchase_orders;
}

export async function fetchAuditDetail(
  token: string,
  threadId: string
): Promise<AuditDetailResponse> {
  const resp = await fetch(`${API_BASE}/api/v1/audits/${threadId}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!resp.ok) throw new Error(`Detail failed (${resp.status})`);
  return (await resp.json()) as AuditDetailResponse;
}

export async function fetchPageBlobUrl(
  token: string,
  threadId: string,
  pageNum: number
): Promise<string> {
  const resp = await fetch(`${API_BASE}/api/v1/audits/${threadId}/pages/${pageNum}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!resp.ok) throw new Error(`Preview failed (${resp.status})`);
  const blob = await resp.blob();
  return URL.createObjectURL(blob);
}

export async function streamAuditUpload(
  token: string,
  file: File,
  onEvent: (ev: AuditStreamEvent) => void
): Promise<AuditStreamEvent | null> {
  const form = new FormData();
  form.append("file", file);
  const resp = await fetch(`${API_BASE}/api/v1/audits/stream`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
    body: form,
  });
  if (!resp.ok || !resp.body) {
    const errText = await resp.text();
    throw new Error(errText || `Upload failed (${resp.status})`);
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let terminal: AuditStreamEvent | null = null;

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split("\n");
    buffer = lines.pop() ?? "";
    for (const rawLine of lines) {
      const line = rawLine.trim();
      if (!line.startsWith("data:")) continue;
      const jsonStr = line.slice(5).trim();
      if (!jsonStr) continue;
      const ev = JSON.parse(jsonStr) as AuditStreamEvent;
      onEvent(ev);
      if (ev.event === "paused" || ev.event === "completed" || ev.event === "error") {
        terminal = ev;
      }
    }
  }
  return terminal;
}

export async function resumeAudit(
  token: string,
  threadId: string,
  decision: "APPROVE" | "REJECT",
  notes: string
): Promise<Record<string, unknown>> {
  const resp = await fetch(`${API_BASE}/api/v1/audits/${threadId}/resume`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ decision, notes }),
  });
  const body = (await resp.json()) as Record<string, unknown>;
  if (!resp.ok) {
    throw new Error(String(body.detail || `Resume failed (${resp.status})`));
  }
  return body;
}
