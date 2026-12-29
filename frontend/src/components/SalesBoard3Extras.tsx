// Under the three columns: how the follow-up calls went, and (admins) the list
// of old quotes to bring back. Looking at the list starts nobody.
import { useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { board3, type Board3Numbers, type OldQuotes } from "@/lib/salesBoard3";
import { houston, houstonDay, plainError, whenWords } from "@/lib/salesDesk";

const box = "rounded-xl border border-border bg-white p-4";
const usd = (n?: number) => `$${(n || 0).toLocaleString("en-US")}`;

export function RepNumbers() {
  const [back, setBack] = useState(0);
  const [got, setGot] = useState<{ back: number; n?: Board3Numbers; error?: string } | null>(null);
  useEffect(() => {
    let live = true;
    const end = new Date(), start = new Date(end.getTime() - back * 86_400_000);
    board3.numbers(houstonDay(start), houstonDay(end)).then((n) => { if (live) setGot({ back, n }); })
      .catch((e) => { if (live) setGot({ back, error: plainError(e, "Couldn't load the numbers.") }); });
    return () => { live = false; };
  }, [back]);
  const cur = got?.back === back ? got : null, n = cur?.n;
  const facts: [string, string, string][] = n ? [
    ["Must-make calls", `${n.must.called} of ${n.must.due}`, `${n.must.missed} missed, ${n.must.open} still open`],
    ["Calls made", String(n.calls.made), n.by_person.map((p) => `${p.name} ${p.calls}`).join(", ") || "None yet"],
    ["Answered", String(n.calls.answered), `${n.calls.voicemail} voicemail, ${n.calls.no_answer} no answer, ${n.calls.not_known} not known`],
    ["Sent to a specialist", String(n.urgent.asked), `${n.urgent.done} taken care of, ${n.urgent.late_now} late now. ${n.transfers} transferred live`],
    ["Bought after an answered call", String(n.bought_after.customers), n.bought_after.collected === undefined ? "First payment in these days"
      : `${usd(n.bought_after.deposits)} deposits, ${usd(n.bought_after.collected)} collected${n.bought_after.payments_with_no_customer ? `. ${n.bought_after.payments_with_no_customer} payments have no customer on them` : ""}`],
  ] : [];
  return (
    <section className={box} aria-label="Follow-up call numbers">
      <div className="flex flex-wrap items-center justify-between gap-2"><h2 className="text-lg font-semibold text-ink">How the follow-up calls went</h2>
        <div className="flex gap-2">{([["Today", 0], ["7 days", 6]] as const).map(([w, d]) => <button key={d} type="button" aria-pressed={back === d} onClick={() => setBack(d)} className={`min-h-11 rounded-lg border px-4 text-sm font-semibold ${back === d ? "border-ink bg-ink text-white" : "border-border text-ink"}`}>{w}</button>)}</div></div>
      {cur?.error ? <p role="alert" className="mt-2 text-base font-semibold text-rose-700">{cur.error}</p> : !n ? <p className="mt-2 text-base text-muted-foreground">Loading…</p> : (
        <><dl className="mt-3 grid gap-4 sm:grid-cols-2 lg:grid-cols-5">{facts.map(([k, v, m]) => <div key={k}><dt className="text-sm font-semibold text-ink">{k}</dt><dd className="text-2xl font-semibold tabular-nums lining-nums text-ink">{v}</dd><dd className="text-sm text-muted-foreground">{m}</dd></div>)}</dl>
          {n.calls.ai_waiting || n.calls.ai_never ? <p className="mt-3 text-sm font-semibold text-cedar">The AI is still reading {n.calls.ai_waiting} answered calls, and never read {n.calls.ai_never}.</p> : null}
          <p className="mt-3 text-sm text-muted-foreground">{n.note}</p></>)}
    </section>
  );
}

export function OldQuotesPanel() {
  const [size, setSize] = useState("20"), [perDay, setPerDay] = useState("10"), [min, setMin] = useState("1000"), [max, setMax] = useState("");
  const [p, setP] = useState<OldQuotes | null>(null), [typed, setTyped] = useState(""), [busy, setBusy] = useState(false), [error, setError] = useState(""), [done, setDone] = useState("");
  const run = async (fn: () => Promise<void>) => { setBusy(true); setError(""); try { await fn(); } catch (e) { setError(plainError(e, "That didn't work. Try again.")); } setBusy(false); };
  const field = (label: string, v: string, set: (s: string) => void) => (
    <label className="text-sm font-semibold text-ink">{label}<Input inputMode="numeric" className="mt-1 min-h-11 bg-white text-base font-normal" value={v} onChange={(e) => { set(e.target.value.replace(/[^\d]/g, "")); setP(null); }} /></label>);
  const why = (t: string, w: Record<string, number>) => Object.keys(w).length ? <div><p className="text-sm font-semibold text-ink">{t}</p><ul className="text-sm text-muted-foreground">{Object.entries(w).sort((a, b) => b[1] - a[1]).map(([k, n]) => <li key={k}>{n}: {k}</li>)}</ul></div> : null;
  return (
    <section className={`${box} space-y-4`} aria-label="Bring back old quotes">
      <div><h2 className="text-lg font-semibold text-ink">Bring back old quotes</h2><p className="text-base text-muted-foreground">Makes a list to look at. Nobody hears from us until you approve it.</p></div>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-5 sm:items-end">{field("How many", size, setSize)}{field("Start per day", perDay, setPerDay)}{field("Price from ($)", min, setMin)}{field("Price up to ($)", max, setMax)}
        <Button variant="outline" className="col-span-2 min-h-11 text-base sm:col-span-1" disabled={busy} onClick={() => run(async () => { setDone(""); setTyped(""); setP(await board3.preview({ size: +size || 0, per_day: +perDay || 0, min_price: +min || 0, max_price: max ? +max : null })); })}>{busy ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : null}Show the list</Button></div>
      {error ? <p role="alert" className="text-base font-semibold text-rose-700">{error}</p> : null}
      {done ? <p role="status" className="text-base font-semibold text-ink">{done}</p> : null}
      {p ? (<>
        <p className="text-base text-ink"><b>{p.counts.eligible}</b> can come back. This list has <b>{p.counts.picked}</b>. {p.counts.below} are under $1,000 and stay as they are.{p.counts.picked ? ` ${p.work}.` : ""}</p>
        <div className="grid gap-4 sm:grid-cols-2">{why("Needs a look first", p.counts.review)}{why("Left out", p.counts.excluded)}</div>
        {p.items.length ? <div className="max-h-80 overflow-auto rounded-lg border"><table className="w-full text-left text-sm"><thead className="sticky top-0 bg-white"><tr>{["Customer", "Price", "Quoted", "Would start"].map((h) => <th key={h} className="p-2 font-semibold">{h}</th>)}</tr></thead>
          <tbody>{p.items.map((i) => <tr key={i.lead_id} className="border-t"><td className="p-2 font-semibold">{i.name}</td><td className="p-2 capitalize tabular-nums">{usd(i.price)} {i.package}</td><td className="p-2">{houston(i.quoted_at, { month: "short", day: "numeric", year: "numeric" })}</td><td className="p-2">{whenWords(i.starts_at)}</td></tr>)}</tbody></table></div> : null}
        <ul className="list-disc space-y-1 pl-5 text-sm text-ink">{p.warnings.map((w) => <li key={w}>{w}</li>)}</ul>
        {!p.can_approve ? <p className="text-base font-semibold text-cedar">Starting them is switched off, so this is only a look.</p> : p.items.length ? (
          <div className="flex flex-wrap items-end gap-3"><label className="text-sm font-semibold text-ink">Type {p.items.length} to start these {p.items.length} customers<Input inputMode="numeric" className="mt-1 min-h-11 w-40 bg-white text-base font-normal" value={typed} onChange={(e) => setTyped(e.target.value)} /></label>
            <Button className="min-h-11 text-base" disabled={busy || typed !== String(p.items.length)} onClick={() => run(async () => { const r = await board3.approve(p.batch_id, +typed); const left = Object.values(r.skipped).reduce((a, b) => a + b, 0); setP(null); setDone(`Started ${r.started}.${left ? ` ${left} left out because something changed.` : ""}`); })}>Start their follow-ups</Button></div>) : null}
      </>) : null}
    </section>
  );
}
