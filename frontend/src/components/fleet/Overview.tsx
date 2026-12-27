// Fleet → Overview: where the trucks are, what needs doing, what happened.
import { useState } from "react";
import { ChevronRight, CircleCheck, CirclePause, TriangleAlert } from "lucide-react";
import { cn } from "@/lib/utils";
import { toast } from "sonner";
import { ago, fleetApi, houstonTime, type FleetIssue, type FleetOverview, type FleetReport, type FleetTrip, type FleetTruck, type Range } from "@/lib/fleetApi";
import { FleetMap } from "./FleetMap";
import { duration, errText, field, ISSUE_STATUS, NONE, num, rangeName, SEVERITY, stateLine, truckColor, unit } from "./format";
import { Btn, FuelBar, Loading, Panel, Stat, StatePill } from "./parts";
import { TripRow } from "./Trips";

function Row({ name, children }: { name: string; children: React.ReactNode }) {
  return <div className="flex min-h-8 items-center justify-between gap-3"><dt className="text-[13px] text-muted-foreground">{name}</dt><dd className="text-right text-[14px] font-medium">{children}</dd></div>;
}

/** Set by mistake as a test? One tap fixes it, and it says what will change first. */
export function CountIt({ id, label, trips, reload }: { id: string; label: string; trips?: number; reload: () => void }) {
  const [busy, setBusy] = useState(false);
  const go = async () => {
    setBusy(true);
    try { const r = await fleetApi.classify(id, "business"); toast.success(`${label} counts now, with ${r.trips} saved trips`); reload(); }
    catch (e) { toast.error(errText(e)); } finally { setBusy(false); }
  };
  return (
    <div className="rounded-xl bg-amber-50 p-3 text-[14px] text-amber-950">
      <p className="font-semibold">{label} is set up as a test, so nothing it does is counted.</p>
      <p className="mt-0.5">If it's a company truck, its {trips ? `${trips} saved` : "saved"} trips will be added to your totals. You can switch it back under Devices.</p>
      <Btn kind="dark" busy={busy} onClick={go} className="mt-2">Yes, it's a company truck</Btn>
    </div>
  );
}

function Ready({ t, reload }: { t: FleetTruck; reload: () => void }) {
  const [note, setNote] = useState<string | null>(null);
  const set = async (state: "" | "ready" | "hold", why = "") => {
    try { await fleetApi.setAvailability(t.id, state, why); setNote(null); reload(); } catch (e) { toast.error(errText(e)); }
  };
  if (note !== null) {
    return (
      <form className="flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); set("hold", note); }}>
        <input autoFocus className={cn(field, "min-w-0 flex-1")} value={note} onChange={(e) => setNote(e.target.value)} placeholder="Why is it on hold?" aria-label="Why is it on hold?" />
        <button type="submit" className="min-h-11 rounded-xl bg-foreground px-3.5 text-[14px] font-semibold text-background">Hold it</button><Btn onClick={() => setNote(null)}>Cancel</Btn>
      </form>
    );
  }
  return (
    <div>
      <div className="grid grid-cols-2 gap-2" role="group" aria-label={`Can ${t.label} go out?`}>
        <Btn kind={t.availability === "ready" ? "dark" : "light"} pressed={t.availability === "ready"} onClick={() => set(t.availability === "ready" ? "" : "ready")}><CircleCheck className="h-4 w-4" />Ready to go</Btn>
        <Btn kind={t.availability === "hold" ? "dark" : "light"} pressed={t.availability === "hold"} onClick={() => (t.availability === "hold" ? set("") : setNote(""))}><CirclePause className="h-4 w-4" />On hold</Btn>
      </div>
      {t.availability ? <p className="mt-1.5 text-[13px] text-muted-foreground">{t.availability_note ? `${t.availability_note} · ` : ""}set by {t.availability_by}, {ago(t.availability_at)}</p> : null}
    </div>
  );
}

