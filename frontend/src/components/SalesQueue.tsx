// The Queue tab on On call (2026-12-26): who to call next, one row per
// customer, most urgent on top. "Take it" holds the customer for 10 minutes
// so two people never call the same one; "How did it end?" says what happens
// next. Loading, couldn't load and nothing waiting each look different, so a
// broken page never reads as "all done".
import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { AlertTriangle, Check, ChevronDown, Loader2, Phone, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { CallbackSheet, OutcomeSheet, ReplySheet } from "@/components/SalesQueueSheets";
import SalesNumbers from "@/components/SalesNumbers";
import {
  agoWords, plainError, salesDesk, whenWords,
  type DeskAhead, type DeskQueue, type DeskRow, type DeskStatus, type RowType,
} from "@/lib/salesDesk";

type Sheet = { kind: "outcome" | "reply" | "callback"; row: DeskRow } | null;
const SHORT: Record<RowType, string> = {
  urgent: "Call back now",
  callback: "Call-backs", missed_call: "Missed calls", reply: "Replies", new_lead: "New leads",
  presentation: "Walk-throughs", sequence: "Follow-up calls", missing_info: "Missing info",
};

export default function SalesQueue({ desk }: { desk: DeskStatus }) {
  const [q, setQ] = useState<DeskQueue | null>(null);
  const [failed, setFailed] = useState("");
  const [only, setOnly] = useState<RowType | "">("");
  const [busy, setBusy] = useState("");
  const [sheet, setSheet] = useState<Sheet>(null);
  const [now, setNow] = useState(() => Date.now());

  const load = useCallback(async () => {
    try { setQ(await salesDesk.queue()); setFailed(""); }
    catch (e) { setFailed(plainError(e, "Couldn't load the queue. Check your connection.")); }
    setNow(Date.now());
  }, []);
  useEffect(() => {
    const first = setTimeout(() => void load(), 0);
    const t = setInterval(() => void load(), 30_000);
    return () => { clearTimeout(first); clearInterval(t); };
  }, [load]);

  const act = async (row: DeskRow, fn: () => Promise<unknown>) => {
    setBusy(row.lead_id);
    try { await fn(); } catch (e) { toast.error(plainError(e, "Couldn't save. Try again.")); }
    await load();
    setBusy("");
  };
  const saved = async (words: string) => { setSheet(null); toast.success(words); await load(); };

  if (!q && failed) return <Failed words={failed} onRetry={load} />;
  if (!q) return <p className="flex items-center gap-2 p-6 text-base text-muted-foreground"><Loader2 className="h-5 w-5 animate-spin" /> Loading the queue…</p>;

  const shown = only ? q.rows.filter((r) => r.type === only) : q.rows;
  return (
    <div className="space-y-4">
      {failed ? (
        <div role="alert" className="flex items-center gap-3 rounded-xl bg-rose-50 p-3 text-base font-semibold text-rose-900 ring-1 ring-rose-200">
          <AlertTriangle className="h-5 w-5 shrink-0" /> <span className="flex-1">Not updating since {whenWords(q.now)}. {failed}</span>
          <Button variant="outline" className="min-h-11" onClick={() => void load()}>Try again</Button>
        </div>
      ) : null}
      <div className="rounded-xl border border-gold/40 bg-white p-4 shadow-sm">
        <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
          <h2 className="text-xl font-semibold lining-nums text-ink">{q.rows.length ? `${q.rows.length} to work` : "Nothing waiting"}</h2>
          <p className={`text-base font-semibold ${q.late ? "text-rose-700" : "text-muted-foreground"}`}>{q.late ? `${q.late} past their time` : "Nobody is past their time"}</p>
        </div>
        {!q.open_now ? <p className="mt-1 text-base font-semibold text-cedar">It's after hours. Don't call or text anybody until we open.</p> : null}
        {!q.from_schedule ? <p className="mt-1 text-sm text-muted-foreground">Nobody is on today's schedule, so everyone sees all unowned work.</p> : null}
        <div className="mt-3 flex flex-wrap gap-2">
          {(Object.keys(SHORT) as RowType[]).map((t) => (
            <button key={t} type="button" aria-pressed={only === t} onClick={() => setOnly(only === t ? "" : t)}
              className={`min-h-11 rounded-lg border px-3 text-sm font-semibold ${only === t ? "border-ink bg-ink text-white" : q.counts[t] ? "border-gold/50 bg-white text-ink" : "border-border bg-white text-muted-foreground"}`}>
              {SHORT[t]} <span className="ml-1 tabular-nums">{q.counts[t]}</span>
            </button>
          ))}
        </div>
      </div>

      {!shown.length ? (
        <p className="rounded-xl border border-dashed border-ink/20 bg-white p-6 text-center text-base text-muted-foreground">
          {only ? `No ${SHORT[only].toLowerCase()} right now.` : `Nobody is waiting on a call right now. Checked at ${whenWords(q.now)}.`}
        </p>
      ) : null}
      <ol className="space-y-3">
        {shown.map((r) => (
          <Row key={r.lead_id} r={r} me={desk.me} now={now} busy={busy === r.lead_id}
            onTake={() => act(r, () => salesDesk.claim(r.lead_id))}
            onRelease={() => act(r, () => salesDesk.release(r.lead_id))}
            onEnd={() => setSheet({ kind: r.type === "reply" && r.held ? "reply" : "outcome", row: r })}
            onCallback={() => setSheet({ kind: "callback", row: r })} />
        ))}
      </ol>

      <Ahead title="Trying again later" rows={q.later} />
      <Ahead title="Coming up" rows={q.upcoming} />
      <Ahead title="Old call-backs to sort out" rows={q.old} />
      <SalesNumbers />

      {sheet?.kind === "outcome" ? <OutcomeSheet row={sheet.row} desk={desk} onClose={() => setSheet(null)} onSaved={saved} /> : null}
      {sheet?.kind === "reply" ? <ReplySheet row={sheet.row} desk={desk} onClose={() => setSheet(null)} onSaved={saved} /> : null}
      {sheet?.kind === "callback" ? <CallbackSheet row={sheet.row} desk={desk} onClose={() => setSheet(null)} onSaved={saved} /> : null}
    </div>
  );
}

function Failed({ words, onRetry }: { words: string; onRetry: () => Promise<void> }) {
  return (
    <div role="alert" className="space-y-3 rounded-xl bg-rose-50 p-6 text-center ring-1 ring-rose-200">
      <p className="text-lg font-semibold text-rose-900">The queue didn't load</p>
      <p className="text-base text-rose-900">{words} There may be customers waiting.</p>
      <Button className="min-h-11" onClick={() => void onRetry()}><RefreshCw className="mr-1 h-4 w-4" /> Try again</Button>
    </div>
  );
}

function Row({ r, me, now, busy, onTake, onRelease, onEnd, onCallback }: {
  r: DeskRow; me: string; now: number; busy: boolean;
  onTake: () => void; onRelease: () => void; onEnd: () => void; onCallback: () => void;
}) {
  const mine = r.claimed_by === me, taken = !!r.claimed_by && !mine;
  const facts = [
    ["Owner", r.owner_name ? `${r.owner_name}${r.owner_away ? " (away)" : ""}` : "Nobody yet"],
    ["Quote", r.quote_from ? `From $${r.quote_from.toLocaleString("en-US")}` : "None sent"],
    ["Last contact", r.last_contact_at ? `${agoWords(r.last_contact_at, now)} ago. ${r.last_contact}` : "None in 30 days"],
  ];
  return (
    <li className={`rounded-xl border bg-white p-4 shadow-sm ${mine ? "border-ink ring-1 ring-ink" : r.late ? "border-rose-300" : "border-border"}`}>
      <div className="grid gap-3 md:grid-cols-[1fr_auto] md:gap-6">
        <div className="min-w-0 space-y-1.5">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <Link to={`/leads/${r.lead_id}`} className="inline-flex min-h-11 items-center text-lg font-semibold text-ink underline decoration-gold/60 underline-offset-4">{r.name || "Customer"}</Link>
            <span className="text-sm font-semibold text-cedar">{r.label}</span>
            <span className={`rounded-md px-2 py-0.5 text-sm font-semibold tabular-nums ${r.late ? "bg-rose-700 text-white" : "bg-gold/15 text-ink"}`}>
              {r.late ? `${agoWords(r.due_at, now)} late` : `By ${whenWords(r.due_at)}`}
            </span>
          </div>
          <p className="break-words text-base text-ink">{r.reason}</p>
          <p className="text-base font-semibold text-ink">{r.next}</p>
          <dl className="grid gap-x-6 gap-y-0.5 text-sm text-muted-foreground sm:grid-cols-[auto_auto_1fr]">
            {facts.map(([k, v]) => <div key={k} className="min-w-0 break-words"><dt className="inline font-semibold">{k}: </dt><dd className="inline">{v}</dd></div>)}
          </dl>
          {r.also.length ? <p className="text-sm text-muted-foreground">Also: {r.also.join(", ")}</p> : null}
          {r.contact_note ? <p className="text-sm font-semibold text-cedar">{r.contact_note}</p> : null}
        </div>
        <div className="flex flex-col gap-2 md:w-52">
          {taken ? <p className="rounded-lg bg-muted p-3 text-center text-sm font-semibold">{r.claimed_by_name || "Somebody"} is on it</p>
            : mine ? (
              <>
                <Button className="min-h-11 w-full text-base" disabled={busy} onClick={onEnd}>{r.held ? "What happens next?" : "How did it end?"}</Button>
                <div className="grid grid-cols-2 gap-2">
                  {r.phone && r.use_channel === "call"
                    ? <a href={`tel:${r.phone}`} className="flex min-h-11 items-center justify-center gap-1 rounded-lg border text-sm font-semibold"><Phone className="h-4 w-4" /> Call</a>
                    : <Link to={`/leads/${r.lead_id}`} className="flex min-h-11 items-center justify-center rounded-lg border text-sm font-semibold">Open</Link>}
                  <button type="button" disabled={busy} onClick={onRelease} className="min-h-11 rounded-lg border text-sm font-semibold">Give back</button>
                </div>
              </>
            ) : (
              <Button className="min-h-11 w-full text-base" disabled={busy} onClick={onTake}>
                {busy ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <Check className="mr-1 h-4 w-4" />} Take it
              </Button>
            )}
          {r.type === "callback" && r.source === "task" && !taken
            ? <button type="button" onClick={onCallback} className="min-h-11 text-sm font-semibold text-muted-foreground underline underline-offset-4">Move, hand over or cancel</button> : null}
        </div>
      </div>
    </li>
  );
}

function Ahead({ title, rows }: { title: string; rows: DeskAhead[] }) {
  if (!rows.length) return null;
  return (
    <details className="group rounded-xl border border-border bg-white">
      <summary className="flex min-h-11 cursor-pointer items-center justify-between px-4 text-base font-semibold text-ink">
        {title} ({rows.length}) <ChevronDown className="h-5 w-5 transition-transform group-open:rotate-180" />
      </summary>
      <ul className="divide-y divide-ink/10 px-4 pb-2">
        {rows.map((r) => (
          <li key={r.lead_id} className="flex flex-wrap items-center gap-x-3 py-1">
            <Link to={`/leads/${r.lead_id}`} className="flex min-h-11 items-center text-base font-semibold text-ink underline decoration-gold/60 underline-offset-4">{r.name || "Customer"}</Link>
            <span className="text-sm font-semibold text-cedar">{r.when || whenWords(r.due_at)}</span>
            <span className="min-w-0 basis-full break-words text-sm text-muted-foreground sm:flex-1 sm:basis-auto">{r.label ? `${r.label}: ` : ""}{r.reason}{r.owner_name ? ` · ${r.owner_name}` : ""}</span>
          </li>
        ))}
      </ul>
    </details>
  );
}
