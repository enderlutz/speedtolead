// Sales board > Follow-up track (Alan, 2026-12-09): "1 through 27 at the top,
// and it shows which customers are in which follow-up", so a VA sees the calls
// she owes today. Follow-ups 5 to 12, where people usually close, are
// outlined in gold on the strip (no separate box for them: Alan, 2026-12-09). Only customers really enrolled in Sequence B are on it (Alan, same
// day); nobody is placed by the calendar. Reads
// GET /api/sales-board/followup-track; nothing here sends or changes anything.
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { AlertTriangle, BookOpen, CheckCircle2, ChevronDown, Hourglass, Image as ImageIcon, Loader2, Mail, MapPin, MessageSquare, Phone, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { getCurrentUser, salesApi, type FollowupGuide, type FollowupTrack, type FollowupTrackCard, type FollowupTrackColumn } from "@/lib/api";
import { cn, errMessage } from "@/lib/utils";

type Pick = number | "calls";
const KIND: Record<string, { label: string; icon: typeof Phone }> = {
  call_task: { label: "Phone call", icon: Phone },
  sms: { label: "Text", icon: MessageSquare },
  mms: { label: "Picture text", icon: ImageIcon },
  email: { label: "Email", icon: Mail },
};
/** "Day 4, whole day" -> "Day 4": the short day shown above each number. */
const dayOf = (day: string) => (day.match(/Day\s*\d+/i)?.[0] ?? day);
const money = (n: number) => `$${Math.round(n).toLocaleString()}`;
/** 5400 -> "1 h 30 min", 2520 -> "42 min". */
const span = (sec: number) => {
  const m = Math.ceil(sec / 60);
  if (m <= 1) return "under a minute";
  return m >= 60 ? `${Math.floor(m / 60)} h ${m % 60 ? `${m % 60} min` : ""}`.trim() : `${m} min`;
};
/** The timers on the timed call (#2) only run while we are open: seconds
 *  left now, counted down from what the server said when it built the page. */
type Clock = { now: number; builtAt: number; open: boolean };
const leftNow = (sec: number, c: Clock) => Math.max(0, sec - (c.open ? Math.max(0, (c.now - c.builtAt) / 1000) : 0));

export default function FollowUpTrack() {
  const [data, setData] = useState<FollowupTrack | null>(null);
  const [err, setErr] = useState("");
  const [pick, setPick] = useState<Pick | null>(null);

  const [loadedAt, setLoadedAt] = useState(() => Date.now());
  const load = useCallback(() => {
    salesApi.followupTrack().then((d) => { setData(d); setLoadedAt(Date.now()); setErr(""); }).catch((e) => setErr(errMessage(e, "Couldn't load the follow-up track")));
  }, []);
  useEffect(() => { load(); const t = setInterval(load, 120_000); return () => clearInterval(t); }, [load]);
  // Ticks the call timers between reloads.
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 15_000); return () => clearInterval(t); }, []);

  const callsToday = data ? data.calls_today.lilly + data.calls_today.alan : 0;
  const current: Pick = pick ?? "calls";

  const shown = useMemo(() => {
    if (!data) return [] as { col: FollowupTrackColumn; card: FollowupTrackCard }[];
    const all = data.columns.flatMap((col) => col.cards.map((card) => ({ col, card })));
    if (current === "calls") return all.filter((x) => x.card.call_today);
    return all.filter((x) => x.col.number === current);
  }, [data, current]);

  if (!data && !err) return <p className="text-sm text-muted-foreground"><Loader2 className="mr-1 inline h-4 w-4 animate-spin" />Loading the follow-up track…</p>;
  if (!data) {
    return (
      <div className="rounded-xl border border-dashed p-6 text-center text-[15px] text-muted-foreground">
        <p>{err}</p>
        <Button variant="outline" className="mt-3 min-h-11" onClick={load}><RefreshCw className="mr-1 h-4 w-4" /> Try again</Button>
      </div>
    );
  }

  const clock: Clock = { now, builtAt: loadedAt, open: !!data.open_now };
  const col = typeof current === "number" ? data.columns.find((c) => c.number === current) : undefined;
  const hidden = col ? col.count - col.cards.length : 0;
  const title = current === "calls" ? "Calls to make today"
    : col ? `Follow-up ${col.number}: ${col.purpose}` : "";

  return (
    <div className="space-y-4">
      {data.note ? (
        <p className="flex items-start gap-2 rounded-xl bg-amber-50 p-3 text-[14px] text-amber-950">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" /><span>{data.note}</span>
        </p>
      ) : null}

      {/* The list a VA works from. */}
      <button type="button" onClick={() => setPick("calls")}
        className={cn("flex min-h-16 w-full items-center gap-3 rounded-2xl border-2 bg-emerald-50 p-3 text-left text-emerald-950", current === "calls" ? "border-emerald-600" : "border-transparent")}>
        <span className="flex h-12 w-12 shrink-0 items-center justify-center rounded-full bg-emerald-600 text-white"><Phone className="h-6 w-6" /></span>
        <span className="min-w-0">
          <span className="block text-[18px] font-extrabold leading-tight">{callsToday} {callsToday === 1 ? "call" : "calls"} to make today</span>
          <span className="block text-[14px]">Lilly {data.calls_today.lilly} · Alan {data.calls_today.alan}</span>
        </span>
      </button>

      {/* 1 through 27 across the top. */}
      <div className="rounded-2xl border bg-card p-2">
        <p className="px-1 pb-2 text-[14px] text-muted-foreground">{data.total} {data.total === 1 ? "customer" : "customers"} enrolled in Sequence B. Tap a number to see who is on it and what happens on it.</p>
        <div className="flex gap-1.5 overflow-x-auto pb-1" role="tablist" aria-label="Follow-ups 1 to 27">
          {data.columns.map((c) => {
            const Icon = (KIND[c.kind] || KIND.sms).icon;
            const on = current === c.number;
            return (
              <button key={c.number} type="button" role="tab" aria-selected={on} onClick={() => setPick(c.number)}
                title={`${c.day} · ${c.purpose}`}
                className={cn("relative flex min-h-[100px] w-[62px] shrink-0 flex-col items-center justify-center gap-0.5 rounded-xl border-2 px-1 leading-tight",
                  on ? "border-ink bg-ink text-white dark:border-gold dark:bg-gold dark:text-ink"
                    : c.hot ? "border-amber-400 bg-amber-50 text-amber-950" : "border-transparent bg-muted/60")}>
                <span className={cn("whitespace-nowrap text-[12px] font-semibold", !on && "text-muted-foreground")}>{dayOf(c.day)}</span>
                <span className="text-[18px] font-extrabold tabular-nums">{c.number}</span>
                <Icon className={cn("h-4 w-4", c.kind === "call_task" && !on && "text-emerald-600")} />
                <span className="text-[14px] font-semibold tabular-nums">{c.count}</span>
                {c.calls_today > 0 ? (
                  <span className="absolute -right-1 -top-1 flex h-5 min-w-5 items-center justify-center rounded-full bg-emerald-600 px-1 text-[12px] font-bold text-white">{c.calls_today}</span>
                ) : null}
              </button>
            );
          })}
        </div>
        <p className="flex flex-wrap gap-x-4 gap-y-1 px-1 pt-2 text-[13px] text-muted-foreground">
          <span>Day = days after the estimate</span><span>Big number = the follow-up</span><span>Bottom number = customers on it</span>
          <span className="inline-flex items-center gap-1"><Phone className="h-3.5 w-3.5 text-emerald-600" />a call step</span>
          <span className="inline-flex items-center gap-1"><span className="h-3 w-3 rounded border-2 border-amber-400 bg-amber-50" />{data.hot.from} to {data.hot.to}, where people close</span>
        </p>
      </div>

      {/* Who is on the picked one. */}
      <div>
        <p className="text-[17px] font-extrabold leading-snug">{title}</p>
        {col ? (
          <p className="text-[14px] text-muted-foreground">
            {col.day} · {(KIND[col.kind] || KIND.sms).label}{col.who ? ` by ${col.who}` : ""} · {col.count} {col.count === 1 ? "customer" : "customers"}
          </p>
        ) : null}
        {col?.guide ? <GuidePanel key={col.number} guide={col.guide} /> : null}
        {current === "calls" ? (
          <p className="mt-1 text-[14px] text-muted-foreground">Tap a follow-up number above to see exactly what happens on it (1 to 12).</p>
        ) : null}
        {!shown.length ? (
          <p className="mt-2 rounded-xl border border-dashed p-6 text-center text-[15px] text-muted-foreground">
            {current === "calls" ? "No follow-up calls fall on today." : "Nobody is on this one right now."}
          </p>
        ) : (
          <div className="mt-2 grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
            {shown.map(({ col: c, card }) => <TrackCard key={card.id} col={c} card={card} showStep={typeof current !== "number"} clock={clock} />)}
          </div>
        )}
        {hidden > 0 ? <p className="p-2 text-center text-sm text-muted-foreground">+{hidden} more not shown (newest estimates first)</p> : null}
      </div>
    </div>
  );
}

