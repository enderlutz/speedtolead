// Fleet: Bouncie truck trackers (2026-11-29). Admin only. Plan: docs/fleet-bouncie.md.
// Phase 1-3: connect Bouncie, devices + the test-to-company-truck move, live
// truck cards, a day's trips on a map, alerts, and events on hold. Job matching
// and payroll review come later and never change pay automatically.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { MapContainer, TileLayer, Polyline, CircleMarker, Popup, useMap } from "react-leaflet";
import "leaflet/dist/leaflet.css";
import { toast } from "sonner";
import { AlertTriangle, Battery, Link2, Loader2, MapPin, RefreshCw, Truck, Wrench } from "lucide-react";
import {
  fleetApi, houstonTime, houstonToday, ago, houstonLocalToIso, houstonNowLocal,
  type FleetAlert, type FleetDevice, type FleetHealth, type FleetHeldEvent, type FleetVehicle, type FleetVehicleDetail,
} from "@/lib/fleetApi";

const HOUSTON: [number, number] = [29.95, -95.6];

function errText(e: unknown): string {
  const m = e instanceof Error ? e.message : String(e);
  const body = m.replace(/^\d+:\s*/, "");
  try { return JSON.parse(body).detail || body; } catch { return body; }
}

function Card({ title, icon, children, right }: { title: string; icon?: React.ReactNode; children: React.ReactNode; right?: React.ReactNode }) {
  return (
    <section className="rounded-2xl border bg-card p-4 shadow-sm">
      <div className="mb-3 flex items-center justify-between gap-2">
        <h2 className="flex items-center gap-2 text-base font-semibold">{icon}{title}</h2>
        {right}
      </div>
      {children}
    </section>
  );
}

function Btn({ children, onClick, busy, tone = "dark", disabled }: { children: React.ReactNode; onClick: () => void; busy?: boolean; tone?: "dark" | "light" | "red"; disabled?: boolean }) {
  const cls = tone === "dark" ? "bg-foreground text-background" : tone === "red" ? "bg-red-600 text-white" : "border bg-background";
  return (
    <button type="button" onClick={onClick} disabled={busy || disabled}
            className={`inline-flex min-h-[44px] items-center justify-center gap-2 rounded-xl px-4 text-sm font-semibold disabled:opacity-50 ${cls}`}>
      {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : null}{children}
    </button>
  );
}

function TestBadge({ test }: { test: boolean }) {
  return test
    ? <span className="rounded-full bg-amber-100 px-2 py-0.5 text-xs font-bold text-amber-900">TEST · not counted</span>
    : <span className="rounded-full bg-emerald-100 px-2 py-0.5 text-xs font-bold text-emerald-900">Company</span>;
}

const STATE_STYLE: Record<string, string> = {
  moving: "bg-emerald-600 text-white", parked: "bg-slate-200 text-slate-900", unknown: "bg-amber-200 text-amber-950",
};

function FitPaths({ paths, point, fitKey }: { paths: [number, number][][]; point: [number, number] | null; fitKey: string }) {
  const map = useMap();
  const fitted = useRef("");
  useEffect(() => {
    // Fit everything once per truck/day; on the live refresh after that, only
    // pan when the truck drives off the visible map (keeps the user's zoom).
    const all = [...paths.flat(), ...(point ? [point] : [])] as [number, number][];
    if (fitted.current !== fitKey) {
      fitted.current = fitKey;
      if (all.length > 1) map.fitBounds(all, { padding: [24, 24], maxZoom: 16 });
      else if (point) map.setView(point, 14);
    } else if (point && !map.getBounds().contains(point)) {
      map.panTo(point);
    }
  }, [map, paths, point, fitKey]);
  return null;
}