function TruckCard({ t, color, staff, selected, onPick, onHealth, reload }: {
  t: FleetTruck; color: string; staff: string[]; selected: boolean; onPick: () => void; onHealth: () => void; reload: () => void;
}) {
  const engine = t.engine_on == null ? NONE : t.engine_on ? `Light on${t.engine_codes.length ? ` · ${t.engine_codes.join(", ")}` : ""}` : "Light off";
  const drive = async (name: string) => { try { await fleetApi.setDriver(t.id, name); reload(); } catch (e) { toast.error(errText(e)); } };
  return (
    <article className={cn("rounded-2xl border bg-card p-4 transition", selected && "border-foreground")}>
      <button type="button" onClick={onPick} aria-pressed={selected} className="w-full rounded-lg text-left focus-visible:outline-2 focus-visible:outline-ring">
        <span className="flex items-start justify-between gap-2">
          <span className="flex min-w-0 items-center gap-2"><span className="h-3 w-3 shrink-0 rounded-full" style={{ background: color }} /><span className="break-words text-[17px] font-bold leading-tight">{t.label}</span></span>
          <StatePill state={t.state} />
        </span>
        <span className="mt-2 block text-[14px]">{stateLine(t)}</span>
        <span className="block text-[14px] text-muted-foreground">{t.address || (t.lat != null ? "On the map. Address not reported" : "No position yet")}</span>
        <span className="block text-[13px] text-muted-foreground">Last signal {ago(t.last_seen_at)}</span>
      </button>
      {t.is_test ? <div className="mt-3"><CountIt id={t.id} label={t.label} reload={reload} /></div> : null}
      <dl className="mt-3 divide-y border-y">
        <Row name="Fuel"><FuelBar pct={t.fuel_pct} at={t.fuel_at} /></Row>
        <Row name="Engine"><span className={t.engine_on ? "font-semibold text-red-800" : t.engine_on == null ? "text-muted-foreground" : ""}>{engine}</span></Row>
        <Row name="Battery"><span className={!t.battery ? "text-muted-foreground" : t.battery !== "normal" ? "font-semibold text-red-800" : ""}>{t.battery ? t.battery[0].toUpperCase() + t.battery.slice(1) : NONE}</span></Row>
        <Row name="Odometer"><span className={t.odometer_mi == null ? "text-muted-foreground" : ""}>{unit(t.odometer_mi, "mi")}</span></Row>
        <Row name="Today">{t.today.trips ? `${t.today.trips} ${t.today.trips === 1 ? "trip" : "trips"} · ${t.today.miles == null ? "miles pending" : `${num(t.today.miles, 1)} mi`}` : "No trips"}</Row>
        <div className="flex min-h-11 items-center justify-between gap-3">
          <dt className="text-[13px] text-muted-foreground"><label htmlFor={`driver-${t.id}`}>Driver</label></dt>
          <dd><select id={`driver-${t.id}`} className="min-h-11 max-w-44 bg-transparent text-right text-[14px] font-medium" value={t.driver} onChange={(e) => drive(e.target.value)}>
            <option value="">Not set</option>{[...new Set([...staff, ...(t.driver ? [t.driver] : [])])].map((n) => <option key={n}>{n}</option>)}
          </select></dd>
        </div>
      </dl>
      <div className="mt-3 space-y-2">
        {t.open_issues ? <Btn onClick={onHealth} className="w-full justify-between"><span className="flex items-center gap-2"><TriangleAlert className="h-4 w-4 text-amber-700" />{t.open_issues} open {t.open_issues === 1 ? "issue" : "issues"}</span><ChevronRight className="h-4 w-4" /></Btn> : null}
        <Ready t={t} reload={reload} />
      </div>
    </article>
  );
}

