// My follow-ups (sales sprint 2026-12-01, audit §6.4–6.5): the follow-up
// specialist's queue (Gioconda "Lily"), and any closer's own tasks. One card
// at a time in due order: who, where, tap to call, which step of which
// sequence, the script for it and the last thing that happened. Tap an
// outcome and the next card slides in. A compact list is one tap away.
// Reads GET /api/sales-tasks/mine; outcomes go to POST /api/sales-tasks/{id}/outcome.
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import {
  CalendarClock, Check, ChevronRight, Flame, Layers, List, Loader2, MapPin, MessageSquare, Phone, PhoneOff, RefreshCw, Square, Undo2,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Panel } from "@/components/Panel";
import { ACCENT } from "@/lib/accents";
import { ReadyToClosePicker } from "@/components/ReadyToClose";
import { isNotLive, READY_TO_CLOSE_REASONS, salesApi, type ReadyToCloseReason, type SalesActionRow, type SalesTask, type SalesTaskOutcome } from "@/lib/api";
import { cn, errMessage } from "@/lib/utils";

const TZ = "America/Chicago";

const KIND_LABEL: Record<string, string> = {
  new_lead: "New lead",
  closer_handback: "Ready to close",
  promised_callback: "Promised call-back",
  agreed_reconnect: "Agreed reconnect",
  estimate_correction: "Estimate correction",
  followup_touch: "Follow-up",
  manual: "Reminder",
};

/** "Estimate follow-up · step 5 · day 3" */
function stepLine(t: SalesTask): string {
  const seq = t.sequence_name
    || (t.family === "A" ? "Info follow-up" : t.family === "B" ? "Estimate follow-up" : KIND_LABEL[t.kind] || "Follow-up");
  const parts = [seq];
  if (t.step_index != null) parts.push(`step ${t.step_index + 1}`);
  if (t.day_offset != null) parts.push(`day ${Math.round(t.day_offset)}`);
  return parts.join(" · ");
}

function dueText(t: SalesTask): string {
  if (!t.due_at) return "Any time";
  const d = new Date(t.due_at);
  if (Number.isNaN(d.getTime())) return t.due_at;
  const today = new Date().toLocaleDateString("en-CA", { timeZone: TZ });
  const day = d.toLocaleDateString("en-CA", { timeZone: TZ });
  const time = t.all_day ? "" : d.toLocaleTimeString([], { timeZone: TZ, hour: "numeric", minute: "2-digit" });
  if (day === today) return time ? `Today ${time}` : "Today";
  const label = d.toLocaleDateString([], { timeZone: TZ, weekday: "short", month: "short", day: "numeric" });
  return time ? `${label} ${time}` : label;
}

function prettyPhone(p: string): string {
  const d = p.replace(/\D/g, "");
  const ten = d.length === 11 && d.startsWith("1") ? d.slice(1) : d;
  return ten.length === 10 ? `(${ten.slice(0, 3)}) ${ten.slice(3, 6)}-${ten.slice(6)}` : p;
}

/** 9 AM Houston on the picked day, as an ISO string with Houston's offset. */
function houstonMorning(ymd: string): string {
  const probe = new Date(`${ymd}T12:00:00Z`);
  const off = new Intl.DateTimeFormat("en-US", { timeZone: TZ, timeZoneName: "shortOffset" })
    .formatToParts(probe).find((p) => p.type === "timeZoneName")?.value || "GMT-6";
  const m = off.match(/GMT([+-])(\d{1,2})(?::(\d{2}))?/);
  const sign = m?.[1] ?? "-", hh = (m?.[2] ?? "6").padStart(2, "0"), mm = m?.[3] ?? "00";
  return `${ymd}T09:00:00${sign}${hh}:${mm}`;
}

type Load = "loading" | "not_live" | "error" | "ok";

