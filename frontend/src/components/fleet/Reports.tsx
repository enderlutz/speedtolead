// Fleet → Reports: the two trucks side by side, and day by day.
import { useState } from "react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { toast } from "sonner";
import { cn } from "@/lib/utils";
import { fleetApi, type FleetMetrics, type FleetReport, type FleetTruck } from "@/lib/fleetApi";
import { dayName, duration, errText, field, NONE, num, rangeName, truckColor, unit } from "./format";
import { Btn, Panel } from "./parts";

const MEASURES = [["miles", "Miles", "mi"], ["idle_s", "Idle hours", "h"], ["gallons", "Gallons", "gal"]] as const;
type Measure = (typeof MEASURES)[number][0];

const LINES: [string, (m: FleetMetrics) => string, ((m: FleetMetrics) => string)?][] = [
  ["Miles", (m) => num(m.miles, 1), (m) => (m.coverage.distance < m.trips ? `${m.coverage.distance} of ${m.trips} trips` : "")],
  ["Finished trips", (m) => String(m.trips), (m) => (m.no_move_trips ? `${m.no_move_trips} never left the spot` : "")],
  ["Average trip", (m) => unit(m.avg_trip_mi, "mi", 1), (m) => (m.avg_trip_s != null ? duration(m.avg_trip_s) : "")],
  ["Miles per day driven", (m) => num(m.miles_per_active_day, 1), (m) => `${m.active_days} days driven`],
  ["Miles per calendar day", (m) => num(m.miles_per_calendar_day, 1), (m) => `${m.calendar_days} days`],
  ["Trip time", (m) => duration(m.trip_s), () => "engine on to engine off"],
  ["Moving", (m) => duration(m.moving_s)],
  ["Engine on, not moving", (m) => duration(m.idle_s), (m) => (m.idle_pct != null ? `${num(m.idle_pct)}% of trip time` : "")],
  ["Fuel burned", (m) => unit(m.gallons, "gal", 1), (m) => `${m.coverage.fuel} of ${m.trips} trips`],
  ["Miles per gallon", (m) => num(m.mpg, 1), (m) => `${m.coverage.mpg} of ${m.trips} trips`],
  ["Fuel cost, estimate", (m) => (m.fuel_cost_est != null ? `$${num(m.fuel_cost_est, 2)}` : m.gallons != null ? "Set a gas price below" : NONE)],
  ["Hard brakes", (m) => num(m.hard_brakes)],
  ["Hard accelerations", (m) => num(m.hard_accels)],
  ["Hard events per 100 mi", (m) => num(m.events_per_100mi, 1), (m) => (m.events_small_sample ? "too few miles to judge" : "")],
  ["Top speed", (m) => unit(m.max_mph, "mph")],
];

