// Fleet (Bouncie truck trackers), 2026-11-29. Admin-only endpoints in
// backend/api/fleet.py. Plan: docs/fleet-bouncie.md.
import { apiRequest } from "@/lib/api";

export type FleetState = "moving" | "parked" | "unknown";

export interface FleetVehicle {
  id: string; label: string; vin: string; make: string; model: string; year: number | null; nickname: string;
  mode: "test" | "business"; is_test: boolean; enabled: boolean; reporting_from: string; reporting_on: boolean;
  last_lat: number | null; last_lng: number | null; last_address: string; last_seen_at: string;
  odometer_mi: number | null; odometer_source: string; fuel_level_pct: number | null; battery_status: string;
  mil_on: boolean | null; state: FleetState; since: string; age_s: number | null; speed_mph: number | null;
  imei_tail?: string; today?: { trips: number; miles: number }; open_alerts?: number;
}

export interface FleetHealth {
  status: "connected" | "disconnected" | "needs_reconnect"; account: string; connected_at: string; connected_by: string;
  last_webhook_at: string; last_sync_at: string; last_refresh_at: string; last_error: string; last_error_at: string;
  missing_config: string[]; events: Record<string, number>; flags: Record<string, boolean>;
}

export interface FleetDevice {
  imei: string; vin: string; nickname: string; make: string; model: string; year: number | null; last_updated: string;
  state: "not_set_up" | "matches" | "vin_changed"; vehicle_id: string | null; vehicle_label: string;
  vehicle_vin: string; vehicle_mode: string;
}

export interface FleetAlert {
  id: string; kind: string; message: string; first_at: string; last_at: string; count: number; is_test: boolean;
  acknowledged_at: string; acknowledged_by: string; resolved_at: string; imei_tail: string;
}

export interface FleetTrip {
  id: string; start_at: string; end_at: string; status: string; is_test: boolean; distance_mi: number | null;
  duration_s: number | null; idle_s: number | null; max_mph: number | null; avg_mph: number | null; source: string;
  reconciled: boolean; path: [number, number][]; path_source: string;
}

export interface FleetVehicleDetail {
  vehicle: FleetVehicle; day: string; trips: FleetTrip[];
  assignments: { imei_tail: string; start_at: string; end_at: string; verified_vin: string; confirmed_by: string; note: string }[];
  alerts: FleetAlert[];
}

export interface FleetHeldEvent { id: string; status: string; type: string; imei_tail: string; vin: string; observed_at: string; reason: string }

const post = <T,>(path: string, body: unknown) => apiRequest<T>(path, { method: "POST", body: JSON.stringify(body) });

export const fleetApi = {
  health: () => apiRequest<FleetHealth>("/api/fleet/health"),
  overview: () => apiRequest<{ day: string; vehicles: FleetVehicle[]; off?: boolean }>("/api/fleet/overview"),
  vehicle: (id: string, day: string) => apiRequest<FleetVehicleDetail>(`/api/fleet/vehicles/${id}?day=${encodeURIComponent(day)}`),
  devices: () => apiRequest<{ devices: FleetDevice[] }>("/api/fleet/devices"),
  alerts: () => apiRequest<{ alerts: FleetAlert[] }>("/api/fleet/alerts"),
  held: () => apiRequest<{ events: FleetHeldEvent[] }>("/api/fleet/quarantine"),
  audit: () => apiRequest<{ audit: { at: string; who: string; action: string; detail: string }[] }>("/api/fleet/audit"),
  authUrl: () => apiRequest<{ url: string }>("/api/integrations/bouncie/auth-url"),
  sync: (days = 3) => post<Record<string, unknown>>("/api/integrations/bouncie/sync", { days }),
  disconnect: () => post<{ ok: boolean }>("/api/integrations/bouncie/disconnect", {}),
  setup: (b: { imei: string; vin: string; label: string; mode: "test" | "business" }) => post<{ vehicle: FleetVehicle }>("/api/fleet/devices/setup", b),
  transfer: (b: { imei: string; new_vin: string; effective_at: string; label: string }) => post<{ vehicle: FleetVehicle }>("/api/fleet/devices/transfer", b),
  reportingOn: (id: string, from_at: string) => post<{ vehicle: FleetVehicle }>(`/api/fleet/vehicles/${id}/reporting`, { from_at }),
  reportingOff: (id: string) => apiRequest<{ vehicle: FleetVehicle }>(`/api/fleet/vehicles/${id}/reporting`, { method: "DELETE" }),
  editVehicle: (id: string, b: { label?: string; enabled?: boolean }) => post<{ vehicle: FleetVehicle }>(`/api/fleet/vehicles/${id}`, b),
  ack: (id: string) => post<unknown>(`/api/fleet/alerts/${id}/ack`, {}),
  resolve: (id: string) => post<unknown>(`/api/fleet/alerts/${id}/resolve`, {}),
  setFlag: (name: string, on: boolean) => post<{ flags: Record<string, boolean> }>("/api/fleet/flags", { name, on }),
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
