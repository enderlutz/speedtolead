// The three sheets behind the queue: how a call ended, what happens after a
// reply, and moving a promised call-back. The server decides what is allowed;
// these only collect it. No card numbers: the $250 always goes by link.
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { getCurrentUser } from "@/lib/api";
import { houstonDay, plainError, salesDesk, whenWords, type DeskRow, type DeskStatus, type HistoryLine, type PlanIn } from "@/lib/salesDesk";

type Props = { row: DeskRow; desk: DeskStatus; onClose: () => void; onSaved: (words: string) => Promise<void> };

function Sheet({ title, row, error, busy, canSave, saveLabel = "Save", onSave, onClose, children }: {
  title: string; row: DeskRow; error: string; busy: boolean; canSave: boolean; saveLabel?: string;
  onSave: () => void; onClose: () => void; children: ReactNode;
}) {
  return (
    <Dialog open onOpenChange={(o) => { if (!o && !busy) onClose(); }}>
      <DialogContent className="flex max-h-[92dvh] flex-col gap-0 bg-white p-0 text-base sm:max-w-lg [&_[data-slot=dialog-close]]:size-11">
        <div className="border-b border-ink/10 p-4 pr-12">
          <DialogTitle className="text-lg font-semibold lining-nums text-ink">{title}</DialogTitle>
          <p className="text-sm text-muted-foreground">{row.name || "Customer"}{row.address ? `, ${row.address}` : ""}</p>
        </div>
        <div className="flex-1 space-y-5 overflow-y-auto p-4">{children}</div>
        <div className="space-y-2 border-t border-ink/10 p-4">
          {error ? <p role="alert" className="text-sm font-semibold text-rose-700">{error}</p> : null}
          <Button className="min-h-11 w-full text-base" disabled={busy || !canSave} onClick={onSave}>
            {busy ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : null}{saveLabel}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}

function Pick({ label, options, value, onChange, optional }: {
  label: string; options: [string, string][]; value: string; onChange: (v: string) => void; optional?: boolean;
}) {
  return (
    <fieldset>
      <legend className="mb-2 text-base font-semibold text-ink">{label}{optional ? <span className="font-normal text-muted-foreground"> (optional)</span> : null}</legend>
      <div className="grid gap-2 sm:grid-cols-2">
        {options.map(([k, words]) => (
          <button key={k} type="button" aria-pressed={value === k} onClick={() => onChange(optional && value === k ? "" : k)}
            className={`min-h-11 rounded-lg border px-3 py-2 text-left text-sm font-semibold ${value === k ? "border-ink bg-ink text-white" : "border-border bg-white text-ink"}`}>{words}</button>
        ))}
      </div>
    </fieldset>
  );
}

function Tick({ on, onChange, children }: { on: boolean; onChange: (v: boolean) => void; children: ReactNode }) {
  return (
    <label className="flex min-h-11 cursor-pointer items-center gap-3 text-sm font-semibold text-ink">
      <input type="checkbox" className="h-5 w-5 shrink-0 accent-[#15130F]" checked={on} onChange={(e) => onChange(e.target.checked)} />
      <span>{children}</span>
    </label>
  );
}

const Note = ({ value, onChange, label = "Note" }: { value: string; onChange: (v: string) => void; label?: string }) => (
  <label className="block text-base font-semibold text-ink">{label}
    <Textarea className="mt-2 min-h-20 text-base font-normal md:text-base" maxLength={500} value={value} onChange={(e) => onChange(e.target.value)} />
    <span className="mt-1 block text-sm font-normal text-muted-foreground">Never write a card number here.</span>
  </label>
);

const newPlan = (owner: string): PlanIn => ({ date: "", time: "", time_end: "", channel: "call", owner, confirmed: false });

function PlanFields({ plan, onChange, desk, hideOwner }: { plan: PlanIn; onChange: (p: PlanIn) => void; desk: DeskStatus; hideOwner?: boolean }) {
  // Changing the day or time un-ticks "they agreed": they agreed to the old one.
  const set = (p: Partial<PlanIn>) => onChange({ ...plan, confirmed: false, ...p });
  const field = "mt-1 min-h-11 bg-white text-base font-normal md:text-base";
  return (
    <div className="space-y-3 rounded-lg bg-gold/10 p-3">
      <p className="text-sm text-ink">Use what they said. No time? Leave it blank and it's any time that day. All times are Houston.</p>
      <label className="block text-sm font-semibold text-ink">Day
        <Input type="date" className={field} min={houstonDay(new Date())} value={plan.date} onChange={(e) => set({ date: e.target.value })} /></label>
      <div className="grid grid-cols-2 gap-3">
        <label className="block text-sm font-semibold text-ink">Time
          <Input type="time" className={field} value={plan.time} onChange={(e) => set({ time: e.target.value, ...(e.target.value ? {} : { time_end: "" }) })} /></label>
        <label className="block text-sm font-semibold text-ink">Until (if a window)
          <Input type="time" className={field} disabled={!plan.time} value={plan.time_end} onChange={(e) => set({ time_end: e.target.value })} /></label>
      </div>
      <div className="grid grid-cols-2 gap-3">
        <label className="block text-sm font-semibold text-ink">How
          <select className="mt-1 min-h-11 w-full rounded-lg border bg-white px-2 text-base font-normal" value={plan.channel} onChange={(e) => set({ channel: e.target.value })}>
            <option value="call">Call</option><option value="text">Text</option><option value="email">Email</option>
          </select></label>
        {hideOwner ? null : (
          <label className="block text-sm font-semibold text-ink">Who
            <select className="mt-1 min-h-11 w-full rounded-lg border bg-white px-2 text-base font-normal" value={plan.owner} onChange={(e) => onChange({ ...plan, owner: e.target.value })}>
              {desk.team.map((p) => <option key={p.username} value={p.username}>{p.name}</option>)}
            </select></label>)}
      </div>
      <Tick on={plan.confirmed} onChange={(v) => onChange({ ...plan, confirmed: v })}>I read this back and they agreed</Tick>
    </div>
  );
}

function useSave(onSaved: Props["onSaved"]) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const save = async (fn: () => Promise<unknown>, words: string) => {
    setBusy(true); setError("");
    try { await fn(); await onSaved(words); }
    catch (e) { setError(plainError(e, "Couldn't save. Nothing was lost; try again.")); setBusy(false); }
  };
  return { busy, error, save };
}

