// HOA / Commercial (brief V2, 2026-12-19): association-owned wood fences in
// Greater Houston. Contacts are screened automatically (with a reason for
// every hold), commercial fit is asked only after a reply, and nobody gets an
// email unless Alan reviews and approves a batch. Nothing on this page sends
// an email: the send switches start off and the server has no sender.
import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import {
  Building2, ClipboardList, Compass, ExternalLink, Eye, KanbanSquare, Layers, Loader2, Mail, PauseCircle, RefreshCw,
  Search, ShieldCheck, Users, X,
} from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { HubHeader, type HubTab } from "@/components/HubHeader";
import { HoaSourcingPanel } from "@/components/HoaSourcingPanel";
import {
  getCurrentUser, hoaApi, type HoaAssociation, type HoaAssociationDetail, type HoaBatch, type HoaContact,
  type HoaOpportunity, type HoaOrg, type HoaPreview, type HoaSummary, type HoaTask,
} from "@/lib/api";
import { cn, errMessage } from "@/lib/utils";

type Tab = "overview" | "communities" | "discovery" | "companies" | "contacts" | "sourcing" | "batches" | "tasks" | "pipeline" | "outreach";
const TABS: HubTab<Tab>[] = [
  { key: "overview", label: "Overview", icon: ShieldCheck, hint: "Counts, holds, planning" },
  { key: "communities", label: "Communities", icon: Building2, hint: "The registry, screened" },
  { key: "discovery", label: "Discovery", icon: Compass, hint: "Communities still needing a contact" },
  { key: "companies", label: "Management companies", icon: Users, hint: "One conversation per company" },
  { key: "contacts", label: "Contacts", icon: Mail, hint: "Eligible, held or excluded, with the reason" },
  { key: "sourcing", label: "Sourcing", icon: Search, hint: "Review, mailbox checks, exceptions" },
  { key: "batches", label: "Batches", icon: Layers, hint: "Pilot first, Alan reviews every contact" },
  { key: "tasks", label: "Tasks", icon: ClipboardList, hint: "Replies first" },
  { key: "pipeline", label: "Pipeline", icon: KanbanSquare, hint: "Only after a reply" },
  { key: "outreach", label: "Outreach", icon: Eye, hint: "Switches, limits, replies, opt-outs" },
];
const NOTE: Record<Tab, string> = {
  overview: "Every number is counted from the records. The money line is planning arithmetic, not a forecast.",
  communities: "Commercial fit is not asked before outreach. It is checked only after someone replies.",
  discovery: "Contacts come only from allowed public business sources, with the page and date. Never guessed.",
  companies: "A manager of many HOAs gets one conversation, unless Alan says the managers work on their own.",
  contacts: "Screening is automatic. Every hold or exclusion says why, and most holds can be fixed here.",
  sourcing: "People act only on exceptions and approvals. Nothing here sends email or enrolls anyone; live Bulko checks need Alan's typed OK.",
  batches: "Pilot: 10–15 contacts. Alan checks each one, then types the approval. Enrolling still sends nothing while the switches are off.",
  tasks: "A positive reply is answered within one business day, by a person.",
  pipeline: "Opened after a real conversation. Values stay empty until quoted.",
  outreach: "Sending is OFF. Daily limits, a risk pause and the sender checks all apply before any email could go.",
};

const STAGE_LABEL: Record<string, string> = {
  imported: "Imported", contact_discovery: "Needs a contact", eligibility_checked: "Screened", eligible: "Eligible",
  held: "Held", approved_batch: "In an approved batch", outreach: "Outreach", responded: "Responded",
  commercial_qualification: "Commercial qualification", walkthrough_scheduled: "Walkthrough scheduled",
  proposal_sent: "Proposal sent", board_decision: "Board decision", won: "Won", lost: "Lost", nurture: "Nurture",
  // V1 names, in case an old row is still around
  research: "Research", qualified: "Qualified", approved_for_outreach: "Approved for outreach",
};
const OPP_STAGES = ["commercial_qualification", "walkthrough_scheduled", "proposal_sent", "board_decision", "won", "lost", "nurture"];
const REASON_LABEL: Record<string, string> = {
  routing_only_mailbox: "Routing-only inbox (webmaster, service desk, payments, compliance)",
  suppressed: "Opted out, bounced, complained or do-not-contact",
  invalid_email_syntax: "Email address is not valid",
  domain_cannot_receive_mail: "Email domain has no mail server",
  marked_wrong_or_stale: "Marked wrong person or out of date",
  management_company_existing_client: "Management company is an existing client",
  active_opportunity: "Already in an active opportunity",
  no_published_email: "No published professional email",
  domain_not_checked: "Email domain not checked yet",
  domain_check_failed: "Email domain check failed",
  source_needs_corroboration: "Old certificate or secondary source: needs a current official source",
  company_contact_needs_role_review: "Directory listing: needs a current company page for the role",
  no_allowed_source: "No allowed source on file",
  shared_inbox_needs_reason: "Shared inbox: needs Alan's reason",
  name_does_not_match_email: "Email does not match the listed name",
  residential_overlap_review: "Also a residential customer or lead",
  all_linked_communities_held: "Every linked community is held",
  community_existing_client: "Community: existing client",
  community_no_fit: "Community: known no-fit",
  community_closed_after_reply: "Community: closed after a reply",
  community_active_opportunity: "Community: active opportunity",
  community_in_conversation: "Community: already in a conversation",
  community_geography_review: "Community: geography needs a check",
  community_commercial_review: "Community: commercial property",
  community_do_not_contact: "Community: do not contact",
  community_disqualified_non_wood: "Community: not wood",
  community_material_transition: "Community: changing fence material",
  community_stain_policy: "Community: stain policy to check",
  community_vendor_only: "Community: vendor portal only",
  community_ownership_unknown: "Community: fence ownership unknown",
  no_eligible_contact: "No eligible contact yet",
  no_fit_after_reply: "No fit (after a reply)",
  no_interest: "No interest (after a reply)",
};
const reasonLabel = (r: string) => REASON_LABEL[r] || r.replace(/_/g, " ");
const SOURCE_KINDS: [string, string][] = [
  ["official_association_site", "The HOA's own website"],
  ["management_company_community_page", "Management company's page for this community"],
  ["published_business_contact_page", "Published business contact page"],
  ["vendor_inquiry_channel", "Vendor inquiry page"],
];
const CAMPAIGN_LABEL: Record<string, string> = { A_community_manager: "A · community manager", B_mgmt_company: "B · management company", A: "A · community manager", B: "B · management company" };
const campaignKey = (c: HoaContact) => (c.suggested_campaign === "B" || c.suggested_campaign === "B_mgmt_company" ? "B_mgmt_company" : "A_community_manager");
const TIER_TONE: Record<string, string> = {
  A: "bg-emerald-600 text-white", B: "bg-sky-600 text-white", C: "bg-slate-200 text-slate-800",
  hold: "bg-amber-200 text-amber-900", "": "bg-muted text-muted-foreground",
};
const ELIG_TONE: Record<string, string> = {
  eligible: "bg-emerald-600 text-white", held: "bg-amber-200 text-amber-900", excluded: "bg-red-100 text-red-900",
  unchecked: "bg-slate-100", unknown: "bg-slate-100",
};
const KIND_LABEL: Record<string, string> = { named_person: "Person", generic: "Shared inbox", routing_only: "Routing only (never)", "": "No email" };
const PURPOSE_LABEL: Record<string, string> = {
  named_professional: "Named professional", manager_role_mailbox: "Manager inbox", vendor_inquiry_channel: "Vendor inquiry inbox",
  shared_inbox: "Shared inbox", routing_only: "Routing only",
};
const isAdmin = () => getCurrentUser()?.role === "admin";
const money = (c: number | null | undefined) => (c == null ? "—" : `$${(c / 100).toLocaleString()}`);
const day = (iso: string) => (iso ? new Date(iso).toLocaleDateString() : "");
const today = () => new Date().toISOString().slice(0, 10);
// The server answers "409: {"detail": ...}"; show the reasons in plain words.
const blockedMsg = (e: unknown, fallback: string) => {
  const raw = errMessage(e, fallback);
  const m = raw.match(/^\d{3}: (.*)$/s);
  if (!m) return raw;
  try {
    const d = (JSON.parse(m[1]) as { detail?: string | { blocked?: string[] } }).detail;
    if (typeof d === "string") return d;
    if (d?.blocked?.length) return d.blocked.join(" · ");
  } catch { /* not JSON */ }
  return m[1] || fallback;
};

function Pill({ children, className }: { children: React.ReactNode; className?: string }) {
  return <span className={cn("inline-flex items-center rounded-full px-2 py-0.5 text-xs font-semibold", className)}>{children}</span>;
}

function Tile({ label, value, sub }: { label: string; value: React.ReactNode; sub?: string }) {
  return (
    <div className="rounded-xl border bg-card p-4">
      <div className="text-sm text-muted-foreground">{label}</div>
      <div className="mt-1 text-2xl font-bold tabular-nums">{value}</div>
      {sub ? <div className="mt-1 text-xs text-muted-foreground">{sub}</div> : null}
    </div>
  );
}

function Field({ label, value, onSave, type = "text", disabled }: {
  label: string; value: string | number | null; onSave: (v: string) => void; type?: string; disabled?: boolean;
}) {
  const [v, setV] = useState(value == null ? "" : String(value));
  useEffect(() => setV(value == null ? "" : String(value)), [value]);
  return (
    <label className="block text-sm">
      <span className="text-muted-foreground">{label}</span>
      <input type={type} value={v} disabled={disabled} onChange={(e) => setV(e.target.value)}
        onBlur={() => { if (v !== (value == null ? "" : String(value))) onSave(v); }}
        className="mt-1 h-11 w-full rounded-md border bg-background px-3 text-[15px]" />
    </label>
  );
}

