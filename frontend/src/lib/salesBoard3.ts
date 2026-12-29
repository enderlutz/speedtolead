// The three-column command center (2026-12-28). Backend: api/sales_board3.py.
import { request } from "@/lib/api";
import type { DeskAhead, DeskRow } from "@/lib/salesDesk";

export interface CallRow {
  id: string; lead_id: string; name: string; phone: string; address: string; ghl_contact_id: string; ghl_location_id: string;
  slot: number; must: boolean; tier: number; late: boolean; touched_at: string; due_at: string; why: string; say: string;
  last: { at: string; subject: string; body: string; channel: string } | null | undefined;
  quoted_at: string; status: string; called_at: string; note: string; claimed_by: string; claimed_by_name: string;
}
export interface CallQueue {
  on: boolean; rows: CallRow[]; checking: CallRow[]; held: CallRow[];
  counts: { must: number; late: number; good: number; all: number }; open_now: boolean; hand_off: string; nobody_free: string;
}
export type BoardRow = DeskRow & { start_at: string; ghl_contact_id: string; ghl_location_id: string };
export interface Board3 {
  specialist: boolean; calls: CallQueue; new_leads?: BoardRow[]; callbacks?: BoardRow[]; other?: BoardRow[];
  upcoming?: DeskAhead[]; later?: DeskAhead[]; old?: DeskAhead[];
}
export interface Board3Status { on: boolean; specialist?: boolean; admin?: boolean; me?: string }
export interface Board3Numbers {
  must: { due: number; called: number; missed: number; open: number };
  calls: { made: number; answered: number; voicemail: number; no_answer: number; not_known: number; ai_waiting: number; ai_never: number };
  urgent: { asked: number; done: number; late_now: number }; transfers: number; by_person: { name: string; calls: number }[];
  bought_after: { customers: number; deposits?: number; collected?: number; payments_with_no_customer?: number }; note: string;
}
export interface OldQuotes {
  batch_id: string; items: { lead_id: string; name: string; price: number; package: string; quoted_at: string; starts_at: string }[];
  counts: { quotes: number; eligible: number; picked: number; below: number; review: Record<string, number>; excluded: Record<string, number> };
  warnings: string[]; can_approve: boolean; work: string;
}

const post = <T,>(path: string, body: unknown = {}) => request<T>(path, { method: "POST", body: JSON.stringify(body) });
const call = (id: string) => `/api/sales-board3/calls/${encodeURIComponent(id)}`;
export const board3 = {
  status: () => request<Board3Status>("/api/sales-board3/status"),
  load: () => request<Board3>("/api/sales-board3"),
  start: (id: string) => post(`${call(id)}/start`),
  hold: (id: string) => post(`${call(id)}/hold`),
  letGo: (id: string) => post(`${call(id)}/let-go`),
  tell: (id: string, what: "transferred" | "call_back", note = "") => post<{ new: boolean }>(`${call(id)}/tell`, { what, note }),
  settle: (id: string, outcome: string) => post(`${call(id)}/settle`, { outcome }),
  urgentDone: (id: string) => post(`/api/sales-board3/urgent/${encodeURIComponent(id)}/done`),
  numbers: (start: string, end: string) => request<Board3Numbers>(`/api/sales-board3/numbers?start=${start}&end=${end}`),
  preview: (body: { size: number; per_day: number; min_price: number; max_price: number | null }) => post<OldQuotes>("/api/reactivation/preview", body),
  approve: (batch_id: string, count: number) => post<{ started: number; skipped: Record<string, number> }>("/api/reactivation/approve", { batch_id, count }),
};
