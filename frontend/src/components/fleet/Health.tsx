// Fleet → Health: one card per real problem, who has it, and what happened.
import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { cn } from "@/lib/utils";
import { ago, fleetApi, houstonTime, houstonToday, type FleetIssue, type FleetIssueHistory, type FleetTruck } from "@/lib/fleetApi";
import { dayName, errText, field, ISSUE_STATUS, SEVERITY } from "./format";
import { Btn, Loading, Panel, Problem } from "./parts";

const LOG: Record<string, string> = { acknowledge: "Seen", assign: "Assigned", schedule: "Service booked for", serviced: "Marked serviced", note: "Note", close: "Closed",
  cleared: "Cleared", dropped: "No longer reported", worse: "Got worse", still_reporting: "Back to open" };
const CLOSED: Record<string, string> = { cleared: "The truck reported it's clear", dropped: "The code left the truck's reports", manual: "Closed by hand", system: "Closed by the system" };

function IssueCard({ i, staff, changed }: { i: FleetIssue; staff: string[]; changed: () => void }) {
  const [h, setH] = useState<FleetIssueHistory | null>(null);
  const [open, setOpen] = useState(false);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState("");
  const show = async () => { setOpen(!open); if (!open) try { setH(await fleetApi.issue(i.id)); } catch (e) { toast.error(errText(e)); } };
  const act = async (a: Parameters<typeof fleetApi.act>[1], value = "", text = "") => {
    setBusy(a);
    try { const r = await fleetApi.act(i.id, a, value, text); if (open) setH(r); setNote(""); changed(); } catch (e) { toast.error(errText(e)); } finally { setBusy(""); }
  };
  const closed = i.status === "closed";
  return (
    <article className="rounded-2xl border bg-card p-4 sm:p-5">
      <div className="flex flex-wrap items-center gap-2">
        <span className={cn("rounded-full px-2 py-0.5 text-[12px] font-semibold", SEVERITY[i.severity].cls)}>{SEVERITY[i.severity].label}</span>
        <span className="text-[13px] text-muted-foreground">{ISSUE_STATUS[i.status]}{i.service_on && !closed ? ` · ${dayName(i.service_on)}` : ""}</span>
      </div>
      <h3 className="mt-1.5 font-sans text-[17px] font-bold">{i.title}</h3>
      <p className="text-[14px]">{i.vehicle_label || (i.imei_tail ? `Tracker …${i.imei_tail}` : "Bouncie connection")}{i.detail ? ` · ${i.detail}` : ""}</p>
      <p className="mt-1 text-[13px] text-muted-foreground">
        First reported {houstonTime(i.first_at)} · last {ago(i.last_at)}{i.kind === "engine" ? ` · reported ${i.count} times` : ""}{i.came_back ? " · it has happened before" : ""}
      </p>
      {closed ? <p className="mt-2 text-[14px] font-medium">{CLOSED[i.closed_how]}, {houstonTime(i.closed_at)}{i.closed_by ? ` (${i.closed_by})` : ""}</p> : (
        <>
          <p className="mt-2 text-[14px]"><b>Next step:</b> {i.next_step}</p>
          {i.kind === "engine" ? <p className="text-[13px] text-muted-foreground">Bouncie doesn't say how serious a code is, and this isn't a diagnosis. Nothing here turns the truck's light off.</p> : null}
          <div className="mt-3 grid grid-cols-2 gap-2 sm:flex sm:flex-wrap">
            {i.status === "open" ? <Btn kind="dark" busy={busy === "acknowledge"} onClick={() => act("acknowledge")}>I've seen it</Btn> : null}
            <select className={field} value={i.assigned_to} onChange={(e) => act("assign", e.target.value)} aria-label="Who has it">
              <option value="">Nobody has it</option>{[...new Set(["Alan", ...staff, ...(i.assigned_to ? [i.assigned_to] : [])])].map((n) => <option key={n}>{n}</option>)}
            </select>
            {i.kind !== "low_fuel" ? <label className="flex items-center gap-2 text-[14px]"><span className="shrink-0">Service on</span>
              <input type="date" min={houstonToday()} className={cn(field, "min-w-0 flex-1")} value={i.service_on} onChange={(e) => e.target.value && act("schedule", e.target.value)} />
            </label> : null}
            {i.status !== "serviced" && !["device_setup", "vin_change", "not_shared", "sync", "webhook"].includes(i.kind) ? <Btn busy={busy === "serviced"} onClick={() => act("serviced")}>{i.kind === "low_fuel" ? "Filled up" : "Mark serviced"}</Btn> : null}
            {i.can_close ? <Btn busy={busy === "close"} onClick={() => act("close")}>Close it</Btn> : null}
          </div>
        </>
      )}
      <button type="button" onClick={show} aria-expanded={open} className="mt-2 min-h-11 text-[14px] font-semibold underline underline-offset-4">{open ? "Hide history" : "History and notes"}</button>
      {open ? (!h ? <Loading what="history" /> : (
        <div className="space-y-3 border-t pt-3 text-[14px]">
          <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); if (note.trim()) act("note", "", note); }}>
            <input className={cn(field, "min-w-0 flex-1")} value={note} onChange={(e) => setNote(e.target.value)} placeholder="Add a note" aria-label="Add a note" />
            <button type="submit" disabled={!note.trim()} className="min-h-11 rounded-xl border px-3.5 font-semibold disabled:opacity-50">Save</button>
          </form>
          <ul className="space-y-1.5">{h.log.map((e, n) => <li key={n}><span className="text-muted-foreground">{houstonTime(e.at)}</span> {LOG[e.kind] || e.kind} {e.detail}{e.who ? ` (${e.who})` : ""}</li>)}</ul>
          {h.previous ? <p>Before this: {houstonTime(h.previous.first_at)} to {houstonTime(h.previous.closed_at)}.</p> : null}
          <details><summary className="min-h-11 cursor-pointer py-2.5 font-semibold">Every report ({h.reports.length})</summary>
            <ul className="columns-2 text-[13px] text-muted-foreground sm:columns-3">{h.reports.map((r) => <li key={r}>{houstonTime(r)}</li>)}</ul></details>
        </div>
      )) : null}
    </article>
  );
}

