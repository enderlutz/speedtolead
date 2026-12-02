// Design Lab → Follow-ups → Sterling A / B (sales sprint 2026-12-01).
// Sequence A = info needed (no address / scope yet); Sequence B = estimate
// sent. Every step shows its day, channel, words and whether Alan approved
// it; nothing unapproved ever goes out. Under it: the shadow report (what
// the engine WOULD have sent, by day, while it only practises) and the
// sales switches, each turned on with a confirm.
// Endpoints: GET /api/followups/sequences?family=, POST …/steps/{id}/approve
// and …/disable, GET /api/followups/shadow-report, GET/POST /api/sales-flags.
import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { CheckCircle2, ChevronDown, ChevronUp, Eye, Loader2, Mail, MessageSquare, Phone, Power, Send, ToggleLeft } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Panel } from "@/components/Panel";
import { ACCENT } from "@/lib/accents";
import {
  getCurrentUser, isNotLive, salesApi, SALES_FLAG_KEYS,
  type SalesFlagKey, type SalesSequenceStep, type SequenceFamily, type ShadowDay,
} from "@/lib/api";
import { cn, errMessage } from "@/lib/utils";

const NOT_LIVE = "Not live yet. It shows up here once the server side lands.";

const FAMILY: Record<SequenceFamily, { label: string; sub: string }> = {
  A: { label: "Sterling A", sub: "Info needed: no address or sides yet. Day 0 = the lead came in." },
  B: { label: "Sterling B", sub: "Estimate sent, not paid. Day 0 = the estimate went out." },
};

const KIND: Record<string, { label: string; icon: React.ElementType }> = {
  sms: { label: "Text", icon: MessageSquare },
  mms: { label: "Text + photo", icon: MessageSquare },
  email: { label: "Email", icon: Mail },
  call_task: { label: "Call (Lily)", icon: Phone },
  call: { label: "Call (Lily)", icon: Phone },
  mail: { label: "Card in the mail", icon: Send },
};

const REASON: Record<string, string> = {
  dnc: "on do-not-contact", dnd: "DND in GHL", paid: "already paid", won: "already won", closed: "closed",
  deferred: "asked us to wait", quiet_hours: "outside texting hours", daily_cap: "already got one today",
  no_email: "no email on file", blocked: "blocked",
  // Phase 2B: explicit customer restriction (send-level; the calendar doesn't move).
  restricted: "asked not to be contacted yet", awaiting_reconnect: "waiting for the agreed call first",
  completed: "campaign finished",
};

export default function SalesSequencesPanel() {
  const isAdmin = getCurrentUser()?.role === "admin";
  return (
    <div className="space-y-4">
      <SequenceSteps isAdmin={isAdmin} />
      <ShadowReport />
      <SalesSwitches isAdmin={isAdmin} />
    </div>
  );
}

function statusOf(s: SalesSequenceStep): { label: string; cls: string } {
  if (!s.enabled) return { label: "Disabled", cls: "bg-stone-200 text-stone-700 dark:bg-stone-700 dark:text-stone-200" };
  if (s.approved_at) return { label: "Approved", cls: "bg-emerald-100 text-emerald-800 dark:bg-emerald-500/15 dark:text-emerald-200" };
  return { label: "Draft", cls: "bg-amber-100 text-amber-900 dark:bg-amber-500/15 dark:text-amber-200" };
}