// ── connection ─────────────────────────────────────────────────────────
function Connection({ health, reload }: { health: FleetHealth | null; reload: () => void }) {
  const [busy, setBusy] = useState("");
  if (!health) return <Card title="Bouncie connection" icon={<Link2 className="h-4 w-4" />}><Loader2 className="h-4 w-4 animate-spin" /></Card>;
  const connected = health.status === "connected";
  const run = async (name: string, fn: () => Promise<unknown>, ok?: string) => {
    setBusy(name);
    try { await fn(); if (ok) toast.success(ok); reload(); } catch (e) { toast.error(errText(e)); } finally { setBusy(""); }
  };
  return (
    <Card title="Bouncie connection" icon={<Link2 className="h-4 w-4" />}
          right={<span className={`rounded-full px-2.5 py-1 text-xs font-bold ${connected ? "bg-emerald-100 text-emerald-900" : health.status === "needs_reconnect" ? "bg-red-100 text-red-900" : "bg-slate-100 text-slate-700"}`}>
            {connected ? "Connected" : health.status === "needs_reconnect" ? "Needs reconnect" : "Not connected"}</span>}>
      {health.missing_config.length ? (
        <p className="mb-3 rounded-xl bg-amber-50 p-3 text-sm text-amber-950">
          Set these on the server (Railway) before connecting: <b>{health.missing_config.join(", ")}</b>
        </p>
      ) : null}
      <dl className="grid grid-cols-2 gap-x-3 gap-y-1 text-sm">
        <dt className="text-muted-foreground">Account</dt><dd>{health.account || "—"}</dd>
        <dt className="text-muted-foreground">Last webhook</dt><dd>{ago(health.last_webhook_at)}</dd>
        <dt className="text-muted-foreground">Last catch-up</dt><dd>{ago(health.last_sync_at)}</dd>
        <dt className="text-muted-foreground">Events</dt>
        <dd>{health.events.processed || 0} done · {health.events.quarantined || 0} on hold · {health.events.error || 0} failed</dd>
      </dl>
      {health.last_error ? <p className="mt-2 text-sm text-red-700">Last problem ({ago(health.last_error_at)}): {health.last_error}</p> : null}
      <div className="mt-3 flex flex-wrap gap-2">
        {!connected ? (
          <Btn busy={busy === "c"} disabled={health.missing_config.length > 0}
               onClick={() => run("c", async () => { const { url } = await fleetApi.authUrl(); window.location.href = url; })}>
            {health.status === "needs_reconnect" ? "Reconnect Bouncie" : "Connect Bouncie"}
          </Btn>
        ) : (
          <>
            <Btn busy={busy === "s"} onClick={() => run("s", () => fleetApi.sync(3), "Vehicles and trips refreshed")}><RefreshCw className="h-4 w-4" />Refresh now</Btn>
            <Btn tone="light" busy={busy === "d"} onClick={() => { if (confirm("Disconnect Bouncie? Saved trips stay.")) run("d", fleetApi.disconnect, "Disconnected"); }}>Disconnect</Btn>
          </>
        )}
      </div>
      <div className="mt-3 flex flex-wrap gap-2 text-sm">
        {(["fleet_ingest"] as const).map((f) => (
          <label key={f} className="flex min-h-[44px] items-center gap-2 rounded-xl border px-3">
            <input type="checkbox" checked={!!health.flags[f]} onChange={(e) => run("f", () => fleetApi.setFlag(f, e.target.checked))} />
            Process incoming events
          </label>
        ))}
      </div>
    </Card>
  );
}