export default function FollowUpQueue() {
  const [state, setState] = useState<Load>("loading");
  const [tasks, setTasks] = useState<SalesTask[]>([]);
  const [overdue, setOverdue] = useState(0);
  const [view, setView] = useState<"card" | "list">(() => {
    try { return sessionStorage.getItem("fuq:view") === "list" ? "list" : "card"; } catch { return "card"; }
  });
  const [currentId, setCurrentId] = useState<string>("");
  const [done, setDone] = useState(0);

  useEffect(() => { try { sessionStorage.setItem("fuq:view", view); } catch { /* private mode */ } }, [view]);

  const load = useCallback((quiet = false) => {
    salesApi.myTasks()
      .then((r) => { setTasks(r.tasks); setOverdue(r.overdue); setState("ok"); })
      .catch((e) => {
        setState(isNotLive(e) ? "not_live" : "error");
        if (!isNotLive(e) && !quiet) toast.error(errMessage(e, "Couldn't load your follow-ups"));
      });
  }, []);
  useEffect(() => {
    load(true);
    const t = setInterval(() => load(true), 60_000);
    return () => clearInterval(t);
  }, [load]);

  const current = useMemo(() => tasks.find((t) => t.id === currentId) || tasks[0] || null, [tasks, currentId]);
  const position = current ? tasks.indexOf(current) + 1 : 0;

  /** Drop a finished task and slide to the one after it. */
  const finish = (id: string) => {
    setTasks((list) => {
      const i = list.findIndex((t) => t.id === id);
      const next = list.filter((t) => t.id !== id);
      setCurrentId(next[Math.min(Math.max(i, 0), next.length - 1)]?.id || "");
      return next;
    });
    setOverdue((n) => Math.max(0, n - (tasks.find((t) => t.id === id)?.overdue ? 1 : 0)));
    setDone((n) => n + 1);
  };

  return (
    <div className="mx-auto max-w-3xl space-y-4 p-4 sm:p-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-2xl font-semibold"><Layers className="h-5 w-5 text-primary" /> My follow-ups</h1>
          <p className="text-sm text-muted-foreground">Today's touches, oldest first. Call, pick what happened, next one comes up.</p>
        </div>
        <Button variant="ghost" className="min-h-11" onClick={() => { setState("loading"); load(); }} aria-label="Refresh"><RefreshCw className="h-4 w-4" /></Button>
      </div>

      {state === "ok" ? (
        <div className="grid grid-cols-3 gap-2 text-center">
          <Stat label="Overdue" value={overdue} tone={overdue ? "bad" : "ok"} />
          <Stat label="To do" value={tasks.length} />
          <Stat label="Done now" value={done} tone={done ? "good" : undefined} />
        </div>
      ) : null}

      {state === "ok" && tasks.length ? (
        <div className="grid grid-cols-2 gap-1 rounded-lg bg-muted/60 p-1" role="tablist" aria-label="View">
          {([["card", "One at a time", Square], ["list", "List", List]] as const).map(([k, label, Icon]) => (
            <button key={k} type="button" role="tab" aria-selected={view === k} onClick={() => setView(k)}
              className={cn("flex min-h-11 items-center justify-center gap-1.5 rounded-md text-sm font-bold",
                view === k ? "bg-ink text-white shadow-sm dark:bg-gold dark:text-ink" : "text-muted-foreground")}>
              <Icon className="h-4 w-4" /> {label}
            </button>
          ))}
        </div>
      ) : null}

      {state === "loading" ? <p className="text-sm text-muted-foreground"><Loader2 className="mr-1 inline h-4 w-4 animate-spin" />Loading your follow-ups…</p> : null}
      {state === "not_live" ? (
        <p className="rounded-xl border border-dashed p-6 text-center text-[15px] text-muted-foreground">My follow-ups isn't live yet. It turns on when the follow-up tasks reach the server.</p>
      ) : null}
      {state === "error" ? (
        <p className="rounded-xl border border-dashed p-6 text-center text-[15px] text-muted-foreground">Couldn't load the queue. Tap refresh to try again.</p>
      ) : null}
      {state === "ok" && !tasks.length ? (
        <p className="rounded-xl border border-dashed p-6 text-center text-[15px] text-muted-foreground">Nothing due. Every follow-up is done. 🎉</p>
      ) : null}

      <DoNow />

      {state === "ok" && current && view === "card" ? (
        <TaskCard key={current.id} task={current} position={position} total={tasks.length} onDone={finish} />
      ) : null}

      {state === "ok" && tasks.length && view === "list" ? (
        <div className="divide-y overflow-hidden rounded-xl border bg-card">
          {tasks.map((t) => (
            <button key={t.id} type="button" onClick={() => { setCurrentId(t.id); setView("card"); }}
              className="flex w-full items-center gap-3 px-3 py-3 text-left hover:bg-muted/50">
              <span className="min-w-0 flex-1">
                <span className="block truncate text-base font-semibold">{t.contact_name || "Customer"}</span>
                <span className="block truncate text-sm text-muted-foreground">{stepLine(t)}</span>
              </span>
              <span className={cn("shrink-0 text-sm font-semibold tabular-nums", t.overdue ? "text-rose-700 dark:text-rose-400" : "text-muted-foreground")}>
                {dueText(t)}
              </span>
              <ChevronRight className="h-4 w-4 shrink-0 text-muted-foreground" />
            </button>
          ))}
        </div>
      ) : null}
    </div>
  );
}

