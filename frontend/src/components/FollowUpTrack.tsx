// Sales board > Follow-up track (Alan, 2026-12-09): "1 through 27 at the top,
// and it shows which customers are in which follow-up", so a VA sees the calls
// she owes today. Follow-ups 5 to 12, where people usually close, are
// outlined in gold on the strip (no separate box for them: Alan, 2026-12-09). Only customers really enrolled in Sequence B are on it (Alan, same
// day); nobody is placed by the calendar. Reads
// GET /api/sales-board/followup-track; nothing here sends or changes anything.
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { AlertTriangle, BookOpen, CheckCircle2, ChevronDown, Clock, ExternalLink, Hourglass, Image as ImageIcon, ImageOff, ListChecks, Loader2, Mail, MapPin, MessageSquare, Phone, PlayCircle, Quote, RefreshCw, UserRound, Users, Voicemail, Zap } from "lucide-react";
import { Button } from "@/components/ui/button";
import { getCurrentUser, salesApi, type BlueprintMedia, type FollowupGuide, type FollowupTrack, type FollowupTrackCard, type FollowupTrackColumn, type FollowupTrackPreview } from "@/lib/api";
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
/** 200000 -> "2 d 7 h", 5400 -> "1 h 30 min": how long until a follow-up goes. */
const until = (sec: number) => {
  const h = Math.floor(sec / 3600);
  if (h >= 24) return `${Math.floor(h / 24)} d${h % 24 ? ` ${h % 24} h` : ""}`;
  return span(sec);
};
/** The timers on the timed call (#2) only run while we are open: seconds
 *  left now, counted down from what the server said when it built the page. */
type Clock = { now: number; builtAt: number; open: boolean };
const leftNow = (sec: number, c: Clock) => Math.max(0, sec - (c.open ? Math.max(0, (c.now - c.builtAt) / 1000) : 0));

// The last track we loaded (Alan, 2026-12-13: "loading kind of slow"): opening
// the tab again shows it at once while a fresh copy loads behind it.
let lastTrack: { data: FollowupTrack; at: number } | null = null;