export function Overview({ o, issues, report, trips, tripTotal, range, staff, stale, pick, onPick, openTrip, goto, reload }: {
  o: FleetOverview; issues: FleetIssue[]; report: FleetReport | null; trips: FleetTrip[] | null; tripTotal: number; range: Range; staff: string[]; stale: boolean;
  pick: string; onPick: (id: string) => void; openTrip: (id: string) => void; goto: (tab: "trips" | "health" | "reports") => void; reload: () => void;
}) {
  const shown = pick ? o.vehicles.filter((v) => v.id === pick) : o.vehicles;
  const m = report?.total;
  const todo = issues.filter((i) => i.severity !== "info");
  return (
    <div className="space-y-4">
      <div className="grid gap-4 lg:grid-cols-[340px_minmax(0,1fr)] lg:grid-rows-[480px_auto_1fr]">
        <div className="order-2 grid content-start gap-4 sm:grid-cols-2 lg:order-none lg:col-start-1 lg:row-span-3 lg:row-start-1 lg:grid-cols-1">
          {o.vehicles.map((t) => <TruckCard key={t.id} t={t} color={truckColor(o.vehicles, t.id)} staff={staff} selected={pick === t.id} onPick={() => onPick(pick === t.id ? "" : t.id)} onHealth={() => goto("health")} reload={reload} />)}
          {!o.vehicles.length ? <Panel>No trucks yet. Set one up under Devices.</Panel> : null}
        </div>
        <div className="order-1 min-w-0 lg:order-none lg:col-start-2 lg:row-start-1">
          <FleetMap trucks={shown} allTrucks={o.vehicles} selected={pick} onPick={onPick} trips={trips || []} onTrip={openTrip} fitKey={`${pick}|${range.from}|${range.to}|${trips ? "r" : ""}`} />
        </div>
        <div className="order-3 min-w-0 lg:order-none lg:col-start-2"><Panel title="What needs action" right={issues.length ? <Btn onClick={() => goto("health")}>Open health</Btn> : null}>
          {todo.length === 0 ? <p className="text-[14px] text-muted-foreground">Nothing open. This only covers what the trackers report.</p> : (
            <ul className="divide-y">
              {todo.slice(0, 5).map((i) => (
                <li key={i.id} className="py-3 first:pt-0 last:pb-0">
                  <p className="flex flex-wrap items-center gap-2 text-[15px] font-semibold"><span className={cn("rounded-full px-2 py-0.5 text-[12px]", SEVERITY[i.severity].cls)}>{SEVERITY[i.severity].label}</span>{i.title}</p>
                  <p className="mt-0.5 text-[14px] text-muted-foreground">{i.vehicle_label || (i.imei_tail ? `Tracker …${i.imei_tail}` : "Bouncie")} · since {houstonTime(i.first_at)} · {i.assigned_to ? `${i.assigned_to} has it` : "nobody assigned"} · {ISSUE_STATUS[i.status]}</p>
                  <p className="mt-1 text-[14px]">{i.next_step}</p>
                </li>
              ))}
            </ul>
          )}
        </Panel></div>
        <div className="order-4 min-w-0 lg:order-none lg:col-start-2"><Panel title={`Company totals, ${rangeName(range)}`} right={<Btn onClick={() => goto("reports")}>Full report</Btn>}>
          {!m ? <Loading what="totals" /> : m.trips + m.active_trips === 0 ? <p className="text-[14px] text-muted-foreground">No company trips in these dates.</p> : (
            <div className={cn("grid grid-cols-2 gap-x-4 gap-y-4 sm:grid-cols-3", stale && "opacity-60")}>
              <Stat value={unit(m.miles, "mi", 1)} label="Driven" />
              <Stat value={String(m.trips)} label={m.trips === 1 ? "Finished trip" : "Finished trips"} note={m.no_move_trips ? `${m.no_move_trips} never left the spot` : undefined} />
              <Stat value={duration(m.idle_s)} label="Engine on, not moving" note={m.idle_pct != null ? `${num(m.idle_pct)}% of trip time` : undefined} />
              <Stat value={duration(m.moving_s)} label="Moving" />
              <Stat value={unit(m.gallons, "gal", 1)} label="Fuel burned" note={m.coverage.fuel < m.trips ? `from ${m.coverage.fuel} of ${m.trips} trips` : undefined} />
              <Stat value={m.fuel_cost_est != null ? `$${num(m.fuel_cost_est, 2)}` : report?.gas_price ? NONE : "Not set"} label="Fuel cost, estimate" note={report?.gas_price ? `at $${report.gas_price.toFixed(2)}/gal` : "Set a gas price in Reports"} />
            </div>
          )}
          {report?.not_counted.length ? <p className="mt-3 text-[13px] text-muted-foreground">Not included: {report.not_counted.map((x) => `${x.label} (${x.why})`).join(", ")}</p> : null}
        </Panel></div>
      </div>

      <Panel title={`Trips, ${rangeName(range)}`} right={tripTotal > 6 ? <Btn onClick={() => goto("trips")}>All {tripTotal}</Btn> : null}>
        {!trips ? <Loading what="trips" /> : trips.length === 0 ? <p className="text-[14px] text-muted-foreground">No company trips in these dates.</p> : (
          <ul className="divide-y">{trips.slice(0, 6).map((t) => <TripRow key={t.id} t={t} color={truckColor(o.vehicles, t.vehicle_id)} onOpen={() => openTrip(t.id)} withDay={range.from !== range.to} />)}</ul>
        )}
      </Panel>
    </div>
  );
}
