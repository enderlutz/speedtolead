// Fleet command center (2026-12-26). Alan only. Plan: docs/fleet-bouncie.md.
// The tabs, dates and truck live in the address, so a view can be reopened.
// Read-only toward jobs, hours and pay, and it never texts anyone.
import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { RefreshCw, Truck } from "lucide-react";
import { toast } from "sonner";
import { cn } from "@/lib/utils";
import { ago, fleetApi, type FleetIssue, type FleetOverview, type FleetReport, type FleetTrip } from "@/lib/fleetApi";
import { Devices } from "@/components/fleet/Devices";
import { Health } from "@/components/fleet/Health";
import { Overview } from "@/components/fleet/Overview";
import { errText, field, presetRange, PRESETS, type Preset } from "@/components/fleet/format";
import { Btn, Loading, Problem } from "@/components/fleet/parts";
import { Reports } from "@/components/fleet/Reports";
import { Trips } from "@/components/fleet/Trips";

const TABS = [["overview", "Overview"], ["trips", "Trips"], ["health", "Health"], ["reports", "Reports"], ["devices", "Devices"]] as const;
type Tab = (typeof TABS)[number][0];

export default function Fleet() {
  const [params, setParams] = useSearchParams();
  const tab = (TABS.find(([k]) => k === params.get("tab"))?.[0] || "overview") as Tab;
  const preset = (PRESETS.find(([k]) => k === params.get("range"))?.[0] || (tab === "reports" ? "7d" : "today")) as Preset;
  const pick = params.get("truck") || "", trip = params.get("trip") || "";
  const customFrom = params.get("from") || "", customTo = params.get("to") || "";
  const set = useCallback((changes: Record<string, string>) => setParams((old) => {
    const p = new URLSearchParams(old);
    Object.entries(changes).forEach(([k, v]) => (v ? p.set(k, v) : p.delete(k)));
    return p;
  }), [setParams]);

  const [o, setO] = useState<FleetOverview | null>(null);
  const [issues, setIssues] = useState<FleetIssue[]>([]);
  const [report, setReport] = useState<FleetReport | null>(null);
  const [trips, setTrips] = useState<{ total: number; trips: FleetTrip[] } | null>(null);
  const [staff, setStaff] = useState<string[]>([]);
  const [err, setErr] = useState("");
  const [rangeErr, setRangeErr] = useState("");
  const [stale, setStale] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [tick, setTick] = useState(0);
  const day = o?.day || "";                     // rolls "today" over at midnight
  const range = useMemo(() => ({ ...presetRange(preset, customFrom, customTo), vehicle: pick }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [preset, customFrom, customTo, pick, day]);

  const loadNow = useCallback(async () => {
    try {
      const [a, b] = await Promise.all([fleetApi.overview(), fleetApi.issues()]);
      setO(a); setIssues(b.issues); setErr("");
    } catch (e) { setErr(errText(e)); }
  }, []);
  const needRange = tab === "overview" || tab === "reports";
  const loadRange = useCallback(async (live: () => boolean = () => true) => {
    if (!needRange) return;
    try {
      const [a, b] = await Promise.all([fleetApi.report(range), tab === "overview" ? fleetApi.trips(range, { limit: 60, routes: true }) : null]);
      if (!live()) return;
      setReport(a); if (b) setTrips(b); setRangeErr("");
    } catch (e) { if (live()) setRangeErr(errText(e)); } finally { if (live()) setStale(false); }
  }, [range, tab, needRange]);
  const reload = useCallback(() => { loadNow(); loadRange(); setTick((n) => n + 1); }, [loadNow, loadRange]);

  useEffect(() => { loadNow(); fleetApi.staff().then((r) => setStaff(r.names)).catch(() => {}); }, [loadNow]);
  useEffect(() => { let on = true; setStale(true); loadRange(() => on); return () => { on = false; }; }, [loadRange]);
  useEffect(() => {
    // Live, but not while the tab is in the background.
    const t = window.setInterval(() => { if (!document.hidden) { loadNow(); loadRange(); } }, 20_000);
    return () => window.clearInterval(t);
  }, [loadNow, loadRange]);
  useEffect(() => {
    const q = params.get("bouncie");
    if (!q) return;
    if (q === "connected") toast.success("Bouncie connected"); else toast.error(q === "state" ? "The sign-in check failed. Try again." : "The Bouncie sign-in didn't finish. Try again.");
    set({ bouncie: "", tab: "devices" });
  }, [params, set]);

  const sync = async () => {
    setSyncing(true);
    try { await fleetApi.sync(3); toast.success("Synced with Bouncie"); } catch (e) { toast.error(errText(e)); } finally { setSyncing(false); reload(); }
  };
  const goto = (t: Tab) => set({ tab: t === "overview" ? "" : t, trip: "" });
  const n = o?.now;
  const attention = issues.filter((i) => i.severity !== "info").length;
  const summary = !n ? "" : [`${n.company} company ${n.company === 1 ? "truck" : "trucks"}`, n.moving && `${n.moving} moving`, n.idling && `${n.idling} idling`, n.parked && `${n.parked} parked`,
    n.no_signal && `${n.no_signal} without a signal`, n.test && `${n.test} test`].filter(Boolean).join(" · ");
  const ready = !n || !n.company ? "" : n.hold ? `${n.hold} on hold` : n.undecided ? `${n.undecided} not marked ready` : "All ready to go";

  return (
    <div className="mx-auto max-w-[1400px] space-y-4 p-3 sm:p-5">
      <header className="overflow-hidden rounded-2xl bg-ink text-ivory">
        <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-4 sm:px-5">
          <div className="min-w-0">
            <h1 className="flex items-center gap-2 font-heading text-[24px] font-bold leading-tight"><Truck className="h-5 w-5 text-gold" />Fleet</h1>
            {n ? <p className="mt-1 text-[14px] text-ivory/85">{summary}</p> : null}
            {n ? <p className="text-[14px]"><button type="button" onClick={() => goto("health")} className={cn("min-h-8 font-semibold underline-offset-4 hover:underline", attention ? "text-gold" : "text-ivory/85")}>{attention ? `${attention} ${attention === 1 ? "thing needs" : "things need"} attention` : "Nothing needs attention"}</button>{ready ? <span className="text-ivory/85"> · {ready}</span> : null}</p> : null}
          </div>
          <div className="flex items-center gap-3">
            <span className="text-[13px] text-ivory/70">Synced {ago(o?.sync.trips_at || "")}</span>
            <Btn kind="gold" busy={syncing} disabled={!o} onClick={sync}>{syncing ? "Syncing" : <><RefreshCw className="h-4 w-4" />Sync now</>}</Btn>
          </div>
        </div>
        <nav className="grid grid-cols-5 border-t border-white/10 px-1 sm:flex sm:px-3" aria-label="Fleet sections">
          {TABS.map(([k, l]) => (
            <button key={k} type="button" onClick={() => goto(k)} aria-current={tab === k ? "page" : undefined}
              className={cn("min-h-12 border-b-[3px] text-[13px] font-semibold sm:px-4 sm:text-[15px]", tab === k ? "border-gold text-gold" : "border-transparent text-ivory/80 hover:text-ivory")}>{l}</button>
          ))}
        </nav>
      </header>

      {err ? <Problem text={o ? `Couldn't refresh. Showing what loaded last. ${err}` : err} retry={loadNow} /> : null}
      {o?.sync.error ? <Problem text={`The last Bouncie sync failed, so this may be out of date: ${o.sync.error}`} /> : null}

      {o && tab !== "devices" && !trip ? (
        <div className="flex flex-wrap items-center gap-2">
          {tab !== "health" ? <select className={cn(field, "flex-1 font-semibold sm:flex-none")} value={preset} aria-label="Dates" onChange={(e) => set({ range: e.target.value })}>{PRESETS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select> : null}
          <select className={cn(field, "min-w-0 flex-1 truncate font-semibold sm:max-w-56 sm:flex-none")} value={pick} aria-label="Truck" onChange={(e) => set({ truck: e.target.value })}><option value="">All trucks</option>{o.vehicles.map((v) => <option key={v.id} value={v.id}>{v.label}</option>)}</select>
          {tab !== "health" && preset === "custom" ? (
            <div className="flex w-full items-center gap-2 sm:w-auto"><input type="date" className={cn(field, "min-w-0 flex-1")} aria-label="From" value={range.from} onChange={(e) => set({ from: e.target.value })} /><span className="text-[14px]">to</span><input type="date" className={cn(field, "min-w-0 flex-1")} aria-label="To" value={range.to} onChange={(e) => set({ to: e.target.value })} /></div>
          ) : null}
        </div>
      ) : null}
      {needRange && rangeErr ? <Problem text={rangeErr} retry={() => loadRange()} /> : null}

      {!o ? (err ? null : <Loading what="the trucks" />) : o.off ? <p>The Fleet page is switched off.</p>
        : tab === "overview" ? <Overview o={o} issues={issues} report={report} trips={trips?.trips || null} tripTotal={trips?.total || 0} range={range} staff={staff} stale={stale} pick={pick} onPick={(id) => set({ truck: id })} openTrip={(id) => set({ tab: "trips", trip: id })} goto={goto} reload={reload} />
        : tab === "trips" ? <Trips range={range} trucks={o.vehicles} tripId={trip} openTrip={(id) => set({ trip: id })} />
        : tab === "health" ? <Health issues={issues} trucks={o.vehicles} pick={pick} staff={staff} reload={reload} />
        : tab === "reports" ? (report ? <Reports r={report} trucks={o.vehicles} stale={stale} reload={reload} /> : rangeErr ? null : <Loading what="the report" />)
        : <Devices changed={reload} tick={tick} />}
    </div>
  );
}