/** "Do now" (Phase 2D): the read-only ranked sales action queue. Plain
 *  list, closed by default. Greyed rows can't be contacted and say why. */
function DoNow() {
  const [open, setOpen] = useState(false);
  const [rows, setRows] = useState<SalesActionRow[] | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    if (!open || rows) return;
    salesApi.actionQueue().then(setRows).catch((e) => setErr(isNotLive(e) ? "Not live yet." : errMessage(e, "Couldn't load")));
  }, [open, rows]);
  const verb = (a: SalesActionRow["suggested_action"]) => (a === "call" ? "Call" : a === "text" ? "Text" : a === "email" ? "Email" : "");
  return (
    <div className="rounded-xl border bg-card">
      <button type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open}
        className="flex min-h-11 w-full items-center justify-between px-3 text-left text-[15px] font-semibold">
        Do now (whole team)
        <ChevronRight className={cn("h-4 w-4 transition-transform", open && "rotate-90")} />
      </button>
      {open ? (
        <div className="divide-y border-t">
          {err ? <p className="p-3 text-sm text-muted-foreground">{err}</p> : null}
          {!rows && !err ? <p className="p-3 text-sm text-muted-foreground"><Loader2 className="mr-1 inline h-4 w-4 animate-spin" />Loading…</p> : null}
          {rows && !rows.length ? <p className="p-3 text-sm text-muted-foreground">Nothing waiting.</p> : null}
          {(rows || []).map((r) => (
            <Link key={`${r.type}:${r.lead_id}`} to={`/leads/${r.lead_id}`}
              className={cn("block px-3 py-3 hover:bg-muted/50", r.blocked && "opacity-50")}>
              <span className="flex items-baseline justify-between gap-2">
                <span className="truncate text-base font-semibold">{r.contact_name || "Customer"}</span>
                <span className="shrink-0 text-sm text-muted-foreground tabular-nums">{r.age_text}</span>
              </span>
              <span className="block text-sm font-semibold">{r.type_label}{r.owner || r.assignee ? ` · ${r.assignee || r.owner}` : ""}</span>
              <span className="block text-[15px] text-muted-foreground">{r.reason}</span>
              <span className="block text-sm font-semibold">
                {r.blocked ? `Don't contact: ${r.blocked_reason}` : `${verb(r.suggested_action)}${r.contact_status ? ` (${r.contact_status})` : ""}`}
              </span>
            </Link>
          ))}
        </div>
      ) : null}
    </div>
  );
}