function Select({ label, value, options, onChange, disabled }: {
  label: string; value: string; options: [string, string][]; onChange: (v: string) => void; disabled?: boolean;
}) {
  return (
    <label className="block text-sm">
      <span className="text-muted-foreground">{label}</span>
      <select value={value} disabled={disabled} onChange={(e) => onChange(e.target.value)}
        className="mt-1 h-11 w-full rounded-md border bg-background px-2 text-[15px]">
        {options.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
      </select>
    </label>
  );
}

function Blocks({ items, tone = "amber" }: { items: string[]; tone?: "amber" | "red" }) {
  if (!items.length) return null;
  return (
    <ul className={cn("space-y-1 rounded-lg p-3 text-sm", tone === "red" ? "bg-red-50 text-red-900" : "bg-amber-50 text-amber-900")}>
      {items.map((b) => <li key={b}>• {b}</li>)}
    </ul>
  );
}

// Typed confirmation: the button only works once the exact words are typed.
function ConfirmBox({ phrase, button, onConfirm, variant = "default" }: {
  phrase: string; button: string; onConfirm: (typed: string) => Promise<void> | void; variant?: "default" | "destructive";
}) {
  const [v, setV] = useState("");
  const [busy, setBusy] = useState(false);
  return (
    <div className="mt-2 grid gap-2 md:grid-cols-[1fr_auto]">
      <input value={v} onChange={(e) => setV(e.target.value)} placeholder={`Type: ${phrase}`}
        className="h-11 rounded-md border bg-background px-3 text-[15px]" />
      <Button variant={variant} className="h-11" disabled={busy || v.trim() !== phrase}
        onClick={async () => { setBusy(true); try { await onConfirm(v.trim()); setV(""); } finally { setBusy(false); } }}>
        {busy ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : null}{button}
      </Button>
    </div>
  );
}

function Reasons({ c }: { c: HoaContact }) {
  const codes = c.reason_codes?.length ? c.reason_codes : [];
  if (!codes.length) return null;
  return <Blocks tone={c.eligibility === "excluded" ? "red" : "amber"} items={codes.map(reasonLabel)} />;
}

// ── Overview ─────────────────────────────────────────────────────────────

function ReasonList({ title, counts }: { title: string; counts: Record<string, number> }) {
  const rows = Object.entries(counts).sort((a, b) => b[1] - a[1]);
  return (
    <div className="rounded-xl border bg-card p-4 text-sm">
      <div className="font-semibold">{title}</div>
      {rows.length ? (
        <ul className="mt-2 space-y-1">
          {rows.map(([k, v]) => <li key={k} className="flex justify-between gap-3"><span>{reasonLabel(k)}</span><b className="tabular-nums">{v}</b></li>)}
        </ul>
      ) : <div className="mt-1 text-muted-foreground">None.</div>}
    </div>
  );
}

function Overview({ s, side }: { s: HoaSummary; side: Awaited<ReturnType<typeof hoaApi.sideResearch>> }) {
  const m = s.metrics;
  const pl = s.planning;
  const p = s.by_priority;
  const st = m.communities_by_stage || {};
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Tile label="Registry records" value={m.registry_rows.toLocaleString()} sub={`${s.source_historical_only} kept from older exports`} />
        <Tile label="Communities (provisional)" value={m.provisional_associations.toLocaleString()} sub={`${s.provisional_groups} need a duplicate check`} />
        <Tile label="Communities by priority: P1 · P2 · P3" value={`${p.P1_core_city || 0} · ${p.P2_county_match || 0} · ${p.P3_geography_review || 0}`}
          sub={`${p.exclude_commercial_review || 0} commercial held · ${p.existing_client_check || 0} existing-client check`} />
        <Tile label="Management companies" value={m.management_orgs} sub={`${m.communities_with_a_contact} communities have a contact`} />
        <Tile label="Professional contacts" value={m.professional_contacts} sub={`${m.unique_emails} unique emails · ${m.unique_valid_emails} valid with a mail server`} />
        <Tile label="Eligible · held · excluded" value={`${m.channel_eligible} · ${m.held} · ${m.excluded}`} sub="People, counted once each" />
        <Tile label="Communities: eligible · held · need a contact" value={`${st.eligible || 0} · ${st.held || 0} · ${(st.contact_discovery || 0).toLocaleString()}`} />
        <Tile label="In an approved batch" value={m.batch_approved} sub={`${s.open_tasks} open tasks`} />
      </div>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Tile label="Emails sent (first touches)" value={`${m.sent} (${m.first_touches_sent})`} sub={`${m.delivered} delivered · ${m.bounced} bounced`} />
        <Tile label="Replies (positive)" value={`${m.replies} (${m.positive_replies})`} sub={`${m.opted_out} opted out · ${m.complaints} complaints`} />
        <Tile label="Qualified · walkthroughs · proposals" value={`${m.commercial_qualifications} · ${m.walkthroughs} · ${m.proposals}`} />
        <Tile label="Won (actual)" value={m.wins} sub={money(m.revenue_cents)} />
      </div>
      <div className="rounded-xl border bg-card p-4">
        <div className="font-semibold">Sending</div>
        <div className="mt-2 flex flex-wrap gap-2 text-sm">
          <Pill className={s.switches.campaign_on ? "bg-emerald-600 text-white" : "bg-slate-200"}>Campaign {s.switches.campaign_on ? "ON" : "OFF"}</Pill>
          <Pill className={s.switches.sender_on ? "bg-emerald-600 text-white" : "bg-slate-200"}>Sender {s.switches.sender_on ? "ON" : "OFF"}</Pill>
          <Pill className={s.switches.dry_run ? "bg-amber-200 text-amber-900" : "bg-slate-200"}>Dry run {s.switches.dry_run ? "ON" : "OFF"}</Pill>
          <Pill className={s.switches.transport_ready ? "bg-emerald-600 text-white" : "bg-red-100 text-red-900"}>
            {s.switches.transport_ready ? `Sender: ${s.switches.transport}` : "No sender set up"}</Pill>
          <Pill className="bg-slate-200">{s.switches.caps.label}: {s.switches.caps.first} first emails · {s.switches.caps.total} total a day</Pill>
          {s.switches.pause_reason ? <Pill className="bg-red-600 text-white">Paused: {s.switches.pause_reason}</Pill> : null}
        </div>
        {s.global_blocks.length ? <div className="mt-3"><Blocks tone="red" items={s.global_blocks} /></div> : null}
      </div>
      <div className="grid gap-3 md:grid-cols-2">
        <ReasonList title="Why contacts are held (fixable)" counts={m.held_by_reason} />
        <ReasonList title="Why contacts are excluded" counts={m.excluded_by_reason} />
      </div>
      <div className="rounded-xl border bg-card p-4 text-sm">
        <div className="font-semibold">Planning arithmetic (not a forecast)</div>
        <p className="mt-1 text-muted-foreground">
          ${pl.average_contract.toLocaleString()} average × {pl.wins_needed} wins = ${pl.goal.toLocaleString()} a year.
          At an assumed {Math.round(pl.assumed_close_rate * 100)}% proposal-to-win rate that is {pl.proposals_needed} proposals a year.
          {" "}{pl.eligible_unique_contacts} eligible people at {pl.first_touches_per_day} first emails a day = {pl.business_days_for_first_touches} business days,
          plus {pl.plus_follow_up_business_days} business days of follow-ups. {pl.note}
        </p>
      </div>
      <div className="rounded-xl border bg-card p-4">
        <div className="font-semibold">Imports</div>
        <ul className="mt-2 space-y-1 text-sm">
          {s.imports.map((r, i) => (
            <li key={i}><b>{r.kind}</b>{r.dry_run ? " (dry run)" : ""} · {day(r.at)} · {Object.entries(r.counts).filter(([, v]) => typeof v === "number").map(([k, v]) => `${k.replace(/_/g, " ")} ${v}`).join(" · ")}</li>
          ))}
        </ul>
      </div>
      {side.length ? (
        <div className="rounded-xl border border-dashed bg-card p-4 text-sm">
          <div className="font-semibold">Separate research (never in HOA campaigns)</div>
          {side.map((r) => (
            <div key={r.id} className="mt-2">
              <b>{r.name}</b> · historical {money(r.historical_amount_cents)} · {r.note}
              <div className="mt-1 flex flex-wrap gap-3">{r.source_urls.map((u) => <a key={u} href={u} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-sky-700 underline">source <ExternalLink className="h-3 w-3" /></a>)}</div>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}

// ── Communities ──────────────────────────────────────────────────────────

const CHECKLIST: [string, string][] = [
  ["physical", "Local physical community confirmed"], ["hoa_wood", "HOA-controlled wood fence (or a scoped repair)"],
  ["owner", "Who owns and pays confirmed"], ["stain", "Approved stain / finish known"], ["need", "Real need or upcoming budget"],
  ["vendor_route", "Vendor onboarding route known"], ["incumbent", "Current vendor (if known)"],
];
const HOLD_OPTS: [string, string][] = [
  ["", "All"], ["none", "No hold"], ["no_eligible_contact", "No eligible contact"],
  ["community_geography_review", "Geography check"], ["community_commercial_review", "Commercial"],
  ["community_existing_client", "Existing client"], ["community_material_transition", "Material change"],
  ["community_stain_policy", "Stain policy"], ["no_fit_after_reply", "No fit (after reply)"],
];

function CommunityRow({ a, onOpen }: { a: HoaAssociation; onOpen: (id: string) => void }) {
  return (
    <button type="button" onClick={() => onOpen(a.id)} className="flex w-full items-start gap-3 p-3 text-left hover:bg-muted/50">
      <Pill className={cn("mt-0.5 w-12 justify-center", TIER_TONE[a.tier] || TIER_TONE[""])}>{a.tier || "—"}</Pill>
      <div className="min-w-0 flex-1">
        <div className="font-semibold">{a.display_name || a.legal_name}</div>
        <div className="text-sm text-muted-foreground">
          {a.city}{a.county ? ` · ${a.county}` : ""} · {a.priority.replace(/_/g, " ")}{a.org_name ? ` · ${a.org_name}` : ""}
        </div>
        <div className="mt-1 flex flex-wrap gap-1">
          <Pill className={a.status === "eligible" ? "bg-emerald-600 text-white" : a.status === "held" ? "bg-amber-200 text-amber-900" : "bg-slate-100"}>
            {STAGE_LABEL[a.status] || a.status}</Pill>
          {a.hold_reason ? <Pill className="bg-amber-100 text-amber-900">{reasonLabel(a.hold_reason)}</Pill> : null}
          {a.commercial_fit !== "unknown" ? <Pill className={a.commercial_fit === "confirmed" ? "bg-emerald-50 text-emerald-900" : "bg-red-50 text-red-900"}>fit {a.commercial_fit.replace(/_/g, " ")}</Pill> : null}
          {a.marker ? <Pill className="bg-amber-100 text-amber-900">{a.marker.replace(/_/g, " ")}</Pill> : null}
          {a.dedupe_status === "provisional_group" ? <Pill className="bg-violet-100 text-violet-900">{a.possible_duplicate_count} certificates: check duplicates</Pill> : null}
        </div>
      </div>
    </button>
  );
}

function Communities({ orgs, onOpen }: { orgs: HoaOrg[]; onOpen: (id: string) => void }) {
  const [f, setF] = useState<Record<string, string>>({ tier: "", priority: "", status: "", marker: "", has_contact: "", eligibility: "", fit: "", hold: "" });
  const [q, setQ] = useState("");
  const [rows, setRows] = useState<HoaAssociation[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(0);
  const [loading, setLoading] = useState(false);
  const load = useCallback(async () => {
    setLoading(true);
    try {
      const r = await hoaApi.associations({ ...f, q, limit: 50, offset: page * 50 });
      setRows(r.rows); setTotal(r.total);
    } catch (e) { toast.error(errMessage(e, "Couldn't load communities")); }
    finally { setLoading(false); }
  }, [f, q, page]);
  useEffect(() => { void load(); }, [load]);
  const set = (k: string) => (v: string) => { setPage(0); setF((o) => ({ ...o, [k]: v })); };
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-2 gap-2 md:grid-cols-6">
        <label className="col-span-2 block text-sm">
          <span className="text-muted-foreground">Search</span>
          <div className="mt-1 flex h-11 items-center rounded-md border bg-background px-2">
            <Search className="h-4 w-4 text-muted-foreground" />
            <input value={q} onChange={(e) => { setPage(0); setQ(e.target.value); }} placeholder="Name or city" className="h-full flex-1 bg-transparent px-2 text-[15px] outline-none" />
          </div>
        </label>
        <Select label="Stage" value={f.status} onChange={set("status")} options={[["", "All"], ...Object.entries(STAGE_LABEL).filter(([k]) => !["research", "qualified", "approved_for_outreach"].includes(k))]} />
        <Select label="Contact eligibility" value={f.eligibility} onChange={set("eligibility")} options={[["", "All"], ["eligible", "Eligible"], ["held", "Held"], ["unknown", "Not screened / no contact"]]} />
        <Select label="Hold reason" value={f.hold} onChange={set("hold")} options={HOLD_OPTS} />
        <Select label="Commercial fit" value={f.fit} onChange={set("fit")} options={[["", "All"], ["unknown", "Unknown (normal before a reply)"], ["confirmed", "Confirmed"], ["no_fit", "No fit"]]} />
        <Select label="Priority" value={f.priority} onChange={set("priority")} options={[["", "All"], ["P1_core_city", "P1 core city"], ["P2_county_match", "P2 county"], ["P3_geography_review", "P3 geography check"], ["exclude_commercial_review", "Commercial (held)"], ["existing_client_check", "Existing client check"]]} />
        <Select label="Tier" value={f.tier} onChange={set("tier")} options={[["", "All"], ["A", "A"], ["B", "B"], ["C", "C"], ["hold", "Held"], ["none", "Not researched"]]} />
        <Select label="Management co." value={f.org || ""} onChange={set("org")} options={[["", "All"], ...orgs.map((o) => [o.id, o.name] as [string, string])]} />
        <Select label="Marker" value={f.marker} onChange={set("marker")} options={[["", "All"], ["none", "None"], ["material_transition", "Material change"], ["stain_policy", "Stain policy"], ["commercial_review", "Commercial"], ["existing_customer", "Existing customer"], ["do_not_contact", "Do not contact"], ["disqualified_non_wood", "Not wood"], ["vendor_only", "Vendor only"], ["ownership_unknown", "Ownership unknown"]]} />
        <Select label="Has a contact" value={f.has_contact} onChange={set("has_contact")} options={[["", "Either"], ["1", "Yes"]]} />
        <Field label="County" value={f.county || ""} onSave={set("county")} />
      </div>
      <div className="flex items-center justify-between text-sm text-muted-foreground">
        <span>{total.toLocaleString()} communities {loading ? <Loader2 className="ml-1 inline h-4 w-4 animate-spin" /> : null}</span>
        <span className="flex gap-2">
          <Button variant="outline" size="sm" disabled={page === 0} onClick={() => setPage(page - 1)}>Back</Button>
          <Button variant="outline" size="sm" disabled={(page + 1) * 50 >= total} onClick={() => setPage(page + 1)}>Next</Button>
        </span>
      </div>
      <div className="divide-y rounded-xl border bg-card">
        {rows.map((a) => <CommunityRow key={a.id} a={a} onOpen={onOpen} />)}
      </div>
    </div>
  );
}

function QualifyForm({ id, onDone }: { id: string; onDone: () => void }) {
  const [v, setV] = useState({ outcome: "qualified", controls_wood: "", scope: "", timing: "", decision_maker: "", assessment_useful: "", note: "" });
  const set = (k: keyof typeof v) => (e: React.ChangeEvent<HTMLInputElement>) => setV({ ...v, [k]: e.target.value });
  return (
    <div className="mt-2 space-y-2 rounded-lg border p-3">
      <Select label="What the reply told us" value={v.outcome} onChange={(outcome) => setV({ ...v, outcome })}
        options={[["qualified", "Good fit: book a walkthrough"], ["needs_follow_up", "Needs a follow-up question"], ["no_fit", "No fit (no wood, not theirs)"], ["no_interest", "Not interested now (nurture)"]]} />
      <div className="grid gap-2 md:grid-cols-2">
        {([["controls_wood", "Do they control a wood fence?"], ["scope", "Rough scope (sections, length)"], ["timing", "Timing / budget cycle"],
          ["decision_maker", "Who decides (board, manager)"], ["assessment_useful", "Would a free assessment help?"], ["note", "Notes"]] as [keyof typeof v, string][]).map(([k, l]) => (
          <label key={k} className="block text-sm"><span className="text-muted-foreground">{l}</span>
            <input value={v[k]} onChange={set(k)} className="mt-1 h-11 w-full rounded-md border bg-background px-3 text-[15px]" /></label>
        ))}
      </div>
      <Button className="h-11" onClick={async () => {
        try { await hoaApi.qualify(id, v); toast.success("Saved"); onDone(); }
        catch (e) { toast.error(blockedMsg(e, "Not saved")); }
      }}>Save the qualification</Button>
    </div>
  );
}

function CommunityPanel({ id, onClose, onPreview }: { id: string; onClose: () => void; onPreview: (c: HoaContact, a: HoaAssociation, custom?: { subject: string; body: string }) => void }) {
  const [d, setD] = useState<HoaAssociationDetail | null>(null);
  const load = useCallback(async () => {
    try { setD(await hoaApi.association(id)); } catch (e) { toast.error(errMessage(e, "Couldn't load")); }
  }, [id]);
  useEffect(() => { void load(); }, [load]);
  const save = async (body: Parameters<typeof hoaApi.patchAssociation>[1]) => {
    try { await hoaApi.patchAssociation(id, body); await load(); toast.success("Saved"); }
    catch (e) { toast.error(blockedMsg(e, "Not saved")); }
  };
  const [ev, setEv] = useState({ url: "", note: "" });
  if (!d) return <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40"><Loader2 className="h-8 w-8 animate-spin text-white" /></div>;
  const a = d.association;
  const inPipeline = OPP_STAGES.includes(a.status);
  const canQualify = ["responded", "commercial_qualification"].includes(a.status);
  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/40" onClick={onClose}>
      <div className="h-full w-full max-w-3xl overflow-y-auto bg-background p-4 shadow-xl md:p-6" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-start gap-3">
          <div className="min-w-0 flex-1">
            <div className="text-xl font-bold">{a.display_name || a.legal_name}</div>
            <div className="text-sm text-muted-foreground">{a.legal_name} · {a.city} · {a.county || "county unknown"}</div>
            <div className="mt-1 flex flex-wrap gap-1">
              <Pill className="bg-slate-100">{STAGE_LABEL[a.status] || a.status}</Pill>
              <Pill className={ELIG_TONE[a.contact_eligibility] || "bg-slate-100"}>contact {a.contact_eligibility}</Pill>
              <Pill className="bg-slate-100">fit {a.commercial_fit.replace(/_/g, " ")}</Pill>
            </div>
          </div>
          <Button variant="outline" size="icon" className="h-11 w-11" onClick={onClose} aria-label="Close"><X className="h-5 w-5" /></Button>
        </div>
        {a.conflict_flag ? <div className="mt-3"><Blocks tone="red" items={[`Conflict with the certificate: ${a.conflict_flag}`]} /></div> : null}
        {d.community_holds.length ? <div className="mt-3"><Blocks items={d.community_holds.map(reasonLabel)} /></div> : null}
        {a.geography_status === "city_zip_fallback_review" ? (
          <div className="mt-3 rounded-lg border border-orange-300 bg-orange-50 p-3 text-sm">
            The county came from the manager's mailing city or ZIP, so it may not be where the community is.
            <Button variant="outline" className="ml-0 mt-2 h-11 md:ml-3 md:mt-0" onClick={() => save({ geography_status: "confirmed" })}>It's in our area: confirm</Button>
          </div>
        ) : null}

        {canQualify ? (
          <>
            <h3 className="mt-6 font-semibold">They replied: commercial qualification</h3>
            <QualifyForm id={a.id} onDone={() => void load()} />
          </>
        ) : null}

        <div className="mt-4 grid gap-3 md:grid-cols-3">
          {inPipeline ? (
            <Select label="Stage" value={a.status} onChange={(v) => save({ status: v })}
              options={d.stages.filter((s) => !d.system_stages.includes(s) || s === a.status).map((s) => [s, STAGE_LABEL[s] || s] as [string, string])} />
          ) : null}
          <Select label="Tier" value={a.tier} onChange={(v) => save({ tier: v })} options={[["", "Not researched"], ["A", "A"], ["B", "B"], ["C", "C"], ["hold", "Held"]]} />
          <Select label="Marker" value={a.marker} onChange={(v) => save({ marker: v })} options={d.markers.map((m) => [m, m ? m.replace(/_/g, " ") : "None"] as [string, string])} />
          <Field label="Name used in emails" value={a.display_name} onSave={(v) => save({ display_name: v })} />
          <Field label="Physical address (verified)" value={a.physical_address} onSave={(v) => save({ physical_address: v })} />
          <Field label="Assigned VA" value={a.assigned_va} onSave={(v) => save({ assigned_va: v })} />
          <Field label="Fence material" value={a.fence_material} onSave={(v) => save({ fence_material: v })} />
          <Field label="Who owns / pays" value={a.fence_ownership} onSave={(v) => save({ fence_ownership: v })} />
          <Field label="Condition" value={a.fence_condition} onSave={(v) => save({ fence_condition: v })} />
          <Field label="Linear feet (measured or documented)" type="number" value={a.linear_ft} onSave={(v) => save({ linear_ft: v ? Number(v) : null })} />
          <Field label="Where the footage came from" value={a.linear_ft_source} onSave={(v) => save({ linear_ft_source: v })} />
          <Field label="Approved stain / finish" value={a.stain_requirements} onSave={(v) => save({ stain_requirements: v })} />
          <Field label="Current vendor" value={a.current_vendor} onSave={(v) => save({ current_vendor: v })} />
          <Field label="Bid / board cycle" value={a.bid_cycle} onSave={(v) => save({ bid_cycle: v })} />
          <Field label="Next review" type="date" value={a.next_review_at} onSave={(v) => save({ next_review_at: v })} />
        </div>
        <div className="mt-3"><Field label="Next action" value={a.next_action} onSave={(v) => save({ next_action: v })} /></div>
        <p className="mt-2 text-xs text-muted-foreground">These details are filled in after a conversation. They are never required before the first email.</p>

        <h3 className="mt-6 font-semibold">What we learned (after a reply)</h3>
        <div className="mt-2 grid gap-1 md:grid-cols-2">
          {CHECKLIST.map(([k, l]) => (
            <label key={k} className="flex min-h-11 items-center gap-3 rounded-md px-2 hover:bg-muted/50">
              <input type="checkbox" className="h-5 w-5" checked={!!a.checklist[k]} onChange={(e) => save({ checklist: { ...a.checklist, [k]: e.target.checked } })} />
              <span className="text-[15px]">{l}</span>
            </label>
          ))}
        </div>

        <h3 className="mt-6 font-semibold">Evidence</h3>
        <ul className="mt-2 space-y-2 text-sm">
          {a.evidence.map((e, i) => (
            <li key={i} className="rounded-md bg-muted/50 p-2">
              {e.note}{e.url ? <> · <a href={e.url} target="_blank" rel="noreferrer" className="text-sky-700 underline">source</a></> : null}
              <span className="text-muted-foreground"> · {e.source} {e.date}</span>
            </li>
          ))}
        </ul>
        <div className="mt-2 grid gap-2 md:grid-cols-[1fr_1fr_auto]">
          <input value={ev.url} onChange={(e) => setEv({ ...ev, url: e.target.value })} placeholder="Source link" className="h-11 rounded-md border px-3" />
          <input value={ev.note} onChange={(e) => setEv({ ...ev, note: e.target.value })} placeholder="What it shows" className="h-11 rounded-md border px-3" />
          <Button className="h-11" onClick={() => { void save({ add_evidence: ev }); setEv({ url: "", note: "" }); }}>Add</Button>
        </div>

        <h3 className="mt-6 font-semibold">Contacts</h3>
        <div className="mt-2 space-y-2">
          {d.contacts.length ? d.contacts.map((c) => (
            <div key={c.id} className="rounded-lg border p-3 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <b>{c.name || c.email || "(no email published)"}</b>
                <Pill className={ELIG_TONE[c.eligibility] || "bg-slate-100"}>{c.eligibility}</Pill>
                <Pill className="bg-slate-100">{PURPOSE_LABEL[c.channel_purpose] || KIND_LABEL[c.mailbox_kind] || c.mailbox_kind}</Pill>
                {c.send_approved ? <Pill className="bg-emerald-600 text-white">in an approved batch</Pill> : null}
              </div>
              <div className="text-muted-foreground">{c.email} · {c.link.observed_role} · seen as "{c.link.observed_name || "—"}" · {c.source_type.replace(/_/g, " ")}</div>
              <div className="mt-2"><Reasons c={c} /></div>
              {c.email ? <Button variant="outline" size="sm" className="mt-2 h-10" onClick={() => onPreview(c, a)}>Preview campaign {campaignKey(c).startsWith("B") ? "B" : "A"}</Button> : null}
            </div>
          )) : <div className="text-sm text-muted-foreground">No contact yet. Add one from the Discovery tab, from an allowed source.</div>}
        </div>

        {d.drafts.map((dr) => {
          const c = d.contacts.find((x) => x.id === dr.contact_id);
          return (
            <div key={dr.id} className="mt-6 rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm">
              <div className="font-semibold">Reviewed first draft · can be used as email 1 in a batch</div>
              <div className="mt-1"><b>Subject:</b> {dr.subject}</div>
              <pre className="mt-1 whitespace-pre-wrap font-sans">{dr.body}</pre>
              <div className="mt-2 text-amber-900">{dr.notes}</div>
              {c ? <Button variant="outline" size="sm" className="mt-2 h-10" onClick={() => onPreview(c, a, { subject: dr.subject, body: dr.body })}>Preview with this as email 1</Button> : null}
            </div>
          );
        })}

        <h3 className="mt-6 font-semibold">Registry certificates</h3>
        <ul className="mt-2 space-y-2 text-sm">
          {d.sources.map((s) => (
            <li key={s.id} className="rounded-md bg-muted/50 p-2">
              <a href={s.certificate_url} target="_blank" rel="noreferrer" className="text-sky-700 underline">{s.association_name}</a>
              <div className="text-muted-foreground">
                {s.id} · {s.city_reported} {s.zip_reported} · county "{s.county_reported}" · {s.source_kind} {s.source_date}
                {s.historical_only ? " · not in the newest export" : ""}{s.review_flag ? ` · ${s.review_flag.replace(/_/g, " ")}` : ""}
              </div>
            </li>
          ))}
        </ul>
        <p className="mt-1 text-xs text-muted-foreground">The registry city/ZIP can be the manager's mailing address, not where the community is.</p>

        <h3 className="mt-6 font-semibold">Tasks</h3>
        <ul className="mt-2 space-y-1 text-sm">
          {d.tasks.length ? d.tasks.map((t) => <li key={t.id}>{t.status === "open" ? "○" : "✓"} {t.title}</li>) : <li className="text-muted-foreground">None.</li>}
        </ul>

        <h3 className="mt-6 font-semibold">Opportunity</h3>
        {d.opportunities.length ? d.opportunities.map((o) => <div key={o.id} className="text-sm">{STAGE_LABEL[o.stage] || o.stage} · quoted {money(o.quoted_value_cents)} · {o.next_action}</div>) : (
          <Button variant="outline" className="mt-2 h-11" onClick={async () => {
            try { await hoaApi.createOpportunity({ association_id: a.id, stage: "commercial_qualification" }); await load(); toast.success("Opportunity opened; any cold emails here stopped"); }
            catch (e) { toast.error(errMessage(e, "Couldn't open")); }
          }}>Open an opportunity (after a real conversation)</Button>
        )}
      </div>
    </div>
  );
}

// ── Discovery ────────────────────────────────────────────────────────────

function Discovery({ onOpen }: { onOpen: (id: string) => void }) {
  const [d, setD] = useState<Awaited<ReturnType<typeof hoaApi.discovery>> | null>(null);
  const [page, setPage] = useState(0);
  const blank = { association_id: "", email: "", name: "", role: "", phone: "", source_url: "", source_kind: "official_association_site",
    retrieved_at: today(), inquiry_evidence: "", email_seen_on_source: false, match_note: "" };
  const [f, setF] = useState(blank);
  const load = useCallback(async () => {
    try { setD(await hoaApi.discovery({ limit: 50, offset: page * 50 })); } catch (e) { toast.error(errMessage(e, "Couldn't load")); }
  }, [page]);
  useEffect(() => { void load(); }, [load]);
  if (!d) return <Loader2 className="h-6 w-6 animate-spin" />;
  const txt = (k: keyof typeof f, label: string, ph = "") => (
    <label className="block text-sm"><span className="text-muted-foreground">{label}</span>
      <input value={String(f[k])} placeholder={ph} onChange={(e) => setF({ ...f, [k]: e.target.value })} className="mt-1 h-11 w-full rounded-md border bg-background px-3 text-[15px]" /></label>
  );
  return (
    <div className="space-y-4">
      <div className={cn("rounded-xl border p-4 text-sm", d.automated ? "bg-emerald-50" : "bg-slate-50")}>
        <div className="font-semibold">{d.automated ? "Automated discovery is on" : "Automated discovery is off"}</div>
        <p className="mt-1">{d.why_off || `Adapters: ${d.adapters.join(", ")}`}</p>
        <p className="mt-1 text-muted-foreground">Allowed sources: {SOURCE_KINDS.map(([, l]) => l).join(" · ")}. Never: guessed addresses, resident lists, blocked pages or submitting forms.</p>
      </div>
      <div className="rounded-xl border bg-card p-4">
        <div className="font-semibold">Add a contact found on an allowed page</div>
        <div className="mt-2 grid gap-2 md:grid-cols-3">
          <Select label="Community" value={f.association_id} onChange={(association_id) => setF({ ...f, association_id })}
            options={[["", "Pick from the list below"], ...d.rows.map((a) => [a.id, a.display_name || a.legal_name] as [string, string])]} />
          {txt("email", "Email (exactly as shown on the page)")}
          {txt("name", "Name (if shown)")}
          {txt("role", "Role (e.g. Community Manager)")}
          {txt("phone", "Business phone (if shown)")}
          <Select label="Kind of page" value={f.source_kind} onChange={(source_kind) => setF({ ...f, source_kind })} options={SOURCE_KINDS} />
          {txt("source_url", "Page address", "https://")}
          {txt("retrieved_at", "Date read", "YYYY-MM-DD")}
          {txt("inquiry_evidence", "What on the page invites business contact", "e.g. 'Contact the manager' section")}
        </div>
        <label className="mt-2 flex min-h-11 items-center gap-3 text-[15px]">
          <input type="checkbox" className="h-5 w-5" checked={f.email_seen_on_source} onChange={(e) => setF({ ...f, email_seen_on_source: e.target.checked })} />
          I saw this exact email on that page (it is not guessed)
        </label>
        <Button className="mt-2 h-11" disabled={!f.association_id || !f.source_url || !f.inquiry_evidence || !f.email_seen_on_source} onClick={async () => {
          try { await hoaApi.addEvidence(f); toast.success("Added and screened"); setF(blank); void load(); }
          catch (e) { toast.error(blockedMsg(e, "Not added")); }
        }}>Add contact</Button>
      </div>
      <div className="flex items-center justify-between text-sm text-muted-foreground">
        <span>{d.total.toLocaleString()} communities need a contact (P1 first, held ones never shown)</span>
        <span className="flex gap-2">
          <Button variant="outline" size="sm" disabled={page === 0} onClick={() => setPage(page - 1)}>Back</Button>
          <Button variant="outline" size="sm" disabled={(page + 1) * 50 >= d.total} onClick={() => setPage(page + 1)}>Next</Button>
        </span>
      </div>
      <div className="divide-y rounded-xl border bg-card">
        {d.rows.map((a) => <CommunityRow key={a.id} a={a} onOpen={onOpen} />)}
      </div>
    </div>
  );
}

// ── Companies ────────────────────────────────────────────────────────────

function Companies({ orgs, reload }: { orgs: HoaOrg[]; reload: () => void }) {
  const [open, setOpen] = useState<string | null>(null);
  const [d, setD] = useState<Awaited<ReturnType<typeof hoaApi.org>> | null>(null);
  const loadOrg = useCallback((id: string) => hoaApi.org(id).then(setD).catch((e) => toast.error(errMessage(e, "Couldn't load"))), []);
  useEffect(() => { if (open) void loadOrg(open); }, [open, loadOrg]);
  const admin = isAdmin();
  const patch = async (id: string, body: Parameters<typeof hoaApi.patchOrg>[1]) => {
    try { await hoaApi.patchOrg(id, body); toast.success("Saved and re-screened"); reload(); void loadOrg(id); }
    catch (e) { toast.error(blockedMsg(e, "Not saved")); }
  };
  return (
    <div className="divide-y rounded-xl border bg-card">
      {orgs.map((o) => (
        <div key={o.id} className="p-3">
          <button type="button" className="flex w-full items-center gap-3 text-left" onClick={() => setOpen(open === o.id ? null : o.id)}>
            <Pill className={o.priority === "A" ? "bg-emerald-600 text-white" : o.priority === "B" ? "bg-sky-600 text-white" : "bg-slate-200"}>{o.priority || "—"}</Pill>
            <div className="min-w-0 flex-1">
              <div className="font-semibold">{o.name}</div>
              <div className="text-sm text-muted-foreground">
                {o.market || "market unknown"} · {o.communities} communities · {o.contacts} contacts
                {o.lock_contact_id ? " · in a conversation" : ""}{o.independent_managers_ok ? " · managers work on their own" : ""}
                {o.existing_client ? " · existing client" : ""}
              </div>
            </div>
          </button>
          {open === o.id && d?.org.id === o.id ? (
            <div className="mt-3 space-y-3">
              {admin ? (
                <div className="grid gap-2 md:grid-cols-3">
                  <label className="flex min-h-11 items-center gap-3 text-[15px]">
                    <input type="checkbox" className="h-5 w-5" checked={!!d.org.independent_managers_ok} onChange={(e) => patch(o.id, { independent_managers_ok: e.target.checked })} />
                    Its managers work on their own (separate conversations OK)
                  </label>
                  <label className="flex min-h-11 items-center gap-3 text-[15px]">
                    <input type="checkbox" className="h-5 w-5" checked={!!d.org.existing_client} onChange={(e) => patch(o.id, { existing_client: e.target.checked })} />
                    Existing client (no cold email)
                  </label>
                  <Field label="Vendor portal (a person applies by hand)" value={d.org.vendor_onboarding_url} onSave={(v) => patch(o.id, { vendor_onboarding_url: v })} />
                </div>
              ) : null}
              <div className="grid gap-3 md:grid-cols-2">
                <div>
                  <div className="text-sm font-semibold">Contacts</div>
                  {d.contacts.map((c) => (
                    <div key={c.id} className="text-sm">{c.name || "(shared inbox)"} · {c.email || "no email"} · <span className={c.eligibility === "eligible" ? "text-emerald-700" : "text-amber-800"}>{c.eligibility}</span></div>
                  ))}
                </div>
                <div>
                  <div className="text-sm font-semibold">Communities</div>
                  {d.communities.map((a) => <div key={a.id} className="text-sm">{a.tier || "—"} · {a.display_name || a.legal_name} · {STAGE_LABEL[a.status] || a.status}</div>)}
                  <div className="mt-2 flex flex-wrap gap-3 text-sm">{o.source_urls.map((u) => <a key={u} href={u} target="_blank" rel="noreferrer" className="text-sky-700 underline">source</a>)}</div>
                </div>
              </div>
            </div>
          ) : null}
        </div>
      ))}
    </div>
  );
}

// ── Contacts ─────────────────────────────────────────────────────────────

function CorroborateForm({ c, onDone }: { c: HoaContact; onDone: () => void }) {
  const [v, setV] = useState({ source_url: "", source_kind: "management_company_community_page", retrieved_at: today(), note: "" });
  return (
    <div className="mt-2 grid gap-2 rounded-lg border p-3 md:grid-cols-2">
      <label className="block text-sm"><span className="text-muted-foreground">Current page that shows this person and email</span>
        <input value={v.source_url} placeholder="https://" onChange={(e) => setV({ ...v, source_url: e.target.value })} className="mt-1 h-11 w-full rounded-md border bg-background px-3 text-[15px]" /></label>
      <Select label="Kind of page" value={v.source_kind} onChange={(source_kind) => setV({ ...v, source_kind })} options={SOURCE_KINDS} />
      <label className="block text-sm"><span className="text-muted-foreground">Date read</span>
        <input value={v.retrieved_at} onChange={(e) => setV({ ...v, retrieved_at: e.target.value })} className="mt-1 h-11 w-full rounded-md border bg-background px-3 text-[15px]" /></label>
      <label className="block text-sm"><span className="text-muted-foreground">What it shows</span>
        <input value={v.note} onChange={(e) => setV({ ...v, note: e.target.value })} className="mt-1 h-11 w-full rounded-md border bg-background px-3 text-[15px]" /></label>
      <Button className="h-11 md:col-span-2" disabled={!v.source_url} onClick={async () => {
        try { await hoaApi.corroborate(c.id, v); toast.success("Confirmed and re-screened"); onDone(); }
        catch (e) { toast.error(blockedMsg(e, "Not saved")); }
      }}>Confirm from this page</Button>
    </div>
  );
}

function Contacts({ onPreview }: { onPreview: (c: HoaContact) => void }) {
  const [f, setF] = useState({ eligibility: "", reason: "", campaign: "", kind: "", q: "" });
  const [rows, setRows] = useState<HoaContact[]>([]);
  const [open, setOpen] = useState<string | null>(null);
  const load = useCallback(async () => {
    try { setRows(await hoaApi.contacts(f)); } catch (e) { toast.error(errMessage(e, "Couldn't load contacts")); }
  }, [f]);
  useEffect(() => { void load(); }, [load]);
  const patch = async (id: string, body: Parameters<typeof hoaApi.patchContact>[1]) => {
    try { await hoaApi.patchContact(id, body); toast.success("Saved and re-screened"); await load(); } catch (e) { toast.error(blockedMsg(e, "Not saved")); }
  };
  const admin = isAdmin();
  const reasonOpts = useMemo(() => {
    const all = new Set<string>();
    rows.forEach((c) => (c.reason_codes || []).forEach((r) => all.add(r)));
    if (f.reason) all.add(f.reason);
    return [["", "All"], ...[...all].sort().map((r) => [r, reasonLabel(r)] as [string, string])] as [string, string][];
  }, [rows, f.reason]);
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-end gap-2">
        <div className="grid flex-1 grid-cols-2 gap-2 md:grid-cols-5">
          <Field label="Search" value={f.q} onSave={(q) => setF({ ...f, q })} />
          <Select label="Screening" value={f.eligibility} onChange={(eligibility) => setF({ ...f, eligibility })} options={[["", "All"], ["eligible", "Eligible"], ["held", "Held"], ["excluded", "Excluded"], ["unchecked", "Not screened"]]} />
          <Select label="Reason" value={f.reason} onChange={(reason) => setF({ ...f, reason })} options={reasonOpts} />
          <Select label="Campaign" value={f.campaign} onChange={(campaign) => setF({ ...f, campaign })} options={[["", "All"], ["A", "A · community manager"], ["B", "B · management company"]]} />
          <Select label="Inbox type" value={f.kind} onChange={(kind) => setF({ ...f, kind })} options={[["", "All"], ["named_person", "Person"], ["generic", "Shared inbox"], ["routing_only", "Routing only"]]} />
        </div>
        <Button variant="outline" className="h-11" onClick={async () => {
          try { const r = await hoaApi.screen(); toast.success(`Screened: ${Object.entries(r.contacts).map(([k, v]) => `${v} ${k}`).join(", ")}`); void load(); }
          catch (e) { toast.error(errMessage(e, "Couldn't screen")); }
        }}>Screen again</Button>
      </div>
      <div className="text-sm text-muted-foreground">{rows.length} contacts</div>
      <div className="space-y-2">
        {rows.map((c) => (
          <div key={c.id} className="rounded-xl border bg-card p-3">
            <div className="flex flex-wrap items-center gap-2">
              <b>{c.name || "(shared inbox)"}</b>
              <span className="text-sm text-muted-foreground">{c.role}{c.org_name ? ` · ${c.org_name}` : ""}</span>
              <Pill className={ELIG_TONE[c.eligibility] || "bg-slate-100"}>{c.eligibility}</Pill>
              <Pill className={c.channel_purpose === "routing_only" ? "bg-red-100 text-red-900" : c.channel_purpose === "shared_inbox" ? "bg-amber-100 text-amber-900" : "bg-slate-100"}>
                {PURPOSE_LABEL[c.channel_purpose] || KIND_LABEL[c.mailbox_kind] || c.mailbox_kind}</Pill>
              {c.suggested_campaign ? <Pill className="bg-sky-50 text-sky-900">Campaign {CAMPAIGN_LABEL[c.suggested_campaign] || c.suggested_campaign}</Pill> : null}
              {c.send_approved ? <Pill className="bg-emerald-600 text-white">in an approved batch</Pill> : null}
              {c.suppressed ? <Pill className="bg-red-600 text-white">blocked: {c.suppressed_reason}</Pill> : null}
              {c.links && c.links > 1 ? <Pill className="bg-violet-100 text-violet-900">{c.links} communities</Pill> : null}
            </div>
            <div className="mt-1 text-sm">{c.email || "no email published"} {c.phone ? `· ${c.phone}` : ""}</div>
            <div className="mt-1 text-xs text-muted-foreground">
              Mail server: {c.domain_check.replace(/_/g, " ")} · source: {c.source_use.replace(/_/g, " ")}{c.corroborated_at ? ` · confirmed ${day(c.corroborated_at)}` : ""}
              {c.evidence.slice(0, 3).map((e, i) => e.url ? <a key={i} href={e.url} target="_blank" rel="noreferrer" className="ml-2 text-sky-700 underline">source {i + 1}</a> : null)}
            </div>
            {c.notes ? <div className="mt-1 text-sm text-amber-900">{c.notes}</div> : null}
            <div className="mt-2"><Reasons c={c} /></div>
            {c.email && c.channel_purpose !== "routing_only" ? (
              <div className="mt-2 flex flex-wrap gap-2">
                <Button variant="outline" className="h-11" onClick={() => onPreview(c)}>Preview</Button>
                {(c.reason_codes || []).some((r) => ["source_needs_corroboration", "company_contact_needs_role_review", "no_allowed_source", "name_does_not_match_email"].includes(r))
                  ? <Button variant="outline" className="h-11" onClick={() => setOpen(open === c.id ? null : c.id)}>Confirm from a current page</Button> : null}
                {admin && (c.reason_codes || []).includes("shared_inbox_needs_reason") ? (
                  <Button variant="outline" className="h-11" onClick={() => {
                    const r = window.prompt("Why is it OK to write to this shared inbox? (e.g. the company asks vendors to use it)") || "";
                    if (r.trim()) void patch(c.id, { generic_override_reason: r.trim() });
                  }}>Give a reason for this shared inbox</Button>
                ) : null}
                {admin && (c.reason_codes || []).includes("residential_overlap_review") ? (
                  <Button variant="outline" className="h-11" onClick={() => { if (window.confirm("This email is also a residential customer or lead. OK to treat it as a business contact?")) void patch(c.id, { overlap_reviewed: true }); }}>Residential overlap reviewed</Button>
                ) : null}
                <select value="" onChange={(e) => { if (e.target.value) void patch(c.id, { verification_status: e.target.value }); }}
                  className="h-11 rounded-md border bg-background px-2 text-[15px]" aria-label="Mark contact">
                  <option value="">Mark as…</option>
                  <option value="unverified">Not checked</option>
                  <option value="wrong_person">Wrong person</option>
                  <option value="stale">Out of date</option>
                </select>
                {admin && c.send_approved ? <Button variant="outline" className="h-11" onClick={async () => { await hoaApi.revoke(c.id); await load(); }}>Take out of the batch</Button> : null}
              </div>
            ) : null}
            {open === c.id ? <CorroborateForm c={c} onDone={() => { setOpen(null); void load(); }} /> : null}
          </div>
        ))}
      </div>
    </div>
  );
}

// ── Batches ──────────────────────────────────────────────────────────────

const CONFIRM_BATCH = "I approve this HOA batch";
type Member = NonNullable<HoaBatch["members"]>[number];

function MemberCard({ m, draft, editable, onChange, onPreview }: {
  m: Member; draft?: { subject: string; body: string }; editable: boolean;
  onChange: () => void; onPreview: (custom?: { subject: string; body: string }) => void;
}) {
  const [subj, setSubj] = useState(m.custom_subject_1 || "");
  const [body, setBody] = useState(m.custom_body_1 || "");
  const [note, setNote] = useState(m.review_note || "");
  const [custom, setCustom] = useState(!!m.custom_subject_1);
  const review = async (ok: boolean) => {
    try {
      await hoaApi.reviewMember(m.id, { ok, note, custom_subject_1: custom ? subj : "", custom_body_1: custom ? body : "" });
      toast.success(ok ? "Marked OK" : "Taken out"); onChange();
    } catch (e) { toast.error(blockedMsg(e, "Not saved")); }
  };
  const c = m.contact;
  return (
    <div className={cn("rounded-xl border bg-card p-3", m.review_status === "ok" && "border-emerald-400", m.review_status === "rejected" && "opacity-60")}>
      <div className="flex flex-wrap items-center gap-2">
        <b>{c?.name || c?.email || "(gone)"}</b>
        <span className="text-sm text-muted-foreground">{c?.role}{m.company ? ` · ${m.company}` : ""}</span>
        <Pill className={m.review_status === "ok" ? "bg-emerald-600 text-white" : m.review_status === "rejected" ? "bg-red-100 text-red-900" : "bg-slate-100"}>{m.review_status}</Pill>
        <Pill className="bg-sky-50 text-sky-900">{CAMPAIGN_LABEL[m.campaign_key] || m.campaign_key}</Pill>
      </div>
      <div className="mt-1 text-sm">{c?.email} · {m.community || "no single community"}{m.community_tier ? ` (tier ${m.community_tier})` : ""}</div>
      {m.blocks.length ? <div className="mt-2"><Blocks tone="red" items={m.blocks} /></div> : null}
      {editable ? (
        <div className="mt-2 space-y-2">
          <label className="flex min-h-11 items-center gap-3 text-[15px]">
            <input type="checkbox" className="h-5 w-5" checked={custom} onChange={(e) => {
              setCustom(e.target.checked);
              if (e.target.checked && !subj && draft) { setSubj(draft.subject); setBody(draft.body); }
            }} />
            Use a hand-written first email{draft ? " (a reviewed draft is ready)" : ""}
          </label>
          {custom ? (
            <>
              <input value={subj} onChange={(e) => setSubj(e.target.value)} placeholder="Subject" className="h-11 w-full rounded-md border bg-background px-3 text-[15px]" />
              <textarea value={body} onChange={(e) => setBody(e.target.value)} rows={8} className="w-full rounded-md border bg-background p-3 text-[15px]" />
            </>
          ) : null}
          <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="Review note (optional)" className="h-11 w-full rounded-md border bg-background px-3 text-[15px]" />
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" className="h-11" onClick={() => onPreview(custom && subj ? { subject: subj, body } : undefined)}>Preview all 4 emails</Button>
            <Button className="h-11" disabled={m.blocks.length > 0} onClick={() => review(true)}>Checked: OK</Button>
            <Button variant="outline" className="h-11" onClick={() => review(false)}>Take out</Button>
          </div>
        </div>
      ) : (
        <Button variant="outline" className="mt-2 h-11" onClick={() => onPreview(m.custom_subject_1 ? { subject: m.custom_subject_1, body: m.custom_body_1 } : undefined)}>Preview all 4 emails</Button>
      )}
    </div>
  );
}

function Batches({ reload, onPreviewRaw }: { reload: () => void; onPreviewRaw: (contactId: string, campaign: string, associationId?: string, custom?: { subject: string; body: string }) => void }) {
  const [list, setList] = useState<HoaBatch[]>([]);
  const [open, setOpen] = useState<HoaBatch | null>(null);
  const [drafts, setDrafts] = useState<Awaited<ReturnType<typeof hoaApi.drafts>>>([]);
  const [busy, setBusy] = useState(false);
  const admin = isAdmin();
  const load = useCallback(async () => {
    try {
      const [l, d] = await Promise.all([hoaApi.batches(), hoaApi.drafts()]);
      setList(l); setDrafts(d);
    } catch (e) { toast.error(errMessage(e, "Couldn't load batches")); }
  }, []);
  const openBatch = useCallback(async (id: string) => {
    try { setOpen(await hoaApi.batch(id)); } catch (e) { toast.error(errMessage(e, "Couldn't load")); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  const refresh = async () => { await load(); if (open) await openBatch(open.id); reload(); };
  const build = async (kind: string) => {
    setBusy(true);
    try { const b = await hoaApi.buildBatch({ kind }); toast.success(`Draft with ${b.counts.members} contacts`); await load(); setOpen(b); }
    catch (e) { toast.error(blockedMsg(e, "Couldn't build")); }
    finally { setBusy(false); }
  };
  const hasPilot = list.some((b) => b.kind === "pilot" && b.status !== "cancelled");
  const pilotEnrolled = list.some((b) => b.kind === "pilot" && b.status === "enrolled");
  return (
    <div className="space-y-4">
      <div className="rounded-xl border bg-card p-4 text-sm">
        <div className="font-semibold">How a batch works</div>
        <ol className="mt-1 list-decimal space-y-1 pl-5 text-muted-foreground">
          <li>Build a draft: the best eligible contacts, one per company (unless its managers work on their own).</li>
          <li>Alan opens each one, reads the 4 emails, and marks it OK or takes it out.</li>
          <li>Alan types the approval. The pilot can have at most 15.</li>
          <li>Enroll: the steps get planned. While the switches are off, nothing is sent.</li>
        </ol>
        {admin ? (
          <div className="mt-3 flex flex-wrap gap-2">
            <Button className="h-11" disabled={busy || hasPilot} onClick={() => build("pilot")}>Build the pilot draft</Button>
            <Button variant="outline" className="h-11" disabled={busy || !pilotEnrolled} onClick={() => build("expansion")}>Build the next batch</Button>
            {!pilotEnrolled ? <span className="self-center text-muted-foreground">The next batch opens after the pilot is enrolled and reviewed.</span> : null}
          </div>
        ) : <p className="mt-2 text-muted-foreground">Only Alan builds and approves batches.</p>}
      </div>
      <div className="divide-y rounded-xl border bg-card">
        {list.length ? list.map((b) => (
          <button key={b.id} type="button" className="flex w-full items-center gap-3 p-3 text-left hover:bg-muted/50" onClick={() => void openBatch(b.id)}>
            <Pill className={b.status === "approved" || b.status === "enrolled" ? "bg-emerald-600 text-white" : b.status === "cancelled" ? "bg-slate-200" : "bg-amber-200 text-amber-900"}>{b.status}</Pill>
            <div className="flex-1">
              <div className="font-semibold">{b.kind === "pilot" ? "Pilot" : "Expansion"} · {day(b.created_at)}</div>
              <div className="text-sm text-muted-foreground">{b.counts.members} contacts · {b.counts.ok} OK · {b.counts.pending} to check · {b.counts.rejected} out{b.approved_by ? ` · approved by ${b.approved_by}` : ""}</div>
            </div>
          </button>
        )) : <div className="p-6 text-center text-muted-foreground">No batch yet.</div>}
      </div>
      {open ? (
        <div className="space-y-3">
          <div className="flex items-center gap-2">
            <div className="flex-1 text-lg font-bold">{open.kind === "pilot" ? "Pilot" : "Expansion"} batch · {open.status}</div>
            <Button variant="outline" size="icon" className="h-11 w-11" onClick={() => setOpen(null)} aria-label="Close"><X className="h-5 w-5" /></Button>
          </div>
          {(open.members || []).map((m) => {
            const dr = drafts.find((x) => x.contact_id === m.contact_id);
            return (
              <MemberCard key={m.id} m={m} editable={admin && open.status === "draft"}
                draft={dr ? { subject: dr.subject, body: dr.body } : undefined}
                onChange={() => void refresh()}
                onPreview={(custom) => onPreviewRaw(m.contact_id, m.campaign_key, m.association_id || undefined, custom)} />
            );
          })}
          {admin && open.status === "draft" ? (
            <div className="rounded-xl border bg-card p-4">
              <div className="font-semibold">Approve this batch</div>
              <p className="text-sm text-muted-foreground">Every contact must be marked OK or taken out first{open.kind === "pilot" ? ", and the pilot can have at most 15" : ""}.</p>
              <ConfirmBox phrase={CONFIRM_BATCH} button="Approve" onConfirm={async (t) => {
                try { await hoaApi.approveBatch(open.id, t); toast.success("Approved"); await refresh(); }
                catch (e) { toast.error(blockedMsg(e, "Not approved")); }
              }} />
            </div>
          ) : null}
          <div className="flex flex-wrap gap-2">
            {admin && open.status === "approved" ? (
              <Button className="h-11" onClick={async () => {
                try { const r = await hoaApi.enrollBatch(open.id); toast.success(`Enrolled ${r.enrolled.length}${r.blocked.length ? ` · ${r.blocked.length} blocked` : ""}. Nothing sends while the switches are off.`); await refresh(); }
                catch (e) { toast.error(blockedMsg(e, "Not enrolled")); }
              }}>Enroll (plan the steps)</Button>
            ) : null}
            {admin && ["draft", "approved"].includes(open.status) ? (
              <Button variant="outline" className="h-11" onClick={async () => {
                try { await hoaApi.cancelBatch(open.id); toast.success("Cancelled"); setOpen(null); await refresh(); }
                catch (e) { toast.error(blockedMsg(e, "Couldn't cancel")); }
              }}>Cancel this batch</Button>
            ) : null}
          </div>
        </div>
      ) : null}
    </div>
  );
}

// ── Tasks ────────────────────────────────────────────────────────────────

function Tasks({ onOpen }: { onOpen: (id: string) => void }) {
  const [rows, setRows] = useState<HoaTask[]>([]);
  const [kind, setKind] = useState("");
  const load = useCallback(async () => {
    try { setRows(await hoaApi.tasks()); } catch (e) { toast.error(errMessage(e, "Couldn't load tasks")); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  const shown = rows.filter((t) => !kind || t.kind === kind);
  const kinds = useMemo(() => [...new Set(rows.map((t) => t.kind))], [rows]);
  return (
    <div className="space-y-3">
      <div className="max-w-xs"><Select label="Kind" value={kind} onChange={setKind} options={[["", `All (${rows.length})`], ...kinds.map((k) => [k, `${k.replace(/_/g, " ")} (${rows.filter((t) => t.kind === k).length})`] as [string, string])]} /></div>
      <div className="divide-y rounded-xl border bg-card">
        {shown.length ? shown.map((t) => (
          <div key={t.id} className="flex items-start gap-3 p-3">
            <Pill className={t.kind === "reply_triage" ? "bg-red-600 text-white" : "bg-slate-100"}>{t.kind.replace(/_/g, " ")}</Pill>
            <div className="min-w-0 flex-1 text-sm">
              <div>{t.title}</div>
              <div className="text-muted-foreground">
                {t.association ? <button type="button" className="text-sky-700 underline" onClick={() => onOpen(t.association_id)}>{t.association}</button> : null}
                {t.contact ? ` · ${t.contact}` : ""}{t.due_at ? ` · due ${day(t.due_at)}` : ""}
              </div>
            </div>
            <Button variant="outline" className="h-11" onClick={async () => { await hoaApi.patchTask(t.id, { status: "done" }); await load(); }}>Done</Button>
          </div>
        )) : <div className="p-6 text-center text-muted-foreground">No open tasks.</div>}
      </div>
    </div>
  );
}

// ── Pipeline ─────────────────────────────────────────────────────────────

function Pipeline() {
  const [rows, setRows] = useState<HoaOpportunity[]>([]);
  const load = useCallback(async () => {
    try { setRows(await hoaApi.opportunities()); } catch (e) { toast.error(errMessage(e, "Couldn't load")); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  if (!rows.length) return <div className="rounded-xl border bg-card p-6 text-center text-muted-foreground">No opportunities yet. One opens after a reply and a real conversation.</div>;
  return (
    <div className="flex gap-3 overflow-x-auto pb-2">
      {OPP_STAGES.map((s) => (
        <div key={s} className="w-72 shrink-0 rounded-xl border bg-muted/30 p-2">
          <div className="px-1 pb-2 font-semibold">{STAGE_LABEL[s]} · {rows.filter((o) => o.stage === s).length}</div>
          {rows.filter((o) => o.stage === s).map((o) => (
            <div key={o.id} className="mb-2 rounded-lg border bg-card p-2 text-sm">
              <div className="font-semibold">{o.association}</div>
              <div className="text-muted-foreground">Quoted {money(o.quoted_value_cents)} · board {o.board_decision_date || "—"}</div>
              <select value={o.stage} onChange={async (e) => {
                try { await hoaApi.patchOpportunity(o.id, { stage: e.target.value }); await load(); }
                catch (err) { toast.error(blockedMsg(err, "Not saved")); }
              }} className="mt-2 h-11 w-full rounded-md border bg-background px-2" aria-label="Stage">
                {OPP_STAGES.map((x) => <option key={x} value={x}>{STAGE_LABEL[x]}</option>)}
              </select>
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}

// ── Outreach ─────────────────────────────────────────────────────────────

const CONFIRM_RAMP = "I approve the HOA ramp";
const CONFIRM_CASE_STUDY = "Woodridge Forest is approved for outreach";

function Outreach({ s, reload }: { s: HoaSummary; reload: () => void }) {
  const [act, setAct] = useState<Awaited<ReturnType<typeof hoaApi.activity>> | null>(null);
  const [sup, setSup] = useState<Awaited<ReturnType<typeof hoaApi.suppressions>>>([]);
  const [audit, setAudit] = useState<Awaited<ReturnType<typeof hoaApi.audit>>>([]);
  const [inb, setInb] = useState({ email: "", kind: "reply", detail: "", sentiment: "unknown" });
  const [phase, setPhase] = useState(s.switches.caps.phase);
  const load = useCallback(async () => {
    try {
      const [a, b, c] = await Promise.all([hoaApi.activity(), hoaApi.suppressions(), hoaApi.audit()]);
      setAct(a); setSup(b); setAudit(c);
    } catch (e) { toast.error(errMessage(e, "Couldn't load")); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  const admin = isAdmin();
  const sw = s.switches;
  const setSw = async (body: Parameters<typeof hoaApi.switches>[0]) => {
    try { await hoaApi.switches(body); toast.success("Saved"); reload(); void load(); }
    catch (e) { toast.error(blockedMsg(e, "Not saved")); }
  };
  return (
    <div className="space-y-4">
      <div className="rounded-xl border bg-card p-4">
        <div className="font-semibold">What still blocks any email</div>
        <div className="mt-2"><Blocks tone="red" items={s.global_blocks} /></div>
        {sw.pause_reason ? <div className="mt-2"><Blocks tone="red" items={[`Paused for safety: ${sw.pause_reason}. Only Alan turning the campaign back on clears it.`]} /></div> : null}
        {admin ? (
          <Button variant="destructive" className="mt-3 h-11" onClick={async () => {
            const r = await hoaApi.pause(); toast.success(`Paused · ${r.paused} conversations`); reload(); void load();
          }}><PauseCircle className="mr-2 h-4 w-4" />Pause everything</Button>
        ) : null}
      </div>

      <div className="grid gap-3 md:grid-cols-2">
        <div className="rounded-xl border bg-card p-4 text-sm">
          <div className="font-semibold">Daily limits</div>
          <p className="mt-1">Now: <b>{sw.caps.label}</b>: up to {sw.caps.first} first emails and {sw.caps.total} emails in all per day (follow-ups count). At least {Math.round(sw.min_gap_seconds / 60)} minutes between emails, one per person per day, weekdays 9 AM–4 PM Houston.</p>
          {act ? <p className="mt-1 text-muted-foreground">Today: {act.today.first} first emails · {act.today.total} in all.</p> : null}
          <ul className="mt-2 space-y-1 text-muted-foreground">
            {Object.entries(sw.ramp).map(([k, r]) => <li key={k}>{k === sw.caps.phase ? "▶ " : ""}{r.label}: {r.first} first / {r.total} total</li>)}
          </ul>
          <p className="mt-2 text-muted-foreground">Moving up is never automatic. Alan moves it after checking bounces, complaints and replies. A provider limit can only lower these.</p>
          {admin ? (
            <>
              <div className="mt-2 grid gap-2 md:grid-cols-2">
                <Select label="Ramp step" value={phase} onChange={setPhase} options={Object.entries(sw.ramp).map(([k, r]) => [k, r.label] as [string, string])} />
                <Field label="Provider daily limit (0 = none set)" type="number" value={sw.caps.provider_limit} onSave={(v) => setSw({ provider_daily_limit: Number(v) || 0 })} />
              </div>
              {phase !== sw.caps.phase ? <ConfirmBox phrase={CONFIRM_RAMP} button="Move the ramp" onConfirm={(t) => setSw({ ramp_phase: phase, confirm: t })} /> : null}
            </>
          ) : null}
        </div>
        <div className="rounded-xl border bg-card p-4 text-sm">
          <div className="font-semibold">Sender</div>
          <p className="mt-1">Proposed: {sw.proposed_sender.from_name} &lt;{sw.proposed_sender.from_email}&gt; · <span className="text-amber-800">{sw.proposed_sender.status}</span></p>
          <p className="mt-1">Email service: {sw.transport_ready ? sw.transport : "none set up"}</p>
          {sw.identity_missing.length ? <div className="mt-2"><Blocks items={sw.identity_missing.map((k) => `Missing: ${k.replace(/_/g, " ")}`)} /></div> : null}
          <div className="mt-3 font-semibold">Case study in email 3</div>
          <p className="mt-1">{sw.case_study_approved ? "Approved: " : "Not approved yet, so email 3 says: "}"{sw.case_study_text}"</p>
          {admin && !sw.case_study_approved ? <ConfirmBox phrase={CONFIRM_CASE_STUDY} button="Approve the case study" onConfirm={(t) => setSw({ case_study_approved: true, confirm: t })} /> : null}
          {admin && sw.case_study_approved ? <Button variant="outline" className="mt-2 h-11" onClick={() => setSw({ case_study_approved: false })}>Stop using it</Button> : null}
          <div className="mt-3 text-muted-foreground">Links used: {sw.approved_links.join(" · ")}</div>
        </div>
      </div>

      <div className="rounded-xl border bg-card p-4">
        <div className="font-semibold">Log a reply, opt-out or bounce</div>
        <p className="text-sm text-muted-foreground">Any of these stops that person's emails at once. Opt-out, hard bounce, complaint and do-not-contact block the address for good. A positive reply makes a task to answer within one business day.</p>
        <div className="mt-2 grid gap-2 md:grid-cols-[2fr_1fr_1fr_2fr_auto]">
          <input value={inb.email} onChange={(e) => setInb({ ...inb, email: e.target.value })} placeholder="Their email" className="h-11 rounded-md border px-3" />
          <select value={inb.kind} onChange={(e) => setInb({ ...inb, kind: e.target.value })} className="h-11 rounded-md border px-2" aria-label="Kind">
            {["reply", "out_of_office", "referral", "opt_out", "bounce_hard", "bounce_soft", "complaint", "do_not_contact"].map((k) => <option key={k} value={k}>{k.replace(/_/g, " ")}</option>)}
          </select>
          <select value={inb.sentiment} disabled={inb.kind !== "reply"} onChange={(e) => setInb({ ...inb, sentiment: e.target.value })} className="h-11 rounded-md border px-2" aria-label="How it read">
            {["unknown", "positive", "neutral", "negative"].map((k) => <option key={k} value={k}>{k}</option>)}
          </select>
          <input value={inb.detail} onChange={(e) => setInb({ ...inb, detail: e.target.value })} placeholder="What they said" className="h-11 rounded-md border px-3" />
          <Button className="h-11" disabled={!inb.email} onClick={async () => {
            try {
              const r = await hoaApi.logInbound({ ...inb, sentiment: inb.kind === "reply" ? inb.sentiment : "" });
              toast.success(`Logged · ${r.stopped_enrollments} stopped`); setInb({ email: "", kind: "reply", detail: "", sentiment: "unknown" }); void load(); reload();
            } catch (e) { toast.error(errMessage(e, "Not logged")); }
          }}>Log it</Button>
        </div>
      </div>

      <div className="rounded-xl border bg-card p-4 text-sm">
        <div className="font-semibold">Conversations</div>
        {act?.enrollments.length ? act.enrollments.map((e) => <div key={e.id}>{e.contact} · {CAMPAIGN_LABEL[e.campaign_key] || e.campaign_key} · {e.status}{e.stop_reason ? ` (${e.stop_reason})` : ""}</div>) : <div className="text-muted-foreground">None. Nobody is enrolled.</div>}
        <div className="mt-3 font-semibold">Steps</div>
        {act?.events.length ? act.events.map((e) => <div key={e.id}>Day {e.step} · {e.status} · {day(e.scheduled_for)}{e.reason ? ` · ${e.reason}` : ""}</div>) : <div className="text-muted-foreground">No steps planned.</div>}
        <div className="mt-3 font-semibold">Replies and bounces</div>
        {act?.inbound.length ? act.inbound.map((i) => <div key={i.id}>{i.email_norm} · {i.kind.replace(/_/g, " ")}{i.sentiment ? ` (${i.sentiment})` : ""} · {day(i.received_at)}</div>) : <div className="text-muted-foreground">None.</div>}
        <div className="mt-3 font-semibold">Opt-outs and blocks ({sup.length})</div>
        {sup.map((x) => <div key={x.email_norm}>{x.email_norm} · {x.reason} · {day(x.created_at)}</div>)}
      </div>

      <div className="rounded-xl border bg-card p-4 text-sm">
        <div className="font-semibold">Change log (who changed what)</div>
        {audit.length ? audit.slice(0, 50).map((x) => <div key={x.id} className="text-muted-foreground">{day(x.at)} · {x.actor} · {x.action.replace(/_/g, " ")}</div>) : <div className="text-muted-foreground">Nothing yet.</div>}
      </div>
    </div>
  );
}

function PreviewSheet({ p, onClose }: { p: HoaPreview; onClose: () => void }) {
  return (
    <div className="fixed inset-0 z-[60] flex justify-end bg-black/40" onClick={onClose}>
      <div className="h-full w-full max-w-2xl overflow-y-auto bg-background p-4 md:p-6" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center gap-3">
          <div className="flex-1">
            <div className="text-xl font-bold">Preview · nothing is sent</div>
            <div className="text-sm text-muted-foreground">To {p.to} · {CAMPAIGN_LABEL[p.campaign] || p.campaign} · {p.version} · {p.caps.label}</div>
          </div>
          <Button variant="outline" size="icon" className="h-11 w-11" onClick={onClose} aria-label="Close"><X className="h-5 w-5" /></Button>
        </div>
        <div className="mt-3 space-y-2">
          <Blocks tone="red" items={p.global_blocks} />
          <Blocks items={p.contact_blocks} />
        </div>
        {p.steps.map((s) => (
          <div key={s.day} className="mt-4 rounded-lg border p-3">
            <div className="text-sm text-muted-foreground">Day {s.day} · would go {new Date(s.scheduled_for).toLocaleString("en-US", { timeZone: "America/Chicago", weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })} Houston</div>
            <div className="mt-1 font-semibold">{s.subject}</div>
            <pre className="mt-2 whitespace-pre-wrap font-sans text-[15px]">{s.body}</pre>
            {s.unresolved.length ? <div className="mt-2"><Blocks tone="red" items={s.unresolved.map((u) => `Not filled in: {{${u}}}`)} /></div> : null}
          </div>
        ))}
      </div>
    </div>
  );
}

// ── Page ─────────────────────────────────────────────────────────────────

export default function HoaCommercial() {
  const [params, setParams] = useSearchParams();
  const tab = (TABS.find((t) => t.key === params.get("tab"))?.key ?? "overview") as Tab;
  const pick = (k: Tab) => setParams((p) => { const n = new URLSearchParams(p); n.set("tab", k); return n; }, { replace: true });
  const [s, setS] = useState<HoaSummary | null>(null);
  const [orgs, setOrgs] = useState<HoaOrg[]>([]);
  const [side, setSide] = useState<Awaited<ReturnType<typeof hoaApi.sideResearch>>>([]);
  const [openId, setOpenId] = useState<string | null>(null);
  const [preview, setPreview] = useState<HoaPreview | null>(null);
  const load = useCallback(async () => {
    try {
      const [a, b, c] = await Promise.all([hoaApi.summary(), hoaApi.orgs(), hoaApi.sideResearch()]);
      setS(a); setOrgs(b); setSide(c);
    } catch (e) { toast.error(errMessage(e, "Couldn't load HOA data")); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  const previewRaw = async (contact_id: string, campaign_key: string, association_id?: string, custom?: { subject: string; body: string }) => {
    try {
      setPreview(await hoaApi.preview({ contact_id, campaign_key, association_id, custom_subject_1: custom?.subject, custom_body_1: custom?.body }));
    } catch (e) { toast.error(blockedMsg(e, "Couldn't preview")); }
  };
  const showPreview = (c: HoaContact, a?: HoaAssociation, custom?: { subject: string; body: string }) =>
    void previewRaw(c.id, campaignKey(c), a?.id || c.best_association_id || undefined, custom);
  return (
    <div className="space-y-4 p-4 md:p-6">
      <HubHeader icon={Building2} title="HOA / Commercial"
        subtitle="Association-owned wood fences in Greater Houston: screened automatically, approved by Alan in batches."
        tabs={TABS} tab={tab} onTab={pick} note={NOTE[tab]}
        action={<Button variant="outline" className="h-11 border-white/25 bg-white/10 text-white hover:bg-white/20 hover:text-white" onClick={() => void load()}><RefreshCw className="mr-2 h-4 w-4" />Refresh</Button>} />
      {!s ? <Loader2 className="h-6 w-6 animate-spin" /> : (
        <>
          {tab === "overview" ? <Overview s={s} side={side} /> : null}
          {tab === "communities" ? <Communities orgs={orgs} onOpen={setOpenId} /> : null}
          {tab === "discovery" ? <Discovery onOpen={setOpenId} /> : null}
          {tab === "companies" ? <Companies orgs={orgs} reload={() => void load()} /> : null}
          {tab === "contacts" ? <Contacts onPreview={(c) => showPreview(c)} /> : null}
          {tab === "sourcing" ? <HoaSourcingPanel /> : null}
          {tab === "batches" ? <Batches reload={() => void load()} onPreviewRaw={(id, k, a, cu) => void previewRaw(id, k, a, cu)} /> : null}
          {tab === "tasks" ? <Tasks onOpen={setOpenId} /> : null}
          {tab === "pipeline" ? <Pipeline /> : null}
          {tab === "outreach" ? <Outreach s={s} reload={() => void load()} /> : null}
        </>
      )}
      {openId ? <CommunityPanel id={openId} onClose={() => { setOpenId(null); void load(); }} onPreview={(c, a, custom) => showPreview(c, a, custom)} /> : null}
      {preview ? <PreviewSheet p={preview} onClose={() => setPreview(null)} /> : null}
    </div>
  );
}
