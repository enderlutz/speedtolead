// Crew hours on Project Manager (Alan, 2026-11-03: "add the tab for the
// workers' hours so I can see all the workers' hours"). A week at a time, one
// card per worker: their total, then each day with start, finish and hours.
// A day they worked (job photos) with no hours logged shows in amber with
// the photo times, so nobody's day goes missing. Cards, not a table: Alan
// reads this on his phone.
// 2026-11-07 (Alan: "tell me how much I owe him… total hourly pay and total
// flat pay"): each card adds the money. Hours × their rate, flat pay, the
// receipts they're owed, and one "Owe $" line. The office writes receipts
// down here and taps Paid when the money went out.
import { useEffect, useMemo, useState } from "react";
import { ChevronLeft, ChevronRight, Clock, Loader2 } from "lucide-react";
import { api, type CrewDay, type HoursEntry } from "@/lib/api";
import { cn } from "@/lib/utils";
import { addDays, fmt, startOfWeek, toIso } from "./dates";

type Missing = { username: string; name: string; date: string; first: string; last: string };
/** Flat-pay jobs that day (2026-11-05): a day paid only in flats isn't missing. */
type Flat = { username: string; name: string; date: string; total: number; lines: { job: string; task: string; pay: number }[] };
type Receipt = { id: string; date: string; amount: number; what: string; paid_at: string };
/** What one worker is owed for the week (2026-11-07). */
type Owed = { username: string; name: string; hours: number; hours_in_flat: number; hourly_rate: number; hourly_pay: number;
  flat_pay: number; receipts: Receipt[]; receipt_total: number; owed: number;
  paid?: { id: string; amount: number; method: string; paid_on: string } | null };
type Data = { start: string; end: string; entries: HoursEntry[]; missing?: Missing[]; flat?: Flat[]; owed?: Owed[]; pay_days?: Record<string, string> };
const TASK: Record<string, string> = { cleaning: "cleaning", staining: "staining", repairs: "repairs", pressure_washing: "washing" };
const usd = (n: number) => `$${n.toLocaleString("en-US", { minimumFractionDigits: n % 1 ? 2 : 0, maximumFractionDigits: 2 })}`;

const METHOD: Record<string, string> = { zelle: "Zelle", cashapp: "Cash App", cash: "Cash", venmo: "Venmo", check: "Check", other: "Other" };
const PAY: Record<string, string> = { mon: "Monday", tue: "Tuesday", wed: "Wednesday", thu: "Thursday", fri: "Friday", sat: "Saturday", sun: "Sunday" };
const clock = (hm: string) => {
  const [h, m] = hm.split(":").map(Number);
  return `${((h + 11) % 12) + 1}:${String(m).padStart(2, "0")} ${h < 12 ? "AM" : "PM"}`;
};
const dayWords = (iso: string) => fmt(iso, { weekday: "short", month: "short", day: "numeric" });
const hrs = (n: number) => `${n % 1 ? n.toFixed(2).replace(/0$/, "") : n} h`;