export function OutcomeSheet({ row, desk, onClose, onSaved }: Props) {
  const c = desk.choices;
  const key = useRef("");                      // one per sheet, so a retry is the same outcome
  const [outcome, setOutcome] = useState("");
  const [objection, setObjection] = useState("");
  const [next, setNext] = useState("");
  const [note, setNote] = useState("");
  const [reason, setReason] = useState("");
  const [missing, setMissing] = useState<string[]>([]);
  const [steps, setSteps] = useState<Record<string, string>>({});
  const [plan, setPlan] = useState(() => newPlan(desk.me));
  const { busy, error, save } = useSave(onSaved);

  const nexts = c.allowed_next[outcome] || [];
  const nextAction = nexts.length === 1 ? nexts[0] : next;
  const showSteps = ["presented_unsold", "ready_to_pay", "not_presented"].includes(outcome);
  const talkedObjection = ["presented_unsold", "callback_requested", "declined"].includes(outcome);
  const ready = !!outcome && (!nexts.length || !!nextAction) && (nextAction !== "callback" || (!!plan.date && plan.confirmed))
    && (outcome !== "declined" || !!reason) && (outcome !== "missing_information" || missing.length > 0);

  const submit = () => {
    key.current ||= crypto.randomUUID();
    return save(() => salesDesk.outcome(row.lead_id, {
      outcome, client_key: key.current, note, next_action: nextAction, reason: outcome === "declined" ? reason : "",
      objection: talkedObjection ? objection : "", missing: outcome === "missing_information" ? missing : [],
      steps: showSteps ? steps : {}, callback: nextAction === "callback" ? plan : undefined,
    }), "Saved");
  };
  return (
    <Sheet title="How did it end?" row={row} error={error} busy={busy} canSave={ready} onSave={() => void submit()} onClose={onClose}>
      <Pick label="Pick one" options={Object.entries(c.outcomes)} value={outcome} onChange={(v) => { setOutcome(v); setNext(""); }} />
      {outcome === "verified_paid" ? <p className="text-sm text-muted-foreground">This only saves if the payment is on record. If it isn't, send them the payment link.</p> : null}
      {outcome === "ready_to_pay" ? <p className="text-sm text-muted-foreground">Send the $250 link from their page. Never take a card number over the phone.</p> : null}
      {outcome === "opt_out" ? <p className="text-sm font-semibold text-rose-700">Calls, texts and emails to them stop right away.</p> : null}
      {outcome === "missing_information" ? (
        <fieldset>
          <legend className="text-base font-semibold text-ink">What's missing?</legend>
          <div className="grid grid-cols-2">{c.missing.map((m) => (
            <Tick key={m} on={missing.includes(m)} onChange={(v) => setMissing(v ? [...missing, m] : missing.filter((x) => x !== m))}><span className="first-letter:uppercase">{m}</span></Tick>))}</div>
        </fieldset>
      ) : null}
      {showSteps ? (
        <fieldset>
          <legend className="text-base font-semibold text-ink">What you covered</legend>
          <p className="text-sm text-muted-foreground">Tick what you did. For the rest, say why if you know.</p>
          <ol className="mt-1 divide-y divide-ink/10">{c.steps.map(([k, words], i) => (
            <li key={k} className="grid items-center gap-x-3 sm:grid-cols-2">
              <Tick on={steps[k] === "done"} onChange={(v) => setSteps({ ...steps, [k]: v ? "done" : "" })}>{i + 1}. {words}</Tick>
              {steps[k] === "done" ? null : <Input aria-label={`Why not: ${words}`} placeholder="Why not" maxLength={120} className="mb-2 min-h-11 text-base sm:mb-0 md:text-base"
                value={steps[k] || ""} onChange={(e) => setSteps({ ...steps, [k]: e.target.value })} />}
            </li>))}</ol>
        </fieldset>
      ) : null}
      {outcome === "declined" ? <Pick label="Why is it a definite no?" options={Object.entries(c.decline_reasons)} value={reason} onChange={setReason} /> : null}
      {outcome === "declined" ? <p className="text-sm text-muted-foreground">Price, timing or asking a spouse is not a no. Pick "Walked through" or a call-back for those.</p> : null}
      {talkedObjection ? <Pick label="What held them back?" optional options={Object.entries(c.objections)} value={objection} onChange={setObjection} /> : null}
      {nexts.length > 1 ? <Pick label="What happens next?" options={nexts.map((n) => [n, c.next[n]])} value={next} onChange={setNext} /> : null}
      {nextAction === "callback" ? <PlanFields plan={plan} onChange={setPlan} desk={desk} /> : null}
      {outcome ? <Note value={note} onChange={setNote} /> : null}
    </Sheet>
  );
}

const REPLY: [string, string][] = [
  ["resume", "Answered. Carry on with the follow-ups"], ["defer", "They named a later day"],
  ["waiting_on_us", "We owe them something"], ["declined", "Definite no"], ["opt_out", "Stop contacting"],
];

export function ReplySheet({ row, desk, onClose, onSaved }: Props) {
  const [pick, setPick] = useState("");
  const [note, setNote] = useState("");
  const [reason, setReason] = useState("");
  const [day, setDay] = useState("");
  const [agreed, setAgreed] = useState(false);
  const { busy, error, save } = useSave(onSaved);
  const ready = !!pick && (pick !== "declined" || !!reason) && (pick !== "defer" || (!!day && agreed)) && (pick !== "waiting_on_us" || !!note.trim());
  return (
    <Sheet title="What happens next?" row={row} error={error} busy={busy} canSave={ready} onClose={onClose}
      onSave={() => void save(() => salesDesk.reply(row.lead_id, { resolution: pick, note, reason, until: day, confirmed: agreed }), "Saved")}>
      <p className="rounded-lg bg-gold/10 p-3 text-base text-ink">{row.reason}</p>
      <p className="text-sm text-muted-foreground">Automatic follow-ups are waiting until you pick.</p>
      <Pick label="Pick one" options={REPLY} value={pick} onChange={setPick} />
      {pick === "defer" ? (
        <div className="rounded-lg bg-gold/10 p-3">
          <label className="block text-sm font-semibold text-ink">The day they said
            <Input type="date" min={houstonDay(new Date())} className="mt-1 min-h-11 bg-white text-base font-normal md:text-base" value={day} onChange={(e) => { setDay(e.target.value); setAgreed(false); }} /></label>
          <Tick on={agreed} onChange={setAgreed}>The customer named this day</Tick>
        </div>
      ) : null}
      {pick === "declined" ? <Pick label="Why is it a definite no?" options={Object.entries(desk.choices.decline_reasons)} value={reason} onChange={setReason} /> : null}
      {pick ? <Note value={note} onChange={setNote} label={pick === "waiting_on_us" ? "What do we owe them?" : "Note"} /> : null}
    </Sheet>
  );
}

const EVENT: Record<string, string> = {
  created: "Promised", attempted: "Tried, no answer", rescheduled: "Moved", reassigned: "Handed over",
  completed: "Done", canceled: "Canceled", missed_alert: "Alan was told it was missed",
};

export function CallbackSheet({ row, desk, onClose, onSaved }: Props) {
  const [what, setWhat] = useState("move");
  const [plan, setPlan] = useState(() => newPlan(""));
  const [owner, setOwner] = useState("");
  const [reason, setReason] = useState("");
  const [log, setLog] = useState<HistoryLine[] | null>(null);
  const [logFailed, setLogFailed] = useState(false);
  const { busy, error, save } = useSave(onSaved);
  useEffect(() => {
    let live = true;
    salesDesk.history(row.ref).then((h) => { if (live) setLog(h.history); }).catch(() => { if (live) setLogFailed(true); });
    return () => { live = false; };
  }, [row.ref]);
  const name = (u: string) => desk.team.find((p) => p.username === u)?.name || (u === getCurrentUser()?.sub ? "You" : u === "system" ? "The system" : u);
  const ready = !!reason.trim() && (what === "cancel" || (what === "hand" ? !!owner : !!plan.date && plan.confirmed));
  const go = () => what === "cancel" ? save(() => salesDesk.cancel(row.ref, { reason }), "Canceled")
    : what === "hand" ? save(() => salesDesk.handOver(row.ref, { owner, reason }), "Handed over")
      : save(() => salesDesk.move(row.ref, { ...plan, reason }), "Moved");
  return (
    <Sheet title={`Call-back: ${row.when || whenWords(row.due_at)}`} row={row} error={error} busy={busy} canSave={ready} onSave={() => void go()} onClose={onClose}>
      <Pick label="What do you need?" options={[["move", "Move it"], ["hand", "Hand it over"], ["cancel", "Cancel it"]]} value={what} onChange={setWhat} />
      {what === "move" ? <PlanFields plan={plan} onChange={setPlan} desk={desk} hideOwner /> : null}
      {what === "hand" ? <Pick label="Who takes it?" options={desk.team.filter((p) => p.username !== row.owner).map((p) => [p.username, p.name])} value={owner} onChange={setOwner} /> : null}
      <label className="block text-base font-semibold text-ink">Why?
        <Input className="mt-2 min-h-11 text-base font-normal md:text-base" maxLength={300} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
      <div>
        <h3 className="text-base font-semibold text-ink">What happened so far</h3>
        {logFailed ? <p className="text-sm text-rose-700">Couldn't load the history.</p> : log === null ? <p className="text-sm text-muted-foreground">Loading…</p> : (
          <ul className="mt-1 space-y-1">{log.map((h, i) => (
            <li key={i} className="text-sm text-muted-foreground"><b className="text-ink">{EVENT[h.event] || h.event}</b>, {whenWords(h.at)}, {name(h.actor)}{typeof h.detail.reason === "string" ? `. ${h.detail.reason}` : ""}</li>))}</ul>)}
      </div>
    </Sheet>
  );
}
