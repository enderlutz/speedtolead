// HOA sourcing pipeline API (handoff 2026-12-25). Admin-only routes under
// /api/hoa/sourcing. Kept in its own file so lib/api.ts is untouched.
import { API_BASE } from "@/lib/apiBase";
import { clearToken, getDivision, getToken } from "@/lib/api";

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const token = getToken();
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      "X-Division": getDivision(),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(init?.headers || {}),
    },
  });
  if (res.status === 401) {
    clearToken();
    window.location.href = "/login";
    throw new Error("Unauthorized");
  }
  const text = await res.text();
  if (!res.ok) {
    let msg = text;
    try { msg = (JSON.parse(text) as { detail?: string }).detail || text; } catch { /* plain text */ }
    throw new Error(msg || `HTTP ${res.status}`);
  }
  const type = res.headers.get("content-type") || "";
  return (type.includes("application/json") ? JSON.parse(text) : text) as T;
}
const post = <T,>(path: string, body?: unknown) => call<T>(path, { method: "POST", body: JSON.stringify(body ?? {}) });

export type SourcingRow = {
  contact_id: string; email: string; name: string; role: string; company: string; org_id: string;
  eligibility: string; reasons: string[]; reason_text: string[]; exceptions: string[];
  source_use: string; channel_purpose: string; source_url: string; evidence_date: string;
  domain_check: string; mailbox: string; mailbox_source: string; mailbox_checked_at: string;
  verify_job_status: string; review: { decision: string; reason: string; by: string; at: string } | null;
  campaign: string; in_pilot_preview: boolean; approved_for_pilot: boolean; enrolled: boolean;
  last_outreach_at: string; replies: number;
};
export type SourcingPolicy = {
  geography: string[]; source_fresh_days: number; verify_fresh_days: number; max_job_size: number;
  max_credit_cap: number; auto_poll: boolean;
};
export type SourcingOverview = {
  funnel: Record<string, number>;
  exceptions: Record<string, number>;
  contacts: SourcingRow[];
  pilot: { would_pick: number; minimum: number; meets_minimum: boolean };
  flags: Record<string, boolean | string>;
  policy: SourcingPolicy;
  verify_plan: { ready_count: number; max_credits: number; skipped: Record<string, number>;
    stale_positive_results: { contact_id: string; email: string; checked_at: string }[]; verify_live: boolean; halted: string };
  at: string;
};
export type VerifyJob = {
  id: string; status: string; method: string; provider_job_id: string; member_count: number; credit_cap: number;
  credits_charged: number; credits_refunded: number; authorized_by: string; authorized_at: string;
  submitted_by: string; submitted_at: string; applied_by: string; applied_at: string; last_error: string; note: string;
  result_counts: Record<string, number>;
  members: { email: string; contact_id: string; provider_status: string; reason: string; mapped_state: string }[];
};
export type VerifyPlan = { ready: { contact_id: string; email: string; org_id: string }[]; ready_count: number; max_credits: number;
  skipped: Record<string, number>; max_job_size: number; verify_live: boolean; halted: string };

export const sourcingApi = {
  overview: () => call<SourcingOverview>("/api/hoa/sourcing"),
  review: (id: string, body: { decision: string; reason: string; inbox_reason?: string; source_url?: string }) =>
    post<{ eligibility: string; reasons: string[] }>(`/api/hoa/sourcing/contacts/${id}/review`, body),
  plan: () => call<VerifyPlan>("/api/hoa/sourcing/verify/plan"),
  jobs: () => call<VerifyJob[]>("/api/hoa/sourcing/verify/jobs"),
  createJob: (body: { contact_ids: string[]; credit_cap: number; note?: string }) =>
    post<{ job_id: string; created: boolean; status: string; members: number }>("/api/hoa/sourcing/verify/jobs", body),
  uploadCsv: (id: string) => call<string>(`/api/hoa/sourcing/verify/jobs/${id}/upload.csv`),
  manualSubmitted: (id: string, provider_job_id: string) =>
    post<{ status: string }>(`/api/hoa/sourcing/verify/jobs/${id}/manual-submitted`, { provider_job_id }),
  resultsCsv: (id: string, csv: string) =>
    post<{ result: string; applied: number; counts?: Record<string, number> }>(`/api/hoa/sourcing/verify/jobs/${id}/results-csv`, { csv }),
  cancelJob: (id: string, reason: string) => post<{ status: string }>(`/api/hoa/sourcing/verify/jobs/${id}/cancel`, { reason }),
  submitJob: (id: string) => post<{ status: string }>(`/api/hoa/sourcing/verify/jobs/${id}/submit`),
  pollJob: (id: string) => post<Record<string, unknown>>(`/api/hoa/sourcing/verify/jobs/${id}/poll`),
  reconcileJob: (id: string) => post<{ status: string }>(`/api/hoa/sourcing/verify/jobs/${id}/reconcile`),
  kill: (on: boolean, reason: string) => post<{ kill: boolean }>("/api/hoa/sourcing/kill", { on, reason }),
  verifyLive: (on: boolean, confirm: string) => post<{ verify_live: boolean }>("/api/hoa/sourcing/verify-live", { on, confirm }),
  candidates: (rows: Record<string, unknown>[], apply: boolean) =>
    post<{ dry_run: boolean; decisions: { row: number; email: string; decision: string; reason: string }[]; summary: Record<string, number>; writes: number }>(
      "/api/hoa/sourcing/candidates", { rows, apply }),
};