export default function FollowUpTrack({ callsAbove = false }: { callsAbove?: boolean }) {
  const [data, setData] = useState<FollowupTrack | null>(() => lastTrack?.data ?? null);
  const [err, setErr] = useState("");
  const [pick, setPick] = useState<Pick | null>(null);

  const [loadedAt, setLoadedAt] = useState(() => lastTrack?.at ?? Date.now());
  const load = useCallback(() => {
    salesApi.followupTrack().then((d) => { const at = Date.now(); lastTrack = { data: d, at }; setData(d); setLoadedAt(at); setErr(""); }).catch((e) => setErr(errMessage(e, "Couldn't load the follow-up track")));
  }, []);
  useEffect(() => { load(); const t = setInterval(load, 120_000); return () => clearInterval(t); }, [load]);
  // Ticks the call timers between reloads.
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 5_000); return () => clearInterval(t); }, []);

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
        <p className="flex items-start gap-2 rounded-xl bg-amber-50 p-3 text-[14px] text-amber-950 dark:bg-amber-950/40 dark:text-amber-100">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" /><span>{data.note}</span>
        </p>
      ) : null}

      {/* The list a VA works from. */}
      <button type="button" onClick={() => setPick("calls")}
        className={cn("flex min-h-16 w-full items-center gap-3 rounded-2xl border-2 bg-emerald-50 p-3 text-left text-emerald-950 dark:bg-emerald-950/40 dark:text-emerald-50", current === "calls" ? "border-emerald-600 dark:border-emerald-500" : "border-transparent")}>
        <span className="flex h-12 w-12 shrink-0 items-center justify-center rounded-full bg-emerald-600 text-white"><Phone className="h-6 w-6" /></span>
        <span className="min-w-0">
          <span className="block text-[18px] font-extrabold leading-tight">{callsToday} {callsToday === 1 ? "call" : "calls"} to make today</span>
          <span className="block text-[14px]">{callsAbove ? "They are in Specialist call-backs above when it is time to call" : `Lilly ${data.calls_today.lilly} · Alan ${data.calls_today.alan}`}</span>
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
                title={`${c.day} · ${c.purpose}${c.call_purpose ? ` · Call: ${c.call_purpose}` : ""}`}
                className={cn("relative flex min-h-[100px] w-[62px] shrink-0 flex-col items-center justify-center gap-0.5 rounded-xl border-2 px-1 leading-tight",
                  on ? "border-ink bg-ink text-white dark:border-gold dark:bg-gold dark:text-ink"
                    : c.hot ? "border-amber-400 bg-amber-50 text-amber-950 dark:border-amber-500/70 dark:bg-amber-950/40 dark:text-amber-100" : "border-transparent bg-muted/60")}>
                <span className={cn("whitespace-nowrap text-[12px] font-semibold", !on && "text-muted-foreground")}>{dayOf(c.day)}</span>
                <span className="text-[18px] font-extrabold tabular-nums">{c.number}</span>
                {/* A text or email that also gets a call (Alan 2026-12-28): both icons. */}
                <span className="flex items-center gap-0.5">
                  <Icon className={cn("h-4 w-4", c.kind === "call_task" && !on && "text-emerald-600")} />
                  {c.call_too ? <><span className="text-[11px] font-bold">+</span><Phone className={cn("h-4 w-4", !on && "text-emerald-600")} aria-label="and a call" /></> : null}
                </span>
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
          <span className="inline-flex items-center gap-1"><MessageSquare className="h-3.5 w-3.5" />+<Phone className="h-3.5 w-3.5 text-emerald-600" />a text or email and a call</span>
          <span className="inline-flex items-center gap-1"><span className="h-3 w-3 rounded border-2 border-amber-400 bg-amber-50 dark:border-amber-500/70 dark:bg-amber-950/40" />{data.hot.from} to {data.hot.to}, where people close</span>
        </p>
      </div>

      {/* The picked one: its guide, then who is on it. */}
      <div>
        <p className="text-[20px] font-extrabold leading-snug">{title}</p>
        {col && !col.guide ? (
          <p className="text-[14px] text-muted-foreground">
            {col.day} · {(KIND[col.kind] || KIND.sms).label}{col.call_too ? " + a call" : ""}{col.who ? ` by ${col.who}` : ""}
          </p>
        ) : null}
        {col?.call_purpose ? (
          <p className="mt-2 flex items-start gap-2 rounded-xl bg-emerald-50 px-3 py-2.5 text-[15px] text-emerald-950 dark:bg-emerald-950/40 dark:text-emerald-50">
            <Phone className="mt-0.5 h-5 w-5 shrink-0 text-emerald-600 dark:text-emerald-400" />
            <span><span className="font-bold">{col.call_too ? `Call too, after the ${(KIND[col.kind] || KIND.sms).label.toLowerCase()} goes: ` : "Call: "}</span>{col.call_purpose}</span>
          </p>
        ) : null}
        {col?.guide ? <GuidePanel key={col.number} col={col} guide={col.guide} /> : null}
        {current === "calls" ? (
          <p className="mt-1 text-[14px] text-muted-foreground">Tap a follow-up number above to see exactly what happens on it (1 to 12).</p>
        ) : null}
        {col ? (
          <p className="mt-5 flex items-center gap-2 text-[16px] font-bold">
            <Users className="h-5 w-5 text-muted-foreground" />
            {col.count} {col.count === 1 ? "customer" : "customers"} on follow-up {col.number} right now
          </p>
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
// plain steps and the exact words, straight from Sequence B. Starts closed
// (Alan 12-10: closed every time a day is tapped); one tap opens it. Alan, same
// day: "visually easy and understandable, pretty on light and dark mode",
// so it reads as a card: when / how / who tiles, numbered steps, then one
// coloured card per wording, grouped by which customer it is for.
const WORDS: Record<string, { title: string; tag: string; icon: typeof Phone; chip: string; edge: string; tint: string }> = {
  call_script: { title: "Say this on the call", tag: "You say it. Read it like you would talk.", icon: Phone,
    chip: "bg-emerald-600", edge: "border-l-emerald-600", tint: "text-emerald-800 dark:text-emerald-300" },
  voicemail: { title: "Voicemail", tag: "No answer? Leave this.", icon: Voicemail,
    chip: "bg-violet-600", edge: "border-l-violet-600", tint: "text-violet-800 dark:text-violet-300" },
  backup_sms: { title: "Backup text", tag: "Sends by itself when nobody called in time.", icon: MessageSquare,
    chip: "bg-sky-600", edge: "border-l-sky-600", tint: "text-sky-800 dark:text-sky-300" },
  sms: { title: "Text", tag: "Sent automatically. Nothing to do.", icon: MessageSquare,
    chip: "bg-sky-600", edge: "border-l-sky-600", tint: "text-sky-800 dark:text-sky-300" },
  mms: { title: "Picture text", tag: "Sent automatically, with the picture.", icon: ImageIcon,
    chip: "bg-amber-600", edge: "border-l-amber-600", tint: "text-amber-800 dark:text-amber-300" },
  email: { title: "Email", tag: "Sent automatically, from Alan.", icon: Mail,
    chip: "bg-bronze", edge: "border-l-bronze", tint: "text-bronze dark:text-gold" },
};
const WORDS_DEFAULT = WORDS.sms;

function GuidePanel({ col, guide }: { col: FollowupTrackColumn; guide: FollowupGuide }) {
  const [open, setOpen] = useState(false);
  const kind = KIND[col.kind] || KIND.sms;
  const KindIcon = kind.icon;
  // Group the wordings by the case they are for, in the order they came.
  const groups = useMemo(() => {
    const out: { case: string; msgs: FollowupGuide["messages"] }[] = [];
    for (const m of guide.messages) {
      const g = out.find((x) => x.case === m.case);
      if (g) g.msgs.push(m); else out.push({ case: m.case, msgs: [m] });
    }
    return out;
  }, [guide]);
  const tile = "flex min-w-0 items-center gap-2.5 rounded-xl bg-muted/70 px-3 py-2.5 dark:bg-white/5";
  const tileIcon = "flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-card text-bronze shadow-sm dark:bg-white/10 dark:text-gold";
  const label = "block text-[12px] font-bold uppercase tracking-wide text-muted-foreground";
  const h4 = "mb-2 flex items-center gap-2 text-[13px] font-bold uppercase tracking-wide text-muted-foreground";

  return (
    <div className="mt-3 overflow-hidden rounded-2xl border border-gold/50 bg-card shadow-sm dark:border-gold/30">
      <button type="button" aria-expanded={open} onClick={() => setOpen((v) => !v)}
        className="flex min-h-14 w-full items-center gap-3 bg-gradient-to-r from-gold/25 to-bronze/5 px-4 py-3 text-left dark:from-gold/20 dark:to-transparent">
        <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br from-gold-light to-bronze text-white shadow-sm shadow-black/10">
          <BookOpen className="h-5 w-5" />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block text-[12px] font-bold uppercase tracking-wide text-bronze dark:text-gold">Follow-up {col.number} · what happens</span>
          <span className="block text-[17px] font-bold leading-snug">{guide.what}</span>
        </span>
        <ChevronDown className={cn("h-6 w-6 shrink-0 text-muted-foreground transition-transform", open && "rotate-180")} />
      </button>

      {open ? (
        <div className="space-y-5 px-4 pb-5 pt-4">
          {/* At a glance. */}
          <div className="grid gap-2 sm:grid-cols-3">
            <div className={tile}>
              <span className={tileIcon}><Clock className="h-5 w-5" /></span>
              <span className="min-w-0"><span className={label}>When</span><span className="block text-[15px] font-bold leading-tight">{guide.when || col.day}</span></span>
            </div>
            <div className={tile}>
              <span className={tileIcon}><KindIcon className="h-5 w-5" /></span>
              <span className="min-w-0"><span className={label}>How</span><span className="block text-[15px] font-bold leading-tight">{kind.label}{col.call_too ? " + a call" : ""}</span></span>
            </div>
            <div className={tile}>
              <span className={tileIcon}>{col.who ? <UserRound className="h-5 w-5" /> : <Zap className="h-5 w-5" />}</span>
              <span className="min-w-0">
                <span className={label}>Who</span>
                <span className="block text-[15px] font-bold leading-tight">{col.who ? `${col.who} makes the call` : col.call_too ? `The ${kind.label.toLowerCase()} goes by itself · then we call` : "Automatic · nothing to do"}</span>
              </span>
            </div>
          </div>

          {/* The steps, numbered. */}
          <section>
            <h4 className={h4}><ListChecks className="h-4 w-4" />How it works</h4>
            <ol className="space-y-2">
              {guide.how.map((h, i) => (
                <li key={i} className="flex items-start gap-3">
                  <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-ink text-[14px] font-bold text-white dark:bg-gold dark:text-ink">{i + 1}</span>
                  <span className="pt-0.5 text-[15px] leading-relaxed">{h}</span>
                </li>
              ))}
            </ol>
          </section>

          {/* The exact words, one card each, grouped by case. */}
          <section>
            <h4 className={h4}><Quote className="h-4 w-4" />The exact words</h4>
            <div className="space-y-4">
              {groups.map((g, gi) => (
                <div key={gi} className="space-y-2">
                  {g.case ? (
                    <p className="flex items-center gap-2 text-[15px] font-bold">
                      <span className="rounded-full bg-ink px-2.5 py-0.5 text-[12px] font-bold uppercase tracking-wide text-white dark:bg-gold dark:text-ink">
                        {groups.length > 1 ? `Case ${gi + 1} of ${groups.length}` : "When"}
                      </span>
                      {g.case}
                    </p>
                  ) : null}
                  <div className={cn("grid gap-2", g.msgs.length > 1 && "lg:grid-cols-2", g.msgs.length > 2 && "xl:grid-cols-3")}>
                    {g.msgs.map((m, i) => {
                      const w = WORDS[m.channel] || WORDS_DEFAULT;
                      const Icon = w.icon;
                      return (
                        <div key={i} className={cn("flex flex-col rounded-xl border border-border border-l-4 bg-card p-3 shadow-sm dark:bg-white/[0.03]", w.edge)}>
                          <div className="flex items-center gap-2.5">
                            <span className={cn("flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-white", w.chip)}><Icon className="h-4 w-4" /></span>
                            <span className="min-w-0">
                              <span className={cn("block text-[15px] font-bold leading-tight", w.tint)}>{w.title}</span>
                              <span className="block text-[13px] leading-tight text-muted-foreground">{w.tag}</span>
                            </span>
                          </div>
                          {m.subject ? <p className="mt-2 text-[14px] text-muted-foreground">Subject: <span className="font-semibold text-foreground">{m.subject}</span></p> : null}
                          <p className="mt-2 whitespace-pre-line rounded-lg bg-muted/60 p-3 text-[15px] leading-relaxed dark:bg-white/5">{m.text}</p>
                          {m.media?.length ? (
                            <div className="mt-2 space-y-2">
                              {m.media.map((x, j) => <GuideMedia key={j} m={x} />)}
                            </div>
                          ) : null}
                        </div>
                      );
                    })}
                  </div>
                </div>
              ))}
            </div>
          </section>
        </div>
      ) : null}
    </div>
  );
}

// The real thing the customer gets with the words (Alan 2026-12-10: "make
// sure the video and the picture actually shows, so the VA can see what goes
// out"): the picture at phone size, the video with its play button, the
// article as a link card with its address.
function GuideMedia({ m }: { m: BlueprintMedia }) {
  const cap = "flex items-center gap-1.5 text-[13px] font-semibold text-muted-foreground";
  if (m.type === "image") {
    return (
      <figure>
        <img src={m.url} alt={m.label || ""} loading="lazy" className="max-h-72 w-auto max-w-full rounded-lg object-contain ring-1 ring-black/10 dark:ring-white/15" />
        <figcaption className={cn(cap, "mt-1")}><ImageIcon className="h-4 w-4 shrink-0" />This picture goes with it{m.label ? `: ${m.label}` : ""}</figcaption>
      </figure>
    );
  }
  if (m.type === "video") {
    return (
      <figure>
        <div className="max-w-md overflow-hidden rounded-lg bg-black ring-1 ring-black/10 dark:ring-white/15">
          <video controls playsInline preload="none" poster={m.poster} className="mx-auto max-h-80 w-full">
            <source src={m.url} type="video/mp4" />
          </video>
        </div>
        <figcaption className={cn(cap, "mt-1")}><PlayCircle className="h-4 w-4 shrink-0" />This is the video they get{m.page ? ` (the link opens ${m.page})` : ""}. Press play to watch it.</figcaption>
      </figure>
    );
  }
  if (m.type === "link") {
    return (
      <a href={m.url} target="_blank" rel="noreferrer"
        className="flex min-h-11 items-start gap-2.5 rounded-lg border border-border bg-muted/40 p-3 hover:border-gold dark:bg-white/5">
        <ExternalLink className="mt-0.5 h-4 w-4 shrink-0 text-bronze dark:text-gold" />
        <span className="min-w-0">
          <span className="block text-[12px] font-bold uppercase tracking-wide text-muted-foreground">The link they get{m.source ? ` · ${m.source}` : ""}</span>
          <span className="block text-[15px] font-bold">{m.label}</span>
          <span className="block break-all text-[13px] text-muted-foreground underline">{m.url}</span>
        </span>
      </a>
    );
  }
  return (
    <p className="flex items-start gap-2 rounded-lg border-2 border-dashed border-amber-300 bg-amber-50/60 p-3 text-[14px] text-amber-950 dark:border-amber-500/60 dark:bg-amber-950/30 dark:text-amber-100">
      <ImageOff className="mt-0.5 h-4 w-4 shrink-0" /><span><span className="font-bold">No picture yet.</span> {m.note}</span>
    </p>
  );
}

function TrackCard({ col, card: l, showStep, clock }: { col: FollowupTrackColumn; card: FollowupTrackCard; showStep: boolean; clock: Clock }) {
  const admin = getCurrentUser()?.role === "admin";
  const left = leftNow(l.open_seconds_left ?? 0, clock);
  const chip = "inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-[13px] font-bold";
  return (
    <div className="rounded-xl border bg-card transition hover:border-gold hover:shadow-sm">
    <Link to={`/leads/${l.id}`} className="block min-h-11 p-3">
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
          <span className={cn(chip, "bg-sky-100 text-sky-900 dark:bg-sky-900/50 dark:text-sky-100")}><MessageSquare className="h-4 w-4" />Text only · customer asked for no call · text goes {l.call_opens_label}</span>
        ) : l.call_state === "waiting" ? (
          // The hour after the estimate: nobody calls yet.
          <span className={cn(chip, "bg-slate-200 text-slate-900 dark:bg-slate-700 dark:text-slate-100")}>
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
          <span className={cn(chip, "bg-amber-100 text-amber-900 dark:bg-amber-900/50 dark:text-amber-100")}><Phone className="h-4 w-4" />Time is up, no call made · the backup text goes instead</span>
        ) : l.called ? (
          <span className="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2.5 py-1 text-[13px] font-bold text-emerald-900 dark:bg-emerald-900/50 dark:text-emerald-100"><CheckCircle2 className="h-4 w-4" />Called</span>
        ) : l.call_today ? (
          <span className="inline-flex items-center gap-1 rounded-full bg-emerald-600 px-2.5 py-1 text-[13px] font-bold text-white"><Phone className="h-4 w-4" />{col.who} calls today</span>
        ) : l.call_overdue ? (
          <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2.5 py-1 text-[13px] font-bold text-amber-900 dark:bg-amber-900/50 dark:text-amber-100"><Phone className="h-4 w-4" />Call not made yet</span>
        ) : l.due_at ? (
          // Alan 2026-12-13: they sit on the follow-up that's coming, with a countdown to it.
          (() => {
            const secs = (Date.parse(l.due_at) - clock.now) / 1000;
            return secs > 0 ? (
              <span className={cn(chip, "bg-slate-900 text-white dark:bg-white dark:text-slate-900")}>
                <Hourglass className="h-4 w-4" />Follow-up {col.number} in {until(secs)}{l.due_label ? ` · ${l.due_label}` : ""}
              </span>
            ) : (
              <span className={cn(chip, "bg-emerald-600 text-white")}><Zap className="h-4 w-4" />Follow-up {col.number} going out now</span>
            );
          })()
        ) : null}
        {l.next ? <span className="text-[13px] text-muted-foreground">Next: #{l.next} on {l.next_due}</span> : null}
      </div>
    </Link>
    {col.number === 3 ? <TextPreview leadId={l.id} n={col.number} /> : null}
    </div>
  );
}

// Alan, 2026-12-13: "under each customer ... something really small where you
// can click on it and it shows the text message they'll be getting, with the
// photo." Loads only when opened; reads only.
function TextPreview({ leadId, n }: { leadId: string; n: number }) {
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<FollowupTrackPreview | null>(null);
  const [err, setErr] = useState("");
  const toggle = () => {
    const next = !open;
    setOpen(next);
    if (next && !data) {
      setErr("");
      salesApi.followupTrackPreview(leadId, n).then(setData).catch((e) => setErr(errMessage(e, "Could not build their text")));
    }
  };
  return (
    <div className="border-t px-3 pb-2">
      <button type="button" onClick={toggle} className="flex min-h-11 w-full items-center gap-1.5 text-[13px] font-semibold text-muted-foreground hover:text-foreground">
        <MessageSquare className="h-4 w-4" />See their text
        <ChevronDown className={cn("ml-auto h-4 w-4 transition", open && "rotate-180")} />
      </button>
      {open ? (
        err ? <p className="pb-1 text-[13px] text-red-700 dark:text-red-300">{err}</p>
        : !data ? <p className="flex items-center gap-1.5 pb-1 text-[13px] text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" />Building their text…</p>
        : data.messages.length === 0 ? <p className="pb-1 text-[13px] text-muted-foreground">No text on this follow-up.</p>
        : (
          <div className="space-y-2 pb-1">
            {data.messages.map((m, i) => (
              <div key={i} className="space-y-1.5">
                {m.photos[0] ? <img src={m.photos[0]} alt="The finished fence photo they get" loading="lazy" className="max-h-40 w-auto max-w-full rounded-lg object-contain ring-1 ring-black/10 dark:ring-white/15" /> : null}
                <p className="whitespace-pre-wrap rounded-2xl rounded-bl-sm bg-muted px-3 py-2 text-[14px] leading-snug dark:bg-white/10">{m.text}</p>
                {m.blocked ? <p className="flex items-center gap-1 text-[13px] font-semibold text-amber-800 dark:text-amber-200"><AlertTriangle className="h-4 w-4" />Won't send as it stands: {m.blocked}</p> : null}
              </div>
            ))}
            <p className="text-[12px] text-muted-foreground">As it would go out now. A newer finished job can change the photo before it sends.</p>
          </div>
        )
      ) : null}
    </div>
  );
}