function SequenceSteps({ isAdmin }: { isAdmin: boolean }) {
  const [family, setFamily] = useState<SequenceFamily>("B");
  const [steps, setSteps] = useState<SalesSequenceStep[] | null>(null);
  const [state, setState] = useState<"loading" | "ok" | "not_live" | "error">("loading");
  const [busy, setBusy] = useState("");

  const load = useCallback((f: SequenceFamily) => {
    setState("loading");
    salesApi.sequenceSteps(f)
      .then((s) => { setSteps(s); setState("ok"); })
      .catch((e) => { setSteps(null); setState(isNotLive(e) ? "not_live" : "error"); });
  }, []);
  useEffect(() => { load(family); }, [family, load]);

  const act = async (s: SalesSequenceStep, what: "approve" | "disable") => {
    if (what === "disable" && !window.confirm("Disable this step? It stops going out to everyone in the sequence.")) return;
    setBusy(`${what}:${s.id}`);
    try {
      if (what === "approve") await salesApi.approveStep(s.id); else await salesApi.disableStep(s.id);
      toast.success(what === "approve" ? "Approved" : "Disabled");
      load(family);
    } catch (e) {
      toast.error(isNotLive(e) ? "Not live yet" : errMessage(e, "Couldn't save"));
    } finally { setBusy(""); }
  };

  const counts = (steps || []).reduce((m, s) => { const k = statusOf(s).label; m[k] = (m[k] || 0) + 1; return m; }, {} as Record<string, number>);

  return (
    <Panel icon={MessageSquare} accent={ACCENT.gold} title="Sterling A / B" sub={FAMILY[family].sub}>
      <div className="grid grid-cols-2 gap-1 rounded-lg bg-muted/60 p-1" role="tablist" aria-label="Sequence">
        {(["A", "B"] as const).map((f) => (
          <button key={f} type="button" role="tab" aria-selected={family === f} onClick={() => setFamily(f)}
            className={cn("min-h-11 rounded-md text-sm font-bold", family === f ? "bg-ink text-white shadow-sm dark:bg-gold dark:text-ink" : "text-muted-foreground")}>
            {FAMILY[f].label}
          </button>
        ))}
      </div>
      {state === "loading" ? <p className="text-sm text-muted-foreground"><Loader2 className="mr-1 inline h-4 w-4 animate-spin" />Loading…</p> : null}
      {state === "not_live" ? <p className="rounded-lg border border-dashed p-4 text-center text-sm text-muted-foreground">{NOT_LIVE}</p> : null}
      {state === "error" ? <p className="rounded-lg border border-dashed p-4 text-center text-sm text-muted-foreground">Couldn't load the steps.</p> : null}
      {state === "ok" && steps ? (
        <>
          <p className="text-sm text-muted-foreground">
            {steps.length} steps · {["Approved", "Draft", "Disabled"].map((k) => `${counts[k] || 0} ${k.toLowerCase()}`).join(" · ")}
            {isAdmin ? "" : " · only Alan approves"}
          </p>
          {!steps.length ? <p className="rounded-lg border border-dashed p-4 text-center text-sm text-muted-foreground">No steps in this sequence yet.</p> : null}
          <ol className="space-y-2">
            {steps.map((s) => {
              const st = statusOf(s);
              const k = KIND[s.kind] || { label: s.kind || "Step", icon: MessageSquare };
              return (
                <li key={s.id} className={cn("rounded-xl border bg-card p-3", !s.enabled && "opacity-70")}>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="rounded-full bg-ink px-2.5 py-0.5 text-sm font-bold text-white dark:bg-gold dark:text-ink">
                      Day {s.day_offset != null ? Math.round(s.day_offset * 10) / 10 : "?"}
                    </span>
                    <span className="inline-flex items-center gap-1 rounded-full bg-muted px-2.5 py-0.5 text-sm font-semibold"><k.icon className="h-3.5 w-3.5" />{k.label}</span>
                    <span className={cn("rounded-full px-2.5 py-0.5 text-sm font-bold", st.cls)}>{st.label}</span>
                    {s.sequence_name ? <span className="text-sm text-muted-foreground">{s.sequence_name}</span> : null}
                  </div>
                  <p className="mt-2 whitespace-pre-line rounded-lg bg-muted/40 p-2.5 text-[15px] leading-relaxed">{s.text || <span className="italic text-muted-foreground">No words yet.</span>}</p>
                  {s.approved_at ? (
                    <p className="mt-1 text-sm text-muted-foreground">Approved {new Date(s.approved_at).toLocaleDateString([], { month: "short", day: "numeric" })}{s.approved_by ? ` by ${s.approved_by}` : ""}</p>
                  ) : null}
                  {isAdmin ? (
                    <div className="mt-2 flex flex-wrap gap-2">
                      {s.enabled && !s.approved_at ? (
                        <Button className="min-h-11" disabled={!!busy} onClick={() => void act(s, "approve")}>
                          {busy === `approve:${s.id}` ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <CheckCircle2 className="mr-1 h-4 w-4" />} Approve
                        </Button>
                      ) : null}
                      {s.enabled ? (
                        <Button variant="outline" className="min-h-11" disabled={!!busy} onClick={() => void act(s, "disable")}>
                          {busy === `disable:${s.id}` ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <Power className="mr-1 h-4 w-4" />} Disable
                        </Button>
                      ) : null}
                    </div>
                  ) : null}
                </li>
              );
            })}
          </ol>
        </>
      ) : null}
    </Panel>
  );
}

function ShadowReport() {
  const [days, setDays] = useState<ShadowDay[] | null>(null);
  const [state, setState] = useState<"loading" | "ok" | "not_live" | "error">("loading");
  const [open, setOpen] = useState<string>("");
  useEffect(() => {
    salesApi.shadowReport(30)
      .then((d) => { setDays(d); setState("ok"); })
      .catch((e) => setState(isNotLive(e) ? "not_live" : "error"));
  }, []);
  const total = (days || []).reduce((n, d) => n + d.would_send, 0);
  const blocked = (days || []).reduce((n, d) => n + d.blocked, 0);
  return (
    <Panel icon={Eye} accent={ACCENT.cyan} title="Shadow report · last 30 days"
      sub="What the engine would have sent while it only practises. Nothing here went to a customer.">
      {state === "loading" ? <p className="text-sm text-muted-foreground"><Loader2 className="mr-1 inline h-4 w-4 animate-spin" />Loading…</p> : null}
      {state === "not_live" ? <p className="rounded-lg border border-dashed p-4 text-center text-sm text-muted-foreground">{NOT_LIVE}</p> : null}
      {state === "error" ? <p className="rounded-lg border border-dashed p-4 text-center text-sm text-muted-foreground">Couldn't load the report.</p> : null}
      {state === "ok" && days ? (
        <>
          <div className="grid grid-cols-2 gap-2 text-center">
            <div className="rounded-lg bg-muted/60 p-2"><p className="text-sm font-semibold text-muted-foreground">Would have sent</p><p className="text-2xl font-bold tabular-nums">{total}</p></div>
            <div className="rounded-lg bg-muted/60 p-2"><p className="text-sm font-semibold text-muted-foreground">Held back</p><p className="text-2xl font-bold tabular-nums">{blocked}</p></div>
          </div>
          {!days.length ? <p className="rounded-lg border border-dashed p-4 text-center text-sm text-muted-foreground">Nothing yet. The engine hasn't had anything to send.</p> : null}
          <ul className="divide-y rounded-xl border">
            {days.map((d) => (
              <li key={d.date}>
                <button type="button" onClick={() => setOpen((o) => (o === d.date ? "" : d.date))}
                  className="flex min-h-12 w-full items-center gap-3 px-3 text-left hover:bg-muted/40">
                  <span className="flex-1 text-[15px] font-semibold">
                    {/^\d{4}-\d{2}-\d{2}$/.test(d.date) ? new Date(`${d.date}T12:00:00`).toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" }) : d.date}
                  </span>
                  <span className="text-sm tabular-nums">{d.would_send} would send</span>
                  {d.blocked ? <span className="text-sm tabular-nums text-muted-foreground">· {d.blocked} held</span> : null}
                  {open === d.date ? <ChevronUp className="h-4 w-4" /> : <ChevronDown className="h-4 w-4" />}
                </button>
                {open === d.date ? (
                  <ul className="space-y-2 px-3 pb-3">
                    {d.rows.map((r, i) => (
                      <li key={`${r.lead_id}-${i}`} className="rounded-lg bg-muted/40 p-2.5">
                        <p className="flex flex-wrap items-center gap-x-2 text-sm">
                          <span className="font-semibold">{r.name || "Customer"}</span>
                          <span className="text-muted-foreground">{[r.family ? `Sterling ${r.family}` : "", r.step, KIND[r.kind]?.label || r.kind].filter(Boolean).join(" · ")}</span>
                          {r.blocked ? <span className="rounded-full bg-stone-200 px-2 text-sm font-semibold text-stone-700 dark:bg-stone-700 dark:text-stone-200">held: {REASON[r.blocked] || r.blocked}</span> : null}
                        </p>
                        {r.text ? <p className="mt-1 line-clamp-3 text-sm text-muted-foreground">{r.text}</p> : null}
                      </li>
                    ))}
                  </ul>
                ) : null}
              </li>
            ))}
          </ul>
        </>
      ) : null}
    </Panel>
  );
}

const FLAG_INFO: Record<SalesFlagKey, { label: string; on: string; danger?: "off" }> = {
  closer_routing_on: { label: "Closer routing", on: "New leads go to an Available closer (Alan or Amy), with a Claim button so nobody calls twice." },
  dashboard_owns_new_leads: { label: "Dashboard follows up new estimates", on: "New estimates are followed up by the dashboard, not by GHL tags and workflows." },
  followup_shadow: { label: "Practice mode (shadow)", on: "The engine writes down what it would send and sends nothing. Turning this OFF lets real texts go out.", danger: "off" },
  historical_recovery_on: { label: "Old estimates back into follow-up", on: "Older open estimates may be put back into Sequence B, a few at a time." },
  meta_capi_on: { label: "Tell Meta about leads and sales", on: "Sends lead and paid events to Meta (Conversions API) so ads learn who buys." },
  followup_master_on: { label: "Master switch for automated sends", on: "Automated follow-up texts and emails may go out. Off = nothing automated sends, ever." },
};

function SalesSwitches({ isAdmin }: { isAdmin: boolean }) {
  const [flags, setFlags] = useState<Record<string, boolean> | null>(null);
  const [state, setState] = useState<"loading" | "ok" | "not_live" | "error">("loading");
  const [ask, setAsk] = useState<{ key: SalesFlagKey; on: boolean } | null>(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => {
    salesApi.salesFlags()
      .then((f) => { setFlags(f); setState("ok"); })
      .catch((e) => setState(isNotLive(e) ? "not_live" : "error"));
  }, []);
  useEffect(() => { load(); }, [load]);

  const flip = (key: SalesFlagKey, on: boolean) => {
    // Every switch turned ON asks first; so does turning practice mode OFF.
    if (on || FLAG_INFO[key].danger === "off") setAsk({ key, on });
    else void save(key, on);
  };
  const save = async (key: SalesFlagKey, on: boolean) => {
    setBusy(true);
    try {
      await salesApi.setSalesFlag(key, on);
      toast.success(`${FLAG_INFO[key].label}: ${on ? "ON" : "OFF"}`);
      setAsk(null);
      load();
    } catch (e) {
      toast.error(isNotLive(e) ? "Not live yet" : errMessage(e, "Couldn't change the switch"));
    } finally { setBusy(false); }
  };

  return (
    <Panel icon={ToggleLeft} accent={ACCENT.ink} title="Switches"
      sub={isAdmin ? "Each new sales behaviour turns on here, one at a time, without a deploy." : "Only Alan can change these."}>
      {state === "loading" ? <p className="text-sm text-muted-foreground"><Loader2 className="mr-1 inline h-4 w-4 animate-spin" />Loading…</p> : null}
      {state === "not_live" ? <p className="rounded-lg border border-dashed p-4 text-center text-sm text-muted-foreground">{NOT_LIVE}</p> : null}
      {state === "error" ? <p className="rounded-lg border border-dashed p-4 text-center text-sm text-muted-foreground">Couldn't load the switches.</p> : null}
      {state === "ok" && flags ? (
        <ul className="divide-y rounded-xl border">
          {SALES_FLAG_KEYS.map((k) => {
            const on = !!flags[k];
            return (
              <li key={k} className="flex items-start gap-3 p-3">
                <div className="min-w-0 flex-1">
                  <p className="text-[15px] font-semibold">{FLAG_INFO[k].label}</p>
                  <p className="text-sm leading-snug text-muted-foreground">{FLAG_INFO[k].on}</p>
                  <p className="text-sm text-muted-foreground/80">{k}</p>
                </div>
                <button type="button" role="switch" aria-checked={on} aria-label={FLAG_INFO[k].label} disabled={!isAdmin || busy}
                  onClick={() => flip(k, !on)}
                  className={cn("flex min-h-11 min-w-[4.5rem] shrink-0 items-center justify-center rounded-full px-3 text-sm font-bold transition disabled:opacity-60",
                    on ? "bg-emerald-600 text-white" : "bg-muted text-muted-foreground ring-1 ring-border")}>
                  {on ? "ON" : "OFF"}
                </button>
              </li>
            );
          })}
        </ul>
      ) : null}
      <Dialog open={!!ask} onOpenChange={(o) => { if (!o) setAsk(null); }}>
        <DialogContent className="sm:max-w-md">
          {ask ? (
            <>
              <DialogHeader>
                <DialogTitle className="text-lg">Turn {FLAG_INFO[ask.key].label} {ask.on ? "ON" : "OFF"}?</DialogTitle>
                <DialogDescription className="text-[15px]">{FLAG_INFO[ask.key].on}</DialogDescription>
              </DialogHeader>
              <DialogFooter className="gap-2">
                <Button variant="outline" className="min-h-11" onClick={() => setAsk(null)}>Cancel</Button>
                <Button className="min-h-11" disabled={busy} onClick={() => void save(ask.key, ask.on)}>
                  {busy ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : null} Yes, turn it {ask.on ? "on" : "off"}
                </Button>
              </DialogFooter>
            </>
          ) : null}
        </DialogContent>
      </Dialog>
    </Panel>
  );
}
