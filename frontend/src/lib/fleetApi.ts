// Fleet (Bouncie truck trackers). Admin-only endpoints in backend/api/fleet.py.
// Every total is worked out on the server (services/fleet_stats.py); the page
// only shows them. Plan: docs/fleet-bouncie.md.
import { apiRequest, getToken } from "@/lib/api";
import { API_BASE } from "@/lib/apiBase";

export type FleetState = "moving" | "idling" | "parked" | "stale" | "unknown";
export type LatLng = [number, number];
export interface Capability { name: string; ok: boolean; at: string }

export interface FleetTruck {
  id: string; label: string; vin_tail: string; make: string; model: string; year: number | null; mode: "test" | "business";
  is_test: boolean; counting: boolean; counting_from: string; enabled: boolean; imei_tail: string;
  lat: number | null; lng: number | null; address: string; last_seen_at: string; state: FleetState; since: string; speed_mph: number | null;
  fuel_pct: number | null; fuel_at: string; battery: string; battery_at: string; engine_on: boolean | null; engine_at: string;
  engine_codes: string[]; odometer_mi: number | null; odometer_at: string; today: { trips: number; miles: number | null }; open_issues: number;
  driver: string; driver_since: string; availability: "" | "ready" | "hold"; availability_note: string; availability_by: string;
  availability_at: string; capabilities: Capability[];
}

export interface SyncStatus { inventory_at?: string; trips_at?: string; started_at?: string; finished_at?: string; error?: string }

export interface FleetOverview {
  day: string; vehicles: FleetTruck[]; off?: boolean; sync: SyncStatus; cooldown_s: number;
  now: { company: number; test: number; moving: number; idling: number; parked: number; no_signal: number; ready: number; hold: number; undecided: number };
}

export interface FleetHealth {
  status: "connected" | "disconnected" | "needs_reconnect"; account: string; connected_at: string; connected_by: string;
  last_webhook_at: string; last_sync_at: string; last_error: string; last_error_at: string;
  missing_config: string[]; events: Record<string, number>; flags: Record<string, boolean>; sync: SyncStatus; cooldown_s: number;
}

export interface FleetDevice {
  imei: string; imei_tail: string; vin: string; vin_tail: string; nickname: string; make: string; model: string; year: number | null;
  last_updated: string; shared: boolean; state: "not_set_up" | "matches" | "vin_changed"; vehicle_id: string | null; vehicle_label: string;
  vehicle_mode: "" | "test" | "business"; vehicle_vin_tail: string; counting_from: string; trips: number; live_trips: number;
  first_trip_at: string; last_trip_at: string; capabilities: Capability[]; history: { label: string; start_at: string; end_at: string; by: string }[];
}

export interface FleetIssue {
  id: string; kind: string; code: string; vehicle_id: string | null; vehicle_label: string; imei_tail: string; is_test: boolean;
  severity: "urgent" | "attention" | "info"; title: string; detail: string; next_step: string; first_at: string; last_at: string; count: number;
  status: "open" | "acknowledged" | "scheduled" | "serviced" | "closed"; assigned_to: string; service_on: string; serviced_at: string;
  closed_at: string; closed_how: "" | "cleared" | "dropped" | "manual" | "system"; closed_by: string; came_back: boolean; can_close: boolean;
}
export interface FleetIssueHistory {
  issue: FleetIssue; log: { at: string; kind: string; who: string; detail: string }[]; reports: string[]; previous: FleetIssue | null;
}

export interface FleetMetrics {
  trips: number; active_trips: number; no_move_trips: number; miles: number | null; trip_s: number | null; idle_s: number | null;
  moving_s: number | null; idle_pct: number | null; avg_trip_mi: number | null; avg_trip_s: number | null; miles_per_calendar_day: number | null;
  miles_per_active_day: number | null; active_days: number; calendar_days: number; gallons: number | null; mpg: number | null;
  fuel_cost_est: number | null; hard_brakes: number | null; hard_accels: number | null; max_mph: number | null; events_per_100mi: number | null;
  events_small_sample: boolean; coverage: { trips: number; distance: number; time: number; fuel: number; mpg: number; events: number };
}
export type DayNumbers = Pick<FleetMetrics, "trips" | "miles" | "idle_s" | "moving_s" | "gallons">;
export interface FleetReport {
  from: string; to: string; gas_price: number | null; total: FleetMetrics;
  days: { day: string; trucks: Record<string, DayNumbers | null> }[];
  trucks: (FleetMetrics & { id: string; label: string; counting_from: string; partial: boolean })[];
  not_counted: { id: string; label: string; why: string }[];
}

export interface FleetTrip {
  id: string; vehicle_id: string; vehicle_label: string; is_test: boolean; day: string; start_at: string; end_at: string;
  status: "active" | "provisional" | "final"; distance_mi: number | null; duration_s: number | null; idle_s: number | null; max_mph: number | null;
  avg_mph: number | null; fuel_gal: number | null; mpg: number | null; hard_braking: number | null; hard_accel: number | null;
  end_odometer: number | null; moved: boolean | null; start_address: string; end_address: string; start_point: LatLng | null; end_point: LatLng | null;
  path?: LatLng[];
}
/** [time ("" when Bouncie sent only a line), lat, lng, mph or null] */
export type RoutePoint = [string, number, number, number | null];
export interface FleetTripDetail extends FleetTrip {
  source: "live points" | "Bouncie's trip line" | "none"; legs: RoutePoint[][]; gaps: number; points: number; thinned: boolean;
  stops: { at: string; seconds: number; lat: number; lng: number }[];
}

