// HOA / Commercial → Sourcing (handoff 2026-12-25). Where each contact is in
// discovery → review → verification → eligibility, and why. People act only
// on exceptions and explicit approvals: review a channel, authorize a
// verification job, paste a Bulko result file. Nothing here sends email,
// enrolls anyone or buys credits; live Bulko calls need Alan's typed sentence.
import { useCallback, useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import { ExternalLink, Loader2, OctagonX, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { sourcingApi, type SourcingOverview, type SourcingRow, type VerifyJob, type VerifyPlan } from "@/lib/hoaSourcingApi";
import { cn, errMessage } from "@/lib/utils";

const FUNNEL: [string, string][] = [
  ["discovered", "Found"], ["source_qualified", "Official source"], ["awaiting_review", "Waiting for review"],
  ["awaiting_verification", "Ready to check"], ["valid", "Mailbox valid"], ["held", "Held"], ["excluded", "Excluded"],
  ["fully_eligible", "Eligible"], ["pilot_preview", "Pilot would pick"], ["approved_for_pilot", "Approved for pilot"],
  ["enrolled", "Enrolled"],
];
const EXC_LABEL: Record<string, string> = {
  awaiting_review: "Waiting for a reviewer", awaiting_verification: "Waiting for a mailbox check",
  missing_or_conflicting_source: "Missing or conflicting source", unclear_role: "Role unclear",
  needs_written_reason: "Shared inbox needs a reason", customer_conflict: "Customer / client conflict",
  community_held: "Community held", invalid: "Mailbox invalid", accept_all: "Accept-all (can't confirm)",
  blocked_or_unreachable: "Check blocked / unreachable", stale_result: "Mailbox check too old",
  stale_evidence: "Source evidence too old", personal_mailbox: "Personal / free-mail", inappropriate: "Not a vendor channel",
  suppressed: "Opted out / bounced", domain_check: "Domain check", rejected: "Rejected by reviewer",
  duplicate_company: "Same company already picked", other: "Other",
};
const TONE: Record<string, string> = {
  eligible: "bg-emerald-600 text-white", held: "bg-amber-200 text-amber-900", excluded: "bg-red-100 text-red-900",
};
const LIVE = "I approve live Bulko verification";

function Flag({ label, on, danger }: { label: string; on: boolean; danger?: boolean }) {
  return (
    <span className={cn("rounded-full px-3 py-1 text-sm font-medium",
      on ? (danger ? "bg-red-600 text-white" : "bg-emerald-600 text-white") : "bg-slate-200 text-slate-800")}>
      {label}: {on ? "ON" : "off"}
    </span>
  );
}

export function HoaSourcingPanel() {
  const [ov, setOv] = useState<SourcingOverview | null>(null);
  const [plan, setPlan] = useState<VerifyPlan | null>(null);
  const [jobs, setJobs] = useState<VerifyJob[]>([]);
  const [filter, setFilter] = useState<string>("awaiting_review");
  const [busy, setBusy] = useState(false);
  const [pick, setPick] = useState<Record<string, boolean>>({});

  const load = useCallback(async () => {
    try {
      const [o, p, j] = await Promise.all([sourcingApi.overview(), sourcingApi.plan(), sourcingApi.jobs()]);
      setOv(o); setPlan(p); setJobs(j);
    } catch (e) { toast.error(errMessage(e, "Couldn't load sourcing")); }
  }, []);
  useEffect(() => { void load(); }, [load]);

  const act = async (fn: () => Promise<unknown>, ok: string) => {
    setBusy(true);
    try { await fn(); toast.success(ok); await load(); }
    catch (e) { toast.error(errMessage(e, "Not done")); }
    finally { setBusy(false); }
  };

  const rows = useMemo(() => (ov?.contacts || []).filter((r) => !filter || r.exceptions.includes(filter)), [ov, filter]);
  if (!ov || !plan) return <div className="flex items-center gap-2 p-6 text-muted-foreground"><Loader2 className="h-5 w-5 animate-spin" /> Loading…</div>;
  const f = ov.flags;
  const halted = String(f.halted || "");
  const chosen = plan.ready.filter((r) => pick[r.contact_id]).map((r) => r.contact_id);

  const review = (r: SourcingRow, decision: "approve" | "reject" | "defer") => {
    const reason = window.prompt(`${decision} ${r.email}: write the reason (required)`);
    if (!reason) return;
    let inbox_reason = "";
    if (decision === "approve" && r.reasons.includes("shared_inbox_needs_reason")) {
      inbox_reason = window.prompt("Shared inbox: why is it the right channel for a vendor introduction?") || "";
    }
    void act(() => sourcingApi.review(r.contact_id, { decision, reason, inbox_reason, source_url: r.source_url }), "Review saved");
  };

  return (
    <div className="space-y-5">
      {/* Flags + kill switch */}
      <section className="rounded-xl border bg-card p-4">
        <div className="flex flex-wrap items-center gap-2">
          <Flag label="Campaign" on={!!f.campaign_on} danger />
          <Flag label="Sender" on={!!f.sender_on} danger />
          <Flag label="Dry run" on={!!f.dry_run} />
          <Flag label="Live verification" on={!!f.verify_live} danger />
          <Flag label="Live discovery" on={!!f.discovery_live} danger />
          <Flag label="Auto poll" on={!!f.auto_poll} danger />
          <Flag label="Auto-enroll" on={!!f.auto_enroll} danger />
          <span className="flex-1" />
          <Button variant="outline" className="h-11" onClick={() => void load()}><RefreshCw className="mr-2 h-4 w-4" />Refresh</Button>
          {halted ? (
            <Button className="h-11" disabled={busy} onClick={() => void act(() => sourcingApi.kill(false, ""), "Pipeline running again")}>
              Resume pipeline
            </Button>
          ) : (
            <Button variant="destructive" className="h-11" disabled={busy} onClick={() => {
              const why = window.prompt("Stop all verification jobs and imports. Why?");
              if (why) void act(() => sourcingApi.kill(true, why), "Pipeline stopped");
            }}><OctagonX className="mr-2 h-4 w-4" />Stop pipeline</Button>
          )}
        </div>
        {halted ? <p className="mt-2 font-medium text-red-700">Stopped: {halted}</p> : null}
        <p className="mt-2 text-sm text-muted-foreground">
          Pilot would pick <b>{ov.pilot.would_pick}</b>; the minimum is <b>{ov.pilot.minimum}</b>
          {ov.pilot.meets_minimum ? " (met)." : " (not met: a pilot can't be approved)."} Only Alan's typed, audited
          pilot-minimum change lowers it. Checks older than {ov.policy.verify_fresh_days} days and sources older than{" "}
          {ov.policy.source_fresh_days} days are flagged.
        </p>
      </section>

      {/* Funnel */}
      <section className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-6">
        {FUNNEL.map(([k, label]) => (
          <div key={k} className="rounded-xl border bg-card p-3">
            <div className="text-2xl font-semibold tabular-nums">{ov.funnel[k] ?? 0}</div>
            <div className="text-sm text-muted-foreground">{label}</div>
          </div>
        ))}
      </section>

      {/* Exceptions */}
      <section className="rounded-xl border bg-card p-4">
        <h3 className="mb-2 text-lg font-semibold">Exceptions</h3>
        <div className="mb-3 flex flex-wrap gap-2">
          <button className={cn("h-11 rounded-full border px-3 text-sm", !filter && "bg-foreground text-background")} onClick={() => setFilter("")}>
            All · {ov.contacts.length}
          </button>
          {Object.entries(ov.exceptions).sort((a, b) => b[1] - a[1]).map(([k, n]) => (
            <button key={k} className={cn("h-11 rounded-full border px-3 text-sm", filter === k && "bg-foreground text-background")}
              onClick={() => setFilter(k)}>{EXC_LABEL[k] || k} · {n}</button>
          ))}
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-left text-muted-foreground">
              <tr><th className="p-2">Contact</th><th className="p-2">Status and why</th><th className="p-2">Source</th>
                <th className="p-2">Mailbox</th><th className="p-2">Review</th><th className="p-2" /></tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.contact_id} className="border-t align-top">
                  <td className="p-2"><div className="font-medium">{r.email || "(no email)"}</div>
                    <div className="text-muted-foreground">{[r.name, r.role, r.company].filter(Boolean).join(" · ")}</div></td>
                  <td className="p-2">
                    <span className={cn("rounded px-2 py-0.5 text-xs font-semibold", TONE[r.eligibility] || "bg-slate-100")}>{r.eligibility}</span>
                    {r.in_pilot_preview ? <span className="ml-1 rounded bg-sky-100 px-2 py-0.5 text-xs">in pilot preview</span> : null}
                    <ul className="mt-1 list-disc pl-4 text-muted-foreground">{r.reason_text.map((t) => <li key={t}>{t}</li>)}</ul>
                  </td>
                  <td className="p-2">{r.source_url ? <a className="inline-flex items-center gap-1 underline" href={r.source_url} target="_blank" rel="noreferrer">
                    page <ExternalLink className="h-3 w-3" /></a> : "—"}<div className="text-muted-foreground">{r.evidence_date || ""}</div></td>
                  <td className="p-2">{r.mailbox}<div className="text-muted-foreground">{r.mailbox_source || (r.verify_job_status ? `job: ${r.verify_job_status}` : "")}</div></td>
                  <td className="p-2">{r.review ? <><b>{r.review.decision}</b><div className="text-muted-foreground">{r.review.reason}</div></> : "—"}</td>
                  <td className="p-2">
                    {r.eligibility !== "excluded" ? (
                      <div className="flex flex-wrap gap-1">
                        <Button size="sm" className="h-11" disabled={busy} onClick={() => review(r, "approve")}>Approve</Button>
                        <Button size="sm" variant="outline" className="h-11" disabled={busy} onClick={() => review(r, "defer")}>Defer</Button>
                        <Button size="sm" variant="outline" className="h-11" disabled={busy} onClick={() => review(r, "reject")}>Reject</Button>
                      </div>
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {!rows.length ? <p className="p-4 text-center text-muted-foreground">Nothing here.</p> : null}
        </div>
      </section>

      {/* Verification */}
      <section className="rounded-xl border bg-card p-4">
        <h3 className="text-lg font-semibold">Mailbox checks</h3>
        <p className="text-sm text-muted-foreground">
          Only reviewer-approved, never-checked contacts with a working domain can join a job. Unknown and accept-all
          results are never re-checked automatically. Every submitted address counts against the approved number.
        </p>
        <div className="mt-2 text-sm">
          Ready: <b>{plan.ready_count}</b> · most credits: <b>{plan.max_credits}</b> · left out:{" "}
          {Object.entries(plan.skipped).map(([k, n]) => `${k.replace(/_/g, " ")} ${n}`).join(", ") || "none"}
        </div>
        {plan.ready.length ? (
          <div className="mt-3 space-y-1">
            {plan.ready.map((r) => (
              <label key={r.contact_id} className="flex min-h-11 items-center gap-2">
                <input type="checkbox" className="h-5 w-5" checked={!!pick[r.contact_id]}
                  onChange={(e) => setPick({ ...pick, [r.contact_id]: e.target.checked })} />{r.email}
              </label>
            ))}
            <Button className="mt-2 h-11" disabled={busy || !chosen.length || !!halted}
              onClick={() => void act(() => sourcingApi.createJob({ contact_ids: chosen, credit_cap: chosen.length }), "Job authorized (nothing sent)")}>
              Authorize a check of {chosen.length} address{chosen.length === 1 ? "" : "es"}
            </Button>
          </div>
        ) : null}

        <div className="mt-4 space-y-3">
          {jobs.map((j) => (
            <div key={j.id} className="rounded-lg border p-3 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <b>{j.status}</b><span>· {j.member_count} addresses · cap {j.credit_cap} · charged {j.credits_charged}
                  {j.credits_refunded ? ` (Bulko refunded ${j.credits_refunded})` : ""}</span>
                {j.provider_job_id ? <span className="rounded bg-slate-100 px-2">{j.provider_job_id}</span> : null}
                <span className="text-muted-foreground">authorized by {j.authorized_by} {j.authorized_at.slice(0, 16)}</span>
              </div>
              {j.last_error ? <div className="text-amber-800">{j.last_error}</div> : null}
              {Object.keys(j.result_counts).length ? <div>Results: {Object.entries(j.result_counts).map(([k, n]) => `${k} ${n}`).join(", ")}</div> : null}
              <div className="mt-2 flex flex-wrap gap-2">
                {j.status === "authorized" ? <>
                  <Button size="sm" variant="outline" className="h-11" onClick={async () => {
                    try {
                      const csv = await sourcingApi.uploadCsv(j.id);
                      const a = document.createElement("a");
                      a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv" }));
                      a.download = `hoa-verify-${j.id.slice(0, 8)}.csv`; a.click();
                    } catch (e) { toast.error(errMessage(e, "No file")); }
                  }}>Download upload file</Button>
                  <Button size="sm" variant="outline" className="h-11" disabled={busy} onClick={() => {
                    const id = window.prompt("You uploaded this file to the Bulko dashboard. Bulko job id (vj_…):");
                    if (id) void act(() => sourcingApi.manualSubmitted(j.id, id.trim()), "Marked submitted");
                  }}>I uploaded it to Bulko</Button>
                  {f.verify_live ? <Button size="sm" className="h-11" disabled={busy || !!halted}
                    onClick={() => void act(() => sourcingApi.submitJob(j.id), "Submitted to Bulko")}>Submit by API</Button> : null}
                  <Button size="sm" variant="outline" className="h-11" disabled={busy} onClick={() => {
                    const why = window.prompt("Cancel this job (never submitted). Why?");
                    if (why) void act(() => sourcingApi.cancelJob(j.id, why), "Cancelled");
                  }}>Cancel</Button>
                </> : null}
                {j.status === "submitted" && j.method === "dashboard_csv" ? (
                  <label className="inline-flex h-11 cursor-pointer items-center rounded-md border px-3">
                    Upload Bulko results file
                    <input type="file" accept=".csv,text/csv" className="hidden" onChange={async (e) => {
                      const file = e.target.files?.[0];
                      if (file) await act(async () => sourcingApi.resultsCsv(j.id, await file.text()), "Results applied");
                      e.target.value = "";
                    }} />
                  </label>
                ) : null}
                {f.verify_live && j.method === "api" && (j.status === "submitted" || j.status === "completed") ?
                  <Button size="sm" className="h-11" disabled={busy} onClick={() => void act(() => sourcingApi.pollJob(j.id), "Checked")}>Check status</Button> : null}
                {f.verify_live && j.status === "uncertain" ?
                  <Button size="sm" className="h-11" disabled={busy} onClick={() => void act(() => sourcingApi.reconcileJob(j.id), "Looked it up")}>Find it at Bulko</Button> : null}
              </div>
            </div>
          ))}
          {!jobs.length ? <p className="text-muted-foreground">No verification jobs yet.</p> : null}
        </div>

        <div className="mt-4 border-t pt-3 text-sm">
          {f.verify_live ? (
            <Button variant="outline" className="h-11" disabled={busy} onClick={() => void act(() => sourcingApi.verifyLive(false, ""), "Live verification off")}>
              Turn live verification off
            </Button>
          ) : (
            <Button variant="outline" className="h-11" disabled={busy} onClick={() => {
              const t = window.prompt(`Live Bulko calls (uses credits). Type exactly: ${LIVE}`);
              if (t) void act(() => sourcingApi.verifyLive(true, t), "Live verification on");
            }}>Turn live verification on…</Button>
          )}
        </div>
      </section>
    </div>
  );
}