// ── devices (setup + move) ─────────────────────────────────────────────
function DeviceRow({ d, reload }: { d: FleetDevice; reload: () => void }) {
  const [label, setLabel] = useState(d.state === "vin_changed" ? "Company truck" : `${d.year || ""} ${d.make} ${d.model}`.trim() || "Test truck");
  const [mode, setMode] = useState<"test" | "business">("test");
  const [when, setWhen] = useState(houstonNowLocal());
  const [busy, setBusy] = useState(false);
  const go = async (fn: () => Promise<unknown>, ok: string) => {
    setBusy(true);
    try { await fn(); toast.success(ok); reload(); } catch (e) { toast.error(errText(e)); } finally { setBusy(false); }
  };
  return (
    <div className="rounded-xl border p-3 text-sm">
      <p className="font-semibold">Device …{d.imei.slice(-4)} · {d.year} {d.make} {d.model}</p>
      <p className="text-muted-foreground">Bouncie says VIN {d.vin || "unknown"} · updated {ago(d.last_updated)}</p>
      {d.state === "matches" ? <p className="mt-1">In <b>{d.vehicle_label}</b> ({d.vehicle_mode}). All good.</p> : null}
      {d.state === "not_set_up" ? (
        <div className="mt-2 space-y-2">
          <p>Not set up yet. Its events are on hold until you set it up.</p>
          <input className="min-h-[44px] w-full rounded-xl border px-3" value={label} onChange={(e) => setLabel(e.target.value)} placeholder="Name, e.g. Test truck" />
          <div className="flex gap-2">
            {(["test", "business"] as const).map((m) => (
              <button key={m} type="button" onClick={() => setMode(m)}
                      className={`min-h-[44px] flex-1 rounded-xl border px-3 font-semibold ${mode === m ? "bg-foreground text-background" : ""}`}>
                {m === "test" ? "Test vehicle (not counted)" : "Company truck"}
              </button>
            ))}
          </div>
          <Btn busy={busy} onClick={() => go(() => fleetApi.setup({ imei: d.imei, vin: d.vin, label, mode }), "Device set up")}>Set up this device</Btn>
        </div>
      ) : null}
      {d.state === "vin_changed" ? (
        <div className="mt-2 space-y-2 rounded-xl bg-amber-50 p-3">
          <p className="font-semibold text-amber-950">The device moved: it was in {d.vehicle_label} ({d.vehicle_vin}), now Bouncie shows VIN {d.vin}.</p>
          <p>Check the VIN on the door sticker matches, then enter when you actually plugged it in. Earlier trips stay with {d.vehicle_label}. Business reporting stays off until you turn it on.</p>
          <input className="min-h-[44px] w-full rounded-xl border px-3" value={label} onChange={(e) => setLabel(e.target.value)} />
          <label className="block">Plugged into the new truck at (Houston time)
            <input type="datetime-local" className="mt-1 min-h-[44px] w-full rounded-xl border px-3" value={when} onChange={(e) => setWhen(e.target.value)} />
          </label>
          <Btn busy={busy} onClick={() => go(() => fleetApi.transfer({ imei: d.imei, new_vin: d.vin, effective_at: houstonLocalToIso(when), label }), "Move confirmed")}>Confirm move</Btn>
        </div>
      ) : null}
    </div>
  );
}