export interface Range { from: string; to: string; vehicle: string }
const qs = (r: Range, extra: Record<string, string> = {}) =>
  new URLSearchParams({ from: r.from, to: r.to, ...(r.vehicle ? { vehicle: r.vehicle } : {}), ...extra }).toString();
const post = <T = { ok: boolean }>(path: string, body: unknown) => apiRequest<T>(path, { method: "POST", body: JSON.stringify(body) });

export const fleetApi = {
  health: () => apiRequest<FleetHealth>("/api/fleet/health"),
  overview: () => apiRequest<FleetOverview>("/api/fleet/overview"),
  devices: () => apiRequest<{ devices: FleetDevice[] }>("/api/fleet/devices"),
  staff: () => apiRequest<{ names: string[] }>("/api/fleet/staff"),
  report: (r: Range) => apiRequest<FleetReport>(`/api/fleet/report?${qs(r)}`),
  trips: (r: Range, o: { offset?: number; limit?: number; routes?: boolean; oldestFirst?: boolean } = {}) =>
    apiRequest<{ total: number; offset: number; trips: FleetTrip[] }>(`/api/fleet/trips?${qs(r, {
      offset: String(o.offset ?? 0), limit: String(o.limit ?? 50), routes: String(!!o.routes), oldest_first: String(!!o.oldestFirst) })}`),
  trip: (id: string) => apiRequest<FleetTripDetail>(`/api/fleet/trips/${id}`),
  issues: (status: "open" | "closed" = "open") => apiRequest<{ issues: FleetIssue[] }>(`/api/fleet/issues?status=${status}`),
  issue: (id: string) => apiRequest<FleetIssueHistory>(`/api/fleet/issues/${id}`),
  act: (id: string, action: "acknowledge" | "assign" | "schedule" | "serviced" | "note" | "close", value = "", note = "") =>
    post<FleetIssueHistory>(`/api/fleet/issues/${id}/${action}`, { value, note }),
  classify: (id: string, mode: "test" | "business", from_at = "") => post<{ trips: number; from: string }>(`/api/fleet/vehicles/${id}/classify`, { mode, from_at }),
  setDriver: (id: string, name: string) => post(`/api/fleet/vehicles/${id}/driver`, { name }),
  setAvailability: (id: string, state: "" | "ready" | "hold", note = "") => post(`/api/fleet/vehicles/${id}/availability`, { state, note }),
  setGasPrice: (gas_price: number) => post<unknown>("/api/fleet/settings", { gas_price }),
  rename: (id: string, label: string) => post<unknown>(`/api/fleet/vehicles/${id}`, { label }),
  authUrl: () => apiRequest<{ url: string }>("/api/integrations/bouncie/auth-url"),
  sync: (days = 3) => post<Record<string, unknown>>("/api/integrations/bouncie/sync", { days }),
  disconnect: () => post("/api/integrations/bouncie/disconnect", {}),
  setup: (b: { imei: string; vin: string; label: string; mode: "test" | "business" }) => post<unknown>("/api/fleet/devices/setup", b),
  transfer: (b: { imei: string; new_vin: string; effective_at: string; label: string }) => post<unknown>("/api/fleet/devices/transfer", b),
  setFlag: (name: string, on: boolean) => post<unknown>("/api/fleet/flags", { name, on }),
  /** The CSV needs the sign-in header, so it's fetched and then saved. */
  downloadCsv: async (r: Range) => {
    const res = await fetch(`${API_BASE}/api/fleet/trips.csv?${qs(r)}`, { headers: { Authorization: `Bearer ${getToken() || ""}` } });
    if (!res.ok) throw new Error(`${res.status}: ${await res.text()}`);
    const a = document.createElement("a");
    a.href = URL.createObjectURL(await res.blob());
    a.download = `fleet-trips-${r.from}-to-${r.to}.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  },
};

// ── Houston time helpers ──────────────────────────────────────────────
const TZ = "America/Chicago";

export function houstonTime(iso: string, withDay = true): string {
  if (!iso) return "never";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("en-US", { timeZone: TZ, ...(withDay ? { weekday: "short", month: "short", day: "numeric" } : {}), hour: "numeric", minute: "2-digit" });
}

export function houstonToday(): string {
  return new Date().toLocaleDateString("en-CA", { timeZone: TZ });
}

export function ago(iso: string): string {
  if (!iso) return "never";
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 90) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} days ago`;
}

/** "2026-11-30T09:15" typed as Houston wall time -> UTC ISO. */
export function houstonLocalToIso(local: string): string {
  if (!local) return "";
  const [d, t] = local.split("T");
  const [y, m, day] = d.split("-").map(Number);
  const [hh, mm] = (t || "00:00").split(":").map(Number);
  const guess = Date.UTC(y, m - 1, day, hh, mm);
  const shown = new Date(new Date(guess).toLocaleString("en-US", { timeZone: TZ }));
  const asUtc = new Date(new Date(guess).toLocaleString("en-US", { timeZone: "UTC" }));
  const offset = asUtc.getTime() - shown.getTime();
  return new Date(guess + offset).toISOString();
}

export function houstonNowLocal(): string {
  const p = new Intl.DateTimeFormat("en-CA", { timeZone: TZ, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false })
    .formatToParts(new Date()).reduce<Record<string, string>>((a, x) => ({ ...a, [x.type]: x.value }), {});
  return `${p.year}-${p.month}-${p.day}T${p.hour === "24" ? "00" : p.hour}:${p.minute}`;
}