function Stat({ label, value, tone }: { label: string; value: number; tone?: "bad" | "ok" | "good" }) {
  return (
    <div className={cn("rounded-xl p-2",
      tone === "bad" ? "bg-rose-600 text-white" : tone === "good" ? "bg-emerald-100 text-emerald-900 dark:bg-emerald-500/15 dark:text-emerald-200" : "bg-muted")}>
      <p className="text-sm font-semibold">{label}</p>
      <p className="text-2xl font-bold tabular-nums">{value}</p>
    </div>
  );
}

function TaskCard({ task: t, position, total, onDone }: { task: SalesTask; position: number; total: number; onDone: (id: string) => void }) {
  const [busy, setBusy] = useState<SalesTaskOutcome | "">("");
  const [pickReason, setPickReason] = useState(false);
  const [waitOpen, setWaitOpen] = useState(false);
  const [waitDay, setWaitDay] = useState("");
  const [stopOpen, setStopOpen] = useState(false);
  const today = new Date().toLocaleDateString("en-CA", { timeZone: TZ });

  const send = async (outcome: SalesTaskOutcome, extra: { note?: string; defer_until?: string; reason?: ReadyToCloseReason } = {}, ok = "Saved") => {
    setBusy(outcome);
    try {
      await salesApi.taskOutcome(t.id, { outcome, ...extra });
      toast.success(ok);
      onDone(t.id);
    } catch (e) {
      toast.error(isNotLive(e) ? "Saving outcomes isn't live yet" : errMessage(e, "Couldn't save"));
      setBusy("");
    }
  };
  const ready = (reason: ReadyToCloseReason) => {
    const label = READY_TO_CLOSE_REASONS.find((r) => r.key === reason)?.label || reason;
    setPickReason(false);
    void send("ready_to_close", { reason, note: label }, "Sent to a closer");
  };

  return (
    <div className="animate-in fade-in slide-in-from-right-8 duration-300">
      <Panel icon={Phone} accent={t.overdue ? ACCENT.rose : ACCENT.gold}
        title={<span className="flex flex-wrap items-center gap-x-2">{t.contact_name || "Customer"}
          <span className="text-sm font-normal text-muted-foreground">{position} of {total}</span></span>}
        sub={stepLine(t)}
        right={<span className={cn("shrink-0 rounded-full px-2.5 py-1 text-sm font-bold tabular-nums",
          t.overdue ? "bg-rose-600 text-white" : "bg-muted text-foreground")}>{t.overdue ? "Overdue · " : ""}{dueText(t)}</span>}
>
        {t.address ? (
          <a href={`https://maps.google.com/?q=${encodeURIComponent(t.address)}`} target="_blank" rel="noreferrer"
            className="flex items-start gap-1.5 text-[15px] text-muted-foreground underline-offset-2 hover:underline">
            <MapPin className="mt-0.5 h-4 w-4 shrink-0" />{t.address}
          </a>
        ) : null}
        <div className="grid grid-cols-[1fr_auto] gap-2">
          {t.phone ? (
            <a href={`tel:${t.phone.replace(/[^\d+]/g, "")}`}
              className="flex min-h-12 items-center justify-center gap-2 rounded-lg bg-emerald-600 px-3 text-base font-bold text-white hover:bg-emerald-700">
              <Phone className="h-5 w-5" /> Call {prettyPhone(t.phone)}
            </a>
          ) : <p className="flex min-h-12 items-center justify-center rounded-lg bg-muted text-sm text-muted-foreground">No phone on file</p>}
          <Link to={`/leads/${t.lead_id}`} className="flex min-h-12 items-center justify-center rounded-lg border px-4 text-sm font-semibold">Lead</Link>
        </div>

        {t.script || t.note ? (
          <div className="rounded-xl border border-gold/40 bg-gold/10 p-3">
            <p className="mb-1 text-sm font-bold text-bronze dark:text-gold">Script for this step</p>
            <p className="whitespace-pre-line text-[15px] leading-relaxed">{t.script || t.note}</p>
            {t.script && t.note && t.note !== t.script ? <p className="mt-2 text-sm text-muted-foreground">Note: {t.note}</p> : null}
          </div>
        ) : null}

        <div className="flex gap-2 rounded-xl bg-muted/50 p-3">
          <MessageSquare className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" />
          <div className="min-w-0">
            <p className="text-sm font-semibold">Last time</p>
            <p className="text-[15px] leading-snug text-muted-foreground">{t.last_interaction || "Nothing logged yet."}</p>
            {t.last_interaction_at ? <p className="text-sm text-muted-foreground">{new Date(t.last_interaction_at).toLocaleString([], { timeZone: TZ, month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })}</p> : null}
          </div>
        </div>

        {/* What happened. */}
        <div className="grid grid-cols-2 gap-2">
          <OutcomeButton icon={PhoneOff} label="No answer" busy={busy === "no_answer"} disabled={!!busy}
            onClick={() => void send("no_answer", {}, "No answer logged")} />
          <OutcomeButton icon={Check} label="Talked, not now" busy={busy === "talked_not_now"} disabled={!!busy}
            onClick={() => void send("talked_not_now", {}, "Logged")} />
          <OutcomeButton icon={Flame} label="Ready to close" busy={busy === "ready_to_close"} disabled={!!busy} strong
            onClick={() => setPickReason(true)} />
          <OutcomeButton icon={CalendarClock} label="Asked to wait" busy={busy === "deferred"} disabled={!!busy}
            onClick={() => { setWaitOpen((o) => !o); setStopOpen(false); }} />
        </div>
        {waitOpen ? (
          <div className="space-y-2 rounded-xl border p-3">
            <label className="block text-sm font-semibold">Wait until
              <Input type="date" min={today} value={waitDay} onChange={(e) => setWaitDay(e.target.value)} className="mt-1 h-11 text-base" />
            </label>
            <Button className="min-h-11 w-full" disabled={!waitDay || !!busy}
              onClick={() => void send("deferred", { defer_until: houstonMorning(waitDay), note: `Customer asked to wait until ${waitDay}` }, "No automated texts until then; a call-back is set for that day")}>
              No contact until {waitDay || "…"}
            </Button>
          </div>
        ) : null}
        {stopOpen ? (
          <div className="space-y-2 rounded-xl border border-rose-300 bg-rose-50 p-3 dark:border-rose-500/40 dark:bg-rose-500/10">
            <p className="text-sm font-semibold text-rose-900 dark:text-rose-200">They asked us to stop. No more texts, emails or calls to this customer. Sure?</p>
            <div className="grid grid-cols-2 gap-2">
              <Button variant="outline" className="min-h-11" onClick={() => setStopOpen(false)}><Undo2 className="mr-1 h-4 w-4" /> Back</Button>
              <Button variant="destructive" className="min-h-11" disabled={!!busy}
                onClick={() => void send("stop", { note: "Customer asked us to stop" }, "Stopped. No more contact.")}>Yes, stop</Button>
            </div>
          </div>
        ) : (
          <button type="button" onClick={() => { setStopOpen(true); setWaitOpen(false); }}
            className="min-h-11 w-full rounded-lg text-sm font-semibold text-rose-700 hover:bg-rose-50 dark:text-rose-400 dark:hover:bg-rose-500/10">
            Asked us to stop
          </button>
        )}
      </Panel>
      <ReadyToClosePicker open={pickReason} onOpenChange={setPickReason} onPick={ready} busy={!!busy} />
    </div>
  );
}

function OutcomeButton({ icon: Icon, label, onClick, busy, disabled, strong }: {
  icon: React.ElementType; label: string; onClick: () => void; busy: boolean; disabled: boolean; strong?: boolean;
}) {
  return (
    <Button variant={strong ? "default" : "outline"} disabled={disabled} onClick={onClick}
      className={cn("min-h-12 text-[15px] font-semibold", strong && "bg-rose-600 text-white hover:bg-rose-700")}>
      {busy ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <Icon className="mr-1.5 h-4 w-4" />} {label}
    </Button>
  );
}
