// Fleet → Trips: the list, and one trip's route, stops and numbers.
import { useCallback, useEffect, useState } from "react";
import { ArrowLeft, ChevronRight, Download } from "lucide-react";
import { toast } from "sonner";
import { cn } from "@/lib/utils";
import { fleetApi, houstonTime, type FleetTrip, type FleetTripDetail, type FleetTruck, type Range } from "@/lib/fleetApi";
import { FleetMap } from "./FleetMap";
import { dayName, duration, errText, NONE, num, rangeName, truckColor, unit } from "./format";
import { Btn, Loading, Panel, Problem, Stat } from "./parts";

const STATUS: Record<FleetTrip["status"], string> = { active: "Still driving", provisional: "Waiting for final numbers", final: "" };
const clock = (iso: string) => houstonTime(iso, false);

export function TripRow({ t, color, onOpen, withDay }: { t: FleetTrip; color: string; onOpen: () => void; withDay?: boolean }) {
  const where = t.start_address || t.end_address ? `${t.start_address || "Start not named"} → ${t.end_address || "End not named"}` : "";
  return (
    <li>
      <button type="button" onClick={onOpen} className="flex w-full items-center gap-3 rounded-lg py-3 text-left hover:bg-muted/50 focus-visible:outline-2 focus-visible:outline-ring">
        <span className="h-3 w-3 shrink-0 rounded-full" style={{ background: color }} aria-hidden />
        <span className="min-w-0 flex-1">
          <span className="block text-[15px] font-semibold">{withDay ? `${dayName(t.day)}, ` : ""}{clock(t.start_at)} – {t.end_at ? clock(t.end_at) : "now"}</span>
          <span className="block text-[13px] text-muted-foreground">{t.vehicle_label}{STATUS[t.status] ? ` · ${STATUS[t.status]}` : ""}</span>
          {where ? <span className="block text-[13px] text-muted-foreground">{where}</span> : null}
        </span>
        <span className="shrink-0 text-right text-[14px] tabular-nums">
          <span className="block font-semibold">{t.distance_mi == null ? "Miles pending" : t.moved ? `${num(t.distance_mi, 1)} mi` : "Didn't move"}</span>
          <span className="block text-[13px] text-muted-foreground">{duration(t.duration_s)}{t.idle_s != null && t.moved ? `, ${duration(t.idle_s)} idle` : ""}</span>
        </span>
        <ChevronRight className="h-4 w-4 shrink-0 text-muted-foreground" />
      </button>
    </li>
  );
}

function TripView({ id, trucks, back }: { id: string; trucks: FleetTruck[]; back: () => void }) {
  const [t, setT] = useState<FleetTripDetail | null>(null);
  const [err, setErr] = useState("");
  const active = t?.status === "active";
  const load = useCallback(() => fleetApi.trip(id).then((x) => { setT(x); setErr(""); }).catch((e) => setErr(errText(e))), [id]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    if (!active) return;
    const timer = window.setInterval(load, 20_000);
    return () => window.clearInterval(timer);
  }, [active, load]);
  return (
    <div className="space-y-4">
      <Btn onClick={back}><ArrowLeft className="h-4 w-4" />All trips</Btn>
      {err ? <Problem text={err} retry={load} /> : null}
      {!t ? (err ? null : <Loading what="the trip" />) : (
        <div className="grid gap-4 lg:grid-cols-[340px_minmax(0,1fr)]">
          <Panel className="order-2 lg:order-1">
            <h2 className="font-sans text-[18px] font-bold">{t.vehicle_label}</h2>
            <p className="text-[14px]">{dayName(t.day, true)}, {clock(t.start_at)} – {t.end_at ? clock(t.end_at) : "now"}</p>
            {STATUS[t.status] ? <p className="text-[14px] font-semibold text-amber-800">{STATUS[t.status]}</p> : null}
            <p className="mt-2 text-[14px]"><span className="text-muted-foreground">From</span> {t.start_address || "address not saved"}</p>
            <p className="text-[14px]"><span className="text-muted-foreground">To</span> {t.end_address || (t.status === "active" ? "still driving" : "address not saved")}</p>
            <div className="mt-4 grid grid-cols-2 gap-4">
              <Stat value={unit(t.distance_mi, "mi", 1)} label="Distance" />
              <Stat value={duration(t.duration_s)} label="Trip time" />
              <Stat value={duration(t.idle_s)} label="Engine on, not moving" />
              <Stat value={unit(t.max_mph, "mph")} label="Top speed" />
              <Stat value={unit(t.fuel_gal, "gal", 2)} label="Fuel burned" />
              <Stat value={num(t.mpg, 1)} label="Miles per gallon" />
              <Stat value={num(t.hard_braking)} label="Hard brakes" />
              <Stat value={num(t.hard_accel)} label="Hard accelerations" />
              <Stat value={unit(t.end_odometer, "mi")} label="Odometer at the end" />
            </div>
          </Panel>
          <div className="order-1 space-y-2 lg:order-2">
            <FleetMap trucks={[]} allTrucks={trucks} trip={t} fitKey={t.id} className="h-[340px] lg:h-[560px]" />
            <p className="text-[13px] text-muted-foreground">
              {t.source === "live points" ? `Drawn from ${num(t.points)} recorded points${t.thinned ? ", thinned to draw faster" : ""}. ${t.gaps ? `The signal dropped ${t.gaps} time${t.gaps > 1 ? "s" : ""}, and those stretches are left blank.` : "No gaps in the signal."}`
                : t.source === "none" ? "Bouncie has no route for this trip." : "Drawn from the line Bouncie saved for this trip. It has no times or speeds, so stops can't be shown."}
            </p>
            {t.stops.length ? (
              <Panel title="Stops with the engine on">
                <ul className="divide-y text-[14px]">{t.stops.map((s, i) => <li key={i} className="flex justify-between gap-3 py-2"><span>From {clock(s.at)}</span><span className="font-semibold">{duration(s.seconds)}</span></li>)}</ul>
              </Panel>
            ) : null}
          </div>
        </div>
      )}
    </div>
  );
}