// What happens on the picked follow-up, for the VAs (Alan 2026-12-10): the
// plain steps and the exact words, straight from Sequence B. Open when a
// number is picked; one tap folds it away to see the customers.
function GuidePanel({ guide }: { guide: FollowupGuide }) {
  const [open, setOpen] = useState(true);
  return (
    <div className="mt-2 rounded-xl border border-border bg-muted/30">
      <button type="button" aria-expanded={open} onClick={() => setOpen((v) => !v)}
        className="flex min-h-11 w-full items-center justify-between gap-2 px-3 py-2 text-left">
        <span className="flex min-w-0 items-center gap-2 text-[15px] font-semibold">
          <BookOpen className="h-4 w-4 shrink-0" />What happens on this follow-up
        </span>
        <ChevronDown className={cn("h-5 w-5 shrink-0 transition-transform", open && "rotate-180")} />
      </button>
      {open ? (
        <div className="space-y-3 border-t border-border px-3 pb-3 pt-2">
          <p className="text-[15px] font-semibold">{guide.what}</p>
          <ul className="list-disc space-y-1 pl-5 text-[15px]">
            {guide.how.map((h, i) => <li key={i}>{h}</li>)}
          </ul>
          {guide.messages.map((m, i) => (
            <div key={i} className="rounded-lg border border-border bg-card p-3">
              <p className="text-[14px] font-bold">{m.kind}{m.label && m.label !== m.kind ? ` · ${m.label}` : ""}</p>
              <p className="mt-1 whitespace-pre-line text-[15px] leading-relaxed">{m.text}</p>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}

function TrackCard({ col, card: l, showStep, clock }: { col: FollowupTrackColumn; card: FollowupTrackCard; showStep: boolean; clock: Clock }) {
  const admin = getCurrentUser()?.role === "admin";
  const left = leftNow(l.open_seconds_left ?? 0, clock);
  const chip = "inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-[13px] font-bold";
  return (
    <Link to={`/leads/${l.id}`} className="block min-h-11 rounded-xl border bg-card p-3 transition hover:border-gold hover:shadow-sm">
      <div className="flex items-start justify-between gap-2">
        <span className="min-w-0 truncate text-[16px] font-bold">{l.name || "Customer"}</span>
        {admin && l.signature_value > 0 ? <span className="shrink-0 text-[15px] font-bold tabular-nums">{money(l.signature_value)}</span> : null}
      </div>
      {l.address ? <p className="flex items-center gap-1 truncate text-[14px] text-muted-foreground"><MapPin className="h-3.5 w-3.5 shrink-0" />{l.address}</p> : null}
      <p className="text-[14px] text-muted-foreground">
        {showStep ? `Follow-up ${col.number} · ` : ""}Day {l.day} since the estimate
      </p>
      <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
        {l.call_state === "text_only" ? (
          // The customer said not to call: no call task, only the text.
          <span className={cn(chip, "bg-sky-100 text-sky-900")}><MessageSquare className="h-4 w-4" />Text only · customer asked for no call · text goes {l.call_opens_label}</span>
        ) : l.call_state === "waiting" ? (
          // The hour after the estimate: nobody calls yet.
          <span className={cn(chip, "bg-slate-200 text-slate-900")}>
            <Hourglass className="h-4 w-4" />
            {clock.open && left > 0 ? `Waiting on call · opens in ${span(left)}` : `Waiting on call · opens ${l.call_opens_label}`}
          </span>
        ) : l.call_state === "open" && left > 0 ? (
          // The 2 hours to call or leave a voicemail before the backup text.
          <span className={cn(chip, left <= 30 * 60 ? "bg-red-600 text-white" : "bg-emerald-600 text-white")}>
            <Phone className="h-4 w-4" />
            {clock.open ? `Call now · ${span(left)} left before the text sends` : `Call when we open · ${span(left)} left, text sends ${l.text_at_label}`}
          </span>
        ) : l.call_state === "open" || l.call_state === "text_due" ? (
          <span className={cn(chip, "bg-amber-100 text-amber-900")}><Phone className="h-4 w-4" />Time is up, no call made · the backup text goes instead</span>
        ) : l.called ? (
          <span className="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2.5 py-1 text-[13px] font-bold text-emerald-900"><CheckCircle2 className="h-4 w-4" />Called</span>
        ) : l.call_today ? (
          <span className="inline-flex items-center gap-1 rounded-full bg-emerald-600 px-2.5 py-1 text-[13px] font-bold text-white"><Phone className="h-4 w-4" />{col.who} calls today</span>
        ) : l.call_overdue ? (
          <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2.5 py-1 text-[13px] font-bold text-amber-900"><Phone className="h-4 w-4" />Call not made yet</span>
        ) : null}
        {l.next ? <span className="text-[13px] text-muted-foreground">Next: #{l.next} on {l.next_due}</span> : null}
      </div>
    </Link>
  );
}
