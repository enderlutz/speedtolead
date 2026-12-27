// Fleet → Devices: the Bouncie connection, every tracker, and which truck it's in.
import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { ago, fleetApi, houstonLocalToIso, houstonNowLocal, houstonTime, type FleetDevice, type FleetHealth } from "@/lib/fleetApi";
import { CountIt } from "./Overview";
import { errText, field } from "./format";
import { Btn, Loading, Panel, Problem } from "./parts";

function Connection({ h, changed }: { h: FleetHealth; changed: () => void }) {
  const [busy, setBusy] = useState("");
  const [sure, setSure] = useState(false);
  const on = h.status === "connected";
  const run = async (name: string, fn: () => Promise<unknown>, ok = "") => { setBusy(name); try { await fn(); if (ok) toast.success(ok); changed(); } catch (e) { toast.error(errText(e)); } finally { setBusy(""); } };
  const signIn = () => run("c", async () => { window.location.href = (await fleetApi.authUrl()).url; });
  const facts: [string, string][] = [["Truck list and readings", ago(h.sync.inventory_at || h.last_sync_at)], ["Finished trips", ago(h.sync.trips_at || h.last_sync_at)], ["Last live update", ago(h.last_webhook_at)],
    ["Updates handled", `${(h.events.processed || 0).toLocaleString()} · ${h.events.quarantined || 0} on hold · ${h.events.error || 0} failed`]];
  return (
    <Panel title="Bouncie connection" right={<span className="text-[14px] font-semibold">{on ? "Connected" : h.status === "needs_reconnect" ? "Needs you to sign in again" : "Not connected"}</span>}>
      {h.missing_config.length ? <div className="mb-3"><Problem text={`Missing on the server: ${h.missing_config.join(", ")}`} /></div> : null}
      {h.last_error ? <div className="mb-3"><Problem text={`Last sync failed ${ago(h.last_error_at)}: ${h.sync.error || h.last_error}`} /></div> : null}
      <dl className="grid gap-x-6 text-[14px] sm:grid-cols-2">{facts.map(([k, v]) => <div key={k} className="flex justify-between gap-3 border-b py-2"><dt className="text-muted-foreground">{k}</dt><dd className="text-right font-medium">{v}</dd></div>)}</dl>
      <p className="mt-3 text-[14px] text-muted-foreground">Bouncie only shares the trucks you tick when you sign in. If you add a truck, sign in again and tick all of them. Nothing saved here is lost.</p>
      <div className="mt-3 flex flex-wrap gap-2">
        <Btn kind={on ? "light" : "dark"} busy={busy === "c"} disabled={h.missing_config.length > 0} onClick={signIn}>{on ? "Sign in again to add a truck" : "Sign in to Bouncie"}</Btn>
        {on ? (sure ? <><Btn busy={busy === "d"} className="border-red-400 text-red-800" onClick={() => run("d", fleetApi.disconnect, "Disconnected")}>Yes, disconnect</Btn><Btn onClick={() => setSure(false)}>Keep it</Btn></> : <Btn onClick={() => setSure(true)}>Disconnect</Btn>) : null}
        {!h.flags.fleet_ingest ? <Btn kind="gold" onClick={() => run("f", () => fleetApi.setFlag("fleet_ingest", true), "Updates are on")}>Updates are paused. Turn them on</Btn> : null}
      </div>
    </Panel>
  );
}

