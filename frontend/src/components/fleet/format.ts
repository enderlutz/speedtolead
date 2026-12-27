// Fleet wording, numbers, colours and dates (no components).
import { ago, houstonTime, houstonToday, type FleetIssue, type FleetState, type FleetTruck, type Range } from "@/lib/fleetApi";

// One colour per truck, by its place in the name order, so a filter or a change
// from test to company never repaints it. Checked for colour blindness on light and dark (dataviz validator).
const TRUCK_COLORS = ["#2a78d6", "#c2571a", "#0f8a6a", "#8a5bd1"];
export const truckColor = (trucks: { id: string; label: string }[], id: string) => TRUCK_COLORS[Math.max(0, [...trucks].sort((a, b) => a.label.localeCompare(b.label)).findIndex((t) => t.id === id)) % TRUCK_COLORS.length];

export const NONE = "Not reported";
export const num = (x: number | null | undefined, digits = 0) =>
  x == null ? NONE : x.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
export const unit = (x: number | null | undefined, suffix: string, digits = 0) => (x == null ? NONE : `${num(x, digits)} ${suffix}`);
export function duration(s: number | null | undefined): string {
  if (s == null) return NONE;
  const m = Math.round(s / 60);
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${m % 60} min`;
}

export function errText(e: unknown): string {
  const m = (e instanceof Error ? e.message : String(e)).replace(/^\d+:\s*/, "");
  try { return JSON.parse(m).detail || m; } catch { return m || "Something went wrong"; }
}

export const STATE: Record<FleetState, { label: string; dot: string }> = {
  moving: { label: "Moving", dot: "#15803d" }, idling: { label: "Idling", dot: "#b7791f" }, parked: { label: "Parked", dot: "#57534e" },
  stale: { label: "Signal lost", dot: "#b91c1c" }, unknown: { label: "No data yet", dot: "#a8a29e" },
};

/** "Parked since 7:00 PM": what the last reading proves, and when that was. */
export function stateLine(t: FleetTruck): string {
  const day = (iso: string) => houstonTime(iso, new Date(iso).toLocaleDateString("en-CA", { timeZone: "America/Chicago" }) !== houstonToday());
  if (t.state === "moving") return `Driving since ${day(t.since)}${t.speed_mph != null ? ` · ${Math.round(t.speed_mph)} mph` : ""}`;
  if (t.state === "idling") return `Engine on, not moving since ${day(t.since)}`;
  if (t.state === "parked") return t.since ? `Parked since ${day(t.since)}` : "Parked";
  if (t.state === "stale") return `Was driving. Last signal ${ago(t.last_seen_at)}`;
  return "Waiting for its first trip";
}

export const SEVERITY: Record<FleetIssue["severity"], { label: string; cls: string }> = {
  urgent: { label: "Urgent", cls: "bg-red-100 text-red-900" },
  attention: { label: "Needs attention", cls: "bg-amber-100 text-amber-900" },
  info: { label: "Good to know", cls: "bg-muted text-foreground" },
};
export const ISSUE_STATUS: Record<FleetIssue["status"], string> = {
  open: "New", acknowledged: "Seen", scheduled: "Service booked", serviced: "Serviced, waiting for the truck to agree", closed: "Closed",
};

export const field = "min-h-11 rounded-xl border bg-background px-3 text-[14px] focus-visible:outline-2 focus-visible:outline-ring";

// ── dates (Houston days, Monday first) ────────────────────────────────
const shift = (day: string, n: number) => { const d = new Date(`${day}T12:00:00Z`); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); };
export const PRESETS = [["today", "Today"], ["yesterday", "Yesterday"], ["week", "This week"], ["7d", "Last 7 days"], ["month", "This month"], ["custom", "Pick dates"]] as const;
export type Preset = (typeof PRESETS)[number][0];
export function presetRange(p: Preset, from = "", to = ""): { from: string; to: string } {
  const t = houstonToday();
  if (p === "yesterday") return { from: shift(t, -1), to: shift(t, -1) };
  if (p === "week") { const start = shift(t, -((new Date(`${t}T12:00:00Z`).getUTCDay() + 6) % 7)); return { from: start, to: shift(start, 6) }; }
  if (p === "7d") return { from: shift(t, -6), to: t };
  if (p === "month") return { from: `${t.slice(0, 8)}01`, to: t };
  if (p === "custom") return { from: from || t, to: to || from || t };
  return { from: t, to: t };
}
export const dayName = (day: string, long = false) =>
  new Date(`${day}T12:00:00Z`).toLocaleDateString("en-US", { timeZone: "UTC", weekday: long ? "long" : "short", month: "short", day: "numeric" });
export const rangeName = (r: Pick<Range, "from" | "to">) => (r.from === r.to ? dayName(r.from) : `${dayName(r.from)} to ${dayName(r.to)}`);
