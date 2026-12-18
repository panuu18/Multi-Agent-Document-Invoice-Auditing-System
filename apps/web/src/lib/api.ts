export type Role = "AP_CLERK" | "FINANCE_REVIEWER" | "VP_FINANCE" | "AUDITOR_READONLY" | "ADMIN";

export interface AuditRunSummary {
  thread_id: string;
  filename: string;
  vendor_name?: string;
  invoice_id?: string;
  po_number?: string | null;
  total_amount?: string;
  risk_level: "LOW" | "MEDIUM" | "HIGH";
  final_decision: string;
  summary: string;
  created_by?: string;
  updated_at?: string;
}

export interface AuditStreamEvent {
  event: "started" | "node_update" | "paused" | "completed" | "error";
  thread_id: string;
  node?: string;
  status?: string;
  final_decision?: string;
  detail?: string;
  trace?: Array<{ node: string; status: string; duration_ms: number; summary: string }>;
}

const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE_URL?.replace(/\/$/, "") || "http://127.0.0.1:8000";

export async function issueDevToken(role: Role, email: string): Promise<string> {
  const resp = await fetch(`${API_BASE}/api/v1/auth/dev-token`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ role, email }),
  });
  if (!resp.ok) {
    throw new Error(`Auth failed (${resp.status})`);
  }
  const data = (await resp.json()) as { access_token: string };
  return data.access_token;
}

export async function fetchAuditHistory(
  token: string,
  status?: string
): Promise<AuditRunSummary[]> {
  const url = new URL(`${API_BASE}/api/v1/audits`);
  if (status && status !== "ALL") url.searchParams.set("status", status);
  const resp = await fetch(url.toString(), {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!resp.ok) throw new Error(`History failed (${resp.status})`);
  const data = (await resp.json()) as { runs: AuditRunSummary[] };
  return data.runs;
}

export async function fetchAuditDetail(token: string, threadId: string): Promise<Record<string, unknown>> {
  const resp = await fetch(`${API_BASE}/api/v1/audits/${threadId}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!resp.ok) throw new Error(`Detail failed (${resp.status})`);
  return (await resp.json()) as Record<string, unknown>;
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