// ── truck card ─────────────────────────────────────────────────────────
function VehicleCard({ v, selected, onPick, reload }: { v: FleetVehicle; selected: boolean; onPick: () => void; reload: () => void }) {
  const [when, setWhen] = useState(houstonNowLocal());
  const [busy, setBusy] = useState(false);
  const go = async (fn: () => Promise<unknown>, ok: string) => {
    setBusy(true);
    try { await fn(); toast.success(ok); reload(); } catch (e) { toast.error(errText(e)); } finally { setBusy(false); }
  };
  return (
    <div className={`rounded-2xl border p-4 ${selected ? "ring-2 ring-foreground" : ""}`}>
      <button type="button" onClick={onPick} className="w-full text-left">
        <div className="flex flex-wrap items-center gap-2">
          <Truck className="h-5 w-5" /><span className="text-base font-semibold">{v.label}</span><TestBadge test={v.is_test} />
          <span className={`rounded-full px-2 py-0.5 text-xs font-bold ${STATE_STYLE[v.state]}`}>
            {v.state === "moving" ? "Moving" : v.state === "parked" ? "Parked" : "No fresh signal"}
          </span>
        </div>
        <p className="mt-1 text-sm text-muted-foreground">
          {v.state === "parked" && v.since ? `Parked since ${houstonTime(v.since, false)}` : v.state === "moving" ? `Driving${v.speed_mph != null ? ` · ${Math.round(v.speed_mph)} mph` : ""}` : `Last heard ${ago(v.last_seen_at)}`}
        </p>
        <p className="text-sm">{v.last_address || (v.last_lat != null ? `${v.last_lat.toFixed(4)}, ${v.last_lng?.toFixed(4)}` : "No position yet")}</p>
        <p className="mt-1 text-sm">Today: <b>{v.today?.trips ?? 0}</b> trips · <b>{v.today?.miles ?? 0}</b> mi
          {v.odometer_mi != null ? ` · odometer ${Math.round(v.odometer_mi).toLocaleString()} (${v.odometer_source})` : ""}</p>
        <div className="mt-1 flex flex-wrap gap-2 text-sm">
          {v.battery_status && v.battery_status !== "normal" ? <span className="flex items-center gap-1 text-red-700"><Battery className="h-4 w-4" />Battery {v.battery_status}</span> : null}
          {v.mil_on ? <span className="flex items-center gap-1 text-red-700"><Wrench className="h-4 w-4" />Check engine on</span> : null}
          {v.open_alerts ? <span className="flex items-center gap-1 text-amber-800"><AlertTriangle className="h-4 w-4" />{v.open_alerts} alert(s)</span> : null}
        </div>
      </button>
      {v.mode === "business" ? (
        <div className="mt-3 rounded-xl bg-muted/50 p-3 text-sm">
          {v.reporting_on ? (
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span>Counting for the business since {houstonTime(v.reporting_from)}</span>
              <Btn tone="light" busy={busy} onClick={() => go(() => fleetApi.reportingOff(v.id), "Reporting off")}>Stop counting</Btn>
            </div>
          ) : (
            <div className="space-y-2">
              <p>Not counted for the business yet. Turn it on once the move checks out.</p>
              <input type="datetime-local" className="min-h-[44px] w-full rounded-xl border px-3" value={when} onChange={(e) => setWhen(e.target.value)} />
              <Btn busy={busy} onClick={() => go(() => fleetApi.reportingOn(v.id, houstonLocalToIso(when)), "Business reporting on")}>Start counting from this time</Btn>
            </div>
          )}
        </div>
      ) : null}
    </div>
  );
}