export function Health({ issues, trucks, pick, staff, reload }: { issues: FleetIssue[]; trucks: FleetTruck[]; pick: string; staff: string[]; reload: () => void }) {
  const [closed, setClosed] = useState<FleetIssue[] | null>(null);
  const [showClosed, setShowClosed] = useState(false);
  const [err, setErr] = useState("");
  const load = useCallback(() => fleetApi.issues("closed").then((r) => { setClosed(r.issues); setErr(""); }).catch((e) => setErr(errText(e))), []);
  useEffect(() => { if (showClosed) load(); }, [showClosed, load, issues.length]);
  const mine = (l: FleetIssue[]) => l.filter((i) => !pick || !i.vehicle_id || i.vehicle_id === pick);
  return (
    <div className="space-y-4">
      {mine(issues).length ? mine(issues).map((i) => <IssueCard key={i.id} i={i} staff={staff} changed={reload} />) : <Panel><p className="text-[14px]">No open issues. That means nothing bad was reported, not that a truck was inspected.</p></Panel>}
      <Panel title="What each truck can tell us">
        <div className="grid gap-4 sm:grid-cols-2">
          {trucks.filter((t) => !pick || t.id === pick).map((t) => (
            <div key={t.id}><h3 className="font-sans text-[15px] font-bold">{t.label}</h3>
              <ul className="divide-y text-[14px]">{t.capabilities.map((c) => <li key={c.name} className="flex justify-between gap-3 py-2"><span>{c.name}</span><span className={c.ok ? "" : "text-muted-foreground"}>{c.at ? `Read ${ago(c.at)}` : c.ok ? "Supported, no reading yet" : "Not reported"}</span></li>)}</ul></div>
          ))}
        </div>
      </Panel>
      <Btn onClick={() => setShowClosed(!showClosed)} className="w-full">{showClosed ? "Hide closed issues" : "Show closed issues"}</Btn>
      {showClosed ? (err ? <Problem text={err} retry={load} /> : !closed ? <Loading what="closed issues" /> : mine(closed).length ? mine(closed).map((i) => <IssueCard key={i.id} i={i} staff={staff} changed={load} />) : <p className="text-center text-[14px] text-muted-foreground">Nothing closed yet.</p>) : null}
    </div>
  );
}
