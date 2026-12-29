// Sales Command Center (2026-12-28): New leads, Specialist call-backs and
// Follow-up calls. The follow-up rep only ever gets her own column; the server
// decides that. Calls go out from GoHighLevel, and how a call ended comes from
// the phone system, so there is no form to fill in after each one.
// `short` (Sales board, above the follow-up tracks): a few cards per column
// and no numbers or old quotes; those are on the On call page.
import { Children, useCallback, useEffect, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { AlertTriangle, ChevronDown, Loader2, Phone, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { CallbackSheet, OutcomeSheet, ReplySheet } from "@/components/SalesQueueSheets";
import { OldQuotesPanel, RepNumbers } from "@/components/SalesBoard3Extras";
import SalesNumbers from "@/components/SalesNumbers";
import { officeCallLink } from "@/lib/ghlLink";
import { board3, type Board3, type Board3Status, type BoardRow, type CallQueue, type CallRow } from "@/lib/salesBoard3";
import { agoWords, plainError, salesDesk, whenWords, type DeskAhead, type DeskStatus } from "@/lib/salesDesk";

type Sheet = { kind: "outcome" | "reply" | "callback"; row: BoardRow } | null;
const pretty = (p: string) => p.replace(/^\+?1?(\d{3})(\d{3})(\d{4})$/, "($1) $2-$3");
const openCall = (r: { phone: string; ghl_location_id: string; ghl_contact_id: string }) => {
  const to = officeCallLink(r.phone, r.ghl_location_id, r.ghl_contact_id);
  return { ...to, go: () => { if (to.ghl) window.open(to.href, "_blank", "noopener"); else if (to.href) window.location.href = to.href; } };
};

const SHORT_CARDS = 2;

export default function SalesBoard3({ status, desk, short = false }: { status: Board3Status; desk: DeskStatus; short?: boolean }) {
  const [b, setB] = useState<Board3 | null>(null);
  const [failed, setFailed] = useState("");
  const [busy, setBusy] = useState("");
  const [mineId, setMine] = useState<CallRow | null>(null);     // the call the rep is on, kept until she taps Next
  const [sheet, setSheet] = useState<Sheet>(null);
  const [now, setNow] = useState(() => Date.now());
  const load = useCallback(async () => {
    try { setB(await board3.load()); setFailed(""); }
    catch (e) { setFailed(plainError(e, "Couldn't load. Check your connection.")); }
    setNow(Date.now());
  }, []);
  useEffect(() => {
    const first = setTimeout(() => void load(), 0), t = setInterval(() => void load(), 30_000);
    return () => { clearTimeout(first); clearInterval(t); };
  }, [load]);
  // A long call keeps its hold; a closed laptop lets go after ten minutes.
  useEffect(() => {
    if (!mineId) return;
    const t = setInterval(() => void board3.hold(mineId.id).catch(() => {}), 4 * 60_000);
    return () => clearInterval(t);
  }, [mineId]);

  const act = async (id: string, fn: () => Promise<unknown>) => {
    setBusy(id);
    let ok = true;
    try { await fn(); } catch (e) { ok = false; toast.error(plainError(e, "Couldn't save. Try again.")); }
    await load();
    setBusy("");
    return ok;
  };
  const saved = async (words: string) => { setSheet(null); toast.success(words); await load(); };

  if (!b) return failed ? (
    <div role="alert" className="space-y-3 rounded-xl bg-rose-50 p-6 text-center ring-1 ring-rose-200">
      <p className="text-lg font-semibold text-rose-900">The list didn't load</p>
      <p className="text-base text-rose-900">{failed} There may be customers waiting.</p>
      <Button className="min-h-11" onClick={() => void load()}><RefreshCw className="mr-1 h-4 w-4" /> Try again</Button>
    </div>
  ) : <p className="flex items-center gap-2 p-6 text-base text-muted-foreground"><Loader2 className="h-5 w-5 animate-spin" /> Loading…</p>;

  const calls = <RepColumn short={short} q={b.calls} me={status.me || ""} now={now} busy={busy} current={mineId}
    onStart={async (r) => {
      // Open GoHighLevel inside the tap, or the browser blocks the new tab.
      const w = openCall(r).ghl ? window.open("", "_blank") : null;
      const ok = await act(r.id, () => board3.start(r.id));
      if (!ok) { w?.close(); return; }
      setMine(r);
      const to = openCall(r);
      if (w) { w.opener = null; w.location.href = to.href; } else to.go();
    }}
    onNext={async () => { const r = mineId; setMine(null); if (r) await act(r.id, () => board3.letGo(r.id)); }}
    onTell={(r, what) => act(r.id, async () => {
      await board3.tell(r.id, what);
      toast.success(what === "transferred" ? "Got it, you transferred them" : "A specialist will call them back");
    })}
    onSettle={(r, how) => act(r.id, () => board3.settle(r.id, how))} />;

  const row = (r: BoardRow) => <SpecialistCard key={`${r.type}${r.lead_id}`} r={r} me={status.me || ""} now={now} busy={busy === r.lead_id}
    onTake={() => act(r.lead_id, () => salesDesk.claim(r.lead_id))} onRelease={() => act(r.lead_id, () => salesDesk.release(r.lead_id))}
    onEnd={() => setSheet({ kind: r.type === "reply" && r.held ? "reply" : "outcome", row: r })}
    onMove={r.type === "callback" && r.source === "task" ? () => setSheet({ kind: "callback", row: r }) : undefined}
    onDone={r.type === "urgent" ? () => act(r.lead_id, () => board3.urgentDone(r.ref)) : undefined} />;
  const news = b.new_leads || [], backs = b.callbacks || [], late = (rs: BoardRow[]) => rs.filter((r) => r.late).length;

  return (
    <div className="space-y-4">
      {failed ? <p role="alert" className="flex items-center gap-2 rounded-xl bg-rose-50 p-3 text-base font-semibold text-rose-900 ring-1 ring-rose-200"><AlertTriangle className="h-5 w-5 shrink-0" /> Not updating. {failed}</p> : null}
      {!b.calls.open_now ? <p className="rounded-xl border border-gold/40 bg-white p-3 text-base font-semibold text-cedar">We're closed right now. Don't call anybody until we open.</p> : null}
      {b.specialist ? (
        <div className="grid items-start gap-4 lg:grid-cols-3">
          <Column title="New leads" n={news.length} late={late(news)} empty="No new leads waiting"><Cards short={short}>{news.map(row)}</Cards></Column>
          <Column title="Specialist call-backs" n={backs.length} late={late(backs)} empty="Nobody is waiting on a specialist">
            <Cards short={short}>{backs.map(row)}</Cards>
            <Ahead title="Coming up" rows={b.upcoming} /><Ahead title="Trying again later" rows={b.later} /><Ahead title="Old call-backs to sort out" rows={b.old} />
          </Column>
          {calls}
        </div>
      ) : <div className="mx-auto max-w-2xl">{calls}</div>}
      {b.other?.length ? <Fold title={`More for specialists: walk-throughs and missing info (${b.other.length})`}><div className="grid gap-3 lg:grid-cols-3">{b.other.map(row)}</div></Fold> : null}
      {short ? null : <><RepNumbers />
        {b.specialist ? <SalesNumbers /> : null}
        {status.admin ? <OldQuotesPanel /> : null}</>}
      {sheet?.kind === "outcome" ? <OutcomeSheet row={sheet.row} desk={desk} onClose={() => setSheet(null)} onSaved={saved} /> : null}
      {sheet?.kind === "reply" ? <ReplySheet row={sheet.row} desk={desk} onClose={() => setSheet(null)} onSaved={saved} /> : null}
      {sheet?.kind === "callback" ? <CallbackSheet row={sheet.row} desk={desk} onClose={() => setSheet(null)} onSaved={saved} /> : null}
    </div>
  );
}

function Cards({ short, children }: { short: boolean; children: ReactNode }) {
  const [all, setAll] = useState(false);
  const cards = Children.toArray(children), extra = cards.length - SHORT_CARDS;
  if (!short || extra <= 0) return <>{children}</>;
  return (
    <>
      {all ? cards : cards.slice(0, SHORT_CARDS)}
      <Button variant="outline" className="min-h-11 w-full text-base" aria-expanded={all} onClick={() => setAll(!all)}>{all ? "Show less" : `Show ${extra} more`}</Button>
    </>
  );
}

function Column({ title, n, late, empty, children }: { title: string; n: number; late: number; empty: string; children: ReactNode }) {
  return (
    <section aria-label={title} className="min-w-0 space-y-3">
      <header className="flex items-baseline justify-between gap-2 border-b-2 border-ink pb-2">
        <h2 className="text-lg font-semibold lining-nums text-ink">{title} <span className="tabular-nums text-muted-foreground">{n}</span></h2>
        {late ? <span className="text-sm font-semibold text-rose-700">{late} late</span> : null}
      </header>
      {!n ? <p className="rounded-xl border border-dashed border-ink/20 bg-white p-4 text-center text-base text-muted-foreground">{empty}</p> : null}
      {children}
    </section>
  );
}

export function Fold({ title, children }: { title: string; children: ReactNode }) {
  return (
    <details className="group rounded-xl border border-border bg-white">
      <summary className="flex min-h-11 cursor-pointer items-center justify-between gap-2 px-4 text-base font-semibold text-ink">{title}<ChevronDown className="h-5 w-5 shrink-0 transition-transform group-open:rotate-180" /></summary>
      <div className="px-4 pb-4">{children}</div>
    </details>
  );
}

function Ahead({ title, rows }: { title: string; rows?: DeskAhead[] }) {
  if (!rows?.length) return null;
  return (
    <Fold title={`${title} (${rows.length})`}>
      <ul className="divide-y divide-ink/10">{rows.map((r) => (
        <li key={r.lead_id} className="py-1">
          <Link to={`/leads/${r.lead_id}`} className="flex min-h-11 items-center justify-between gap-2 text-base font-semibold text-ink"><span className="underline decoration-gold/60 underline-offset-4">{r.name || "Customer"}</span><span className="text-right text-sm text-cedar">{r.when || whenWords(r.due_at)}</span></Link>
          <p className="break-words text-sm text-muted-foreground">{r.reason}{r.owner_name ? ` · ${r.owner_name}` : ""}</p>
        </li>))}</ul>
    </Fold>
  );
}

function SpecialistCard({ r, me, now, busy, onTake, onRelease, onEnd, onMove, onDone }: {
  r: BoardRow; me: string; now: number; busy: boolean; onTake: () => Promise<boolean>; onRelease: () => void; onEnd: () => void; onMove?: () => void; onDone?: () => void;
}) {
  const mine = r.claimed_by === me, taken = !!r.claimed_by && !mine, to = openCall(r), canCall = r.use_channel === "call" && !!to.href;
  return (
    <article className={`space-y-2 rounded-xl border bg-white p-4 shadow-sm ${mine ? "border-ink ring-1 ring-ink" : r.late ? "border-rose-300" : "border-border"}`}>
      <div className="flex items-start justify-between gap-2">
        <Link to={`/leads/${r.lead_id}`} className="inline-flex min-h-11 min-w-0 items-center break-words text-lg font-semibold text-ink underline decoration-gold/60 underline-offset-4">{r.name || "Customer"}</Link>
        <span className={`mt-2 shrink-0 rounded-md px-2 py-0.5 text-sm font-semibold tabular-nums ${r.late ? "bg-rose-700 text-white" : "bg-gold/15 text-ink"}`}>
          {r.type === "new_lead" ? `Waiting ${agoWords(r.start_at, now)}` : r.late ? `${agoWords(r.due_at, now)} late` : `By ${whenWords(r.due_at)}`}</span>
      </div>
      {r.type !== "new_lead" ? <p className="text-sm font-semibold text-cedar">{r.label}{r.when ? `: ${r.when}` : ""}</p> : null}
      <p className="break-words text-base text-ink">{r.reason}</p>
      {r.type !== "new_lead" ? <p className="break-words text-base font-semibold text-ink">{r.next}</p> : null}
      <p className="break-words text-sm text-muted-foreground">
        {r.quote_from ? `Quote from $${r.quote_from.toLocaleString("en-US")}` : "No estimate sent"}{r.owner_name ? ` · ${r.owner_name}${r.owner_away ? " (away)" : ""}` : " · Nobody has it yet"}
        {r.last_contact_at ? ` · ${agoWords(r.last_contact_at, now)} ago: ${r.last_contact}` : ""}</p>
      {r.contact_note ? <p className="text-sm font-semibold text-cedar">{r.contact_note}</p> : null}
      {taken ? <p className="rounded-lg bg-muted p-3 text-center text-sm font-semibold">{r.claimed_by_name || "Somebody"} is on it</p> : mine ? (
        <div className="grid grid-cols-2 gap-2">
          <Button className="col-span-2 min-h-11 text-base" disabled={busy} onClick={onEnd}>{r.held ? "What happens next?" : "How did it end?"}</Button>
          <button type="button" disabled={!canCall} onClick={to.go} className="flex min-h-11 items-center justify-center gap-1 rounded-lg border text-sm font-semibold disabled:opacity-50"><Phone className="h-4 w-4" /> Call</button>
          <button type="button" disabled={busy} onClick={onRelease} className="min-h-11 rounded-lg border text-sm font-semibold">Give back</button>
        </div>
      ) : (
        <Button className="min-h-11 w-full text-base" disabled={busy} onClick={async () => {
          const w = canCall && to.ghl ? window.open("", "_blank") : null;
          if (!(await onTake())) { w?.close(); return; }
          if (w) { w.opener = null; w.location.href = to.href; } else if (canCall) to.go();
        }}>{busy ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : canCall ? <Phone className="mr-1 h-4 w-4" /> : null}{canCall ? "Take it and call" : "Take it"}</Button>
      )}
      {!taken && (onMove || onDone) ? <button type="button" disabled={busy} onClick={onMove || onDone} className="min-h-11 w-full text-sm font-semibold text-muted-foreground underline underline-offset-4">{onMove ? "Move, hand over or cancel" : "Already taken care of"}</button> : null}
    </article>
  );
}

function LastMessage({ r, now }: { r: CallRow; now: number }) {
  if (!r.last) return null;
  return (
    <div className="rounded-lg bg-muted/60 p-3">
      <p className="text-sm font-semibold text-ink">Last {r.last.channel} we sent, {agoWords(r.last.at, now)} ago</p>
      {r.last.subject ? <p className="text-sm font-semibold text-ink">{r.last.subject}</p> : null}
      <p className="line-clamp-4 whitespace-pre-line break-words text-sm text-muted-foreground">{r.last.body}</p>
    </div>
  );
}

const Badge = ({ r }: { r: CallRow }) => <span className={`shrink-0 rounded-md px-2 py-0.5 text-sm font-semibold ${r.late ? "bg-rose-700 text-white" : r.must ? "bg-ink text-white" : "bg-gold/15 text-ink"}`}>{r.late ? "Must call, late" : r.must ? "Must call" : "Good to call"}</span>;

function RepColumn({ short, q, me, now, busy, current, onStart, onNext, onTell, onSettle }: {
  short: boolean; q: CallQueue; me: string; now: number; busy: string; current: CallRow | null;
  onStart: (r: CallRow) => void; onNext: () => void; onTell: (r: CallRow, what: "transferred" | "call_back") => Promise<boolean>; onSettle: (r: CallRow, how: string) => void;
}) {
  const [told, setTold] = useState(""), [all, setAll] = useState(false);
  const free = q.rows.filter((r) => !r.claimed_by || r.claimed_by === me), next = current || free[0], rest = q.rows.filter((r) => r.id !== next?.id);
  const review = q.checking.filter((r) => r.status === "review"), checking = q.checking.filter((r) => r.status !== "review" && r.id !== current?.id);
  return (
    <Column title="Follow-up calls" n={q.counts.all} late={q.counts.late}
      empty={!q.on ? "Follow-up calls aren't switched on yet" : "No follow-up calls right now. More come in as follow-ups go out"}>
      {next ? (
        <article className="space-y-3 rounded-xl border-2 border-ink bg-white p-4 shadow-sm">
          <div className="flex items-center justify-between gap-2"><p className="text-sm font-semibold text-cedar">{current ? "On this call" : "Call next"}</p><Badge r={next} /></div>
          <div><Link to={`/leads/${next.lead_id}`} className="inline-flex min-h-11 items-center break-words text-xl font-semibold text-ink underline decoration-gold/60 underline-offset-4">{next.name || "Customer"}</Link>
            <p className="text-sm text-muted-foreground">{pretty(next.phone)} · {next.why} {agoWords(next.touched_at, now)} ago</p></div>
          {next.note ? <p className="text-sm font-semibold text-rose-700">{next.note}</p> : null}
          <p className="border-l-4 border-gold pl-3 text-base font-medium text-ink">"{next.say}"</p>
          <LastMessage r={next} now={now} />
          {current ? (
            <div className="space-y-2">
              <div className="rounded-lg border border-gold/50 p-3 text-sm text-ink"><p className="font-semibold">They have a question? Say:</p><p>"{q.hand_off}"</p><p className="mt-2 font-semibold">Nobody free?</p><p>"{q.nobody_free}"</p></div>
              <div className="grid grid-cols-2 gap-2">
                {([["transferred", "I transferred them"], ["call_back", "They need a call back"]] as const).map(([k, w]) => (
                  <button key={k} type="button" disabled={!!busy || told === next.id + k} onClick={async () => { if (await onTell(next, k)) setTold(next.id + k); }}
                    className="min-h-11 rounded-lg border px-2 text-sm font-semibold disabled:opacity-60">{told === next.id + k ? "Saved" : w}</button>))}
              </div>
              <Button className="min-h-12 w-full text-base" disabled={!!busy} onClick={onNext}>Done, next customer</Button>
            </div>
          ) : <Button className="min-h-12 w-full text-base" disabled={!!busy || !q.open_now} onClick={() => onStart(next)}>{busy === next.id ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <Phone className="mr-1 h-4 w-4" />} Call in GoHighLevel</Button>}
        </article>
      ) : null}
      {review.length ? (
        <div className="space-y-3 rounded-xl border border-gold/60 bg-white p-4">
          <p className="text-base font-semibold text-ink">We couldn't tell how these ended</p>
          {review.map((r) => (
            <div key={r.id} className="space-y-1"><p className="text-sm font-semibold text-ink">{r.name}, {whenWords(r.called_at)}</p>
              <div className="grid grid-cols-3 gap-2">{[["answered", "Answered"], ["voicemail", "Voicemail"], ["no_answer", "No answer"]].map(([k, w]) => (
                <button key={k} type="button" disabled={!!busy} onClick={() => onSettle(r, k)} className="min-h-11 rounded-lg border text-sm font-semibold">{w}</button>))}</div></div>))}
        </div>
      ) : null}
      {rest.length ? (<>
        <ol className="divide-y divide-ink/10 rounded-xl border border-border bg-white px-4">{(short && !all ? rest.slice(0, SHORT_CARDS) : rest).map((r) => (
          <li key={r.id} className="py-2"><div className="flex items-center justify-between gap-2"><Link to={`/leads/${r.lead_id}`} className="inline-flex min-h-11 min-w-0 items-center break-words text-base font-semibold text-ink underline decoration-gold/60 underline-offset-4">{r.name || "Customer"}</Link><Badge r={r} /></div>
            <p className="text-sm text-muted-foreground">{r.claimed_by && r.claimed_by !== me ? `${r.claimed_by_name || "Somebody"} is on it` : `${r.why} ${agoWords(r.touched_at, now)} ago`}</p></li>))}</ol>
        {short && rest.length > SHORT_CARDS ? <Button variant="outline" className="min-h-11 w-full text-base" aria-expanded={all} onClick={() => setAll(!all)}>{all ? "Show less" : `Show ${rest.length - SHORT_CARDS} more`}</Button> : null}</>
      ) : null}
      {checking.length ? <Fold title={`Checking how these went (${checking.length})`}><ul className="text-sm text-muted-foreground">{checking.map((r) => <li key={r.id} className="py-1">{r.name}{r.called_at ? `, called ${whenWords(r.called_at)}` : ", waiting for the call to show up"}</li>)}</ul></Fold> : null}
      {q.held.length ? <Fold title={`Not right now (${q.held.length})`}><ul className="text-sm text-muted-foreground">{q.held.map((r) => <li key={r.id} className="py-1"><span className="font-semibold text-ink">{r.name}</span>: {r.note}</li>)}</ul></Fold> : null}
    </Column>
  );
}