// ── day map ────────────────────────────────────────────────────────────
function DayView({ vehicleId }: { vehicleId: string }) {
  const [day, setDay] = useState(houstonToday());
  const [d, setD] = useState<FleetVehicleDetail | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    setD(null); setErr("");
    let live = true;
    const load = () => fleetApi.vehicle(vehicleId, day).then((x) => { if (live) { setD(x); setErr(""); } })
      .catch((e) => { if (live) setErr(errText(e)); });
    load();
    // Today: refresh every 20 s so the dot and the open trip follow the truck
    // (Bouncie sends a point about every 15-30 s while driving).
    const t = day === houstonToday() ? window.setInterval(load, 20_000) : undefined;
    return () => { live = false; if (t) window.clearInterval(t); };
  }, [vehicleId, day]);
  const paths = useMemo(() => (d?.trips || []).map((t) => t.path).filter((p) => p.length > 1), [d]);
  const point: [number, number] | null = d?.vehicle.last_lat != null && d?.vehicle.last_lng != null ? [d.vehicle.last_lat, d.vehicle.last_lng] : null;
  return (
    <Card title={d ? `${d.vehicle.label}: trips` : "Trips"} icon={<MapPin className="h-4 w-4" />}
          right={<input type="date" className="min-h-[44px] rounded-xl border px-3 text-sm" value={day} onChange={(e) => setDay(e.target.value)} />}>
      {err ? <p className="text-sm text-red-700">{err}</p> : null}
      {!d && !err ? <Loader2 className="h-4 w-4 animate-spin" /> : null}
      {d ? (
        <>
          {d.vehicle.is_test ? <p className="mb-2 rounded-xl bg-amber-50 p-2 text-sm text-amber-950">Test vehicle: these trips never count toward jobs, hours, pay or truck reports.</p> : null}
          <div className="isolate h-[360px] overflow-hidden rounded-xl border sm:h-[460px]">
            <MapContainer center={point || HOUSTON} zoom={11} scrollWheelZoom style={{ height: "100%", width: "100%" }}>
              <TileLayer attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
                         url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png" />
              <FitPaths paths={paths} point={point} fitKey={`${vehicleId}|${day}`} />
              {paths.map((p, i) => <Polyline key={i} positions={p} pathOptions={{ color: i % 2 ? "#b45309" : "#1d4ed8", weight: 4 }} />)}
              {point ? (
                <CircleMarker center={point} radius={9} pathOptions={{ color: "#111", fillColor: "#facc15", fillOpacity: 1 }}>
                  <Popup>{d.vehicle.state === "moving" ? "Driving now" : "Last known spot"} · {ago(d.vehicle.last_seen_at)}</Popup>
                </CircleMarker>
              ) : null}
            </MapContainer>
          </div>
          <ul className="mt-3 space-y-2">
            {d.trips.length === 0 ? <li className="text-sm text-muted-foreground">No trips this day.</li> : null}
            {d.trips.map((t) => (
              <li key={t.id} className="rounded-xl border p-3 text-sm">
                <p className="font-semibold">{houstonTime(t.start_at, false)} → {t.end_at ? houstonTime(t.end_at, false) : "still driving"}</p>
                <p className="text-muted-foreground">
                  {t.distance_mi != null ? `${t.distance_mi.toFixed(1)} mi` : "distance pending"}
                  {t.duration_s != null ? ` · ${Math.round(t.duration_s / 60)} min` : ""}
                  {t.max_mph != null ? ` · top ${Math.round(t.max_mph)} mph` : ""}
                  {` · route from ${t.path_source}`}{t.reconciled ? " · checked with Bouncie" : ""}
                </p>
              </li>
            ))}
          </ul>
          {d.assignments.length ? (
            <details className="mt-3 text-sm">
              <summary className="min-h-[44px] cursor-pointer py-2 font-semibold">Device history</summary>
              <ul className="space-y-1">
                {d.assignments.map((a, i) => (
                  <li key={i}>Device …{a.imei_tail}: {a.start_at.startsWith("2000-") ? "from setup" : houstonTime(a.start_at)} → {a.end_at ? houstonTime(a.end_at) : "now"} · VIN {a.verified_vin} · {a.note} by {a.confirmed_by}</li>
                ))}
              </ul>
            </details>
          ) : null}
        </>
      ) : null}
    </Card>
  );
}

// ── alerts + on hold ───────────────────────────────────────────────────
function Alerts({ alerts, reload }: { alerts: FleetAlert[]; reload: () => void }) {
  const act = async (fn: () => Promise<unknown>) => { try { await fn(); reload(); } catch (e) { toast.error(errText(e)); } };
  return (
    <Card title={`Alerts (${alerts.length})`} icon={<AlertTriangle className="h-4 w-4" />}>
      {alerts.length === 0 ? <p className="text-sm text-muted-foreground">Nothing open.</p> : null}
      <ul className="space-y-2">
        {alerts.map((a) => (
          <li key={a.id} className="rounded-xl border p-3 text-sm">
            <p className="flex flex-wrap items-center gap-2 font-semibold">{a.kind.replace(/_/g, " ")} {a.is_test ? <TestBadge test /> : null}{a.count > 1 ? <span className="text-muted-foreground">×{a.count}</span> : null}</p>
            <p>{a.message}</p>
            <p className="text-muted-foreground">{houstonTime(a.last_at)}{a.acknowledged_at ? ` · seen by ${a.acknowledged_by}` : ""}</p>
            <div className="mt-2 flex gap-2">
              {!a.acknowledged_at ? <Btn tone="light" onClick={() => act(() => fleetApi.ack(a.id))}>Seen</Btn> : null}
              <Btn tone="light" onClick={() => act(() => fleetApi.resolve(a.id))}>Resolved</Btn>
            </div>
          </li>
        ))}
      </ul>
    </Card>
  );
}