export function CrewHours() {
  const today = toIso(new Date());
  const [start, setStart] = useState(() => startOfWeek(today));
  const end = addDays(start, 6);
  const [d, setD] = useState<Data | null>(null);
  const [err, setErr] = useState(false);
  const [tick, setTick] = useState(0);
  const reload = () => setTick((t) => t + 1);
  // Day-rate workers' storage-unit taps (2026-12-20), by "username|date".
  const [taps, setTaps] = useState<Map<string, CrewDay>>(new Map());
  useEffect(() => {
    let live = true;
    api.getCrewDays(start, end)
      .then((x) => { if (live) setTaps(new Map(x.days.map((t) => [`${t.username.toLowerCase()}|${t.work_date}`, t]))); })
      .catch(() => { if (live) setTaps(new Map()); });
    return () => { live = false; };
  }, [start, end, tick]);
  useEffect(() => {
    let live = true;
    if (!tick) setD(null);
    setErr(false);
    api.getCrewHours(start, end).then((x) => { if (live) setD(x); }).catch(() => { if (live) setErr(true); });
    return () => { live = false; };
  }, [start, end, tick]);

  // One card per worker: logged days and days missing, newest first.
  const people = useMemo(() => {
    if (!d) return [];
    const by = new Map<string, { username: string; name: string; total: number; flat: number; flats: Map<string, Flat>; owed?: Owed;
      days: (HoursEntry | (Missing & { missing: true }) | (Flat & { flatOnly: true }) | (CrewDay & { tapsOnly: true; date: string }))[] }>();
    const get = (username: string, name: string) => {
      const k = username.toLowerCase();
      if (!by.has(k)) by.set(k, { username, name, total: 0, flat: 0, flats: new Map(), days: [] });
      return by.get(k)!;
    };
    for (const e of d.entries) { const p = get(e.username, e.name); p.total += e.hours; p.days.push(e); }
    for (const m of d.missing || []) get(m.username, m.name).days.push({ ...m, missing: true });
    for (const f of d.flat || []) {
      const p = get(f.username, f.name);
      p.flat += f.total; p.flats.set(f.date, f);
      if (!p.days.some((x) => x.date === f.date)) p.days.push({ ...f, flatOnly: true });
    }
    for (const o of d.owed || []) get(o.username, o.name).owed = o;
    // Tapped in at the storage unit but on no job's crew list that day: no
    // pay counted, so it shows on its own.
    for (const t of taps.values()) {
      const p = get(t.username, t.name);
      if (!p.days.some((x) => x.date === t.work_date)) p.days.push({ ...t, tapsOnly: true, date: t.work_date });
    }
    const out = [...by.values()];
    for (const p of out) { p.total = Math.round(p.total * 100) / 100; p.days.sort((a, b) => b.date.localeCompare(a.date)); }
    return out.sort((a, b) => b.total - a.total || a.name.localeCompare(b.name));
  }, [d, taps]);
  const weekTotal = people.reduce((t, p) => t + p.total, 0);
  // Paid weeks don't count toward what's still owed (2026-11-08).
  const weekOwed = people.reduce((t, p) => t + (p.owed && !p.owed.paid ? p.owed.owed : 0), 0);
  const thisWeek = start === startOfWeek(today);

  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2">
        <button type="button" aria-label="Week before" onClick={() => setStart(addDays(start, -7))}
                className="flex h-11 w-11 items-center justify-center rounded-xl border bg-background"><ChevronLeft className="h-5 w-5" /></button>
        <div className="min-w-0 flex-1 text-center">
          <p className="text-base font-bold">{dayWords(start)} – {dayWords(end)}</p>
          <p className="text-sm text-muted-foreground">
            {thisWeek ? "This week · " : ""}Mon to Sun · {d ? `${hrs(Math.round(weekTotal * 100) / 100)} logged` : "…"}
            {d && weekOwed ? ` · owe ${usd(Math.round(weekOwed * 100) / 100)}` : ""}
          </p>
        </div>
        <button type="button" aria-label="Week after" onClick={() => setStart(addDays(start, 7))} disabled={thisWeek}
                className="flex h-11 w-11 items-center justify-center rounded-xl border bg-background disabled:opacity-30"><ChevronRight className="h-5 w-5" /></button>
      </div>
      <p className="text-sm text-muted-foreground">What each worker typed in on My Hours, and what that comes to. Each person's pay week ends on their own pay day.</p>

      {err ? <p className="rounded-xl bg-rose-50 p-3 text-base text-rose-800">Couldn't load the hours. Pull down to refresh.</p>
        : !d ? <Loader2 className="mx-auto h-6 w-6 animate-spin text-muted-foreground" />
        : !people.length ? <p className="rounded-xl border bg-background p-4 text-base text-muted-foreground">Nobody logged hours or took job photos this week.</p>
        : people.map((p) => (
          <section key={p.username} className="rounded-2xl border bg-background p-3.5 shadow-sm">
            <div className="flex items-baseline justify-between gap-2">
              <p className="text-lg font-bold">{p.name}</p>
              <p className="text-2xl font-black tabular-nums">{hrs(p.total)}</p>
            </div>
            {p.owed ? <PayLines o={p.owed} start={start} end={end} onChange={reload} />
              : p.flat ? <p className="text-base font-bold text-emerald-800">+ {usd(Math.round(p.flat * 100) / 100)} flat pay</p> : null}
            {d.pay_days?.[p.username] ? <p className="mt-1 text-sm text-muted-foreground">Pay day {PAY[d.pay_days[p.username]] || d.pay_days[p.username]}</p> : null}
            <ul className="mt-2 divide-y">
              {p.days.map((x) => "tapsOnly" in x ? (
                <li key={`t-${x.date}`} className="py-2">
                  <span className="block text-[15px] font-semibold">{dayWords(x.date)}</span>
                  <DayTaps t={x} />
                  <span className="block text-[14px] text-amber-800">On no job's crew list that day, so no pay counted. Add them to the job.</span>
                </li>
              ) : "flatOnly" in x ? (
                <li key={`f-${x.date}`} className="flex items-start justify-between gap-2 py-2">
                  <span className="min-w-0">
                    <span className="block text-[15px] font-semibold">{dayWords(x.date)}</span>
                    <FlatLines f={x} />
                    <DayTaps t={taps.get(`${p.username.toLowerCase()}|${x.date}`)} />
                  </span>
                  <span className="text-lg font-bold tabular-nums text-emerald-800">{usd(x.total)}</span>
                </li>
              ) : "missing" in x ? (
                <li key={`m-${x.date}`} className="flex items-center justify-between gap-2 py-2">
                  <span className="min-w-0">
                    <span className="block text-[15px] font-semibold">{dayWords(x.date)}</span>
                    <span className="block text-[14px] text-amber-800">Photos {clock(x.first)} – {clock(x.last)} · no hours logged</span>
                  </span>
                  <span className="rounded-lg bg-amber-100 px-2 py-1 text-sm font-bold text-amber-900">Missing</span>
                </li>
              ) : (
                <li key={x.date} className="flex items-center justify-between gap-2 py-2">
                  <span className="min-w-0">
                    <span className="block text-[15px] font-semibold">{dayWords(x.date)}</span>
                    <span className="flex items-center gap-1 text-[14px] text-muted-foreground"><Clock className="h-3.5 w-3.5" />{clock(x.start)} – {clock(x.end)}</span>
                    {x.note ? <span className="block text-[14px] text-muted-foreground">“{x.note}”</span> : null}
                    {p.flats.get(x.date) ? <FlatLines f={p.flats.get(x.date)!} /> : null}
                  </span>
                  <span className={cn("text-lg font-bold tabular-nums")}>{hrs(x.hours)}</span>
                </li>
              ))}
            </ul>
          </section>
        ))}
    </div>
  );
}

