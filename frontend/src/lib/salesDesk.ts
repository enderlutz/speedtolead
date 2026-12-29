// The VA work queue (2026-12-26). Backend: api/sales_desk.py.
import { request } from "@/lib/api";

export type RowType = "callback" | "missed_call" | "reply" | "new_lead" | "presentation" | "sequence" | "missing_info" | "urgent";

export interface DeskChoices {
  outcomes: Record<string, string>;
  objections: Record<string, string>;
  missing: string[];
  steps: [string, string][];
  next: Record<string, string>;
  allowed_next: Record<string, string[]>;
  decline_reasons: Record<string, string>;
}
export interface DeskStatus {
  on: boolean;
  me: string;
  admin: boolean;
  choices: DeskChoices;
  team: { username: string; name: string }[];
}
export interface DeskRow {
  lead_id: string; name: string; address: string; phone: string; quote_from: number | null;
  type: RowType; label: string; reason: string; next: string; tier: number; due_at: string; late: boolean; state: string;
  owner: string; owner_name: string; owner_away: boolean; ref: string; source: string; use_channel: string;
  contact_note: string; last_contact_at: string; last_contact: string; also: string[];
  claimed_by: string; claimed_by_name: string; held?: boolean; attempted?: boolean; when?: string; moved?: number;
}
export interface DeskAhead {
  lead_id: string; name: string; due_at: string; reason: string; owner_name: string;
  when?: string; ref?: string; source?: string; label?: string; late?: boolean;
}
export interface DeskQueue {
  rows: DeskRow[]; upcoming: DeskAhead[]; later: DeskAhead[]; old: DeskAhead[];
  counts: Record<RowType, number>; labels: Record<RowType, string>;
  late: number; likely_presented: number; now: string; open_now: boolean; from_schedule: boolean;
}
export interface PlanIn { date: string; time: string; time_end: string; channel: string; owner: string; confirmed: boolean }
export interface OutcomeIn {
  outcome: string; client_key: string; objection?: string; note?: string; next_action?: string;
  callback?: PlanIn; missing?: string[]; steps?: Record<string, string>; reason?: string;
}
export interface Rate { n: number; of: number; pct: number | null; target: number | null }
export interface DeskScore {
  staffed_hours: number; note: string;
  new_leads: { within_5: Rate; median_minutes: number | null; not_called: number };
  replies: { within_15: Rate; median_minutes: number | null; not_answered: number };
  callbacks: { on_time: number; late: number; missed: number; on_time_rate: Rate };
  now: { overdue: number; overdue_callbacks: number; unanswered: number; waiting: number };
  calls: { made: number; conversations: Rate };
  presented: Rate;
  sent_after_stop: { n: number; target: number; stopped_no_date: number };
  cohorts: (Rate & { days: number; from: string; to: string })[];
  money?: { deposits: number; collected: number };
}
export interface HistoryLine { event: string; actor: string; at: string; detail: Record<string, unknown> }

const post = <T,>(path: string, body: unknown = {}) => request<T>(path, { method: "POST", body: JSON.stringify(body) });
const lead = (id: string) => `/api/sales-desk/leads/${encodeURIComponent(id)}`;
const cb = (id: string) => `/api/sales-desk/callbacks/${encodeURIComponent(id)}`;

export const salesDesk = {
  status: () => request<DeskStatus>("/api/sales-desk/status"),
  queue: () => request<DeskQueue>("/api/sales-desk"),
  score: (start: string, end: string) => request<DeskScore>(`/api/sales-desk/scoreboard?start=${start}&end=${end}`),
  claim: (id: string) => post(`${lead(id)}/claim`),
  release: (id: string) => post(`${lead(id)}/release`),
  outcome: (id: string, body: OutcomeIn) => post(`${lead(id)}/outcome`, body),
  reply: (id: string, body: Record<string, unknown>) => post(`${lead(id)}/reply`, body),
  history: (id: string) => request<{ history: HistoryLine[]; when: string }>(`${cb(id)}/history`),
  move: (id: string, body: PlanIn & { reason: string }) => post(`${cb(id)}/reschedule`, body),
  handOver: (id: string, body: { owner: string; reason: string }) => post(`${cb(id)}/reassign`, body),
  cancel: (id: string, body: { reason: string }) => post(`${cb(id)}/cancel`, body),
};

/** Our server's own words ("They already paid…"), not "409: {json}". */
export function plainError(e: unknown, fallback: string): string {
  const m = e instanceof Error ? e.message : "";
  try {
    const d = JSON.parse(m.slice(m.indexOf("{"))).detail;
    if (typeof d === "string" && d) return d;
  } catch { /* not ours */ }
  return fallback;
}

const TZ = "America/Chicago";
export const houston = (iso: string, o: Intl.DateTimeFormatOptions) => new Date(iso).toLocaleString("en-US", { timeZone: TZ, ...o });
export const houstonDay = (d: Date | string) => new Date(d).toLocaleDateString("en-CA", { timeZone: TZ });
export function whenWords(iso: string): string {
  const t = houston(iso, { hour: "numeric", minute: "2-digit" });
  return houstonDay(iso) === houstonDay(new Date()) ? t : `${houston(iso, { weekday: "short", month: "short", day: "numeric" })}, ${t}`;
}
export function agoWords(iso: string, now: number): string {
  const m = Math.max(0, Math.round((now - new Date(iso).getTime()) / 60000));
  if (m < 60) return `${m} min`;
  if (m < 48 * 60) return `${Math.floor(m / 60)} hr`;
  return `${Math.floor(m / 1440)} days`;
}