function OnHold({ events }: { events: FleetHeldEvent[] }) {
  if (!events.length) return null;
  return (
    <Card title={`On hold (${events.length})`}>
      <p className="mb-2 text-sm text-muted-foreground">Events we couldn't tie to a set-up truck. Nothing is guessed. They're kept and rerun after a device is set up or a move is confirmed.</p>
      <ul className="space-y-1 text-sm">
        {events.slice(0, 40).map((e) => (
          <li key={e.id}>{houstonTime(e.observed_at)} · {e.type} · device …{e.imei_tail} · VIN {e.vin || "?"} · <b>{e.reason.replace(/_/g, " ")}</b></li>
        ))}
      </ul>
    </Card>
  );
}

export default function Fleet() {
  const [health, setHealth] = useState<FleetHealth | null>(null);
  const [vehicles, setVehicles] = useState<FleetVehicle[]>([]);
  const [devices, setDevices] = useState<FleetDevice[]>([]);
  const [alerts, setAlerts] = useState<FleetAlert[]>([]);
  const [held, setHeld] = useState<FleetHeldEvent[]>([]);
  const [picked, setPicked] = useState<string>("");

  const reload = useCallback(() => {
    fleetApi.health().then(setHealth).catch((e) => toast.error(errText(e)));
    fleetApi.overview().then((o) => {
      setVehicles(o.vehicles);
      setPicked((p) => p || o.vehicles[0]?.id || "");
    }).catch(() => {});
    fleetApi.devices().then((d) => setDevices(d.devices)).catch(() => {});
    fleetApi.alerts().then((a) => setAlerts(a.alerts)).catch(() => {});
    fleetApi.held().then((h) => setHeld(h.events.filter((e) => e.status === "quarantined"))).catch(() => {});
  }, []);

  useEffect(() => {
    const q = new URLSearchParams(window.location.search).get("bouncie");
    if (q === "connected") toast.success("Bouncie connected");
    else if (q) toast.error(q === "state" ? "Sign-in check failed. Try Connect again." : "Bouncie sign-in didn't finish. Try again.");
    if (q) window.history.replaceState(null, "", "/fleet");
    reload();
    const t = window.setInterval(reload, 20_000);
    return () => window.clearInterval(t);
  }, [reload]);

  return (
    <div className="mx-auto max-w-5xl space-y-4 p-4">
      <div>
        <h1 className="text-2xl font-bold">Fleet</h1>
        <p className="text-sm text-muted-foreground">Truck trackers (Bouncie). Read-only: nothing here changes jobs, hours or pay.</p>
      </div>
      <Connection health={health} reload={reload} />
      {devices.length ? (
        <Card title="Devices"><div className="space-y-2">{devices.map((d) => <DeviceRow key={d.imei} d={d} reload={reload} />)}</div></Card>
      ) : null}
      {vehicles.length ? (
        <div className="grid gap-3 sm:grid-cols-2">
          {vehicles.map((v) => <VehicleCard key={v.id} v={v} selected={v.id === picked} onPick={() => setPicked(v.id)} reload={reload} />)}
        </div>
      ) : health?.status === "connected" ? <p className="text-sm text-muted-foreground">No trucks set up yet. Set up the device above.</p> : null}
      {picked ? <DayView vehicleId={picked} /> : null}
      <Alerts alerts={alerts} reload={reload} />
      <OnHold events={held} />
    </div>
  );
}