/** "36.25 h × $18 = $652.50 hourly · + $272 flat pay · + $37.06 receipt · Owe $689.56", with the receipt form. */
function PayLines({ o, start, end, onChange }: { o: Owed; start: string; end: string; onChange: () => void }) {
  const [adding, setAdding] = useState(false);
  const [amt, setAmt] = useState("");
  const [what, setWhat] = useState("");
  const [day, setDay] = useState(toIso(new Date()));
  const [busy, setBusy] = useState(false);
  const [oops, setOops] = useState("");
  const save = async () => {
    const n = Number(amt);
    if (!(n > 0)) { setOops("How much was the receipt?"); return; }
    setBusy(true); setOops("");
    try {
      await api.addCrewReceipt({ username: o.username, date: day, amount: Math.round(n * 100) / 100, what: what.trim() });
      setAdding(false); setAmt(""); setWhat(""); onChange();
    } catch { setOops("Didn't save. Try again."); } finally { setBusy(false); }
  };
  const [paying, setPaying] = useState(false);
  const [method, setMethod] = useState("zelle");
  const markPaid = async () => {
    setBusy(true); setOops("");
    try { await api.markWeekPaid({ username: o.username, week_start: start, week_end: end, amount: o.owed, method }); setPaying(false); onChange(); }
    catch { setOops("Didn't save. Try again."); } finally { setBusy(false); }
  };
  const unmark = async () => {
    if (!o.paid) return;
    setBusy(true); setOops("");
    try { await api.unmarkWeekPaid(o.paid.id); onChange(); } catch { setOops("Didn't save. Try again."); } finally { setBusy(false); }
  };
  const paid = async (id: string) => {
    setBusy(true);
    try { await api.crewReceiptPaid(id); onChange(); } catch { setOops("Didn't save. Try again."); } finally { setBusy(false); }
  };
  return (
    <div className="mt-1 space-y-1 text-[15px]">
      {o.hours ? <p>{hrs(o.hours)} × {usd(o.hourly_rate)} = <b className="tabular-nums">{usd(o.hourly_pay)}</b> hourly</p> : null}
      {o.hours_in_flat ? <p className="text-sm text-muted-foreground">{hrs(o.hours_in_flat)} on flat-pay days, already in the flat</p> : null}
      {o.flat_pay ? <p className="text-emerald-800">+ <b className="tabular-nums">{usd(o.flat_pay)}</b> flat pay</p> : null}
      {o.receipts.map((r) => (
        <p key={r.id} className="flex items-center justify-between gap-2 text-amber-900">
          <span className="min-w-0">+ <b className="tabular-nums">{usd(r.amount)}</b> receipt · {r.what || "receipt"} · {dayWords(r.date)}</span>
          {r.paid_at ? null : <button type="button" disabled={busy} onClick={() => paid(r.id)} className="h-9 shrink-0 rounded-lg border px-3 text-sm font-semibold">Paid back</button>}
        </p>
      ))}
      {o.paid ? (
        <p className="flex flex-wrap items-center justify-between gap-2 rounded-xl bg-emerald-50 px-3 py-2 text-emerald-900">
          <span className="text-lg font-black">✓ Paid <span className="tabular-nums">{usd(o.paid.amount)}</span>
            <span className="text-sm font-semibold"> · {METHOD[o.paid.method] || o.paid.method} · {dayWords(o.paid.paid_on)}</span></span>
          <button type="button" disabled={busy} onClick={unmark} className="h-9 rounded-lg border border-emerald-300 px-3 text-sm">Undo</button>
        </p>
      ) : (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="text-lg font-black">Owe <span className="tabular-nums">{usd(o.owed)}</span></p>
          {paying ? (
            <span className="flex flex-wrap items-center gap-2">
              <select aria-label="How they were paid" value={method} onChange={(e) => setMethod(e.target.value)} className="h-11 rounded-xl border bg-background px-2 text-base">
                {Object.entries(METHOD).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
              <button type="button" disabled={busy} onClick={markPaid} className="h-11 rounded-xl bg-emerald-700 px-4 text-base font-semibold text-white disabled:opacity-50">Paid {usd(o.owed)}</button>
              <button type="button" onClick={() => setPaying(false)} className="h-11 rounded-xl border px-3 text-base">Cancel</button>
            </span>
          ) : o.owed > 0 ? <button type="button" onClick={() => setPaying(true)} className="h-11 rounded-xl border px-4 text-base font-semibold">Mark paid</button> : null}
        </div>
      )}
      {oops && !adding ? <p className="text-sm text-rose-700">{oops}</p> : null}
      {adding ? (
        <div className="flex flex-wrap items-center gap-2 pt-1">
          <input inputMode="decimal" placeholder="$ amount" value={amt} onChange={(e) => setAmt(e.target.value)} className="h-11 w-28 rounded-xl border bg-background px-3 text-base" />
          <input placeholder="What for (Lowe's, brushes)" value={what} onChange={(e) => setWhat(e.target.value)} className="h-11 min-w-[10rem] flex-1 rounded-xl border bg-background px-3 text-base" />
          <input type="date" aria-label="Receipt day" value={day} onChange={(e) => setDay(e.target.value)} className="h-11 rounded-xl border bg-background px-3 text-base" />
          <button type="button" disabled={busy} onClick={save} className="h-11 rounded-xl bg-foreground px-4 text-base font-semibold text-background disabled:opacity-50">Save</button>
          <button type="button" onClick={() => { setAdding(false); setOops(""); }} className="h-11 rounded-xl border px-3 text-base">Cancel</button>
          {oops ? <span className="w-full text-sm text-rose-700">{oops}</span> : null}
        </div>
      ) : <button type="button" onClick={() => setAdding(true)} className="h-9 rounded-lg border px-3 text-sm">+ Receipt they're owed</button>}
    </div>
  );
}

/** "Flat pay: House A cleaning $60 · House B staining $65" */
function FlatLines({ f }: { f: Flat }) {
  return (
    <span className="block text-[14px] text-emerald-800">
      Flat pay: {f.lines.map((l) => `${l.job} ${TASK[l.task] || l.task} ${usd(l.pay)}`).join(" · ")}
    </span>
  );
}

/** "Storage 7:12 AM (12 min late) → 4:40 PM (20 min early)", with where the
 *  phone was. Day-rate workers only (2026-12-20). */
function DayTaps({ t }: { t?: CrewDay }) {
  if (!t) return null;
  const off = (w?: string) => !!w && w !== "at the storage unit" && w !== "location saved";
  const spot = (w?: string, map?: string) => w ? (map ? <a href={map} target="_blank" rel="noreferrer" className="underline underline-offset-2">{w}</a> : w) : null;
  return (
    <span className="mt-0.5 block text-[14px]">
      <span className="text-muted-foreground">Storage </span>
      <span className="font-semibold">{t.start_time}</span>
      {t.late_min ? <span className="font-semibold text-amber-800"> ({t.late_min} min late)</span> : null}
      {" → "}
      {t.end_time ? <span className="font-semibold">{t.end_time}</span> : <span className="font-semibold text-amber-800">no End my day tap</span>}
      {t.end_time && t.early_min ? <span className="font-semibold text-amber-800"> ({t.early_min} min early)</span> : null}
      {t.start_where || t.end_where ? (
        <span className={cn("block", off(t.start_where) || off(t.end_where) ? "text-amber-800" : "text-muted-foreground")}>
          Start: {spot(t.start_where, t.start_map)}{t.end_where ? <> · End: {spot(t.end_where, t.end_map)}</> : null}
        </span>
      ) : null}
    </span>
  );
}