const PAGE = 40;
export function Trips({ range, trucks, tripId, openTrip }: { range: Range; trucks: FleetTruck[]; tripId: string; openTrip: (id: string) => void }) {
  const [rows, setRows] = useState<FleetTrip[] | null>(null);
  const [total, setTotal] = useState(0);
  const [oldest, setOldest] = useState(false);
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");
  const load = useCallback(async (offset: number) => {
    setBusy(offset ? "more" : "first");
    try {
      const r = await fleetApi.trips(range, { offset, limit: PAGE, oldestFirst: oldest });
      setRows((old) => (offset && old ? [...old, ...r.trips] : r.trips)); setTotal(r.total); setErr("");
    } catch (e) { setErr(errText(e)); } finally { setBusy(""); }
  }, [range, oldest]);
  useEffect(() => { load(0); }, [load]);
  if (tripId) return <TripView key={tripId} id={tripId} trucks={trucks} back={() => openTrip("")} />;
  const csv = async () => { setBusy("csv"); try { await fleetApi.downloadCsv(range); } catch (e) { toast.error(errText(e)); } finally { setBusy(""); } };
  const days = [...new Set((rows || []).map((t) => t.day))];
  return (
    <Panel title={`${total} ${total === 1 ? "trip" : "trips"}, ${rangeName(range)}`} right={
      <div className="flex gap-2"><Btn onClick={() => setOldest(!oldest)}>{oldest ? "Oldest first" : "Newest first"}</Btn><Btn busy={busy === "csv"} disabled={!total} onClick={csv}><Download className="h-4 w-4" />Spreadsheet</Btn></div>}>
      {err ? <Problem text={err} retry={() => load(0)} /> : null}
      {!rows ? (err ? null : <Loading what="trips" />) : rows.length === 0 ? <p className="text-[14px] text-muted-foreground">No company trips in these dates.</p> : (
        <div className={cn(busy === "first" && "opacity-60")}>
          {days.map((d) => (
            <section key={d} className="mt-2 first:mt-0">
              <h3 className="border-b py-2 font-sans text-[14px] font-bold">{dayName(d, true)}</h3>
              <ul className="divide-y">{rows.filter((t) => t.day === d).map((t) => <TripRow key={t.id} t={t} color={truckColor(trucks, t.vehicle_id)} onOpen={() => openTrip(t.id)} />)}</ul>
            </section>
          ))}
          {rows.length < total ? <Btn className="mt-3 w-full" busy={busy === "more"} onClick={() => load(rows.length)}>Show more ({total - rows.length} left)</Btn> : null}
        </div>
      )}
      {rows?.some((t) => t.distance_mi == null) ? <p className="mt-2 text-[13px] text-muted-foreground">Miles show as pending until Bouncie sends them. {NONE} means it never did.</p> : null}
    </Panel>
  );
}