function Device({ d, changed }: { d: FleetDevice; changed: () => void }) {
  const [label, setLabel] = useState(d.vehicle_label && d.state === "matches" ? d.vehicle_label : d.nickname || "");
  const [mode, setMode] = useState<"" | "test" | "business">("");
  const [when, setWhen] = useState(houstonNowLocal());
  const [busy, setBusy] = useState(false);
  const go = async (fn: () => Promise<unknown>, ok: string) => { setBusy(true); try { await fn(); toast.success(ok); changed(); } catch (e) { toast.error(errText(e)); } finally { setBusy(false); } };
  const car = [d.year, d.make, d.model].filter(Boolean).join(" ");
  return (
    <Panel title={d.state === "matches" ? d.vehicle_label : d.nickname || `Tracker …${d.imei_tail}`}
      right={<span className="text-[14px] font-semibold">{d.state === "not_set_up" ? "Not set up" : d.state === "vin_changed" ? "In a different truck" : d.vehicle_mode === "test" ? "Test, not counted" : d.counting_from ? "Company truck, counted" : "Company truck, not counted yet"}</span>}>
      <p className="text-[14px] text-muted-foreground">Tracker …{d.imei_tail} · VIN …{d.vin_tail || "unknown"}{car ? ` · ${car}` : ""}</p>
      {!d.shared ? <div className="mt-2"><Problem text="Bouncie isn't sharing this one with the dashboard. Sign in again above and tick every truck." /></div> : null}
      {d.state === "matches" ? (
        <>
          <dl className="mt-3 grid gap-x-6 text-[14px] sm:grid-cols-2">
            {([["Last reading", ago(d.last_updated)], ["Trips saved", String(d.trips)], ["First trip", d.first_trip_at ? houstonTime(d.first_trip_at) : "None yet"], ["Trips seen live", `${d.live_trips} of ${d.trips}`],
              ...(d.counting_from ? [["Counted from", houstonTime(d.counting_from)]] : [])] as [string, string][]).map(([k, v]) => <div key={k} className="flex justify-between gap-3 border-b py-2"><dt className="text-muted-foreground">{k}</dt><dd className="text-right font-medium">{v}</dd></div>)}
          </dl>
          {d.trips > 0 && d.live_trips === 0 ? <p className="mt-2 text-[14px] text-muted-foreground">Its saved trips came from the catch-up. Live updates haven't been seen yet and should start on its next drive.</p> : null}
          {d.vehicle_id && !d.counting_from ? <div className="mt-3"><CountIt id={d.vehicle_id} label={d.vehicle_label} trips={d.trips} reload={changed} /></div> : null}
          <details className="mt-2 text-[14px]"><summary className="min-h-11 cursor-pointer py-2.5 font-semibold">Rename, change type, history</summary>
            <form className="flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); go(() => fleetApi.rename(d.vehicle_id!, label), "Renamed"); }}>
              <input className={`${field} min-w-0 flex-1`} value={label} onChange={(e) => setLabel(e.target.value)} aria-label="Truck name" /><button type="submit" disabled={busy || !label.trim()} className="min-h-11 rounded-xl border px-3.5 font-semibold disabled:opacity-50">Rename</button>
            </form>
            {d.vehicle_mode === "business" ? <Btn className="mt-2" busy={busy} onClick={() => go(() => fleetApi.classify(d.vehicle_id!, "test"), "It's a test truck now")}>Make it a test truck (stops counting all its trips)</Btn> : null}
            <ul className="mt-3 space-y-1">{d.history.map((x, i) => <li key={i}>In {x.label} {x.start_at.startsWith("2000-") ? "since it was installed" : `from ${houstonTime(x.start_at)}`}{x.end_at ? ` to ${houstonTime(x.end_at)}` : ""} (set by {x.by})</li>)}</ul>
          </details>
        </>
      ) : (
        <div className="mt-3 space-y-3 text-[14px]">
          {d.state === "vin_changed" ? <p>It was in {d.vehicle_label} (VIN …{d.vehicle_vin_tail}) and now reports VIN {d.vin}. Check that against the door sticker. Trips from before the move stay with {d.vehicle_label}.</p>
            : <p>Its data is on hold until you say which truck this is. Check VIN {d.vin || "unknown"} against the door sticker.</p>}
          <label className="block font-medium">Truck name<input className={`${field} mt-1 w-full`} value={label} onChange={(e) => setLabel(e.target.value)} placeholder="Sterling Truck 003" /></label>
          {d.state === "not_set_up" ? (
            <div role="group" aria-label="What is it?" className="grid gap-2 sm:grid-cols-2">
              <Btn pressed={mode === "business"} kind={mode === "business" ? "dark" : "light"} onClick={() => setMode("business")}>Company truck, count it</Btn>
              <Btn pressed={mode === "test"} kind={mode === "test" ? "dark" : "light"} onClick={() => setMode("test")}>Test, don't count it</Btn>
            </div>
          ) : <label className="block font-medium">Plugged in at (Houston time)<input type="datetime-local" className={`${field} mt-1 w-full`} value={when} onChange={(e) => setWhen(e.target.value)} /></label>}
          {d.state === "not_set_up" ? <Btn kind="gold" busy={busy} disabled={!mode || !label.trim()} onClick={() => mode && go(() => fleetApi.setup({ imei: d.imei, vin: d.vin, label, mode }), "Truck set up")}>Set up this truck</Btn>
            : <Btn kind="gold" busy={busy} disabled={!label.trim()} onClick={() => go(() => fleetApi.transfer({ imei: d.imei, new_vin: d.vin, effective_at: houstonLocalToIso(when), label }), "Move confirmed")}>Confirm the move</Btn>}
        </div>
      )}
    </Panel>
  );
}

export function Devices({ changed, tick }: { changed: () => void; tick: number }) {
  const [h, setH] = useState<FleetHealth | null>(null);
  const [d, setD] = useState<FleetDevice[] | null>(null);
  const [err, setErr] = useState("");
  const load = useCallback(() => Promise.all([fleetApi.health(), fleetApi.devices()]).then(([a, b]) => { setH(a); setD(b.devices); setErr(""); }).catch((e) => setErr(errText(e))), []);
  useEffect(() => { load(); }, [load, tick]);
  const all = () => { load(); changed(); };
  return (
    <div className="space-y-4">
      {err ? <Problem text={err} retry={load} /> : null}
      {h ? <Connection h={h} changed={all} /> : err ? null : <Loading what="the connection" />}
      {d?.map((x) => <Device key={`${x.imei_tail}-${x.state}`} d={x} changed={all} />)}
      {d && !d.length ? <Panel>No trackers yet. Sign in to Bouncie to find them.</Panel> : null}
    </div>
  );
}