export function Reports({ r, trucks, stale, reload }: { r: FleetReport; trucks: FleetTruck[]; stale: boolean; reload: () => void }) {
  const [measure, setMeasure] = useState<Measure>("miles");
  const [price, setPrice] = useState(r.gas_price ? r.gas_price.toFixed(2) : "");
  const [busy, setBusy] = useState(false);
  const [, title, suffix] = MEASURES.find((x) => x[0] === measure)!;
  const value = (x: number | null | undefined) => (x == null ? null : measure === "idle_s" ? x / 3600 : x);
  const data = r.days.map((d) => ({ day: d.day, ...Object.fromEntries(r.trucks.map((t) => [t.id, value(d.trucks[t.id]?.[measure])])) }));
  const save = async () => {
    setBusy(true);
    try { await fleetApi.setGasPrice(Number(price) || 0); toast.success("Gas price saved"); reload(); } catch (e) { toast.error(errText(e)); } finally { setBusy(false); }
  };
  const cols = r.trucks.length > 1 ? [...r.trucks.map((t) => ({ id: t.id, label: t.label, m: t as FleetMetrics })), { id: "total", label: "Both together", m: r.total }] : r.trucks.map((t) => ({ id: t.id, label: t.label, m: t as FleetMetrics }));
  if (cols.length === 4) cols[3].label = "All together";
  if (!r.trucks.length) return <Panel><p className="text-[14px]">No company trucks are being counted. Mark a truck as a company truck under Devices.</p></Panel>;
  return (
    <div className={cn("space-y-4", stale && "opacity-60")}>
      {r.days.length > 1 ? (
        <Panel title={`${title} by day`} right={<div className="flex gap-1" role="group" aria-label="What to show">{MEASURES.map(([k, l]) => <Btn key={k} pressed={measure === k} kind={measure === k ? "dark" : "light"} onClick={() => setMeasure(k)}>{l}</Btn>)}</div>}>
          {r.trucks.length > 1 ? <ul className="mb-2 flex flex-wrap gap-4 text-[13px]">{r.trucks.map((t) => <li key={t.id} className="flex items-center gap-1.5"><span className="h-3 w-3 rounded-sm" style={{ background: truckColor(trucks, t.id) }} />{t.label}</li>)}</ul> : null}
          <div className="h-60">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={data} barGap={2} margin={{ left: 0, right: 4, top: 8 }} accessibilityLayer>
                <CartesianGrid vertical={false} stroke="var(--border)" />
                <XAxis dataKey="day" tickFormatter={(d: string) => dayName(d).replace(/^\w+, /, "")} tickLine={false} axisLine={false} minTickGap={16} tick={{ fontSize: 12, fill: "var(--muted-foreground)" }} />
                <YAxis width={36} tickLine={false} axisLine={false} tick={{ fontSize: 12, fill: "var(--muted-foreground)" }} />
                <Tooltip cursor={{ fill: "var(--muted)" }} content={({ active, payload, label }) => (active && payload?.length ? (
                  <div className="rounded-xl border bg-popover p-3 text-[13px] shadow">
                    <p className="mb-1 font-semibold">{dayName(String(label))}</p>
                    {r.trucks.map((t) => { const x = payload.find((p) => p.dataKey === t.id)?.value; return (
                      <p key={t.id} className="flex items-center gap-2"><span className="h-0.5 w-3" style={{ background: truckColor(trucks, t.id) }} /><b className="tabular-nums">{typeof x === "number" ? `${num(x, 1)} ${suffix}` : "No number"}</b><span className="text-muted-foreground">{t.label}</span></p>); })}
                  </div>) : null)} />
                {r.trucks.map((t) => <Bar key={t.id} dataKey={t.id} fill={truckColor(trucks, t.id)} radius={[4, 4, 0, 0]} maxBarSize={22} isAnimationActive={false} />)}
              </BarChart>
            </ResponsiveContainer>
          </div>
        </Panel>
      ) : null}
      <Panel title={`Truck by truck, ${rangeName(r)}`}>
        <table className="w-full table-fixed text-[14px]">
          <thead><tr className="border-b align-bottom"><th className="w-[30%] py-2 text-left font-medium text-muted-foreground sm:w-[34%]"><span className="sr-only">Measure</span></th>
            {cols.map((c) => <th key={c.id} scope="col" className="break-words px-1 py-2 text-right font-bold">{c.id !== "total" ? <span className="mr-1 inline-block h-2.5 w-2.5 rounded-full" style={{ background: truckColor(trucks, c.id) }} /> : null}{c.label.replace(/^Sterling /, "")}</th>)}</tr></thead>
          <tbody>{LINES.map(([name, get, note]) => (
            <tr key={name} className="border-b align-top last:border-0"><th scope="row" className="py-2 pr-2 text-left font-normal text-muted-foreground">{name}</th>
              {cols.map((c) => <td key={c.id} className="px-1 py-2 text-right tabular-nums"><span className={get(c.m) === NONE ? "text-muted-foreground" : "font-semibold"}>{get(c.m)}</span>{note?.(c.m) ? <span className="block text-[12px] text-muted-foreground">{note(c.m)}</span> : null}</td>)}</tr>
          ))}</tbody>
        </table>
        {r.trucks.filter((t) => t.partial).map((t) => <p key={t.id} className="mt-2 text-[13px] text-muted-foreground">{t.label} only counts from {dayName(new Date(t.counting_from).toLocaleDateString("en-CA", { timeZone: "America/Chicago" }))}, so its totals cover fewer days.</p>)}
        {r.not_counted.length ? <p className="mt-2 text-[13px] text-muted-foreground">Not included: {r.not_counted.map((x) => `${x.label} (${x.why})`).join(", ")}</p> : null}
      </Panel>
      <Panel title="Gas price for the estimate">
        <form className="flex flex-wrap items-center gap-2" onSubmit={(e) => { e.preventDefault(); save(); }}>
          <span className="text-[16px]">$</span><input inputMode="decimal" className={cn(field, "w-24")} value={price} onChange={(e) => setPrice(e.target.value.replace(/[^\d.]/g, ""))} placeholder="0.00" aria-label="Gas price per gallon" /><span className="text-[14px]">per gallon</span>
          <Btn kind="dark" busy={busy} onClick={save}>Save</Btn>
        </form>
        <p className="mt-2 text-[13px] text-muted-foreground">Fuel cost is Bouncie's gallons times this price. It's an estimate, not what the gas receipts add up to.</p>
      </Panel>
    </div>
  );
}
