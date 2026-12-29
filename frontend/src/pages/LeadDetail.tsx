import { officeCallLink } from "@/lib/ghlLink";
import { useEffect, useMemo, useState, useCallback, useRef } from "react";
import { useParams, useNavigate, useSearchParams } from "react-router-dom";
import { useNow } from "@/hooks/useNow";
import { api, canSeeRevenue, getCurrentUser, type LeadDetail as LeadDetailType, type EstimateDetail, type MessageEntry, type BreakdownItem, type CallRecordingEntry, type ScheduledJob, type LeadSource, type CallDispositionEntry, type CallDispositionOutcome, type LeadObjectionEntry, type NearbyJob, type QuickbooksInvoice, LEAD_SOURCE_OPTIONS } from "@/lib/api";
import GenerateInvoiceModal from "@/components/GenerateInvoiceModal";
import CallScriptPanel from "@/components/CallScriptPanel";
import ListenButton from "@/components/ListenButton";
import { ReadyToCloseButton } from "@/components/ReadyToClose";

const CALL_SCRIPT_ON = false;
// "Request Alan's Approval" on the send panel, archived 2026-10-14.
const APPROVAL_REQUEST_ON = false;
import FollowUpStatusPanel from "@/components/FollowUpStatusPanel";
import { FollowUpsSwitch } from "@/components/FollowUpsSwitch";
import AutoLostNote from "@/components/AutoLostNote";
import CameInNote from "@/components/CameInNote";
import AddressCheckNote from "@/components/AddressCheckNote";
import { cn, formatCurrency, formatMonthly, formatDate, formatDateTime, timeAgo, errMessage, errName } from "@/lib/utils";
import { ACCENT, accentForName, initials, type Accent } from "@/lib/accents";
import { fireConfetti } from "@/lib/confetti";
import { Panel, Field, StatTile, ToggleChip, Pill } from "@/components/Panel";
import { StripeLinksCard } from "@/components/StripeLinksCard";
import { ProposalLiveSwitch } from "@/components/ProposalLiveSwitch";
import { ProposalOptionsCard } from "@/components/ProposalOptionsCard";
import { AfterPaymentCard } from "@/components/AfterPaymentCard";
import { BookingInviteCard } from "@/components/BookingInviteCard";
import { ScopeDrawingPicker } from "@/components/ScopeDrawingPicker";
import { SidesPicker } from "@/components/SidesPicker";
import { sideChips, sidesFromAnswer } from "@/lib/fenceSides";
import { JourneyStrip, type JourneyStep } from "@/components/JourneyStrip";
import { TIER_KEYS, tiersFromBreakdown, setTierPrice, type TierKey } from "@/lib/breakdown";
import { toast } from "sonner";
import { useSSE } from "@/hooks/useSSE";
import { playSuccessSound, playWarningSound, playReplySound, playProposalViewedSound } from "@/hooks/useNotificationSound";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs";
import EstimatorLeadPanel from "@/components/EstimatorLeadPanel";
import LeadActivityHistory from "@/components/LeadActivityHistory";
import DailyTaskList from "@/components/DailyTaskList";
import {
  ArrowLeft, MapPin, Phone, Mail, Calculator, RefreshCw,
  Send, AlertTriangle, CheckCircle2, FileText, Lightbulb, MessageSquare, ExternalLink, Shield, Pencil, Save, Archive, ArchiveRestore, Eye, Navigation, Clock, Calendar, Plus, Undo2, Trash2, Loader2, WandSparkles, Upload, ChevronDown, ChevronUp, Mic, ArrowRightCircle, Star, Play, Pause, RotateCw, DollarSign, Copy, GraduationCap, X,
  Ruler, Camera, History, Rocket, Gem, PhoneCall, Crown, Medal, CalendarCheck, CircleDollarSign, Route, Flame, UserRound, Hourglass, Compass, Paintbrush, Check, Receipt, Palette, Sparkles, MessageSquareWarning,
  Hammer, Home,
} from "lucide-react";
import { useTrainingMode } from "@/lib/training_mode_context";
import PdfPreviewModal from "@/components/PdfPreviewModal";
import ScheduleJobModal from "@/components/ScheduleJobModal";
// import ScheduledVisitsCard from "@/components/ScheduledVisitsCard"; // archived 2026-10-16
import CalendarGlimpse from "@/components/CalendarGlimpse";
import { LeadDelayPanel } from "@/components/EstimateDelay";
import TimeSpentCard from "@/components/TimeSpentCard";
import SatelliteMeasureCard from "@/components/SatelliteMeasureCard";
import EstimateHistoryCard from "@/components/EstimateHistoryCard";
// import CustomProposalCard from "@/components/CustomProposalCard"; // archived 2026-10-08
import ExteriorTab from "@/components/ExteriorTab";
import FenceScopeSummaryCard from "@/components/FenceScopeSummaryCard";
import UpsellTab from "@/components/UpsellTab";
import CompanyCamTab from "@/components/CompanyCamTab";
import { V2_STAGES } from "@/lib/leadStages";
import { bothClocks, centralToUTC, ctHour, ctISO, dayHeader, formatDateCT } from "@/lib/date";
import { bufferedEstimateSend, estimateSentAt, estimateSmsState, firstFenceSms, insideOnlySaved, SEND_BUFFER_MINUTES } from "@/lib/estimateSend";
import { isSpanish, tr } from "@/lib/i18n";
import SyncedTranscriptPlayer from "@/components/SyncedTranscriptPlayer";

type SendWhen = "now" | "ten" | "pick";
const INSIDE_SMS_SUMMARY = "One text includes the estimate link and explains that only the inside is priced. The customer can reply to change sections, which may change the price.";

const FENCE_HEIGHT_OPTIONS = [
  "Didn't answer", "4ft", "5ft", "6ft standard", "6.5ft standard with rot board", "7ft", "8ft", "10ft", "Not sure",
];
const FENCE_AGE_OPTIONS = [
  "Didn't answer", "Brand new (less than 6 months)", "1-6 years", "6-15 years", "Older than 15 years / Not sure",
];
const PREVIOUSLY_STAINED_OPTIONS = ["Didn't answer", "No", "Yes"];

/**
 * Map what GHL actually stores onto the four timeline answers.
 *
 * The Meta lead form has been reworded several times and its picklist labels
 * never matched this list exactly. Measured 2026-10-01 across every non-test
 * lead: 1,418 of the 1,691 that HAD a timeline answer did not match any
 * option, so the <select> rendered blank — and because Save & Recalculate
 * writes whatever the control holds, saving a lead then overwrote the
 * customer's answer with "". The three families of mismatch were
 * "Just planning ahead/ getting a quote" (920), "sometime this month"
 * lowercased (274), and "As soon as possible?" with a trailing question
 * mark (224).
 *
 * Matching is done on intent, not on exact strings, so the next time the ad
 * form is reworded this keeps working. An unrecognised value is returned
 * unchanged rather than blanked — losing the answer is worse than showing an
 * odd label, and Save & Recalculate still writes it back, so a save
 * round-trips it intact.
 */
/** The customer's height answer onto the estimator's own options (Alan,
 *  2026-11-13: the form says "6.5ft (Standard with rot board)", the list said
 *  "6.5ft standard with rot board", so the box came up empty and a 6.5 ft
 *  fence was priced at 6 ft). What the customer picked is preset, always. */
function normalizeHeight(raw: unknown): string {
  const s = String(raw ?? "").trim();
  if (!s) return "Didn't answer";
  if (FENCE_HEIGHT_OPTIONS.includes(s)) return s;
  const v = s.toLowerCase();
  if (v.includes("6.5") || v.includes("rot board")) return "6.5ft standard with rot board";
  if (v.startsWith("10")) return "10ft";
  if (v.startsWith("8")) return "8ft";
  if (v.startsWith("7")) return "7ft";
  if (v.startsWith("6") || v.includes("standard")) return "6ft standard";
  if (v.startsWith("5")) return "5ft";
  if (v.startsWith("4")) return "4ft";
  if (v.includes("not sure")) return "Not sure";
  if (v.includes("didn")) return "Didn't answer";
  return s;
}

function normalizeTimeline(raw: unknown): string {
  const s = String(raw ?? "").trim();
  if (!s) return "";
  const v = s.toLowerCase().replace(/[?!.]/g, " ").replace(/\s+/g, " ").trim();
  if (v.includes("as soon as possible") || v.includes("asap")) return "As soon as possible";
  if (v.includes("2 weeks") || v.includes("two weeks")) return "Within 2 weeks";
  if (v.includes("this month")) return "Sometime this month";
  if (v.includes("planning ahead") || v.includes("getting a quote")) return "Just planning ahead";
  return s;
}

/** How the customer's own timeline answer is painted. It is their answer,
 *  not ours — shown, never edited (Alan, 2026-10-08) — and it doesn't
 *  change the price, so it rides as a badge instead of taking a box. */
const TIMELINE_LOOK: Record<string, { grad: string; icon: React.ElementType; hint: string }> = {
  "As soon as possible": { grad: "from-rose-500 to-orange-500", icon: Flame, hint: "Ready now" },
  "Within 2 weeks": { grad: "from-amber-500 to-orange-500", icon: Rocket, hint: "Soon" },
  "Sometime this month": { grad: "from-sky-500 to-blue-600", icon: Calendar, hint: "This month" },
  "Just planning ahead": { grad: "from-slate-500 to-slate-700", icon: Compass, hint: "Shopping around" },
};

/** The sides on the estimate — or, when nobody has picked any yet, what
 *  the customer wrote on the form ("inside facing" → the four insides). */
function pickSides(raw: unknown, answer: unknown): string[] {
  const chosen = Array.isArray(raw)
    ? (raw as string[])
    : raw ? String(raw).split(",").map((s) => s.trim()).filter(Boolean) : [];
  if (chosen.length > 0) return chosen;
  return sidesFromAnswer(String(answer ?? "")) ?? [];
}

/** How the customer's "Repairs?" answer is painted. "Yes — some boards,
 *  posts or a gate need attention" is the one the crew has to know about. */
function repairsLook(answer: string): { grad: string; icon: React.ElementType; hint: string } {
  const v = answer.toLowerCase();
  if (/^\s*no\b/.test(v)) return { grad: "from-slate-500 to-slate-700", icon: Paintbrush, hint: "Staining only" };
  if (/^\s*yes|need|repair/.test(v)) return { grad: "from-amber-500 to-orange-600", icon: Hammer, hint: "Wants repairs" };
  return { grad: "from-slate-500 to-slate-700", icon: Hammer, hint: "Their answer" };
}

/** One of the customer's own form answers: shown, never edited. */
function AnswerTile({ icon: Icon, grad, label, value, hint }: {
  icon: React.ElementType; grad: string; label: string; value: string; hint: string;
}) {
  return (
    <div className={`flex items-center gap-3 rounded-xl bg-gradient-to-r ${grad} px-3 py-2.5 text-white shadow-sm`}>
      <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-white/20 ring-1 ring-white/40">
        <Icon className="h-4 w-4" />
      </div>
      <div className="min-w-0 flex-1">
        <p className="text-[10px] font-bold uppercase tracking-wider text-white/80">{label}</p>
        <p className="truncate text-sm font-semibold" title={value}>{value}</p>
      </div>
      <span className="shrink-0 rounded-full bg-white/20 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide">{hint}</span>
    </div>
  );
}

/** A form answer the customer left empty, or filled with a "nothing". */
function isBlankAnswer(v: unknown): boolean {
  const s = String(v ?? "").trim().toLowerCase().replace(/[.!]/g, "");
  return !s || ["none", "no", "n/a", "na", "nothing", "nope", "-", "--"].includes(s);
}
const CONFIDENCE_OPTIONS = [
  { label: "I'm confident", value: "100" },
  { label: "Somewhat confident", value: "80" },
  { label: "I'm not confident", value: "60" },
];

// Three states, three colours, carried through the whole page: green is
// always "go", amber is always "waiting on something", red is always "stop".
const APPROVAL_CONFIG = {
  green:  { label: "Ready to send",         icon: CheckCircle2, cls: "border-emerald-300 bg-gradient-to-r from-emerald-50 to-teal-50 text-emerald-900", chip: "from-emerald-500 to-teal-600" },
  yellow: { label: "Add-ons pending",       icon: Hourglass,    cls: "border-amber-300 bg-gradient-to-r from-amber-50 to-orange-50 text-amber-900",     chip: "from-amber-500 to-orange-600" },
  // Was "Owner review required" in red — Alan, 2026-10-08: heavy for what
  // it is. The reason underneath still says exactly what to look at.
  red:    { label: "Something to think about", icon: Lightbulb,    cls: "border-gold/50 bg-gradient-to-r from-ivory to-card text-walnut",                chip: "from-gold to-bronze" },
} as const;

const selectCls = "h-10 w-full rounded-xl border border-input bg-background px-3 text-sm focus:outline-none focus:ring-2 focus:ring-ring";

/** The gradient behind each confidence choice: sure is green, unsure is red,
 *  so the VA's own doubt is visible from across the room. */
const CONFIDENCE_TONE: Record<string, string> = {
  "100": "from-emerald-500 to-teal-600",
  "80":  "from-amber-500 to-orange-600",
  "60":  "from-rose-500 to-pink-600",
};

/** Bronze, ink-and-gold, gold. Signature is the one we recommend, so it is
 *  the only one painted solid: charcoal with the brand gold on it. Legacy
 *  sits on ivory with a gold edge. */
const TIER_LOOK = {
  essential: { label: "Essential", tag: "Good",        icon: Medal, accent: ACCENT.bronze, card: "border bg-card" },
  signature: { label: "Signature", tag: "Recommended", icon: Star,  accent: ACCENT.ink,    card: "" },
  legacy:    { label: "Legacy",    tag: "Best finish", icon: Crown, accent: ACCENT.gold,   card: "border border-gold/40 bg-gradient-to-br from-ivory to-card shadow-sm shadow-gold/10" },
} as const;

// New Build button, archived 2026-10-08 (Alan: focus on Ask for Address).
// Flip to true to bring it back; the endpoint and its SMS are untouched.
const SHOW_NEW_BUILD: boolean = false;

// Route stack / nearby jobs card, archived 2026-10-08 (Alan: not needed
// right now). Flip to true to bring it back; the endpoint is untouched.
const SHOW_ROUTE_STACK: boolean = false;
// QuickBooks payments at the bottom of the lead, archived (Alan, 2026-10-14:
// "we're switching over to Stripe"). The card, its endpoints and the Revenue
// page are kept; flip to true to bring it back.
const SHOW_QB_PAYMENTS = false;
// The QuickBooks $250 deposit row in Payment links, archived (Alan,
// 2026-10-14: the VA kept sending it instead of the Stripe $250). The
// Stripe deposit in the same panel is the one to send. Flip to bring it back.
const SHOW_QB_DEPOSIT: boolean = false;
// "Confidence in the measurement", archived (Alan, 2026-10-14: "nobody gives
// a fuck about that"). The saved value stays "100" unless set before, so
// nothing downstream changes. Flip to bring it back.
const SHOW_CONFIDENCE: boolean = false;

// The lead page's tabs: a tile (icon over a short label) on a phone, a row
// (icon beside the full label) from `sm` up. The active one is the card
// colour with the brand bronze text.
const LEAD_TAB =
  "h-auto flex-col gap-1 rounded-lg px-1 py-2 text-center text-[10px] font-semibold leading-tight whitespace-normal " +
  "sm:h-[calc(100%-1px)] sm:flex-row sm:gap-1.5 sm:rounded-md sm:px-2 sm:py-0.5 sm:text-sm sm:font-medium sm:whitespace-nowrap " +
  "data-active:bg-card data-active:text-bronze data-active:shadow-sm data-active:ring-1 data-active:ring-gold/30 " +
  "[&_svg]:size-4 [&_svg]:shrink-0";

const STAGE_DECLINED = "f207a600-81c9-4150-941c-e977ea876929";

/** The options, plus the lead's own source when that isn't one of them.
 *
 *  513 leads carry "contact_mirror" (written by the GHL contact mirror, not
 *  a channel anybody picks). A <select> whose value matches no <option>
 *  renders blank, so those leads looked sourceless — and picking anything
 *  from the dropdown would have silently overwritten the provenance. */
function leadSourceOptionsFor(current: string) {
  const known = LEAD_SOURCE_OPTIONS.some((o) => o.value === current);
  if (!current || known) return LEAD_SOURCE_OPTIONS;
  return [
    { value: current as LeadSource, label: `${current} (how we found them)` },
    ...LEAD_SOURCE_OPTIONS,
  ];
}


function ApprovalBanner({
  cfg, reason, className,
}: {
  cfg: (typeof APPROVAL_CONFIG)[keyof typeof APPROVAL_CONFIG];
  reason?: string;
  className?: string;
}) {
  const Icon = cfg.icon;
  return (
    <div className={cn("flex items-start gap-3 rounded-2xl border p-3", cfg.cls, className)}>
      <div className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br ${cfg.chip} shadow-sm`}>
        <Icon className="h-4 w-4 text-white" />
      </div>
      <div className="min-w-0">
        <p className="font-heading text-sm font-bold leading-tight">{cfg.label}</p>
        {reason ? <p className="mt-0.5 text-xs opacity-90">{reason}</p> : null}
      </div>
    </div>
  );
}

/** Since the estimate went out: are the GHL follow-ups running, how many
 *  automated texts have gone, how many calls we've tried. The follow-ups
 *  run while the opportunity sits in ESTIMATE SENT; see
 *  backend/services/followup_status.py for how each number is read. */
function SinceEstimateCard({ info, discovery }: {
  info: NonNullable<LeadDetailType["after_estimate"]>;
  discovery?: LeadDetailType["discovery_call"];
}) {
  const STATUS = {
    running: { dot: "bg-emerald-500 animate-pulse", cls: "border-emerald-300 bg-emerald-50 text-emerald-900",
      title: "Follow-ups running", sub: "Still in Estimate Sent, so the GHL texts keep going." },
    stopped: { dot: "bg-slate-400", cls: "border-slate-300 bg-slate-50 text-slate-800",
      title: "Follow-ups stopped", sub: `Moved to ${info.stage_name || "another stage"}, which ends them.` },
    not_started: { dot: "bg-amber-500", cls: "border-amber-300 bg-amber-50 text-amber-900",
      title: "No follow-ups", sub: "Sent without the follow-up tag. Nobody is chasing this one but us." },
    waiting: { dot: "bg-sky-500", cls: "border-sky-300 bg-sky-50 text-sky-900",
      title: "Follow-ups start with the send", sub: "Scheduled — the tag goes on when the estimate does." },
  }[info.status];
  return (
    <Panel id="est-followups" className="scroll-mt-4" icon={Hourglass} title="Since the estimate"
           sub={`Sent ${timeAgo(info.last_sent_at)}`} accent={ACCENT.cyan}>
      <div className={cn("flex items-start gap-2 rounded-xl border px-3 py-2", STATUS.cls)}>
        <span className={cn("mt-1.5 h-2 w-2 shrink-0 rounded-full", STATUS.dot)} />
        <div>
          <p className="text-sm font-bold leading-tight">{STATUS.title}</p>
          <p className="text-[11px] leading-snug opacity-90">{STATUS.sub}</p>
        </div>
      </div>
      {discovery ? (
        <p className={cn("flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium",
          discovery.done ? "bg-emerald-50 text-emerald-800" : "bg-muted/50 text-muted-foreground")}>
          <Phone className="h-3.5 w-3.5" />
          {discovery.done
            ? `Discovery call before the estimate${discovery.mid_call_send ? " — sent while on the phone" : ""}`
            : "No discovery call before the estimate"}
        </p>
      ) : null}
      <div className="grid grid-cols-2 gap-2">
        <StatTile icon={MessageSquare} label="Follow-up texts" accent={ACCENT.violet}
                  hint={info.last_auto_text_at ? `Last one ${timeAgo(info.last_auto_text_at)}` : "None sent yet"}>
          <p className="font-heading text-2xl font-bold tabular-nums">{info.auto_texts}</p>
        </StatTile>
        <StatTile icon={Phone} label="Calls tried" accent={ACCENT.emerald}
                  hint={info.calls_tried
                    ? `${info.calls_connected} connected · last ${timeAgo(info.last_call_at || "")}`
                    : "Nobody has called yet"}>
          <p className="font-heading text-2xl font-bold tabular-nums">{info.calls_tried}</p>
        </StatTile>
      </div>
    </Panel>
  );
}

function ObjectionsPanel({
  leadId, objections, categories, onChange, collapsed, onToggle,
}: {
  leadId: string;
  objections: LeadObjectionEntry[];
  categories: Record<string, { label: string; winnable: boolean }>;
  onChange: () => void;
  collapsed?: boolean;
  onToggle?: () => void;
}) {
  const [scanning, setScanning] = useState(false);
  const after = objections.filter((o) => o.timing === "after_estimate");
  const before = objections.filter((o) => o.timing !== "after_estimate");
  const tone = (cat: string) =>
    cat === "opt_out" ? "border-red-300 bg-red-50 text-red-900"
      : categories[cat]?.winnable === false ? "border-slate-300 bg-slate-50 text-slate-800"
      : "border-amber-300 bg-amber-50 text-amber-950";
  const scan = async () => {
    setScanning(true);
    try {
      const r = await api.scanObjections(leadId);
      toast.success(r.scanned ? `Read ${r.scanned} new text${r.scanned === 1 ? "" : "s"} or calls — ${r.found} objection${r.found === 1 ? "" : "s"} found`
        : "Nothing new to read");
      onChange();
    } catch (e) {
      toast.error(errMessage(e, "Scan failed"));
    } finally {
      setScanning(false);
    }
  };
  const remove = async (o: LeadObjectionEntry) => {
    if (!window.confirm(`Remove "${categories[o.category]?.label || o.category}"? It won't be added back.`)) return;
    try { await api.removeObjection(leadId, o.id); onChange(); }
    catch (e) { toast.error(errMessage(e, "Couldn't remove")); }
  };
  const row = (o: LeadObjectionEntry) => (
    <div key={o.id} className={cn("flex items-start gap-2 rounded-xl border px-2.5 py-2", tone(o.category),
      o.timing !== "after_estimate" && "opacity-70")}>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-xs font-bold">{categories[o.category]?.label || o.category}</span>
          {/* Alan (2026-10-09): say it plainly — "Confident" or "Not
              confident" — not a faint "maybe" on some rows and nothing on
              the rest. Not confident is the pile to check first. */}
          <span className={cn("rounded-full px-1.5 text-[9px] font-bold uppercase tracking-wide leading-4",
            o.confidence === "low" ? "bg-black/10 opacity-80" : "bg-emerald-600/15 text-emerald-900")}>
            {o.confidence === "low" ? "Not confident" : "Confident"}
          </span>
          <span className="text-[10px] opacity-70">
            {o.source === "call" ? (o.mid_call_send ? "on the call the estimate went out" : "on a call") : "by text"} · {timeAgo(o.said_at)}
          </span>
        </div>
        <p className="mt-0.5 text-xs italic leading-snug">“{o.quote}”</p>
      </div>
      <button type="button" onClick={() => remove(o)} title="Wrong — remove it"
              className="shrink-0 rounded-md p-1 opacity-50 transition hover:bg-black/5 hover:opacity-100">
        <X className="h-3.5 w-3.5" />
      </button>
    </div>
  );
  return (
    <Panel
      id="est-objections"
      className="scroll-mt-4"
      icon={MessageSquareWarning}
      title="Objections"
      sub={objections.length
        ? `${after.length} after the estimate${before.length ? ` · ${before.length} before` : ""} — read from their texts and calls`
        : "Read automatically from every new text and call"}
      accent={ACCENT.amber}
      collapsed={collapsed}
      onToggle={onToggle}
      right={
        <Button size="sm" variant="outline" onClick={scan} disabled={scanning}
                title="Read this customer's whole history now. New texts and calls are read automatically.">
          {scanning ? <Loader2 className="h-3.5 w-3.5 mr-1 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5 mr-1" />}
          Scan history
        </Button>
      }
    >
      {objections.length === 0 ? (
        <p className="text-xs text-muted-foreground">
          None found. Every text and call has been read; new ones are read as they arrive.
        </p>
      ) : (
        <div className="space-y-1.5">
          {objections.some((o) => o.category === "opt_out") ? (
            <p className="rounded-lg bg-red-600 px-2.5 py-1.5 text-xs font-semibold text-white">
              This customer asked us to stop. Check do-not-contact before reaching out.
            </p>
          ) : null}
          {after.map(row)}
          {before.length ? (
            <>
              <p className="pt-1 text-[10px] font-bold uppercase tracking-wider text-muted-foreground">Before the estimate</p>
              {before.map(row)}
            </>
          ) : null}
        </div>
      )}
    </Panel>
  );
}

/** True when an address has a house number in front of a street name —
 *  "12419 Longwood Trace Ln", not "Longwood Trace Lane", "Conroe TX",
 *  "PO BOX 745" or "# 135". The map and the measurement need the house. */
function hasHouseNumber(address: string | null | undefined): boolean {
  const a = (address || "").trim();
  if (!a || /\bp\.?\s*o\.?\s*box\b/i.test(a)) return false;
  return /(^|[^#\d])\b\d{1,6}[a-z]?\s+[a-z]{2,}/i.test(a);
}

/** One fact about the customer, with the icon doing the labelling. */
function ContactFact({
  icon: Icon, accent, label, right, children,
}: {
  icon: React.ElementType;
  accent: Accent;
  label: string;
  right?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <div className="flex items-start gap-2.5 rounded-xl border bg-muted/20 px-2.5 py-2">
      <div className={`mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-gradient-to-br ${accent.grad} shadow-sm`}>
        <Icon className="h-3.5 w-3.5 text-white" />
      </div>
      <div className="min-w-0 flex-1">
        <p className="text-[10px] font-bold uppercase tracking-wider text-muted-foreground">{label}</p>
        <div className="truncate text-sm font-medium">{children}</div>
      </div>
      {right}
    </div>
  );
}

/** "+17135550123" → "(713) 555-0123" so a number is easy to read back on a
 *  call (Alan, 2026-11-03). Display only; anything not a US number shows as is. */
function prettyPhone(p: string): string {
  const d = p.replace(/\D/g, "").replace(/^1(?=\d{10}$)/, "");
  return d.length === 10 ? `(${d.slice(0, 3)}) ${d.slice(3, 6)}-${d.slice(6)}` : p;
}

/** A contact fact you edit where it sits: tap it, change it, tick to save
 *  (Alan, 2026-10-08 — no more Edit button for the whole card). Enter saves,
 *  Escape puts it back. */
function EditableFact({
  icon, accent, label, value, display, right, onSave, placeholder, maxLength, inputMode, className, wrap,
}: {
  icon: React.ElementType;
  accent: Accent;
  label: string;
  value: string;
  display?: React.ReactNode;
  right?: React.ReactNode;
  onSave: (next: string) => Promise<void>;
  placeholder?: string;
  maxLength?: number;
  inputMode?: React.HTMLAttributes<HTMLInputElement>["inputMode"];
  className?: string;
  /** Wrap a long value onto more lines instead of cutting it off. */
  wrap?: boolean;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(value);
  const [saving, setSaving] = useState(false);
  const open = () => { setDraft(value); setEditing(true); };
  const confirm = async () => {
    const next = draft.trim();
    if (next === (value || "").trim()) { setEditing(false); return; }
    setSaving(true);
    try {
      await onSave(next);
      setEditing(false);
    } catch {
      // onSave already said why; the field stays open to fix.
    } finally {
      setSaving(false);
    }
  };
  return (
    <div className={className}>
      <ContactFact
        icon={icon}
        accent={accent}
        label={label}
        right={editing ? (
          <div className="flex shrink-0 items-center gap-1 self-center">
            <button type="button" onClick={confirm} disabled={saving} title="Save"
              className="flex h-7 w-7 items-center justify-center rounded-lg bg-emerald-600 text-white shadow-sm hover:bg-emerald-700 disabled:opacity-50">
              {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Check className="h-3.5 w-3.5" />}
            </button>
            <button type="button" onClick={() => setEditing(false)} disabled={saving} title="Cancel"
              className="flex h-7 w-7 items-center justify-center rounded-lg border text-muted-foreground hover:text-foreground">
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        ) : (
          <div className="flex shrink-0 items-center gap-1 self-center">
            {right}
            <button type="button" onClick={open} title={`Edit ${label.toLowerCase()}`}
              className="flex h-7 w-7 items-center justify-center rounded-lg text-muted-foreground hover:bg-muted hover:text-foreground">
              <Pencil className="h-3.5 w-3.5" />
            </button>
          </div>
        )}
      >
        {editing ? (
          <Input
            autoFocus
            value={draft}
            placeholder={placeholder}
            maxLength={maxLength}
            inputMode={inputMode}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") { e.preventDefault(); confirm(); }
              if (e.key === "Escape") setEditing(false);
            }}
            className="mt-0.5 h-8 text-sm"
          />
        ) : (
          <button type="button" onClick={open} className={cn("block w-full text-left hover:text-primary", wrap ? "break-words" : "truncate")}>
            {display ?? (value || "—")}
          </button>
        )}
      </ContactFact>
    </div>
  );
}

/** One package price. Signature is the one we lead with, so it is the only
 *  one painted solid; the other two sit either side of it like bronze and
 *  gold. */
function TierCard({ tier, price }: { tier: keyof typeof TIER_LOOK; price: number }) {
  const look = TIER_LOOK[tier];
  const Icon = look.icon;
  const monthly = formatMonthly(price);
  const hero = tier === "signature";
  return (
    <div className={cn(
      "relative flex items-center gap-3 overflow-hidden rounded-xl p-3",
      hero ? "bg-gradient-to-br from-stone-800 via-ink to-stone-900 text-white shadow-lg shadow-black/25 ring-1 ring-gold/50" : look.card,
    )}>
      {hero ? <div className="pointer-events-none absolute -right-8 -top-8 h-24 w-24 rounded-full bg-gold/25 blur-2xl" /> : null}
      {hero ? <div className="pointer-events-none absolute inset-x-0 top-0 h-px bg-gradient-to-r from-transparent via-gold-light/70 to-transparent" /> : null}
      <div className={cn(
        "flex h-9 w-9 shrink-0 items-center justify-center rounded-xl shadow-sm",
        hero ? "bg-gradient-to-br from-gold-light to-bronze ring-1 ring-gold-light/60 shadow-gold/30" : `bg-gradient-to-br ${look.accent.grad}`,
      )}>
        <Icon className={cn("h-4 w-4", hero ? "fill-current text-ink" : "text-white")} />
      </div>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="font-heading text-sm font-semibold">{look.label}</span>
          <span className={cn(
            "rounded-full px-1.5 py-0.5 text-[9px] font-bold uppercase tracking-wide",
            hero ? "bg-gold/25 text-gold-light ring-1 ring-gold/40" : look.accent.soft,
          )}>
            {look.tag}
          </span>
        </div>
        {monthly ? <p className={cn("text-[10px]", hero ? "text-white/70" : "text-muted-foreground")}>{monthly}</p> : null}
      </div>
      <p className={cn("font-heading font-bold tabular-nums", hero ? "text-2xl text-gold-light" : "text-lg")}>{formatCurrency(price)}</p>
    </div>
  );
}

/** A small labelled fact for the meta card. */
function Fact({ icon: Icon, label, children }: { icon: React.ElementType; label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-center gap-2 rounded-lg bg-muted/30 px-2.5 py-2">
      <Icon className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
      <div className="min-w-0">
        <p className="text-[9px] font-bold uppercase tracking-wider text-muted-foreground">{label}</p>
        <p className="truncate text-xs font-medium">{children}</p>
      </div>
    </div>
  );
}

export default function LeadDetail() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const [urlParams] = useSearchParams();
  const { trainingModeOn, activeCall, startCall } = useTrainingMode();
  const [practicing, setPracticing] = useState(false);
  const [lead, setLead] = useState<LeadDetailType | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [approving, setApproving] = useState(false);
  const [sendSms, setSendSms] = useState(true);
  // Default to also emailing the estimate — VA can uncheck. Only actually
  // sends when the lead has an email (see the checked= guard on the box).
  const [alsoEmail, setAlsoEmail] = useState(true);
  // Every Sterling send is the interactive page (Alan, 2026-11-01: "the
  // interactive page is default from now on"); the Send as chip is gone and
  // the backend picks it (A&T stays on the PDF there).
  const sendInteractive: boolean | null = true;
  // The numbered scope drawing confirmed for an interactive send (Alan,
  // 2026-10-13). Not needed when two or more saved options carry their own.
  const [scopeDrawing, setScopeDrawing] = useState<string | null>(null);
  const [optionDrafts, setOptionDrafts] = useState(0);
  const [nextNumber, setNextNumber] = useState("");
  useEffect(() => {
    if (sendInteractive) api.getNextProposalNumber().then((r) => setNextNumber(r.number)).catch(() => setNextNumber(""));
  }, [sendInteractive]);
  // Archived 2026-11-01 (Alan): no "Options in one proposal" and no "Which
  // drawing goes with this estimate?" on the send. A second price goes out
  // as its own estimate, and the estimate is the sides, never a drawing, so
  // the send never waits on one. Flip to bring them back.
  const SHOW_OPTIONS_AND_DRAWING = false;
  const SHOW_ESTIMATED_IN_PERSON = false;
  const needsDrawing = SHOW_OPTIONS_AND_DRAWING && sendInteractive === true && optionDrafts < 2;
  const [checkingResponse, setCheckingResponse] = useState(false);
  const [requestingReview, setRequestingReview] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [previewOpen, setPreviewOpen] = useState(false);
  const [leadSource, setLeadSource] = useState<string>("ad");
  const [messages, setMessages] = useState<MessageEntry[]>([]);
  const [invoiceModalOpen, setInvoiceModalOpen] = useState(() => urlParams.get("invoice") === "1");
  const [latestScheduledJob, setLatestScheduledJob] = useState<ScheduledJob | null>(null);

  const [linearFeet, setLinearFeet] = useState("");
  const [fenceHeight, setFenceHeight] = useState("");
  const [fenceAge, setFenceAge] = useState("");
  const [previouslyStained, setPreviouslyStained] = useState("");
  const [timeline, setTimeline] = useState("");
  const [confidencePct, setConfidencePct] = useState("100");
  const [zipCode, setZipCode] = useState("");
  const [fenceSides, setFenceSides] = useState<string[]>([]);
  const [additionalServices, setAdditionalServices] = useState("");
  const [additionalNotes, setAdditionalNotes] = useState("");
  const [notesExpanded, setNotesExpanded] = useState(false);
  const [militaryDiscount, setMilitaryDiscount] = useState(false);
  const [confidenceNote, setConfidenceNote] = useState("");
  const [askingAddress, setAskingAddress] = useState(false);
  const [askingNewBuild, setAskingNewBuild] = useState(false);
  const [declineModalOpen, setDeclineModalOpen] = useState(false);
  // Multi-estimate switcher — null means "auto-pick the latest editable one"
  const [selectedEstimateId, setSelectedEstimateId] = useState<string | null>(null);
  const [creatingNewEstimate, setCreatingNewEstimate] = useState(false);

  // Which cards are open. The page follows the process: before the estimate
  // goes out the inputs are open and the aftermath is folded; after it goes
  // out, the reverse. Nothing is hidden, only folded — a tap opens any card
  // (Alan, 2026-10-09: "too much going on"). Keyed by lead so a choice on
  // one customer never carries to the next.
  const [panelOpen, setPanelOpen] = useState<Record<string, boolean>>({});
  const isOpen = (key: string, dflt: boolean) => panelOpen[`${id}:${key}`] ?? dflt;
  const toggle = (key: string, dflt: boolean) =>
    setPanelOpen((p) => ({ ...p, [`${id}:${key}`]: !(p[`${id}:${key}`] ?? dflt) }));

  // Two-tab layout (2026-06-08). Estimate is the default landing tab — it's
  // what VAs hit when refining inputs and sending. Call is the cockpit Alan
  // opens before / during / after a sales call.
  //
  // The "N new" counter on the Call tab counts inbound SMS arrived since the
  // user last opened the Call tab for THIS lead. Stored per-lead in
  // localStorage so the badge resets correctly when you actually look at the
  // messages, not just when you load the page.
  // Estimators live in the Estimator tab — open straight to it for them.
  const [activeTab, setActiveTab] = useState<"estimate" | "call" | "exterior" | "upsell" | "estimator" | "companycam" | "stats">(
    () => (getCurrentUser()?.role === "estimator" ? "estimator" : "estimate"),
  );
  const callTabSeenKey = id ? `at_lead_${id}_call_seen_at` : "";
  const [callTabSeenAt, setCallTabSeenAt] = useState<string>(() => {
    if (!callTabSeenKey) return "1970-01-01T00:00:00.000Z";
    return localStorage.getItem(callTabSeenKey) || "1970-01-01T00:00:00.000Z";
  });

  useEffect(() => {
    if (!id) return;
    setLoading(true);
    Promise.all([
      api.getLead(id),
      api.getMessages(id).catch(() => []),
    ]).then(([data, msgs]) => {
      setLead(data);
      setMessages(msgs);
      // Contact fields
      setLeadSource(data.lead_source || "ad");
      // Estimator fields
      const fd = data.form_data || {};
      setLinearFeet(fd.linear_feet || "");
      setFenceHeight(normalizeHeight(fd.fence_height));
      setFenceAge(fd.fence_age || "Didn't answer");
      setPreviouslyStained(fd.previously_stained || "Didn't answer");
      setTimeline(normalizeTimeline(fd.service_timeline));
      setConfidencePct(fd.confident_pct || "100");
      setZipCode(fd.zip_code || data.zip_code || "");
      setFenceSides(pickSides(fd.fence_sides, fd.sides_wanted));
      setAdditionalServices(fd.additional_services || "");
      setAdditionalNotes(fd.additional_notes || "");
      setMilitaryDiscount(Boolean(fd.military_discount));
      setConfidenceNote(fd.confidence_note || "");

      // Auto-open the decline-reasons modal once when a lead lands in
      // DECLINED ESTIMATE without any reasons captured yet, unless the VA
      // has already skipped it. The manual "Capture decline reasons" button
      // stays available regardless.
      const fdAny = fd as Record<string, unknown>;
      const reasonsArr = (fdAny.decline_reasons as string[] | undefined) || [];
      if (
        data.ghl_pipeline_stage_id === STAGE_DECLINED &&
        reasonsArr.length === 0 &&
        !fdAny.decline_skipped
      ) {
        setDeclineModalOpen(true);
      }
    }).catch(() => toast.error("Failed to load lead")).finally(() => setLoading(false));
  }, [id]);

  // Pull the most recent ScheduledJob for this lead — Generate Invoice
  // targets a specific scheduled job (revenue is tracked there). If a lead
  // hasn't been scheduled yet, the Generate Invoice button is hidden.
  useEffect(() => {
    if (!id) return;
    api.listScheduledJobs({}).then((r) => {
      const mine = r.jobs.filter((j) => j.lead_id === id);
      if (mine.length === 0) { setLatestScheduledJob(null); return; }
      mine.sort((a, b) => (b.job_date || "").localeCompare(a.job_date || ""));
      setLatestScheduledJob(mine[0]);
    }).catch(() => {});
  }, [id]);

  // The customer's own answers from the ad form (2026-10-09): shown in
  // Estimator input, never edited. sides_wanted is their words; when they
  // parse ("inside facing" → the four insides) the picker is offered them.
  const repairsAnswer = String(lead?.form_data?.repairs ?? "").trim();
  const sidesAnswer = String(lead?.form_data?.sides_wanted ?? "").trim();
  const answerSides = sidesAnswer ? sidesFromAnswer(sidesAnswer) : null;
  const answerOnPicker = !!answerSides
    && answerSides.length === fenceSides.length
    && answerSides.every((s) => fenceSides.includes(s));

  // What the objection scanner found for this customer.
  const [objections, setObjections] = useState<LeadObjectionEntry[]>([]);
  const [objectionCats, setObjectionCats] = useState<Record<string, { label: string; winnable: boolean }>>({});
  const loadObjections = useCallback(() => {
    if (!id) return;
    api.listObjections(id)
      .then((r) => { setObjections(r.objections); setObjectionCats(r.categories); })
      .catch(() => { /* the panel just stays empty */ });
  }, [id]);
  useEffect(() => { loadObjections(); }, [loadObjections]);

  // Arriving with ?focus=inputs (from sending the fence scope): open the
  // Estimate tab and bring the Estimator Input into view once it's drawn.
  const focusedRef = useRef(false);
  useEffect(() => {
    // ?focus=measure (from Company Cam's square footage, Alan 2026-10-18):
    // the same, onto Measure & capture, opened.
    const focus = urlParams.get("focus");
    if (focusedRef.current || !lead || (focus !== "inputs" && focus !== "measure")) return;
    focusedRef.current = true;
    setActiveTab("estimate");
    if (focus === "measure") setPanelOpen((p) => ({ ...p, [`${id}:measure`]: true }));
    requestAnimationFrame(() => requestAnimationFrame(() => {
      document.getElementById(focus === "measure" ? "est-measure" : "est-inputs")?.scrollIntoView({ behavior: "smooth", block: "start" });
    }));
  }, [lead, urlParams, id]);

  // Logged call outcomes, for the "Heard back" step of the customer journey.
  const [dispositions, setDispositions] = useState<CallDispositionEntry[]>([]);
  useEffect(() => {
    if (!id) return;
    let cancelled = false;
    api.listCallDispositions(id)
      .then((r) => { if (!cancelled) setDispositions(r.dispositions || []); })
      .catch(() => { /* the step just stays open */ });
    return () => { cancelled = true; };
  }, [id]);

  // Opening a customer pulls their latest texts and calls from GHL right
  // then (Alan, 2026-10-19), instead of waiting for the background rounds.
  useEffect(() => {
    if (!id) return;
    let alive = true;
    api.refreshContactHistory(id).then((r) => {
      if (!alive || !(r.new_messages || r.new_recordings)) return;
      api.getMessages(id).then((m) => { if (alive) setMessages(m); }).catch(() => {});
      api.getLead(id).then((l) => { if (alive) setLead(l); }).catch(() => {});
    }).catch(() => {});
    return () => { alive = false; };
  }, [id]);

  // Real-time: update if customer replies or views proposal for THIS lead
  useSSE(useCallback((event) => {
    if (!id) return;
    const eventLeadId = event.data.lead_id as string;
    if (eventLeadId !== id) return;

    if (event.type === "customer_reply") {
      playReplySound();
      toast.info(`Customer replied: "${(event.data.body as string)?.slice(0, 80)}"`, { duration: 8000 });
      api.getMessages(id).then(setMessages).catch(() => {});
      api.getLead(id).then(setLead).catch(() => {});
    }
    if (event.type === "proposal_viewed") {
      playProposalViewedSound();
      toast(`${lead?.contact_name || "Customer"} is viewing their estimate right now!`, { duration: 6000 });
    }
  }, [id, lead?.contact_name]));

  // Call-tab unread counter. Counts inbound SMS that arrived after the
  // user's last visit to the Call tab for this lead. Outbound and our own
  // chatbot replies don't count — only new messages FROM the customer.
  const unreadCallCount = useMemo(() => {
    if (!messages.length) return 0;
    return messages.filter(
      (m) => m.direction === "inbound" && (m.created_at || "") > callTabSeenAt,
    ).length;
  }, [messages, callTabSeenAt]);
  void unreadCallCount; // consumed by the Call tab badge (hidden 2026-07-14; kept for restore)

  // Approval returns before the PDF worker creates its queue row. A new
  // proposal for a revised estimate gets a new token and never inherits this.
  const [scheduledProposals, setScheduledProposals] = useState<Record<string, string>>({});
  // Sorted newest-first for the switcher tabs. Cancelled estimates (e.g. a
  // retracted custom-PDF proposal) are hidden — they're managed from the
  // "Send a custom PDF" card, not the normal estimate switcher.
  const sortedEstimates: EstimateDetail[] = useMemo(() => {
    if (!lead?.estimates?.length) return [];
    return lead.estimates.filter((e) => e.status !== "cancelled").map(e => {
      const due = e.proposal_token && scheduledProposals[e.proposal_token];
      return due && !e.same_day_sms && e.status === "sent"
        ? { ...e, same_day_sms: { status: "preparing", send_at: due, sent_at: null } } : e;
    }).sort((a, b) => {
      // Pending first, then by created_at desc
      if (a.status === "pending" && b.status !== "pending") return -1;
      if (b.status === "pending" && a.status !== "pending") return 1;
      return (b.created_at || "").localeCompare(a.created_at || "");
    });
  }, [lead?.estimates, scheduledProposals]);

  // Picks the currently-displayed estimate. Null selectedEstimateId means
  // "auto-pick the most recent editable one" (latest pending → fallback to
  // first overall). Once the user clicks a tab we honor their pick.
  const estimate: EstimateDetail | undefined = useMemo(() => {
    if (!sortedEstimates.length) return undefined;
    if (selectedEstimateId) {
      const found = sortedEstimates.find((e) => e.id === selectedEstimateId);
      if (found) return found;
    }
    return sortedEstimates.find((e) => e.status === "pending") || sortedEstimates[0];
  }, [sortedEstimates, selectedEstimateId]);
  // The proposal they were sent, for the "Estimate sent" card's View button.
  const [liveProposal, setLiveProposal] = useState<{ interactive: boolean; url: string } | null>(null);
  useEffect(() => {
    if (!lead?.id || estimate?.status !== "sent") return;
    let alive = true;
    const load = () => api.getProposalLive(lead.id)
      .then((r) => { if (alive) setLiveProposal(r.proposal ? { interactive: r.proposal.interactive, url: r.proposal.url } : null); })
      .catch(() => { if (alive) setLiveProposal(null); });
    load();
    window.addEventListener("proposal-live-changed", load);
    return () => { alive = false; window.removeEventListener("proposal-live-changed", load); };
  }, [lead?.id, estimate?.status, estimate?.id]);

  // Repopulate form fields when the user switches to a different estimate
  // (so the inputs match what's actually in that estimate). The initial-load
  // effect populates from lead.form_data on first render — this effect only
  // fires on subsequent estimate changes.
  const lastLoadedEstimateRef = useRef<string | null>(null);
  useEffect(() => {
    if (!estimate) return;
    if (lastLoadedEstimateRef.current === null) {
      // First time we see the estimate, the initial-load effect already
      // populated from form_data (which mirrors the latest estimate's inputs).
      lastLoadedEstimateRef.current = estimate.id;
      return;
    }
    if (lastLoadedEstimateRef.current === estimate.id) return;
    lastLoadedEstimateRef.current = estimate.id;
    const inputs = (estimate.inputs || {}) as Record<string, unknown>;
    setLinearFeet(String(inputs.linear_feet ?? ""));
    setFenceHeight(normalizeHeight(inputs.fence_height));
    setFenceAge(String(inputs.fence_age ?? "Didn't answer"));
    setPreviouslyStained(String(inputs.previously_stained ?? "Didn't answer"));
    setTimeline(normalizeTimeline(inputs.service_timeline));
    setConfidencePct(String(inputs.confident_pct ?? "100"));
    setZipCode(String(inputs.zip_code ?? ""));
    setFenceSides(pickSides(inputs.fence_sides, inputs.sides_wanted ?? sidesAnswer));
    setAdditionalServices(String(inputs.additional_services ?? ""));
    setAdditionalNotes(String(inputs.additional_notes ?? ""));
    setMilitaryDiscount(Boolean(inputs.military_discount));
    setConfidenceNote(String(inputs.confidence_note ?? ""));
  }, [estimate, sidesAnswer]);

  const handleSaveRecalculate = async () => {
    if (!id) return;
    setSaving(true);
    try {
      const result = await api.updateFormData(
        id,
        {
          linear_feet: linearFeet,
          fence_height: fenceHeight,
          fence_age: fenceAge,
          previously_stained: previouslyStained,
          service_timeline: timeline,
          confident_pct: confidencePct,
          // The contact's ZIP is the one that prices the job.
          zip_code: lead?.zip_code || zipCode,
          fence_sides: fenceSides,
          additional_services: additionalServices,
          additional_notes: additionalNotes,
          military_discount: militaryDiscount,
          confidence_note: confidenceNote,
          include_financing: true,
        },
        estimate?.id,
      );
      // Refetch the full lead so all estimates are up-to-date — we no longer
      // overwrite estimates with [result.estimate] because that would erase
      // other estimates in the multi-estimate view.
      const fresh = await api.getLead(id);
      setLead(fresh);
      void result;
      toast.success("Estimate recalculated");
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Failed to recalculate");
    } finally {
      setSaving(false);
    }
  };

  const [pricingBusy, setPricingBusy] = useState(false);
  const toggleNewCustomerPricing = async (on: boolean) => {
    if (!id) return;
    const ask = on
      ? "Add 10% customer pricing for this customer?\n\nTheir unsent estimate gets re-priced now. If every estimate was already sent, a new one starts at the higher price. Estimates already sent stay as they are."
      : "Remove the 10% customer pricing for this customer?\n\nTheir unsent estimate goes back to the regular price. Estimates already sent stay as they are.";
    if (!window.confirm(ask)) return;
    setPricingBusy(true);
    try {
      const r = await api.setLeadCustomerPricing(id, on);
      const fresh = await api.getLead(id);
      setLead(fresh);
      if (r.changed === false) toast.info(on ? "Already on 10% customer pricing" : "Already on regular pricing");
      else if (r.recalculated === false) toast.warning("Pricing saved, but the estimate couldn't recalculate. Press Save & Recalculate.");
      else toast.success(on ? "10% customer pricing on. The estimate was re-priced." : "Back to regular pricing. The estimate was re-priced.");
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Couldn't change the pricing");
    } finally {
      setPricingBusy(false);
    }
  };

  const handleCreateNewEstimate = async () => {
    if (!id) return;
    setCreatingNewEstimate(true);
    try {
      const fresh_estimate = await api.createNewEstimate(id);
      const fresh = await api.getLead(id);
      setLead(fresh);
      setSelectedEstimateId(fresh_estimate.id);
      toast.success("New estimate started from the last one — adjust the inputs and recalculate. The earlier one stays in the history.");
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Failed to create estimate");
    } finally {
      setCreatingNewEstimate(false);
    }
  };

  const [regularWhen, setRegularWhen] = useState<SendWhen>("now");
  // Keep the scope text opt-in local to this proposal. A confirmed inside-only
  // job gets the standard message, even though the selected sides look identical.
  const [unconfirmedSend, setUnconfirmedSend] = useState<{ estimateId: string; when: "now" | "ten" } | null>(null);
  const scopeText = unconfirmedSend && unconfirmedSend.estimateId === estimate?.id ? unconfirmedSend : null;
  const sendWhen = scopeText?.when ?? regularWhen;
  const firstSms = firstFenceSms(lead, estimate, sendSms);
  const insideReady = firstSms && insideOnlySaved(lead, estimate, fenceSides, linearFeet);
  const sendClock = useNow(15_000);
  const smsState = estimate && estimateSmsState(estimate, sendClock);
  const sentAt = estimate && estimateSentAt(estimate);
  const smsToken = estimate?.proposal_token;
  const due = smsState?.pending ? smsState.sendAt : null;
  const preparing = estimate?.same_day_sms?.status === "preparing";
  useEffect(() => {
    if (!id || !smsToken || !due || !Number.isFinite(Date.parse(due))) return;
    let active = true;
    // Check once for queue creation and a few times around the worker's
    // 30-second cadence. Merge only this proposal's status, never form data.
    const refresh = async () => {
      const fresh = await api.getLead(id).catch(() => null);
      const sms = fresh?.estimates.find(e => e.proposal_token === smsToken)?.same_day_sms;
      if (!active || !sms) return;
      setLead(prev => prev?.id !== id ? prev : {
        ...prev,
        estimates: prev.estimates.map(e => e.proposal_token === smsToken && e.status === "sent"
          ? { ...e, same_day_sms: sms } : e),
      });
    };
    const wait = Math.max(0, Date.parse(due) - Date.now());
    const delays = [wait + 5_000, wait + 40_000, wait + 105_000];
    if (preparing && wait > 5_000) delays.unshift(5_000);
    const timers = delays.map(delay => window.setTimeout(refresh, delay));
    return () => { active = false; timers.forEach(timer => window.clearTimeout(timer)); };
  }, [id, smsToken, due, preparing]);
  const buffer = useMemo(() => bufferedEstimateSend(sendClock), [sendClock]);
  const bufferDisabled = !buffer.open || !sendSms || !lead?.contact_phone;
  const nearClosing = sendWhen === "ten" && buffer.open && !buffer.sendAt;
  const sendBlocked = (sendWhen === "ten" && bufferDisabled) || (!!scopeText && (!insideReady || saving || !buffer.open));
  const sendLabel = approving ? "Sending..." : sendWhen === "pick" ? "Schedule the send"
    : sendWhen === "now" || nearClosing ? tr("Send now")
    : buffer.capped ? tr("Send before closing") : tr(`Send in ${SEND_BUFFER_MINUTES} min`);
  const [withFollowups, setWithFollowups] = useState(true);
  const [scheduledDate, setScheduledDate] = useState("");
  const [scheduledTime, setScheduledTime] = useState("08:00");
  const [showScheduleJob, setShowScheduleJob] = useState(false);
  const [existingScheduledJob, setExistingScheduledJob] = useState<import("@/lib/api").ScheduledJob | null>(null);
  // Phase 3 (2026-06-08) — Calendar Glimpse precedes the Schedule modal on
  // brand-new jobs. When editing an existing job we skip the glimpse and
  // jump straight to the modal (the date is already locked).
  const [showCalendarGlimpse, setShowCalendarGlimpse] = useState(false);
  const [glimpsePickedDate, setGlimpsePickedDate] = useState<string | undefined>(undefined);

  useEffect(() => {
    if (urlParams.get("schedule") === "1" && lead) {
      api.listScheduledJobs({})
        .then((r) => setExistingScheduledJob(r.jobs.find((j) => j.lead_id === lead.id) || null))
        .catch(() => setExistingScheduledJob(null))
        .finally(() => setShowScheduleJob(true));
    }
  }, [urlParams, lead]);
  // Pre-estimate call state removed — section was cut from the UI per spec.
  // Backend Estimate.precall_* fields are still preserved for historical data.

  // Check if it's after 8 PM Central
  const isAfterHours = () => {
    const h = ctHour();
    return h >= 20 || h < 6;
  };

  // After 8 PM Central, default to tomorrow; otherwise today.
  //
  // This used to build a Date from Central wall-clock digits, add a day, then
  // call toISOString() — which shifted it a second time. At 8 PM the two
  // shifts compounded and the field defaulted TWO days out.
  const getDefaultScheduleDate = () => (ctHour() >= 20 ? ctISO(1) : ctISO(0));

  const handleApprove = async (scheduledSendAt?: string, applyTag: boolean = true) => {
    if (!estimate) return;
    if (scopeText && !insideReady) {
      toast.error(tr("Check the saved inside sections and length before sending."));
      return;
    }
    if (scopeText && !bufferedEstimateSend(Date.now()).open) {
      toast.error(tr("Send the inside-only text during Houston business hours."));
      return;
    }
    if (!sendSms && !alsoEmail) {
      toast.error("Pick at least one channel — SMS or email.");
      return;
    }
    if (scheduledSendAt && !sendSms) {
      toast.error("Scheduled sends support SMS only. Send email immediately or schedule SMS.");
      return;
    }
    if (needsDrawing && !scopeDrawing) {
      toast.error("Confirm which scope drawing goes with this estimate (under Send as).");
      document.getElementById("send-drawing")?.scrollIntoView({ behavior: "smooth", block: "center" });
      return;
    }
    setApproving(true);
    try {
      const result = await api.approveEstimate(estimate.id, {
        scopeDrawing: needsDrawing ? scopeDrawing ?? undefined : undefined,
        scheduledSendAt,
        sendSms,
        unconfirmedSections: !!scopeText,
        tenMinutePreset: sendWhen === "ten",
        alsoEmail: alsoEmail && !!lead?.contact_email,
        applyTag,
        followups: applyTag,
      });
      const scheduledAt = result.scheduled_send_at || scheduledSendAt;
      const token = result.proposal_token;
      if (sendWhen === "ten" && result.sms_scheduled && scheduledAt && token) {
        setScheduledProposals(prev => ({ ...prev, [token]: scheduledAt }));
      }
      const data = await api.getLead(id!);
      setLead(data);
      const url = result.proposal_url;
      const smsScheduled = result.sms_scheduled;
      const smsSent = result.sms_sent;
      // Surface the no-tag mode in every toast so VA knows the automation
      // skip actually applied.
      const tagNote = applyTag ? "" : " (follow-ups off)";
      if (smsScheduled) {
        playSuccessSound();
        fireConfetti();
        const sendTime = new Date(scheduledAt!).toLocaleString("en-US", {
          timeZone: "America/Chicago", month: "short", day: "numeric",
          hour: "numeric", minute: "2-digit", hour12: true,
        });
        toast.success(`SMS scheduled for ${sendTime}${tagNote}! Proposal: ${url}`, { duration: 8000 });
      } else if (smsSent) {
        playSuccessSound();
        fireConfetti();
        toast.success(`SMS sent to customer${tagNote}! Proposal: ${url}`, { duration: 8000 });
      } else if (url) {
        playWarningSound();
        toast.warning(`Estimate approved${tagNote} but SMS failed to send. Proposal link: ${url}`, { duration: 10000 });
      } else {
        playSuccessSound();
        toast.success(`Estimate approved${tagNote}!`);
      }
      if (result.opportunity_created) {
        // A call-in lead had no opportunity; the send just made one.
        toast.info("Added to Sterling Leads A — opportunity created at Estimate Sent", { duration: 8000 });
      }
      setRegularWhen("now");
      setUnconfirmedSend(null);
    } catch (e) {
      toast.error(errMessage(e, "Failed to approve"));
    } finally {
      setApproving(false);
    }
  };

  const confirmBufferedSend = () => {
    // Use a fresh clock at both ends of the dialog. The tab may have slept
    // since the last render, or the rep may have left the prompt open.
    const { open, closes, sendAt, capped } = bufferedEstimateSend(Date.now());
    if (!open || !sendSms || !lead?.contact_phone) {
      toast.error(tr("Ten-minute sends require SMS during Houston business hours."));
      return;
    }
    const customer = lead.contact_name || tr("this customer");
    const question = sendAt
      ? (isSpanish() ? `¿Enviar el presupuesto a ${customer} a las ${bothClocks(sendAt)}?`
        : `Send the estimate to ${customer} at ${bothClocks(sendAt)}?`)
      : (isSpanish() ? `¿Enviar el presupuesto a ${customer} ahora? Cerramos a las ${bothClocks(closes)}.`
        : `Send the estimate to ${customer} now? We close at ${bothClocks(closes)}.`);
    const notice = capped ? tr("The wait is slightly shorter so the text can go out before closing.") : "";
    if (!window.confirm([question, notice, scopeText ? tr(INSIDE_SMS_SUMMARY) : ""].filter(Boolean).join("\n\n"))) return;
    if (Date.now() >= (sendAt ?? closes).getTime()) {
      toast.error(tr("The send time has passed. Check the time and try again."));
      return;
    }
    handleApprove(sendAt?.toISOString(), withFollowups);
  };

  const handleCheckResponse = async () => {
    if (!id) return;
    setCheckingResponse(true);
    try {
      const result = await api.checkResponse(id);
      if (result.new_count > 0) {
        toast.success(`${result.new_count} new message(s) found`);
        const msgs = await api.getMessages(id);
        setMessages(msgs);
        const data = await api.getLead(id);
        setLead(data);
      } else {
        toast.info("No new messages");
      }
    } catch {
      toast.error("Failed to check response");
    } finally {
      setCheckingResponse(false);
    }
  };

  const handleRequestReview = async () => {
    if (!estimate) return;
    setRequestingReview(true);
    try {
      await api.requestReview(estimate.id);
      toast.success("Review request sent to Alan via SMS");
    } catch {
      toast.error("Failed to send review request");
    } finally {
      setRequestingReview(false);
    }
  };

  /** Save one contact field from where it sits. The server changes only what
   *  was sent and mirrors it to GHL. Throws so the field stays open on error. */
  const saveContactField = async (field: "contact_name" | "contact_phone" | "contact_email" | "address" | "zip_code", value: string) => {
    if (!id) return;
    try {
      const updated = await api.updateContact(id, { [field]: value });
      setLead((prev) => (prev ? { ...prev, ...updated } : prev));
      // A new address is checked with Google when the lead is read, so read
      // it again: a typo shows "Did they mean ...?" right away.
      if (field === "address" || field === "zip_code") {
        api.getLead(id).then((l) => setLead(l)).catch(() => {});
      }
      const saved = updated.contact_email || "";
      if (field === "contact_email" && saved && updated.email_ok === false) {
        toast.warning("That email doesn't look right. Check it with the customer.", { description: saved, duration: 12000 });
      } else if (field === "contact_email" && saved !== value.trim()) {
        toast.success(`Fixed a typo and saved: ${saved}`, { duration: 8000 });
      } else toast.success("Saved");
    } catch (e) {
      toast.error(errMessage(e, "Couldn't save that"));
      throw e;
    }
  };

  /** Inline source-only update (no full edit modal needed). Fired when admin
   * picks a different option from the lead-source dropdown. */
  const handleSaveLeadSource = async (next: LeadSource) => {
    if (!id) return;
    const prev = leadSource;
    setLeadSource(next);
    try {
      const updated = await api.updateContact(id, { lead_source: next });
      setLead((p) => (p ? { ...p, ...updated } : p));
      toast.success("Source updated");
    } catch {
      setLeadSource(prev);
      toast.error("Failed to save source");
    }
  };

  const handleCancel = async () => {
    const question = smsState?.pending
      ? tr("Cancel the estimate and stop the scheduled SMS? The proposal link will stop working. A text already sent cannot be recalled.")
      : "Cancel this estimate? The customer's proposal link will stop working.";
    if (!estimate || !confirm(question)) return;
    setCancelling(true);
    try {
      await api.cancelEstimate(estimate.id);
      const data = await api.getLead(id!);
      setLead(data);
      toast.success("Estimate cancelled — reverted to pending");
    } catch (e) {
      toast.error(errMessage(e, "Failed to cancel estimate"));
    } finally {
      setCancelling(false);
    }
  };

  const handleArchive = async () => {
    if (!id) return;
    if (!window.confirm(`Archive ${lead?.contact_name || "this lead"}? It'll be removed from the board and Hit List. You can restore it later.`)) return;
    try {
      await api.archiveLead(id);
      const data = await api.getLead(id);
      setLead(data);
      toast.success("Lead archived");
    } catch {
      toast.error("Failed to archive");
    }
  };

  const handleUnarchive = async () => {
    if (!id) return;
    try {
      await api.unarchiveLead(id);
      const data = await api.getLead(id);
      setLead(data);
      toast.success("Lead restored");
    } catch {
      toast.error("Failed to restore");
    }
  };

  const [exportStageId, setExportStageId] = useState<string>(V2_STAGES[0].id);
  const [exporting, setExporting] = useState(false);
  const handleExportToV2 = async () => {
    if (!id) return;
    setExporting(true);
    try {
      await api.exportToV2(id, exportStageId);
      toast.success("Exported to new pipeline");
      navigate("/leads");
    } catch {
      toast.error("Export failed");
    } finally {
      setExporting(false);
    }
  };

  if (loading) {
    return (
      <div className="p-4 sm:p-6">
        <div className="animate-pulse space-y-4">
          <div className="h-8 w-48 bg-muted rounded" />
          <div className="h-64 bg-muted rounded" />
        </div>
      </div>
    );
  }

  if (!lead) {
    return <div className="p-4 sm:p-6"><p className="text-muted-foreground">Lead not found</p></div>;
  }

  const approvalStatus = estimate?.approval_status as keyof typeof APPROVAL_CONFIG | undefined;
  // "Something to think about" (red) archived 2026-10-16 (Alan): it's the
  // first thing on the page and not worth it. Green and amber still show.
  const approvalCfg = approvalStatus && approvalStatus !== "red" ? APPROVAL_CONFIG[approvalStatus] : null;
  // Facebook-ad leads give a street + ZIP (e.g. "123 Main St., 77014"). The
  // street alone geocodes to the wrong city/state (there are hundreds of
  // "123 Main St" across the country), so always pin the map with the ZIP.
  const mapQuery = [lead.address, lead.zip_code].map((s) => (s || "").trim()).filter(Boolean).join(", ");
  const mapsUrl = lead.address
    ? `https://www.google.com/maps/@?api=1&map_action=map&basemap=satellite&center=${encodeURIComponent(mapQuery)}&zoom=20`
    : null;

  // The six stages the strip at the top of the Estimate tab shows. Each one
  // is read straight off data already on the page — nothing is stored.
  // "Replied" — they've answered us at all, usually the intake text.
  // "Heard back" — they've engaged AFTER the estimate went out: a text in,
  // or a call where we actually spoke to them. Voicemail and no-answer don't
  // count; a call logged as closed, an objection or a call-back does.
  // Kept apart from "Viewed" on purpose: viewed-and-silent is the case that
  // needs a call, and it only shows if the two are separate steps.
  // The current cycle. A customer who fills the form again starts over
  // (Alan, 2026-10-09, Allque: came in August 28th, filled the form again
  // October 8th): every step below is measured from their latest form
  // fill, so last month's estimate and last month's call don't tick boxes
  // for this visit. Leads from before GHL's cards exist have no cycle and
  // keep their whole history.
  const cycleStart = lead.intake?.restarts && lead.intake.at ? new Date(lead.intake.at).getTime() : 0;
  const inCycle = (iso: string | null | undefined) => !!iso && new Date(iso).getTime() >= cycleStart;
  const cycleEstimates = sortedEstimates.filter((e) => inCycle(e.sent_at) || inCycle(e.created_at));
  const inbound = messages.filter((m) => m.direction === "inbound" && inCycle(m.created_at));
  const firstSentAt = cycleEstimates
    .map(estimateSentAt)
    .filter((at): at is string => !!at)
    .sort()[0] || "";
  const TALKED: CallDispositionOutcome[] = [
    "closed", "objection_price", "objection_timing", "objection_spouse",
    "objection_hoa", "objection_more_estimates", "callback",
  ];
  const after = (iso: string | null | undefined) =>
    !!firstSentAt && !!iso && new Date(iso).getTime() > new Date(firstSentAt).getTime();
  const afterObjections = objections.filter((o) => o.timing === "after_estimate");
  const heardBack =
    inbound.some((m) => after(m.created_at)) ||
    dispositions.some((d) => TALKED.includes(d.outcome) && after(d.disposed_at)) ||
    afterObjections.length > 0 ||
    // A real conversation after the send — including a call that started
    // before it and was still going (the estimate sent while on the line).
    (lead.after_estimate?.calls_connected || 0) > 0;
  // Replied only counts if it happened BEFORE the first estimate went out.
  // When we sent without one — no answer to the intake text or the calls —
  // that's an override, and a reply afterwards is "Heard back", not this.
  const before = (iso: string | null | undefined) =>
    inCycle(iso) && (!firstSentAt || new Date(iso as string).getTime() <= new Date(firstSentAt).getTime());
  // "12 min", "3 h", "2 d" — how long after the form the call came.
  const fmtMinutes = (m: number) => m < 60 ? `${m} min` : m < 1440 ? `${Math.round(m / 60)} h` : `${Math.round(m / 1440)} d`;
  const disc = lead.discovery_call;
  const cameBack = !!lead.intake?.restarts && (lead.intake?.count || 1) > 1;
  const repliedFirst =
    inbound.some((m) => before(m.created_at)) ||
    dispositions.some((d) => TALKED.includes(d.outcome) && before(d.disposed_at));

  // After Ask for Address: say what is happening, so nobody has to guess.
  // GHL's automation texts the customer from the tag; this only reports it.
  const askedAt = (lead.form_data?.address_asked_at as string | undefined) || "";
  const asked = lead.form_data?.address_action === "asked_for_address";
  const firstName = (lead.contact_name || "the customer").split(" ")[0];
  const repliedSinceAsk = asked && !!askedAt &&
    messages.some((m) => m.direction === "inbound" && (m.created_at || "") > askedAt);
  const addressChase = !asked ? null
    : hasHouseNumber(lead.address)
      ? { replied: true, tone: "bg-emerald-50 text-emerald-800",
          text: `Full address received — the follow-up for it can stop.` }
      : repliedSinceAsk
        ? { replied: true, tone: "bg-sky-50 text-sky-900",
            text: `${firstName} replied since we asked — check their message for the full address and update it here.` }
        : { replied: false, tone: "bg-amber-50 text-amber-900",
            text: `Following up with ${firstName} for their full address — the GHL automation is texting them`
              + (askedAt ? ` (asked ${timeAgo(askedAt)}${lead.form_data?.address_asked_by ? ` by ${lead.form_data.address_asked_by}` : ""})` : "")
              + `. Nothing to do until they reply.` };

  const jp = lead.job_progress;
  const photos = (section: string) => jp?.photos?.[section] || 0;

  const journey: JourneyStep[] = [
    { key: "address", label: "Address", icon: MapPin, accent: ACCENT.blue, target: "est-contact",
      done: hasHouseNumber(lead.address),
      active: !!addressChase && !hasHouseNumber(lead.address),
      activeLabel: addressChase?.replied ? "They replied" : "Asking for it",
      hint: addressChase && !hasHouseNumber(lead.address)
        ? addressChase.text
        : lead.address && !hasHouseNumber(lead.address)
        ? `We only have "${lead.address}" — no house number. Ask for the full address.`
        : "Get a street address on file so the map and the pricing zone can resolve." },
    { key: "replied", label: "Replied", icon: MessageSquare, accent: ACCENT.rose, target: "est-contact",
      done: repliedFirst,
      skipped: !repliedFirst && !!firstSentAt,
      hint: !repliedFirst && firstSentAt
        ? "They never answered before we sent the estimate — sent anyway. A reply now shows under Heard back."
        : "Waiting on their first reply. Answering the intake text is the first sign they're real." },
    // The discovery call: a real phone conversation before the estimate
    // goes out — ideally the one it goes out on. Its own step (Alan,
    // 2026-10-09) because it is the metric: how fast we got them on the
    // phone, how long we talked, and later, how much better those close.
    { key: "discovery", label: "Discovery call", icon: PhoneCall, accent: ACCENT.forest, target: "est-contact",
      done: !!disc?.done,
      skipped: !disc?.done && !!firstSentAt,
      badge: disc?.done && disc.minutes_from_intake != null ? `${fmtMinutes(disc.minutes_from_intake)} after the form` : undefined,
      hint: disc?.done
        ? `Talked ${timeAgo(disc.at || "")}`
          + (disc.seconds >= 60 ? `, ${Math.round(disc.seconds / 60)} min on the phone` : "")
          + (disc.minutes_from_intake != null ? `, ${fmtMinutes(disc.minutes_from_intake)} after they came in` : "")
          + (disc.mid_call_send ? " — and the estimate went out on the call." : ".")
        : firstSentAt
          ? "The estimate went out without a conversation first. A call now counts as hearing back, not as a discovery call."
          : "Get them on the phone before the estimate goes out — best of all, send it while they're on the line." },
    // Not every customer gets a scope, so once the estimate has gone out
    // without one this reads "Skipped", not "You are here".
    { key: "scope", label: "Scope sent", icon: FileText, accent: ACCENT.amber, target: "est-measure",
      done: inCycle(lead.fence_scope_last_sent_at),
      skipped: !inCycle(lead.fence_scope_last_sent_at) && !!firstSentAt,
      hint: !inCycle(lead.fence_scope_last_sent_at) && firstSentAt
        ? "No scope of work went to this customer — the estimate was sent without one."
        : "Draw the scope on the Fence Scope tab and text it, so they confirm the sides before we price." },
    { key: "measured", label: "Measured", icon: Ruler, accent: ACCENT.violet, target: "est-measure",
      done: Number(linearFeet) > 0 || !!lead.measurement_uploaded,
      hint: "Trace the fence on the satellite and capture it — Linear Feet fills itself." },
    { key: "priced", label: "Priced", icon: Calculator, accent: ACCENT.fuchsia, target: "est-inputs",
      done: cycleEstimates.some((e) => (e.tiers?.signature || 0) > 0),
      hint: "Fill in the inputs and hit Save & Recalculate to get the three prices." },
    { key: "sent", label: "Sent", icon: Send, accent: ACCENT.cyan, target: "est-send",
      badge: lead.after_estimate?.status === "running" ? "Follow-ups on"
        : lead.after_estimate?.status === "not_started" ? "No follow-ups" : undefined,
      done: !!firstSentAt,
      hint: "Send the proposal — text and email. The follow-ups start on their own." },
    { key: "viewed", label: "Viewed", icon: Eye, accent: ACCENT.amber, target: "est-send",
      done: (lead.proposal_view_count || 0) > 0,
      hint: "Waiting on the customer to open their proposal. A call now beats a text later." },
    { key: "heard", label: "Heard back", icon: Phone, accent: ACCENT.emerald, target: "est-objections",
      done: heardBack,
      badge: afterObjections.length
        ? `${new Set(afterObjections.map((o) => o.category)).size} objection${new Set(afterObjections.map((o) => o.category)).size === 1 ? "" : "s"}`
        : undefined,
      hint: ((lead.proposal_view_count || 0) > 0
        ? "They opened it and went quiet. Call them now — this is the moment."
        : "No text or real conversation since the estimate went out. Call, then log how it went.")
        + (lead.after_estimate ? ` ${lead.after_estimate.calls_tried} call${lead.after_estimate.calls_tried === 1 ? "" : "s"} tried since, ${lead.after_estimate.calls_connected} connected.` : "") },
    { key: "booked", label: "Booked", icon: CalendarCheck, accent: ACCENT.emerald, target: "est-booking",
      done: !!latestScheduledJob || !!jp?.reserved || (lead.deposit_status || "").toLowerCase() === "paid",
      active: !!jp?.booking_date && !jp?.reserved && !latestScheduledJob,
      activeLabel: "Held, no deposit yet",
      badge: jp?.booking_date ? new Date(`${jp.booking_date}T12:00:00`).toLocaleDateString([], { month: "short", day: "numeric" }) : undefined,
      hint: jp?.booking_date && !jp?.reserved
        ? "The booking invite went out. It turns booked when the deposit is paid."
        : "Collect the deposit and put the visits on the calendar." },

    // ── The job. Read off the last scheduled visit. ──
    { key: "started", label: "Job started", icon: Paintbrush, accent: ACCENT.cyan, target: "est-booking", phase: "job",
      done: !!jp?.started_at || (!!latestScheduledJob && (!!latestScheduledJob.started_at
        || ["in_progress", "completed"].includes(latestScheduledJob.status))),
      hint: "Ticks when the crew takes their first job photo on Company Cam." },
    { key: "colour", label: "Colour chosen", icon: Palette, accent: ACCENT.fuchsia, target: "est-booking", phase: "job",
      done: !!jp?.final_color || ((jp?.color_rows || 0) > 0 && jp?.color_confirmed === jp?.color_rows),
      active: (jp?.color_rows || 0) > 0 && (jp?.color_confirmed || 0) < (jp?.color_rows || 0) && !jp?.final_color,
      activeLabel: `${jp?.color_confirmed || 0} of ${jp?.color_rows || 0} settled`,
      hint: "Confirm the stain colour for every part of the fence on Company Cam." },
    { key: "cleaned", label: "Fence cleaned", icon: Sparkles, accent: ACCENT.cyan, target: "est-booking", phase: "job",
      done: photos("clean_after") > 0,
      active: photos("clean_before") > 0 && photos("clean_after") === 0,
      activeLabel: "Getting cleaned",
      hint: "Cleaner uploads before-cleaning photos on arrival, after-cleaning photos when done." },
    { key: "stained", label: "Fence stained", icon: Paintbrush, accent: ACCENT.emerald, target: "est-booking", phase: "job",
      done: photos("stain_after") > 0,
      active: photos("stain_before") > 0 && photos("stain_after") === 0,
      activeLabel: "Getting stained",
      hint: "Stainer uploads before-staining photos on arrival, after-staining photos when done." },
    { key: "completed", label: "Job done", icon: CheckCircle2, accent: ACCENT.emerald, target: "est-booking", phase: "job",
      done: !!jp?.completed_at || (!!latestScheduledJob && (latestScheduledJob.status === "completed" || !!latestScheduledJob.completed_at)),
      hint: "Walkthrough with the customer, then the crew taps Job done at the bottom of Company Cam." },
    { key: "invoiced", label: "Invoiced", icon: Receipt, accent: ACCENT.violet, target: "est-payments", phase: "job",
      done: !!jp?.invoiced || (!!latestScheduledJob && (!!latestScheduledJob.qb_invoice_id
        || ["pending", "paid"].includes((latestScheduledJob.payment_status || "").toLowerCase()))),
      badge: jp?.invoice_paid ? "Paid" : jp?.invoiced ? "Not paid yet" : undefined,
      hint: "Generate the full invoice under Payment links — it texts them a tap-to-pay link." },
    { key: "reviewed", label: "Google review", icon: Star, accent: ACCENT.gold, target: "est-contact", phase: "job",
      done: !!lead.form_data?.google_review_left_at,
      hint: "Ask every customer for a review, happy or not. Tap here once they've left one.",
      onClick: async () => {
        const left = !lead.form_data?.google_review_left_at;
        const ok = window.confirm(left
          ? `Mark that ${lead.contact_name || "this customer"} left a Google review?`
          : "Un-mark the Google review?");
        if (!ok) return;
        try {
          const r = await api.setGoogleReview(lead.id, left);
          setLead((prev) => prev ? {
            ...prev,
            form_data: { ...prev.form_data, google_review_left_at: r.google_review_left_at || "" },
          } : prev);
          toast.success(left ? "Google review marked" : "Google review un-marked");
        } catch (e) {
          toast.error(errMessage(e, "Couldn't save"));
        }
      } },
  ];

  // What starts open on this lead, read off the journey.
  // Contact and Measure & capture always start open (Alan, 2026-10-16).
  const contactDefault = true;
  // Estimator input always starts open (Alan, 2026-10-16).
  const inputsDefault = true;
  const paymentsDefault = !!latestScheduledJob || (lead.deposit_status || "").toLowerCase() === "paid";

  return (
    <div className="p-4 sm:p-6 space-y-4 sm:space-y-6 max-w-5xl">
      {/* Sticky call script panel — auto-fills from this lead. Persistent
          open/closed state so the VA's choice survives navigation. */}
      {/* Archived 2026-10-13 with the Call List: in the way on a phone (Alan). */}
      {CALL_SCRIPT_ON ? <CallScriptPanel lead={lead} estimate={estimate} /> : null}

      {/* Header — always visible above the Estimate / Call tabs so Alan never
          loses sight of "who am I looking at" when flipping between them. */}
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
        <div className="flex items-start gap-3 min-w-0 flex-1">
        <button
          onClick={() => {
            // Go back to wherever they came from (Leads map, Daily Task List,
            // etc.) so their saved view/scroll restores. Fall back to /leads
            // when there's no in-app history (deep link / fresh tab).
            const idx = (window.history.state && window.history.state.idx) || 0;
            if (idx > 0) navigate(-1);
            else navigate("/leads");
          }}
          aria-label="Back"
          className="text-muted-foreground hover:text-foreground transition-colors shrink-0 mt-0.5"
        >
          <ArrowLeft className="h-5 w-5" />
        </button>
        {/* Every customer gets their own colour, hashed from the name, so the
            page is recognisable at a glance when flipping between leads. */}
        <div className={`flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl bg-gradient-to-br ${accentForName(lead.contact_name || "").grad} font-heading text-sm font-bold text-white shadow-md shadow-black/10 ring-2 ring-gold/40 ring-offset-2 ring-offset-background`}>
          {initials(lead.contact_name || "")}
        </div>
        <div className="min-w-0 flex-1">
          <h1 className="font-heading text-lg sm:text-2xl font-bold tracking-tight truncate">{lead.contact_name || prettyPhone(lead.contact_phone || "") || "Unknown Lead"}</h1>
          {/* Hear the name + address before dialing (2026-11-11). */}
          <ListenButton leadId={lead.id} className="mt-1" />          {/* New-customer pricing (Alan, 2026-11-04): so nobody quotes the
              old number on the phone. The estimate already includes it. */}
          {(lead.price_uplift_pct || 0) > 0 ? (
            <span className="mt-0.5 inline-flex items-center gap-1.5 rounded-full border border-amber-300 bg-amber-50 px-2 py-0.5 text-xs font-semibold text-amber-800"
              title={(lead.form_data as Record<string, unknown> | undefined)?.customer_pricing_by_hand
                ? "Switched to the 10% pricing by hand. Every price is higher, and their estimate already includes it"
                : "New customer: locked on the 10% pricing. Every price is higher, and their estimate already includes it"}>
              {(lead.form_data as Record<string, unknown> | undefined)?.customer_pricing_by_hand
                ? `10% customer pricing (+${lead.price_uplift_pct}%)`
                : `New customer pricing (+${lead.price_uplift_pct}%) 🔒`}
              {/* Only a by-hand switch comes off; new customers stay on it. */}
              {getCurrentUser()?.role === "admin" && !!(lead.form_data as Record<string, unknown> | undefined)?.customer_pricing_by_hand && (
                <button type="button" disabled={pricingBusy} onClick={() => toggleNewCustomerPricing(false)}
                  className="rounded-full px-1 text-amber-900/70 underline-offset-2 hover:underline disabled:opacity-50">
                  Remove
                </button>
              )}
            </span>
          ) : getCurrentUser()?.role === "admin" ? (
            // Owner override (Alan, 2026-11-20): put an old customer on the
            // +10% pricing by hand. Same look as the badge, dashed = off.
            <button type="button" disabled={pricingBusy} onClick={() => toggleNewCustomerPricing(true)}
              className="mt-0.5 inline-flex min-h-[28px] items-center rounded-full border border-dashed border-amber-400 px-2.5 py-0.5 text-xs font-semibold text-amber-800 hover:bg-amber-50 disabled:opacity-50">
              {pricingBusy ? "Updating prices…" : "+ Add 10% customer pricing"}
            </button>
          ) : null}
          {/* One quiet line (Alan, 2026-10-08: "all we need to know is how
              many times they viewed, when they last viewed, and when the
              estimate was sent"). Status, Responded, the follow-up flag and
              the last-call line are gone — the customer journey says all of
              that. */}
          {/* Their real area, not the GHL account name (Alan, 2026-11-03:
              every lead said "Cypress", which is just the account label). */}
          <HeaderMeta
            location={[lead.area, lead.zip_code].filter(Boolean).join(" · ") || null}
            viewCount={lead.proposal_view_count || 0}
            lastViewedAt={lead.proposal_last_viewed_at || lead.proposal_viewed_at}
            sentAt={estimate?.sent_at}
            declined={(((lead.form_data as Record<string, unknown> | undefined)?.decline_reasons as string[] | undefined) || []).length}
          />
        </div>
        </div>
        <div className="flex items-center gap-2 flex-wrap sm:shrink-0 sm:justify-end">
          {trainingModeOn && !activeCall && (
            <Button
              variant="outline"
              size="sm"
              disabled={practicing}
              onClick={async () => {
                if (!lead) return;
                setPracticing(true);
                try {
                  const sess = await api.createTrainingSessionFromLead(lead.id);
                  await startCall({
                    sessionId: sess.id,
                    persona: sess.persona as unknown as import("@/components/training/PersonaCard").Persona,
                    mood: sess.persona.default_mood || "",
                    ttsConfigured: sess.tts_configured,
                  });
                } catch (e) {
                  toast.error(errMessage(e, "Couldn't start practice call"));
                } finally {
                  setPracticing(false);
                }
              }}
              className="border-rose-500/40 text-rose-700 hover:bg-rose-500/10"
            >
              {practicing ? (
                <Loader2 className="h-4 w-4 mr-1.5 animate-spin" />
              ) : (
                <GraduationCap className="h-4 w-4 mr-1.5" />
              )}
              Practice call
            </Button>
          )}
          {/* "Open in GHL" and "Sync from GHL" — archived 2026-10-08, Alan's
              call: everything syncs from GHL on its own now. The resync
              endpoint (api.resyncStageFromGHL) and lib/ghlLink.ts are kept;
              see git history for the buttons. */}
          {/* Header button (Alan, 2026-11-03): only "Booking invite". "Capture
              Decline Reasons", "Schedule Job" and "Send $250 now" are gone from here. Decline reasons still open
              by themselves when the card moves to Declined; ScheduleJobModal
              stays below for the calendar glimpse path. */}
          <Button
            size="sm"
            onClick={() => {
              setActiveTab("estimate");
              setTimeout(() => document.getElementById("est-booking")?.scrollIntoView({ behavior: "smooth", block: "start" }), 50);
            }}
          >
            <CalendarCheck className="h-3.5 w-3.5 mr-1" />
            Booking invite
          </Button>
          {/* Hand the customer to a closer with a reason (sales sprint 2026-12-01). */}
          <ReadyToCloseButton leadId={lead.id} />
        </div>
      </div>

      {/* Closed lost on its own: the reason, their words, and the only Put back (Alan 2026-12-14). */}
      <AutoLostNote leadId={lead.id} name={lead.contact_name} />
      <CameInNote lead={lead} />

      {showCalendarGlimpse && (
        <CalendarGlimpse
          lead={lead}
          onClose={() => setShowCalendarGlimpse(false)}
          onPickDate={(date) => {
            // Close the glimpse, stash the date, open the existing modal.
            // ScheduleJobModal's `initialDate` prop seeds its jobDate state
            // so the user lands on the picked date but can still edit it.
            setGlimpsePickedDate(date);
            setShowCalendarGlimpse(false);
            setShowScheduleJob(true);
          }}
        />
      )}

      {showScheduleJob && (
        <ScheduleJobModal
          lead={lead}
          existing={existingScheduledJob}
          initialDate={glimpsePickedDate}
          onClose={() => {
            setShowScheduleJob(false);
            setExistingScheduledJob(null);
            setGlimpsePickedDate(undefined);
          }}
          onSaved={() => {
            setShowScheduleJob(false);
            setExistingScheduledJob(null);
            setGlimpsePickedDate(undefined);
            api.getLead(id!).then(setLead).catch(() => {});
            toast.success("Schedule saved");
          }}
        />
      )}

      {/* 24h delay alarm — auto-hides when no active delay. Above the tabs
          because it's an SLA emergency Alan must resolve regardless of tab.
          (The $250 deposit gate moved to the Contact Information card's
          Payment Links section in Phase 2.) */}
      <LeadDelayPanel leadId={lead.id} />

      {/* Two-tab cockpit (2026-06-08). Estimate is the default — building /
          pricing / sending the proposal. Call is the sales-call cockpit:
          last-call intel, dispositions, conversations, recordings, follow-up
          automation. The "N new" badge on Call counts inbound SMS that
          arrived since the last time this user opened the Call tab for
          THIS lead. */}
      <Tabs
        value={activeTab}
        onValueChange={(v) => {
          const next = v as "estimate" | "call" | "exterior" | "upsell" | "estimator" | "companycam" | "stats";
          setActiveTab(next);
          if (next === "call" && callTabSeenKey) {
            const now = new Date().toISOString();
            localStorage.setItem(callTabSeenKey, now);
            setCallTabSeenAt(now);
          }
        }}
      >
        {/* On a phone the five tabs are icon-over-label tiles of equal width
            (Alan, 2026-10-08: the one-row strip "looks like shit" on iPhone —
            five long labels in 32px, no icons). From `sm` up: icon beside
            the full label, as before. */}
        <TabsList className="w-full h-auto! rounded-xl bg-ink/[0.06] p-1 ring-1 ring-gold/25 sm:h-8! sm:w-auto sm:rounded-lg sm:p-[3px]">
          <TabsTrigger value="estimate" className={LEAD_TAB}>
            <Calculator /><span className="sm:hidden">Estimate</span><span className="hidden sm:inline">Estimate</span>
          </TabsTrigger>
          <TabsTrigger value="scope" className={LEAD_TAB}>
            <Ruler /><span className="sm:hidden">Scope</span><span className="hidden sm:inline">Fence Scope</span>
          </TabsTrigger>
          <TabsTrigger value="companycam" className={LEAD_TAB}>
            <Camera /><span className="sm:hidden">Company Cam</span><span className="hidden sm:inline">Company Cam</span>
          </TabsTrigger>
          {/* Call / Exterior / Upsell tabs hidden 2026-07-14 to trim visual fat.
              Their tab panels + logic are untouched; uncomment to restore. */}
          {/*
          <TabsTrigger value="call">
            Call
            {unreadCallCount > 0 && (
              <Badge className="ml-1.5 bg-rose-600 text-white text-[10px] h-4 px-1.5 leading-none">
                {unreadCallCount} new
              </Badge>
            )}
          </TabsTrigger>
          <TabsTrigger value="exterior">
            Exterior
            {(lead.exterior_photos?.length ?? 0) > 0 && (
              <Badge variant="secondary" className="ml-1.5 text-[10px] h-4 px-1.5 leading-none">
                {lead.exterior_photos!.length}
              </Badge>
            )}
          </TabsTrigger>
          <TabsTrigger value="upsell">Upsell</TabsTrigger>
          */}
          <TabsTrigger value="estimator" className={LEAD_TAB}>
            <WandSparkles /><span className="sm:hidden">Estimator</span><span className="hidden sm:inline">Estimator</span>
          </TabsTrigger>
          <TabsTrigger value="history" className={LEAD_TAB}>
            <History /><span className="sm:hidden">History</span><span className="hidden sm:inline">Activity History</span>
          </TabsTrigger>
          <TabsTrigger value="stats" className={LEAD_TAB}>
            <Hourglass /><span className="sm:hidden">Stats</span><span className="hidden sm:inline">Customer Stats</span>
          </TabsTrigger>
        </TabsList>

        <TabsContent value="estimate" className="space-y-4 sm:space-y-6 mt-4">
          {/* Six stages from "we have an address" to "it's on the calendar",
              each tappable, each the same colour it is everywhere else on
              the page. Answers "what do I do next on this lead?" before a
              single card is read. */}
          {/* The order a call goes (Alan, 2026-10-16): Contact, Measure & capture,
              Estimator input, the estimate, Send, Customer journey, Objections,
              then booking, payments and Details. One column on every screen. */}
          {/* Contact info */}
          <Panel
            id="est-contact"
            className="scroll-mt-4"
            icon={UserRound}
            title="Contact"
            sub={isOpen("contact", contactDefault)
              ? (lead.area || (lead.zip_code ? `ZIP ${lead.zip_code}` : "Who we're quoting"))
              : ([lead.contact_phone, lead.address].filter(Boolean).join(" · ") || "Who we're quoting")}
            accent={ACCENT.ink}
            collapsed={!isOpen("contact", contactDefault)}
            onToggle={() => toggle("contact", contactDefault)}
            right={(
                  <div className="flex gap-1.5 flex-wrap justify-end">
                    <Button variant="outline" size="sm" onClick={async () => {
                      setAskingAddress(true);
                      try {
                        const r = await api.askForAddress(id!);
                        const data = await api.getLead(id!);
                        setLead(data);
                        toast.success(`Tagged “${r.tag || "asking-for-address"}” — GHL will take it from here`);
                      } catch (e) { toast.error(errMessage(e, "Failed to add tag")); }
                      finally { setAskingAddress(false); }
                    }}
                    disabled={askingAddress || lead?.form_data?.address_action === "asked_for_address" || lead?.pipeline_version === "v1"}
                    title={lead?.pipeline_version === "v1" ? "Export to new pipeline first" : undefined}>
                      <Navigation className="h-3.5 w-3.5 mr-1" />
                      {lead?.form_data?.address_action === "asked_for_address" ? "Following up for address" : askingAddress ? "Tagging..." : "Ask for Address"}
                    </Button>
                    {/* New Build — archived 2026-10-08, Alan's call: focus on
                        Ask for Address. The endpoint (/leads/{id}/new-build)
                        and its SMS are kept; uncomment to bring it back. */}
                    {SHOW_NEW_BUILD && <Button variant="outline" size="sm" onClick={async () => {
                      setAskingNewBuild(true);
                      try {
                        await api.newBuild(id!);
                        const data = await api.getLead(id!);
                        setLead(data);
                        toast.success("New build SMS sent");
                      } catch { toast.error("Failed to send"); }
                      finally { setAskingNewBuild(false); }
                    }}
                    disabled={askingNewBuild || lead?.form_data?.address_action === "new_build" || lead?.pipeline_version === "v1"}
                    title={lead?.pipeline_version === "v1" ? "Export to new pipeline before sending SMS" : undefined}>
                      <MapPin className="h-3.5 w-3.5 mr-1" />
                      {lead?.form_data?.address_action === "new_build" ? "Sent" : askingNewBuild ? "Sending..." : "New Build"}
                    </Button>}
                  </div>
                )}
          >
              <>
                  {/* Each fact edits in place (Alan, 2026-10-08). ZIP sits
                      beside the address — it lives here and nowhere else;
                      the estimate reads it from the contact. */}
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                    <EditableFact icon={UserRound} accent={ACCENT.blue} label="Name"
                      value={lead.contact_name || ""} onSave={(v) => saveContactField("contact_name", v)} />
                    <EditableFact icon={Phone} accent={ACCENT.emerald} label="Phone"
                      value={lead.contact_phone || ""} display={prettyPhone(lead.contact_phone || "")} inputMode="tel"
                      right={lead.contact_phone ? (
                        <a {...(() => { const c = officeCallLink(lead.contact_phone || "", lead.ghl_location_id || "", lead.ghl_contact_id || "");
                              return c.ghl ? { href: c.href, target: "_blank", rel: "noreferrer", title: "Call in GoHighLevel (346-589-7877)" } : { href: c.href, title: "Call" }; })()}
                           className="flex h-7 w-7 items-center justify-center rounded-lg text-muted-foreground hover:bg-muted hover:text-primary">
                          <Phone className="h-3.5 w-3.5" />
                        </a>
                      ) : undefined}
                      onSave={(v) => saveContactField("contact_phone", v)} />
                    <EditableFact icon={Mail} accent={ACCENT.violet} label="Email" className="sm:col-span-2"
                      value={lead.contact_email || ""} inputMode="email"
                      onSave={(v) => saveContactField("contact_email", v)} />
                    {/* Address gets its own line on a phone, and wraps instead
                        of cutting off (Alan, 2026-10-14: "it only shows half"). */}
                    <div className="flex flex-col gap-2 sm:col-span-2 sm:flex-row">
                      <EditableFact icon={MapPin} accent={ACCENT.amber} label="Address" className="min-w-0 flex-1" wrap
                        value={lead.address || ""}
                        right={mapsUrl ? (
                          <a href={mapsUrl} target="_blank" rel="noopener noreferrer" title="Open in Google Maps"
                            className="flex h-7 w-7 items-center justify-center rounded-lg text-muted-foreground hover:bg-muted hover:text-primary">
                            <ExternalLink className="h-3.5 w-3.5" />
                          </a>
                        ) : undefined}
                        onSave={(v) => saveContactField("address", v)} />
                      <EditableFact icon={Compass} accent={ACCENT.cyan} label="ZIP" className="w-full shrink-0 sm:w-60"
                        value={lead.zip_code || ""} maxLength={5} inputMode="numeric" placeholder="77429"
                        onSave={(v) => saveContactField("zip_code", v)} />
                    </div>
                  </div>
                  {/* Google's read of the address (Alan, 2026-12-18): a typo
                      sent the measuring map to the wrong place. */}
                  <AddressCheckNote lead={lead} onChange={(l) => setLead((p) => (p ? { ...p, ...l } : p))} />
                  {/* The area line under the address is gone (Alan, 2026-11-03):
                      it's already in the header next to the ZIP. */}
                  {addressChase ? (
                    <div className="space-y-1">
                      {addressChase ? (
                        <span className={cn("flex items-start gap-1 rounded-md px-1.5 py-1 text-[11px] font-medium leading-snug",
                          addressChase.tone)}>
                          <Clock className="mt-0.5 h-3 w-3 shrink-0" />{addressChase.text}
                        </span>
                      ) : null}
                    </div>
                  ) : null}
                  {/* Inline source picker — fires save on change so admin doesn't have to enter Edit mode for this one field */}
                  <div className="flex items-center gap-2 pt-2 border-t">
                    <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">Source</span>
                    <select
                      value={leadSource}
                      onChange={(e) => handleSaveLeadSource(e.target.value as LeadSource)}
                      className="h-8 rounded-lg border border-input bg-background px-2 text-xs"
                    >
                      {leadSourceOptionsFor(leadSource).map((opt) => (
                        <option key={opt.value} value={opt.value}>{opt.label}</option>
                      ))}
                    </select>
                    <span className="text-[10px] text-muted-foreground italic ml-auto hidden sm:inline">Default = Ad. Update if this came from a different channel.</span>
                  </div>
                </>
          </Panel>

          {/* The "Satellite view" card is archived (2026-10-09, Alan: "it's
              repetitive to see the map on the measure and capture as well…
              just combine it into one"). Measure & capture below is the one
              map now, with an Open in Maps button in its header. */}

          {/* "Before you call" pre-call brief — hidden 2026-09-29, Alan's call:
              not useful in practice and it was taking up room above the
              measurement card. Component, API and the Claude dossier builder
              (services/call_prep.py) are all kept. It only ever ran on a
              button press, so hiding it costs nothing and saves the API call.
              Uncomment to bring it back. */}
          {/* <CallPrepCard leadId={lead.id} leadName={lead.contact_name} /> */}

          {/* Measure the property in place. Sits directly above the
              estimator because its output IS the estimator's first input:
              trace the fence, capture, and Linear Feet fills itself. The
              upload card below stays for the cases this can't serve — new
              construction Google Earth hasn't photographed yet, or a
              surveyor's PDF. */}
          <div id="est-measure" className="scroll-mt-4">
            <SatelliteMeasureCard
              leadId={lead.id}
              closedJob={lead.status === "closed"}
              fenceSides={fenceSides}
              collapsed={!isOpen("measure", true)}
              onToggle={() => toggle("measure", true)}
              lat={lead.lat || 0}
              lng={lead.lng || 0}
              address={lead.address || ""}
              zipCode={lead.zip_code || zipCode || ""}
              onLinearFeet={(feet) => setLinearFeet(String(feet))}
              onChange={() => {
                api.getLead(lead.id).then(setLead).catch(() => {});
              }}
            />
          </div>

          {/* The separate "Measurement screenshot" card is gone (2026-10-08,
              Alan: it and the capture photos were the same thing twice). An
              upload is now one more photo in the Measure & capture list. */}

          {/* Estimate input form */}
          <Panel
            id="est-inputs"
            className="scroll-mt-4"
            icon={Calculator}
            title="Estimator input"
            sub={isOpen("inputs", inputsDefault)
              ? "What the three prices are built from"
              : [linearFeet ? `${linearFeet} ft` : "No feet yet", fenceHeight, fenceAge]
                  .filter((v) => v && v !== "Didn't answer").join(" · ")}
            accent={ACCENT.cedar}
            collapsed={!isOpen("inputs", inputsDefault)}
            onToggle={() => toggle("inputs", inputsDefault)}
            bodyClassName="space-y-4 p-3.5"
            // The same New estimate as on the Estimate card, up here too
            // (Alan, 2026-10-17), so a changed scope starts a fresh one
            // right where the inputs get edited.
            right={(lead?.estimates?.length ?? 0) > 0 ? (
              <Button
                size="sm"
                variant="outline"
                className="h-7 text-xs"
                onClick={handleCreateNewEstimate}
                disabled={creatingNewEstimate}
                title="Start a fresh estimate from the last one's inputs — for when the scope changed or the first one was off. The sent one stays in the history."
              >
                <Plus className="h-3 w-3 mr-1" />
                {creatingNewEstimate ? "Starting…" : "New estimate"}
              </Button>
            ) : undefined}
          >
              {/* The customer's timeline: their answer, read-only. */}
              {timeline ? (() => {
                const look = TIMELINE_LOOK[timeline] ?? { grad: "from-slate-500 to-slate-700", icon: Clock, hint: "Their answer" };
                const TIcon = look.icon;
                return (
                  <div className={`flex items-center gap-3 rounded-xl bg-gradient-to-r ${look.grad} px-3 py-2.5 text-white shadow-sm`}>
                    <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-white/20 ring-1 ring-white/40">
                      <TIcon className="h-4 w-4" />
                    </div>
                    <div className="min-w-0 flex-1">
                      <p className="text-[10px] font-bold uppercase tracking-wider text-white/80">Customer's timeline</p>
                      <p className="truncate text-sm font-semibold">{timeline}</p>
                    </div>
                    <span className="shrink-0 rounded-full bg-white/20 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide">{look.hint}</span>
                  </div>
                );
              })() : null}

              {/* What they told us on the form: repairs, and which sides. */}
              {(repairsAnswer || sidesAnswer) ? (
                <div className={cn("grid gap-2", repairsAnswer && sidesAnswer && "sm:grid-cols-2")}>
                  {repairsAnswer ? (() => {
                    const look = repairsLook(repairsAnswer);
                    return <AnswerTile icon={look.icon} grad={look.grad} label="Repairs?" value={repairsAnswer} hint={look.hint} />;
                  })() : null}
                  {sidesAnswer ? (
                    <AnswerTile
                      icon={Home}
                      grad="from-violet-500 to-purple-600"
                      label="Sides?"
                      value={sidesAnswer}
                      hint={answerOnPicker ? "On the picker" : "Their words"}
                    />
                  ) : null}
                </div>
              ) : null}

              {/* Linear feet is the one number we type. ZIP lives on the
                  contact card and prices the job from there. */}
              <StatTile icon={Ruler} label="Linear feet" accent={ACCENT.violet}>
                <Input
                  type="number"
                  placeholder="e.g. 150"
                  value={linearFeet}
                  onChange={(e) => setLinearFeet(e.target.value)}
                  className="h-11 text-xl font-bold tabular-nums"
                />
              </StatTile>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <Field label="Fence height">
                  <select className={selectCls} value={fenceHeight} onChange={(e) => setFenceHeight(e.target.value)}>
                    {FENCE_HEIGHT_OPTIONS.map((o) => <option key={o} value={o}>{o}</option>)}
                    {!FENCE_HEIGHT_OPTIONS.includes(fenceHeight) ? <option value={fenceHeight}>{fenceHeight}</option> : null}
                  </select>
                  {(() => {
                    // What the customer said on the form, kept apart from
                    // what we price (backend: customer_fence_height).
                    const fd = (lead?.form_data || {}) as Record<string, unknown>;
                    const said = String(fd.customer_fence_height || (!(estimate?.inputs as Record<string, unknown> | undefined)?._saved_at ? fd.fence_height || "" : ""));
                    const saidOpt = normalizeHeight(said);
                    if (!said || saidOpt === "Didn't answer" || saidOpt === "Not sure") return null;
                    return saidOpt === fenceHeight
                      ? <p className="mt-1 text-xs font-semibold text-emerald-700">✓ Customer said {said}</p>
                      : <p className="mt-1 rounded bg-amber-100 px-2 py-1 text-xs font-bold text-amber-900">⚠️ Customer said {said}. Only change it if you measured it yourself.</p>;
                  })()}
                </Field>
                <Field label="Fence age">
                  <select className={selectCls} value={fenceAge} onChange={(e) => setFenceAge(e.target.value)}>
                    {FENCE_AGE_OPTIONS.map((o) => <option key={o} value={o}>{o}</option>)}
                  </select>
                </Field>
                <Field label="Previously stained">
                  <select className={selectCls} value={previouslyStained} onChange={(e) => setPreviouslyStained(e.target.value)}>
                    {PREVIOUSLY_STAINED_OPTIONS.map((o) => <option key={o} value={o}>{o}</option>)}
                  </select>
                </Field>
              </div>

              {/* Confidence as three buttons, green to red, instead of a
                  dropdown: the VA's own doubt should be visible at a glance. */}
              {SHOW_CONFIDENCE && <>
              <Field label="Confidence in the measurement">
                <div className="grid grid-cols-3 gap-1.5">
                  {CONFIDENCE_OPTIONS.map((o) => {
                    const on = confidencePct === o.value;
                    return (
                      <button
                        key={o.value}
                        type="button"
                        aria-pressed={on}
                        onClick={() => setConfidencePct(o.value)}
                        className={cn(
                          "h-10 rounded-xl border px-2 text-xs font-semibold transition active:scale-95",
                          on
                            ? `border-transparent bg-gradient-to-br ${CONFIDENCE_TONE[o.value]} text-white shadow-sm`
                            : "border-input bg-background text-muted-foreground hover:border-foreground/30 hover:text-foreground",
                        )}
                      >
                        {o.label}
                      </button>
                    );
                  })}
                </div>
              </Field>

              {/* Confidence Note — shown when not confident */}
              {confidencePct === "60" && (
                <Field label={<span className="text-rose-600">Why are you not confident?</span>}>
                  <textarea
                    className="w-full border border-rose-200 rounded-xl px-3 py-2 text-sm bg-rose-50/30 focus:outline-none focus:ring-2 focus:ring-rose-300 min-h-[60px]"
                    placeholder="Explain why you're not confident in this measurement..."
                    value={confidenceNote}
                    onChange={(e) => setConfidenceNote(e.target.value)}
                  />
                </Field>
              )}
              </>}

              {/* Fence Sides */}
              <Field
                label="Fence sides"
                hint={sidesAnswer
                  ? <>They wrote: <span className="font-semibold text-foreground/80">“{sidesAnswer}”</span>. Front faces the street.</>
                  : "Tap the sides that get stained. Front faces the street."}
                right={answerSides && !answerOnPicker ? (
                  <button
                    type="button"
                    onClick={() => setFenceSides(answerSides)}
                    className="text-[11px] font-semibold text-violet-700 underline underline-offset-2 hover:text-violet-900"
                  >
                    Use their answer
                  </button>
                ) : undefined}
              >
                <SidesPicker value={fenceSides} onChange={setFenceSides} />
              </Field>

              {/* Additional Services + Add-on Handled + Military Discount */}
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                {/* Only when the customer asked for something extra. */}
                {(!isBlankAnswer(lead.form_data?.additional_services) || !isBlankAnswer(additionalServices)) && (
                <Field label="Additional services">
                  <Input placeholder="e.g. gate painting, pressure washing" value={additionalServices} onChange={(e) => setAdditionalServices(e.target.value)} />
                  {additionalServices && additionalServices.toLowerCase() !== "none" && (
                    <label className="flex items-center gap-2 text-xs mt-1.5 cursor-pointer text-emerald-700">
                      <input
                        type="checkbox"
                        checked={Boolean(lead?.form_data?.addons_handled)}
                        onChange={async (e) => {
                          if (!id) return;
                          try {
                            await api.updateFormData(id, { addons_handled: e.target.checked });
                            const data = await api.getLead(id);
                            setLead(data);
                            toast.success(e.target.checked ? "Add-on marked as handled" : "Add-on unmarked");
                          } catch { toast.error("Failed"); }
                        }}
                        className="rounded border-input"
                      />
                      Add-on sent / handled
                    </label>
                  )}
                </Field>
                )}
                <Field label="Options">
                  <div className="flex flex-wrap gap-1.5">
                    {/* Financing chip removed (Alan, 2026-11-03): financing is
                        standard on every proposal, always shown. */}
                    <ToggleChip
                      on={militaryDiscount}
                      onClick={() => setMilitaryDiscount((v) => !v)}
                      icon={Shield}
                      accent={ACCENT.emerald}
                      title="Apply the military discount"
                    >
                      Military discount
                    </ToggleChip>
                  </div>
                </Field>
              </div>

              {/* Additional Notes — collapsible so long GHL notes don't dominate.
                  Hidden when the customer left none. */}
              {(!isBlankAnswer(lead.form_data?.additional_notes) || !isBlankAnswer(additionalNotes)) && (
              <Field
                label="Additional notes"
                right={additionalNotes ? (
                  <button
                    type="button"
                    onClick={() => setNotesExpanded((v) => !v)}
                    className="text-[11px] text-muted-foreground hover:text-foreground underline"
                  >
                    {notesExpanded ? "Collapse" : "Expand"}
                  </button>
                ) : undefined}
              >
                <textarea
                  className="w-full border border-input rounded-xl px-3 py-2 text-sm bg-background focus:outline-none focus:ring-2 focus:ring-ring resize-y"
                  rows={notesExpanded ? 12 : 3}
                  placeholder="Anything else the customer mentioned (special requests, gate access, pets, etc.)"
                  value={additionalNotes}
                  onChange={(e) => setAdditionalNotes(e.target.value)}
                />
              </Field>
              )}

              <Button
                onClick={handleSaveRecalculate}
                disabled={saving}
                className="h-11 w-full rounded-xl bg-gradient-to-r from-stone-800 to-ink text-sm font-semibold text-gold-light shadow-md shadow-black/20 ring-1 ring-gold/30 hover:from-stone-700 hover:to-stone-900"
              >
                <RefreshCw className={`h-4 w-4 mr-2 ${saving ? "animate-spin" : ""}`} />
                {saving ? "Recalculating..." : "Save & Recalculate"}
              </Button>
          </Panel>

          {/* Tier prices */}
          {estimate && estimate.tiers && (
            <Panel
              icon={Gem}
              title={
                <>
                  Estimate
                  {sortedEstimates.length > 1 && estimate && (
                    <span className="ml-2 text-xs font-normal text-muted-foreground">
                      #{sortedEstimates.length - sortedEstimates.findIndex((e) => e.id === estimate.id)}
                      {estimate.label && ` · ${estimate.label}`}
                    </span>
                  )}
                </>
              }
              sub="Three packages, one fence"
              accent={ACCENT.gold}
              bodyClassName="space-y-2 p-3.5"
              right={
                <Button
                  size="sm"
                  variant="outline"
                  className="h-7 text-xs"
                  onClick={handleCreateNewEstimate}
                  disabled={creatingNewEstimate}
                  title="Start a fresh estimate from this one's inputs — for when the scope changed or the first one was off. The sent one stays in the history."
                >
                  <Plus className="h-3 w-3 mr-1" />
                  {creatingNewEstimate ? "Starting…" : "New estimate"}
                </Button>
              }
            >
                {/* Every estimate on this lead, newest first. Each is a
                    revision: the scope changed, or the first was off. */}
                {sortedEstimates.length > 1 && (
                  <div className="flex flex-wrap gap-1.5 pb-1">
                    {sortedEstimates.map((e, i) => {
                      const isSel = e.id === estimate?.id;
                      const num = sortedEstimates.length - i;
                      const sigPrice = e.tiers?.signature || 0;
                      const sms = estimateSmsState(e, sendClock);
                      return (
                        <button
                          key={e.id}
                          type="button"
                          onClick={() => setSelectedEstimateId(e.id)}
                          className={`text-xs px-2.5 py-1.5 rounded-lg border transition-colors ${
                            isSel
                              ? "bg-gradient-to-br from-stone-800 to-ink text-gold-light border-transparent shadow-sm"
                              : "border-border hover:bg-muted/50"
                          }`}
                          title={e.label || `Estimate #${num}`}
                        >
                          <span className="font-semibold">#{num}</span>
                          {e.label && <span className="ml-1">· {e.label.length > 18 ? e.label.slice(0, 18) + "…" : e.label}</span>}
                          {!e.label && sigPrice > 0 && (
                            <span className="ml-1 opacity-80 tabular-nums">· {formatCurrency(sigPrice)}</span>
                          )}
                          <span className={`ml-1 text-[9px] uppercase tracking-wide ${
                            isSel ? "opacity-90" : sms ? "text-amber-700" : e.status === "sent" ? "text-emerald-600" : e.status === "pending" ? "text-amber-600" : "text-muted-foreground"
                          }`}>
                            {sms ? tr(sms.label) : e.status === "sent" ? "Sent" : e.status === "pending" ? "Pending" : e.status}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                )}
                {(["essential", "signature", "legacy"] as const).map((tier) => (
                  <TierCard key={tier} tier={tier} price={estimate.tiers[tier] || 0} />
                ))}
                {fenceSides.length > 0 && (
                  <div className="flex flex-wrap items-center gap-1 pt-1">
                    <span className="mr-1 text-[10px] font-bold uppercase tracking-wider text-muted-foreground">Sides</span>
                    {sideChips(fenceSides).map((c) => (
                      <Pill key={c.label} accent={c.group === "all" ? ACCENT.gold : c.group === "Inside" ? ACCENT.violet : ACCENT.cyan}>{c.label}</Pill>
                    ))}
                  </div>
                )}
                {estimate.breakdown.length > 0 && (
                  <BreakdownEditor
                    estimateId={estimate.id}
                    items={estimate.breakdown}
                    tiers={estimate.tiers}
                    onSaved={(updated) => {
                      setLead((prev) => {
                        if (!prev) return prev;
                        return {
                          ...prev,
                          estimates: prev.estimates.map((e) => (e.id === updated.id ? updated : e)),
                          estimate: prev.estimate?.id === updated.id ? updated : prev.estimate,
                        };
                      });
                    }}
                  />
                )}
            </Panel>
          )}

          {/* Approval status, right above Send */}
          {approvalCfg && (
            <ApprovalBanner cfg={approvalCfg} reason={estimate?.approval_reason} />
          )}

          {/* Actions */}
          {estimate && estimate.status === "pending" && (
            <Panel
              id="est-send"
              className="scroll-mt-4"
              icon={Rocket}
              title="Send the estimate"
              sub="Text and email · the follow-ups start on their own"
              accent={ACCENT.emerald}
              bodyClassName="space-y-2.5 p-3.5"
            >
              {/* Interactive sends get the interactive page as the preview: her
                  estimate, drawing and saved options, as she'll see them. */}
              {sendInteractive ? (
                <Button variant="outline" onClick={() => navigate(`/new-proposal/mockup?lead=${id}`)} className="h-10 w-full rounded-xl">
                  <Eye className="h-4 w-4 mr-2" /> Edit & Preview Interactive Proposal
                </Button>
              ) : (
                <Button variant="outline" onClick={() => navigate(`/leads/${id}/edit-pdf`)} className="h-10 w-full rounded-xl">
                  <Eye className="h-4 w-4 mr-2" /> Edit & Preview PDF
                </Button>
              )}

              {/* Pre-estimate call section removed per spec — VAs no longer
                  required to log a pre-call before sending. Backend
                  Estimate.precall_* fields stay in place for historical data. */}

              {/* Send disabled — old pipeline */}
              {lead.pipeline_version === "v1" && (
                <div className="rounded-xl border-2 border-red-300 bg-gradient-to-r from-red-50 to-rose-50 p-3">
                  <div className="flex items-start gap-2">
                    <AlertTriangle className="h-4 w-4 text-red-600 mt-0.5 shrink-0" />
                    <div>
                      <p className="text-sm font-semibold text-red-800">Send disabled — old pipeline</p>
                      <p className="text-xs text-red-700 mt-0.5">
                        The old GHL account is no longer reachable, so SMS won't deliver to the customer.
                        Use the <span className="font-semibold">Export to New Pipeline</span> card below first, then send from there.
                      </p>
                    </div>
                  </div>
                </div>
              )}

              {/* After-hours warning */}
              {isAfterHours() && sendWhen === "now" && !scopeText && lead.pipeline_version !== "v1" && (
                <div className="rounded-xl border border-amber-300 bg-gradient-to-r from-amber-50 to-orange-50 p-3">
                  <div className="flex items-start gap-2">
                    <Clock className="h-4 w-4 text-amber-600 mt-0.5 shrink-0" />
                    <div>
                      <p className="text-sm font-medium text-amber-800">It's late — consider scheduling</p>
                      <p className="text-xs text-amber-600 mt-0.5">Customers respond better to messages received between 8-9 AM</p>
                    </div>
                  </div>
                </div>
              )}

              {SHOW_OPTIONS_AND_DRAWING ? <ProposalOptionsCard leadId={lead.id} interactive={sendInteractive} onDrafts={setOptionDrafts} /> : null}
              {needsDrawing ? (
                <div id="send-drawing" className={cn("rounded-xl border p-2.5", scopeDrawing ? "border-border bg-muted/30" : "border-amber-300 bg-amber-50 dark:bg-amber-950/30")}>
                  <p className="mb-1.5 text-sm font-semibold">Which drawing goes with this estimate?</p>
                  {/* The prices being sent, right where the drawing is picked,
                      so the pairing is checked at a glance (Alan, 2026-10-14). */}
                  {estimate?.tiers ? (
                    <div className="mb-2 rounded-lg bg-background p-2 text-xs ring-1 ring-border">
                      <div className="flex flex-wrap items-baseline gap-x-2">
                        <span className="font-bold">{nextNumber || "This estimate"}</span>
                        {nextNumber ? <span className="text-muted-foreground">(number it gets when sent)</span> : null}
                      </div>
                      <div className="mt-1 grid grid-cols-3 gap-1 text-center tabular-nums">
                        {(["essential", "signature", "legacy"] as const).map((t) => (
                          <div key={t} className={cn("rounded-md px-1 py-1", t === "signature" ? "bg-violet-50 font-bold text-violet-900 dark:bg-violet-950/40 dark:text-violet-200" : "bg-muted/50")}>
                            <span className="block text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">{t}</span>
                            {formatCurrency(estimate.tiers[t] || 0)}
                          </div>
                        ))}
                      </div>
                      {(() => {
                        const inp = (estimate.inputs || {}) as Record<string, unknown>;
                        const sides = Array.isArray(inp.fence_sides) ? (inp.fence_sides as string[]) : [];
                        const feet = Number(inp.linear_feet) || 0;
                        return feet || sides.length ? (
                          <p className="mt-1 text-muted-foreground">{feet ? `${feet} ft` : ""}{feet && sides.length ? " · " : ""}{sides.join(", ")}</p>
                        ) : null;
                      })()}
                    </div>
                  ) : null}
                  <ScopeDrawingPicker leadId={lead.id} value={scopeDrawing} onChange={setScopeDrawing} />
                  {scopeDrawing ? <p className="mt-1 text-[11px] text-muted-foreground">Confirmed. It's frozen with these prices when you send.</p> : <p className="mt-1 text-[11px] font-semibold text-amber-800">Tap a drawing to confirm it. The send waits for this.</p>}
                </div>
              ) : null}
              <Field label="Send via">
                <div className="flex flex-wrap gap-1.5">
                  <ToggleChip
                    on={sendSms && !!lead.contact_phone}
                    disabled={!lead.contact_phone}
                    onClick={() => setSendSms((v) => !v)}
                    icon={MessageSquare}
                    accent={ACCENT.emerald}
                    title={lead.contact_phone ? `SMS to ${lead.contact_phone}` : "No phone on file — SMS unavailable"}
                  >
                    SMS
                    {lead.contact_phone && <span className="font-normal opacity-80">· {lead.contact_phone}</span>}
                  </ToggleChip>
                  <ToggleChip
                    on={alsoEmail && !!lead.contact_email}
                    disabled={!lead.contact_email}
                    onClick={() => setAlsoEmail((v) => !v)}
                    icon={Mail}
                    accent={ACCENT.violet}
                    title={lead.contact_email ? `Email to ${lead.contact_email}` : "No email on file — email unavailable"}
                    className="max-w-full overflow-hidden"
                  >
                    Email
                    {lead.contact_email && <span className="min-w-0 truncate font-normal opacity-80">· {lead.contact_email}</span>}
                  </ToggleChip>
                </div>
              </Field>

              {(firstSms || scopeText) && (
                <label className={cn(
                  "flex items-start gap-2.5 rounded-xl border p-3 text-sm",
                  scopeText ? "border-emerald-400 bg-emerald-50/70 dark:bg-emerald-950/30" : "border-border bg-muted/30",
                  insideReady || scopeText ? "cursor-pointer" : "cursor-default"
                )}>
                  <input
                    type="checkbox"
                    className="mt-0.5 size-4 shrink-0 accent-emerald-700"
                    checked={!!scopeText}
                    disabled={approving || (!insideReady && !scopeText)}
                    onChange={e => setUnconfirmedSend(e.target.checked ? { estimateId: estimate.id, when: "ten" } : null)}
                    aria-label={tr("Sections unconfirmed · Inside only")}
                  />
                  <span className="space-y-1">
                    <span className="flex items-center gap-1.5 font-semibold">
                      <MessageSquare className="size-4 shrink-0 text-emerald-700 dark:text-emerald-400" />
                      {tr("Sections unconfirmed · Inside only")}
                    </span>
                    {!scopeText && (
                      <span className="block text-xs text-muted-foreground">{tr("Leave unchecked if the customer confirmed their sections, even for inside only.")}</span>
                    )}
                    {!firstSms ? (
                      <span className="block text-xs font-medium text-amber-800 dark:text-amber-300">
                        {tr("This option needs SMS on the first estimate. Check the contact or uncheck this option.")}
                      </span>
                    ) : !insideReady ? (
                      <span className="block text-xs font-medium text-amber-800 dark:text-amber-300">
                        {tr("To use this text, select all four inside sections only, enter the inside length, then Save & Recalculate.")}
                      </span>
                    ) : (
                      <span className="block text-xs">
                        <strong>{tr("Priced length")} · {Number(linearFeet)} ft.</strong>{" "}
                        {tr("Measure outside fronts separately. Keep them out of the priced length.")}
                      </span>
                    )}
                    {scopeText && <span className="block text-xs">{tr(INSIDE_SMS_SUMMARY)}</span>}
                  </span>
                </label>
              )}

              {/* One row on a desktop. On a phone Send Now takes the full
                  width and the two timing buttons sit under it as a pair —
                  three in a row ran "Schedule" clean off the screen (Alan,
                  2026-10-09). */}
              {/* One choice of when, one switch for the follow-ups, one button
                  that says exactly what it does (Alan, 2026-10-14: "too many
                  buttons"). Follow-ups on = the "estimate sent" tag, which
                  starts the GHL follow-up automations; off = no tag. */}
              <Field label="When">
                <div className={cn("grid gap-1.5", scopeText ? "grid-cols-2" : "grid-cols-3")}>
                  {([["now", "Now"], ["ten", `In ${SEND_BUFFER_MINUTES} min`], ["pick", "Pick a time"]] as const).map(([k, label]) => scopeText && k === "pick" ? null : (
                    <button key={k} type="button"
                      disabled={(k === "ten" && bufferDisabled) || (!!scopeText && !buffer.open)}
                      aria-pressed={sendWhen === k}
                      onClick={() => {
                        if (scopeText && k !== "pick") setUnconfirmedSend({ ...scopeText, when: k });
                        else setRegularWhen(k);
                        if (k === "pick" && !scheduledDate) setScheduledDate(getDefaultScheduleDate());
                      }}
                      className={cn("h-10 rounded-xl text-sm font-semibold ring-1 transition disabled:cursor-not-allowed disabled:opacity-50",
                        sendWhen === k ? "bg-ink text-gold-light ring-ink" : "bg-background text-foreground ring-border hover:bg-muted")}>
                      {tr(label)}
                    </button>
                  ))}
                </div>
                {!buffer.open && (scopeText || sendSms) ? (
                  <p className="mt-2 text-xs font-medium text-amber-800 dark:text-amber-300">
                    {scopeText ? tr("Send the inside-only text during Houston business hours.") : tr("Ten-minute sends require SMS during Houston business hours.")}{" "}
                    {tr("Today in Houston")} · {formatDateCT(buffer.opens.toISOString(), { hour: "numeric", minute: "2-digit" })} – {formatDateCT(buffer.closes.toISOString(), { hour: "numeric", minute: "2-digit" })}.
                  </p>
                ) : nearClosing ? (
                  <p className="mt-2 text-xs font-medium text-amber-800 dark:text-amber-300">
                    {tr("Closing time")} · {bothClocks(buffer.closes)}. {tr("The ten-minute wait would reach closing. Confirm to send now.")}
                  </p>
                ) : null}
              </Field>
              {sendWhen === "pick" && (
                <div className="space-y-2 rounded-xl border border-blue-200 bg-blue-50/60 p-3 dark:border-blue-900 dark:bg-blue-950/30">
                  <div className="grid grid-cols-2 gap-2">
                    <Field label="Date">
                      <Input type="date" value={scheduledDate} onChange={(e) => setScheduledDate(e.target.value)} className="h-8 text-sm" />
                    </Field>
                    <Field label="Time (Houston)">
                      <Input type="time" value={scheduledTime} onChange={(e) => setScheduledTime(e.target.value)} className="h-8 text-sm" />
                    </Field>
                  </div>
                  {/* Weekday derived from the date — the check that catches an
                      off-by-one before the message goes out. The clock line
                      spells out both times for anyone working outside Houston,
                      because the field means Houston time wherever you are. */}
                  {scheduledDate && (
                    <p className="text-xs text-blue-800">
                      {dayHeader(scheduledDate)}
                      {scheduledTime && <> · {bothClocks(centralToUTC(scheduledDate, scheduledTime))}</>}
                    </p>
                  )}
                </div>
              )}
              {/* Follow-ups On/Off (Alan 2026-12-10): on by default, one tap to
                  turn off, no pop-up. */}
              <button
                type="button"
                role="switch"
                aria-checked={withFollowups}
                onClick={() => setWithFollowups((v) => !v)}
                className="flex min-h-11 w-full items-center justify-between gap-3 rounded-xl border border-border bg-muted/30 px-3 py-2 text-left"
              >
                <span className="text-sm font-semibold">Follow-ups</span>
                <span className="flex items-center gap-2">
                  <span className={`text-sm font-bold ${withFollowups ? "text-emerald-700 dark:text-emerald-400" : "text-muted-foreground"}`}>
                    {withFollowups ? "On" : "Off"}
                  </span>
                  <span className={`relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors ${withFollowups ? "bg-emerald-600" : "bg-stone-300 dark:bg-stone-600"}`}>
                    <span className={`inline-block h-5 w-5 rounded-full bg-white shadow transition-transform ${withFollowups ? "translate-x-5" : "translate-x-0.5"}`} />
                  </span>
                </span>
              </button>
              <div className="relative">
                {estimate.approval_status === "green" && !approving && !sendBlocked && lead.pipeline_version !== "v1" && (
                  <div className="pointer-events-none absolute -inset-1 animate-pulse rounded-2xl bg-gradient-to-r from-gold-light to-gold opacity-50 blur-md" />
                )}
                <Button
                  onClick={() => {
                    if (sendWhen === "now") { handleApprove(undefined, withFollowups); return; }
                    if (sendWhen === "ten") { confirmBufferedSend(); return; }
                    if (!scheduledDate) { toast.error("Pick a date"); return; }
                    // Houston wall clock to a real instant; never hardcode the offset.
                    const when = centralToUTC(scheduledDate, scheduledTime);
                    if (isNaN(when.getTime())) { toast.error("Pick a valid time"); return; }
                    handleApprove(when.toISOString(), withFollowups);
                  }}
                  disabled={approving || sendBlocked || lead.pipeline_version === "v1"}
                  title={lead.pipeline_version === "v1" ? "Export to new pipeline before sending" : undefined}
                  className="relative h-auto min-h-14 w-full flex-col gap-0 rounded-xl bg-gradient-to-r from-gold-light via-gold to-bronze py-2 text-ink shadow-md shadow-gold/30 ring-1 ring-gold-light/60 hover:from-gold hover:via-gold hover:to-bronze disabled:from-stone-300 disabled:via-stone-300 disabled:to-stone-300 disabled:text-stone-600 disabled:shadow-none disabled:ring-0"
                >
                  <span className="flex items-center text-base font-bold">
                    <Send className={`mr-2 h-4 w-4 ${approving ? "animate-spin" : ""}`} />
                    {sendLabel}
                  </span>
                </Button>
              </div>
              {/* "Estimated in Person" archived off the send 2026-11-01 (Alan). */}
              {SHOW_ESTIMATED_IN_PERSON ? (() => {
                const manuallySet = typeof (lead?.form_data as Record<string, unknown> | undefined)?.estimated_in_person === "boolean";
                const autoDetected = Boolean(lead?.estimated_in_person_auto) && !manuallySet;
                return (
                  <label className="flex items-center gap-2 text-xs mt-1 cursor-pointer text-muted-foreground w-fit">
                    <input
                      type="checkbox"
                      checked={Boolean(lead?.estimated_in_person)}
                      onChange={async (e) => {
                        if (!id) return;
                        try {
                          await api.updateFormData(id, { estimated_in_person: e.target.checked });
                          const data = await api.getLead(id);
                          setLead(data);
                          toast.success(e.target.checked ? "Marked estimated in person" : "Unmarked");
                        } catch { toast.error("Failed to save"); }
                      }}
                      className="rounded border-input"
                    />
                    Estimated in Person
                    {autoDetected && <span className="text-[10px] text-emerald-600">· auto-detected</span>}
                  </label>
                );
              })() : null}
              {/* "Request Alan's Approval" archived (Alan, 2026-10-14). */}
              {APPROVAL_REQUEST_ON && estimate.approval_status === "red" && (
                <Button variant="outline" onClick={handleRequestReview} disabled={requestingReview} className="w-full rounded-xl">
                  <Shield className={`h-4 w-4 mr-2 ${requestingReview ? "animate-spin" : ""}`} />
                  {requestingReview ? "Sending..." : "Request Alan's Approval"}
                </Button>
              )}
            </Panel>
          )}

          {estimate && estimate.status === "sent" && (
            <div id="est-send" className="relative scroll-mt-4 overflow-hidden rounded-2xl bg-gradient-to-br from-stone-800 via-ink to-stone-900 p-4 text-white shadow-lg shadow-black/25 ring-1 ring-gold/40">
              <div className="pointer-events-none absolute -right-10 -top-10 h-32 w-32 rounded-full bg-gold/25 blur-2xl" />
              <div className="pointer-events-none absolute inset-x-0 top-0 h-px bg-gradient-to-r from-transparent via-gold-light/70 to-transparent" />
              <div className="relative flex items-center gap-3">
                <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full bg-gradient-to-br from-gold-light to-bronze text-ink ring-2 ring-gold-light/50 shadow-md shadow-gold/30">
                  {smsState?.pending ? <Clock className="h-6 w-6" /> : smsState ? <AlertTriangle className="h-6 w-6" /> : <CheckCircle2 className="h-6 w-6" />}
                </div>
                <div className="min-w-0" role="status">
                  <p className="font-heading text-base font-bold leading-tight text-gold-light">{smsState ? tr(smsState.label) : "Estimate sent"}</p>
                  <p className="text-xs text-white/75">
                    {smsState ? <>{tr("Scheduled for")} {formatDateTime(smsState.sendAt)}</> : sentAt ? formatDateTime(sentAt) : ""}
                  </p>
                </div>
              </div>
              {smsState && (
                <p className="relative mt-2 text-sm text-white/90">
                  {smsState.upcoming
                    ? tr("If the customer changes or confirms sections, cancel the scheduled send before editing. This also deactivates the proposal link.")
                    : tr("Check the customer’s message thread before resending. Delivery is unconfirmed.")}
                </p>
              )}
              <div className="relative mt-3 flex flex-wrap gap-2">
                {/* What the customer got: the interactive page when it's on, else
                    the PDF. ?preview=1 so opening it here isn't their view. */}
                <a href={liveProposal?.interactive ? `${liveProposal.url}?preview=1` : api.getEstimatePdfUrl(estimate.id)} target="_blank" rel="noopener noreferrer" className="flex-1">
                  <Button variant="outline" className="h-10 w-full rounded-xl border-white/40 bg-white/10 text-white hover:bg-white/20 hover:text-white">
                    <FileText className="h-4 w-4 mr-2" /> {liveProposal?.interactive ? "View proposal" : "View PDF"}
                  </Button>
                </a>
                <Button
                  variant="outline"
                  onClick={handleCancel}
                  disabled={cancelling}
                  className="h-10 rounded-xl border-white/30 bg-white/10 text-white hover:bg-rose-600 hover:text-white"
                >
                  {cancelling ? "Cancelling..." : smsState?.pending ? tr("Cancel scheduled send") : "Cancel Estimate"}
                </Button>
              </div>
              {/* The proposal's own facts (price window, views, PDF/interactive)
                  live here now, not under Payment links (Alan, 2026-10-27). */}
              <ProposalLiveSwitch leadId={lead.id} variant="dark" />
              <FollowUpsSwitch leadId={lead.id} />
            </div>
          )}

          {/* Folded by default (Alan, 2026-10-16): the header says what's
              next; a tap opens every step. The objections live at the bottom
              of it when open (Alan, 2026-11-03: one card, not two): every
              objection the scanner found in their texts and calls, with their
              exact words. Nobody picks; a wrong one can be removed. */}
          <JourneyStrip
            collapsed={!isOpen("journey", false)}
            onToggle={() => toggle("journey", false)}
            steps={journey}
            note={cameBack
              ? `Came back ${timeAgo(lead.intake?.at || "")} — form filled ${lead.intake?.count} times. The journey restarted from there.`
              : undefined}
            footer={
              <ObjectionsPanel
                leadId={lead.id}
                objections={objections}
                categories={objectionCats}
                onChange={loadObjections}
              />
            }
          />

          {/* Our own booking invite, in place of the Google Calendar one
              (Alan, 2026-10-14). Right above the payment links: the $250
              is what confirms it. */}
          <div id="est-booking" className="scroll-mt-4"><BookingInviteCard lead={lead} /></div>
          <Panel
            id="est-payments"
            className="scroll-mt-4"
            icon={CircleDollarSign}
            title="Payment links"
            sub="The $250 deposit, then the full invoice"
            accent={ACCENT.emerald}
            collapsed={!isOpen("payments", paymentsDefault)}
            onToggle={() => toggle("payments", paymentsDefault)}
            bodyClassName="space-y-2 p-3.5"
          >
            {/* The QuickBooks $250 deposit row, archived: see SHOW_QB_DEPOSIT. */}
            {SHOW_QB_DEPOSIT && <DepositRow
              lead={lead}
              onChange={() => api.getLead(lead.id).then(setLead).catch(() => {})}
            />}
            <FullInvoiceRow
              job={latestScheduledJob}
              onGenerate={() => setInvoiceModalOpen(true)}
            />
            <StripeLinksCard leadId={lead.id} />
          </Panel>

          {/* Deposit and invoice status, under the payment links (Alan, 2026-10-16:
              order is booking invite, payment links, then the estimate). */}
          <AfterPaymentCard leadId={lead.id} />

          {/* (Follow-up automation, Messages, Chatbot, Call Recordings all
              relocated to the Call tab below.) */}

          {/* The small facts, folded (Alan, 2026-10-09). */}
          <Panel icon={Compass} title="Details" sub={`Came in ${formatDate(lead.created_at)}`} accent={ACCENT.slate}
                 collapsed={!isOpen("details", false)} onToggle={() => toggle("details", false)} bodyClassName="p-2">
            <div className="grid grid-cols-2 gap-1.5">
              <Fact icon={Calendar} label="Created">{formatDate(lead.created_at)}</Fact>
              <Fact icon={MapPin} label="ZIP">{lead.zip_code || "—"}</Fact>
              <Fact icon={Paintbrush} label="Service">{lead.service_type}</Fact>
              {/* Where they came from (Alan, 2026-10-16), moved down here from
                  the header 2026-11-03. The ad's name rides along for ads. */}
              {lead.source ? (
                <Fact icon={Rocket} label="Came from">
                  <span title={[lead.source.campaign, lead.source.ad_set, lead.source.ad].filter(Boolean).join(" › ")}>
                    {lead.source.label}{lead.source.ad || lead.source.campaign ? ` · ${lead.source.ad || lead.source.campaign}` : ""}
                  </span>
                </Fact>
              ) : null}
              {estimate && (
                <>
                  <Fact icon={Compass} label="Zone">{String(estimate.inputs?.["_zone"] ?? "—")}</Fact>
                  <Fact icon={Ruler} label="Sq ft">{String(estimate.inputs?.["_sqft"] ?? "—")}</Fact>
                </>
              )}
            </div>
          </Panel>

          {/* Estimate history — every estimate sent to this customer with
              freeform local label + input snapshot. Hides itself when the
              lead has no sent estimates yet. */}
          <EstimateHistoryCard leadId={lead.id} refreshKey={lead.estimates?.length || 0} />

          {/* Export to new pipeline (v1 leads only) */}
          {lead.pipeline_version === "v1" && (
            <Panel icon={ArrowRightCircle} title="Export to new pipeline" sub="History, estimates and contact info all come along" accent={ACCENT.blue}>
                <select
                  value={exportStageId}
                  onChange={(e) => setExportStageId(e.target.value)}
                  className={selectCls}
                  disabled={exporting}
                >
                  {V2_STAGES.map((s) => (
                    <option key={s.id} value={s.id}>{s.label}</option>
                  ))}
                </select>
                <Button onClick={handleExportToV2} disabled={exporting} className="w-full rounded-xl bg-gradient-to-r from-blue-600 to-indigo-700 text-white hover:from-blue-700 hover:to-indigo-800">
                  {exporting ? <Loader2 className="h-4 w-4 mr-2 animate-spin" /> : <ArrowRightCircle className="h-4 w-4 mr-2" />}
                  Export to "{V2_STAGES.find((s) => s.id === exportStageId)?.shortLabel}"
                </Button>
            </Panel>
          )}

          {/* "Since the estimate" moved to the Customer Stats tab (Alan,
              2026-10-14: "pointless on this page"). */}

          {/* "Send a custom PDF" — archived 2026-10-08, Alan's call: unused
              and taking up room. Component, endpoint and any proposals
              already sent through it are kept. Uncomment to bring it back. */}
          {/* <CustomProposalCard
            leadId={lead.id}
            pipelineVersion={lead.pipeline_version}
            onSent={() => { if (id) api.getLead(id).then(setLead).catch(() => {}); }}
          /> */}

          {/* Scheduled visits — archived 2026-10-16 (Alan). The booking invite
              and the calendar cover it. Component, endpoints and visits are
              kept. Uncomment to bring it back. */}
          {/* <div id="est-visits" className="scroll-mt-4">
            <ScheduledVisitsCard
              lead={lead}
              collapsed={!isOpen("visits", visitsDefault)}
              onToggle={() => toggle("visits", visitsDefault)}
            />
          </div> */}

          {/* FenceScope video estimates — hidden 2026-09-28. Route, API and
              data all kept: 3 submissions ever, none from a real customer, and
              nothing sent since 25 Aug. Uncomment to bring it back. */}
          {/* <VideoEstimateCard leadId={lead.id} /> */}

          {/* Phone only: The Hit List sits right under "Send a custom PDF".
              Desktop keeps it full-width below the grid (rendered there when
              !isMobile). Only one instance mounts, so no double fetch. */}
          {/* The Hit List moved to the Customer Stats tab (Alan, 2026-10-14). */}


          {/* Below the grid (full width inside the Estimate tab): route
              stacking hints + worker hours. NearbyJobsCard gets the wider
              canvas it couldn't have when stuffed above the grid. */}
          {SHOW_ROUTE_STACK && <NearbyJobsCard leadId={lead.id} />}
          <TimeSpentCard leadId={lead.id} />

          {/* The lead's Daily Task List row — the exact same row (stage picker,
              call log, notes, E/S/L prices, follow-up, actions) the VA sees on
              the dashboard queue, mirrored here. Desktop position; on phones
              it's rendered up under "Send a custom PDF" instead. */}
          {/* The Hit List lives on the Customer Stats tab now. */}

          {/* QuickBooks payments, archived: see SHOW_QB_PAYMENTS. */}
          {SHOW_QB_PAYMENTS && canSeeRevenue() && <LeadInvoicesCard leadId={lead.id} leadName={lead.contact_name || ""} />}
        </TabsContent>

        <TabsContent value="call" className="space-y-4 sm:space-y-6 mt-4">
          {/* Last AI call intel (Sprint 4 T4.C) — pinned at top so Alan sees
              previous-call context before pinning the next disposition. */}
          <LastCallIntelStrip leadId={lead.id} />

          {/* Disposition picker (Sprint 2 T2.A) — 10-second log post-call. */}
          <CallDispositionCard leadId={lead.id} contactName={lead.contact_name || ""} />

          {/* Recent SMS preview (Sprint 2 T2.D) — last 3 messages with a
              Check button for manual GHL pulls. */}
          <RecentConversationCard
            messages={messages}
            leadPipelineVersion={lead.pipeline_version}
            checking={checkingResponse}
            onCheck={handleCheckResponse}
          />

          {/* Full message history */}
          <Card>
            <CardHeader className="pb-3">
              <div className="flex items-center justify-between">
                <CardTitle className="text-sm sm:text-base flex items-center gap-2">
                  <MessageSquare className="h-4 w-4" /> Messages
                </CardTitle>
                <Button
                  variant="outline" size="sm"
                  onClick={handleCheckResponse}
                  disabled={checkingResponse || lead.pipeline_version === "v1"}
                  title={lead.pipeline_version === "v1" ? "Old pipeline — export to load messages" : undefined}
                >
                  <RefreshCw className={`h-3.5 w-3.5 mr-1 ${checkingResponse ? "animate-spin" : ""}`} />
                  Check
                </Button>
              </div>
            </CardHeader>
            <CardContent>
              {lead.pipeline_version === "v1" ? (
                <p className="text-sm text-muted-foreground text-center py-4">
                  Messages won't load — the old GHL account is no longer reachable.
                  Export to the new pipeline to enable message sync.
                </p>
              ) : messages.length === 0 ? (
                <p className="text-sm text-muted-foreground text-center py-4">No messages yet</p>
              ) : (
                <MessageList messages={messages} />
              )}
            </CardContent>
          </Card>

          {/* Chatbot conversation */}
          <ChatbotMessagesCard leadId={id!} />

          {/* Call recordings + AI analysis (Sprint 4) */}
          <CallRecordingsCard leadId={id!} />

          {/* Automated follow-up runs (admin-only — self-gates) */}
          <FollowUpStatusPanel
            lead={lead}
            onLeadUpdated={() => { if (id) api.getLead(id).then(setLead).catch(() => {}); }}
          />
        </TabsContent>

        <TabsContent value="scope" className="space-y-4 sm:space-y-6 mt-4">
          <FenceScopeSummaryCard leadId={lead.id} />
        </TabsContent>

        <TabsContent value="exterior" className="space-y-4 sm:space-y-6 mt-4">
          <ExteriorTab lead={lead} onChange={(updated) => setLead(updated)} />
        </TabsContent>

        <TabsContent value="upsell" className="space-y-4 sm:space-y-6 mt-4">
          <UpsellTab lead={lead} />
        </TabsContent>

        {/* Company Cam — the job-site record. Mounted lazily: it creates its
            own row and imports the fence scope drawing on first open, so it
            must not fire for every lead page view. */}
        <TabsContent value="companycam" className="space-y-4 sm:space-y-6 mt-4">
          {activeTab === "companycam" ? <CompanyCamTab leadId={lead.id} /> : null}
        </TabsContent>

        <TabsContent value="estimator" className="space-y-4 sm:space-y-6 mt-4">
          <Card>
            <CardContent className="p-4">
              <EstimatorLeadPanel leadId={lead.id} />
            </CardContent>
          </Card>
        </TabsContent>

        {/* Customer stats: the follow-up texts and calls since the estimate,
            off the Estimate tab (Alan, 2026-10-14). */}
        <TabsContent value="stats" className="space-y-4 sm:space-y-6 mt-4">
          {lead.after_estimate
            ? <SinceEstimateCard info={lead.after_estimate} discovery={lead.discovery_call} />
            : <p className="rounded-xl border border-dashed px-4 py-6 text-center text-sm text-muted-foreground">No estimate has gone out yet, so there's nothing to count.</p>}
          {/* The lead's row from the daily queue, under the follow-ups
              (Alan, 2026-10-14: moved off the Estimate tab). */}
          <Panel icon={Flame} title="The Hit List" sub="This lead's row from the daily queue" accent={ACCENT.rose}
                 collapsed={!isOpen("hitlist", true)} onToggle={() => toggle("hitlist", true)}>
            <DailyTaskList leadId={lead.id} />
          </Panel>
        </TabsContent>

        <TabsContent value="history" className="space-y-4 sm:space-y-6 mt-4">
          <Card>
            <CardHeader>
              <CardTitle className="text-base">Activity History</CardTitle>
            </CardHeader>
            <CardContent className="p-4 pt-0">
              <LeadActivityHistory leadId={lead.id} />
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>

      {/* Archive — parked at the very bottom (and behind a confirm) so a lead
          never gets archived by accident. */}
      <div className="mt-8 pt-6 border-t flex justify-center">
        {lead.status === "archived" ? (
          <Button variant="outline" onClick={handleUnarchive} className="max-w-xs">
            <ArchiveRestore className="h-4 w-4 mr-2" /> Restore from Archive
          </Button>
        ) : (
          <Button variant="ghost" onClick={handleArchive} className="max-w-xs text-muted-foreground hover:text-destructive">
            <Archive className="h-4 w-4 mr-2" /> Archive Lead
          </Button>
        )}
      </div>

      {/* PDF Preview Modal */}
      {estimate && lead && (
        <PdfPreviewModal
          open={previewOpen}
          onOpenChange={setPreviewOpen}
          lead={lead}
          estimate={estimate}
          fenceSides={fenceSides}
          onSent={async () => {
            const data = await api.getLead(id!);
            setLead(data);
          }}
        />
      )}

      {/* Decline Reasons Modal */}
      {lead && (
        <DeclineReasonsModal
          open={declineModalOpen}
          onOpenChange={setDeclineModalOpen}
          leadId={lead.id}
          existingReasons={(((lead.form_data as Record<string, unknown> | undefined)?.decline_reasons) as string[] | undefined) || []}
          existingOtherText={String((lead.form_data as Record<string, unknown> | undefined)?.decline_other_text || "")}
          onSaved={async () => {
            const data = await api.getLead(id!);
            setLead(data);
          }}
        />
      )}

      {/* Generate Invoice modal */}
      {invoiceModalOpen && latestScheduledJob && lead && (
        <GenerateInvoiceModal
          job={latestScheduledJob}
          lead={lead}
          onClose={() => setInvoiceModalOpen(false)}
          onSaved={(updatedJob) => {
            setLatestScheduledJob(updatedJob);
            setInvoiceModalOpen(false);
          }}
        />
      )}
    </div>
  );
}


function ChatbotMessagesCard({ leadId }: { leadId: string }) {
  const [messages, setMessages] = useState<{ id: string; direction: string; content: string; is_escalated?: boolean; escalation_reason?: string; created_at: string }[]>([]);
  const [reply, setReply] = useState("");
  const [sending, setSending] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [summary, setSummary] = useState<string | null>(null);
  const [loadingSummary, setLoadingSummary] = useState(false);
  const endRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    api.getChatbotLeadMessages(leadId)
      .then((msgs) => { setMessages(msgs); setLoaded(true); })
      .catch(() => setLoaded(true));
  }, [leadId]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  const fetchSummary = () => {
    setLoadingSummary(true);
    api.getChatbotSummary(leadId)
      .then((res) => setSummary(res.summary))
      .catch(() => setSummary("Failed to load summary."))
      .finally(() => setLoadingSummary(false));
  };

  const handleReply = async () => {
    if (!reply.trim() || sending) return;
    setSending(true);
    try {
      const result = await api.chatbotReply(leadId, reply.trim());
      setReply("");
      const msgs = await api.getChatbotLeadMessages(leadId);
      setMessages(msgs);
      if (result.nudge_scheduled) {
        toast.success("Reply sent as Amy — customer will be nudged in 2 min if they left the page");
      } else {
        toast.success("Reply sent as Amy");
      }
    } catch {
      toast.error("Failed to send reply");
    } finally {
      setSending(false);
    }
  };

  if (!loaded) return null;

  return (
    <Card id="chatbot">
      <CardHeader className="pb-3">
        <CardTitle className="text-sm sm:text-base flex items-center gap-2">
          <MessageSquare className="h-4 w-4 text-amber-600" /> Chatbot Messages
        </CardTitle>
      </CardHeader>
      <CardContent>
        {/* AI Summary */}
        {messages.length > 0 && (
          <div className="mb-3 pb-3 border-b">
            {summary === null ? (
              <Button variant="outline" size="sm" onClick={fetchSummary} disabled={loadingSummary} className="w-full">
                {loadingSummary ? (
                  <><Loader2 className="h-3.5 w-3.5 mr-1.5 animate-spin" /> Generating summary...</>
                ) : (
                  <><WandSparkles className="h-3.5 w-3.5 mr-1.5" /> Generate AI Summary</>
                )}
              </Button>
            ) : (
              <div className="bg-violet-50 border border-violet-200 rounded-lg p-3">
                <p className="text-xs font-semibold text-violet-700 mb-1.5 flex items-center gap-1">
                  <WandSparkles className="h-3 w-3" /> AI Summary
                </p>
                <div className="text-sm text-violet-900 whitespace-pre-line">{summary}</div>
              </div>
            )}
          </div>
        )}

        {messages.length === 0 ? (
          <p className="text-sm text-muted-foreground text-center py-4">No chatbot conversations yet</p>
        ) : (
          <div className="space-y-2 max-h-[300px] overflow-y-auto">
            {messages.map((msg) => (
              <div key={msg.id}>
                {msg.is_escalated && (
                  <div className="flex items-center gap-1 text-[10px] text-amber-600 bg-amber-50 rounded px-2 py-1 mb-1">
                    <AlertTriangle className="h-3 w-3" />
                    Escalated: {msg.escalation_reason || "Could not answer"}
                  </div>
                )}
                <div className={`rounded-lg px-3 py-2 text-sm max-w-[85%] ${
                  msg.direction === "user"
                    ? "bg-muted mr-auto"
                    : msg.direction === "human"
                    ? "bg-blue-50 border border-blue-200 ml-auto text-right"
                    : "bg-amber-50 border border-amber-200 ml-auto text-right"
                }`}>
                  <p className="text-xs font-medium text-muted-foreground mb-0.5">
                    {msg.direction === "user" ? "Customer" : msg.direction === "human" ? "Team (as Amy)" : "Amy"} — {timeAgo(msg.created_at)}
                  </p>
                  <p>{msg.content}</p>
                </div>
              </div>
            ))}
            <div ref={endRef} />
          </div>
        )}

        {/* Reply as Amy */}
        <div className="mt-3 pt-3 border-t space-y-1.5">
          <div className="flex items-center gap-2">
            <input
              type="text"
              value={reply}
              onChange={(e) => setReply(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && handleReply()}
              placeholder="Reply as Amy..."
              className="flex-1 px-3 py-1.5 rounded-md border text-sm focus:outline-none focus:ring-1 focus:ring-primary"
            />
            <Button size="sm" onClick={handleReply} disabled={!reply.trim() || sending}>
              <Send className="h-3.5 w-3.5" />
            </Button>
          </div>
          <p className="text-[10px] text-muted-foreground px-1">
            Tip: Start with "Exact:" to send your message word-for-word as Amy
          </p>
        </div>
      </CardContent>
    </Card>
  );
}


function pickRecorderMime(): { mime: string; ext: string } {
  const candidates: { mime: string; ext: string }[] = [
    { mime: "audio/webm;codecs=opus", ext: "webm" },
    { mime: "audio/webm", ext: "webm" },
    { mime: "audio/mp4", ext: "m4a" },
    { mime: "audio/mp4;codecs=mp4a.40.2", ext: "m4a" },
    { mime: "audio/ogg;codecs=opus", ext: "ogg" },
  ];
  for (const c of candidates) {
    if (typeof MediaRecorder !== "undefined" && MediaRecorder.isTypeSupported(c.mime)) return c;
  }
  return { mime: "", ext: "webm" };
}

function CallRecordingsCard({ leadId }: { leadId: string }) {
  const [recordings, setRecordings] = useState<CallRecordingEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [uploading, setUploading] = useState(false);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [recState, setRecState] = useState<"idle" | "recording" | "uploading" | "done">("idle");
  const [elapsed, setElapsed] = useState(0);
  const [playingId, setPlayingId] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const recorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const streamRef = useRef<MediaStream | null>(null);
  const timerRef = useRef<number | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);

  const loadCalls = useCallback(() => {
    api.getLeadCalls(leadId)
      .then(setRecordings)
      .catch(() => {})
      .finally(() => setLoading(false));
  }, [leadId]);

  const handleToggleFavorite = async (rec: CallRecordingEntry) => {
    const next = !rec.is_favorite;
    setRecordings((prev) => prev.map((r) => (r.id === rec.id ? { ...r, is_favorite: next } : r)));
    try {
      await api.setCallFavorite(rec.id, next);
    } catch {
      toast.error("Couldn't update favorite");
      setRecordings((prev) => prev.map((r) => (r.id === rec.id ? { ...r, is_favorite: !next } : r)));
    }
  };

  const handleArchive = async (rec: CallRecordingEntry) => {
    if (!confirm("Archive this recording? The 'called' icon will be removed if no other recordings remain.")) return;
    try {
      await api.archiveCall(rec.id);
      toast.success("Recording archived");
      loadCalls();
    } catch (e) {
      toast.error(errMessage(e, "Couldn't archive"));
    }
  };

  const handleRetry = async (rec: CallRecordingEntry) => {
    try {
      await api.retryCallTranscription(rec.id);
      toast.success("Retrying transcription...");
      setTimeout(loadCalls, 5000);
      setTimeout(loadCalls, 15000);
    } catch {
      toast.error("Couldn't retry");
    }
  };

  const handlePlay = (rec: CallRecordingEntry) => {
    if (playingId === rec.id) {
      audioRef.current?.pause();
      setPlayingId(null);
      return;
    }
    audioRef.current?.pause();
    const audio = new Audio(api.getCallAudioUrl(rec.id));
    audio.onended = () => setPlayingId(null);
    audio.onerror = () => { toast.error("Couldn't play recording"); setPlayingId(null); };
    audio.play().catch(() => { toast.error("Couldn't play recording"); setPlayingId(null); });
    audioRef.current = audio;
    setPlayingId(rec.id);
  };

  useEffect(() => { loadCalls(); }, [loadCalls]);

  // Warn before tab close while recording
  useEffect(() => {
    if (recState !== "recording") return;
    const handler = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "Recording in progress — leaving will lose it.";
      return e.returnValue;
    };
    window.addEventListener("beforeunload", handler);
    return () => window.removeEventListener("beforeunload", handler);
  }, [recState]);

  const stopTimer = () => {
    if (timerRef.current !== null) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
  };

  const releaseStream = () => {
    streamRef.current?.getTracks().forEach((t) => t.stop());
    streamRef.current = null;
  };

  const triggerUpload = async (file: File) => {
    try {
      await api.uploadCallRecording(file, leadId);
      toast.success("Recording uploaded — transcribing and analyzing...");
      setTimeout(loadCalls, 5000);
      setTimeout(loadCalls, 15000);
      setTimeout(loadCalls, 30000);
    } catch {
      toast.error("Upload failed");
      throw new Error("upload failed");
    }
  };

  const handleStartRecording = async () => {
    if (typeof MediaRecorder === "undefined" || !navigator.mediaDevices?.getUserMedia) {
      toast.error("Recording not supported in this browser");
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      streamRef.current = stream;
      const { mime, ext } = pickRecorderMime();
      const recorder = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
      recorderRef.current = recorder;
      chunksRef.current = [];

      recorder.ondataavailable = (e) => {
        if (e.data && e.data.size > 0) chunksRef.current.push(e.data);
      };
      recorder.onstop = async () => {
        stopTimer();
        releaseStream();
        const blob = new Blob(chunksRef.current, { type: mime || "audio/webm" });
        chunksRef.current = [];
        if (blob.size === 0) {
          setRecState("idle");
          setElapsed(0);
          return;
        }
        setRecState("uploading");
        const filename = `call-${Date.now()}.${ext}`;
        const file = new File([blob], filename, { type: blob.type });
        try {
          await triggerUpload(file);
          setRecState("done");
          setTimeout(() => { setRecState("idle"); setElapsed(0); }, 3000);
        } catch {
          setRecState("idle");
          setElapsed(0);
        }
      };

      recorder.start();
      setElapsed(0);
      setRecState("recording");
      timerRef.current = window.setInterval(() => setElapsed((s) => s + 1), 1000);
    } catch (err) {
      const msg = errName(err) === "NotAllowedError"
        ? "Microphone permission denied"
        : "Could not start recording";
      toast.error(msg);
      releaseStream();
    }
  };

  const handleStopRecording = () => {
    if (recorderRef.current && recorderRef.current.state !== "inactive") {
      recorderRef.current.stop();
    }
  };

  const handleCancelRecording = () => {
    chunksRef.current = [];
    if (recorderRef.current && recorderRef.current.state !== "inactive") {
      // Detach onstop so cancellation doesn't trigger upload
      recorderRef.current.onstop = () => {
        stopTimer();
        releaseStream();
      };
      recorderRef.current.stop();
    } else {
      stopTimer();
      releaseStream();
    }
    setRecState("idle");
    setElapsed(0);
  };

  // Cleanup on unmount
  useEffect(() => () => {
    stopTimer();
    releaseStream();
    audioRef.current?.pause();
    if (recorderRef.current && recorderRef.current.state !== "inactive") {
      recorderRef.current.onstop = null;
      try { recorderRef.current.stop(); } catch { /* already stopped */ }
    }
  }, []);

  const fmtElapsed = (s: number) => {
    const m = Math.floor(s / 60);
    const r = s % 60;
    return `${m}:${r.toString().padStart(2, "0")}`;
  };

  const handleUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setUploading(true);
    try {
      await api.uploadCallRecording(file, leadId);
      toast.success("Recording uploaded — transcribing and analyzing...");
      // Poll for results after a delay
      setTimeout(loadCalls, 5000);
      setTimeout(loadCalls, 15000);
      setTimeout(loadCalls, 30000);
    } catch { toast.error("Upload failed"); }
    finally {
      setUploading(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  };

  const scoreColor = (score: number) => {
    if (score >= 7) return "text-green-600 bg-green-50";
    if (score >= 4) return "text-amber-600 bg-amber-50";
    return "text-red-600 bg-red-50";
  };

  const formatDuration = (secs: number) => {
    if (!secs) return "—";
    const m = Math.floor(secs / 60);
    const s = secs % 60;
    return `${m}:${s.toString().padStart(2, "0")}`;
  };

  return (
    <Card>
      <CardHeader className="pb-3">
        <div className="flex items-center justify-between gap-2 flex-wrap">
          <CardTitle className="text-sm sm:text-base flex items-center gap-2">
            <Mic className="h-4 w-4 text-purple-600" /> Call Recordings
          </CardTitle>
          <div className="flex gap-2 flex-wrap">
            {recState === "idle" && (
              <Button
                variant="default"
                size="sm"
                className="bg-red-600 hover:bg-red-700 text-white"
                onClick={handleStartRecording}
                title="Put your phone on speakerphone first, then start"
              >
                <Mic className="h-3.5 w-3.5 mr-1" />
                Record Call
              </Button>
            )}
            {recState === "recording" && (
              <>
                <div className="flex items-center gap-2 px-2.5 py-1 rounded-md bg-red-50 border border-red-200">
                  <span className="h-2 w-2 rounded-full bg-red-600 animate-pulse" />
                  <span className="text-xs font-mono font-semibold text-red-700">{fmtElapsed(elapsed)}</span>
                </div>
                <Button variant="default" size="sm" className="bg-red-600 hover:bg-red-700 text-white" onClick={handleStopRecording}>
                  Stop
                </Button>
                <Button variant="outline" size="sm" onClick={handleCancelRecording}>
                  Cancel
                </Button>
              </>
            )}
            {recState === "uploading" && (
              <div className="flex items-center gap-2 px-2.5 py-1 text-xs text-muted-foreground">
                <Loader2 className="h-3.5 w-3.5 animate-spin" /> Uploading...
              </div>
            )}
            {recState === "done" && (
              <div className="flex items-center gap-2 px-2.5 py-1 text-xs text-green-700">
                <CheckCircle2 className="h-3.5 w-3.5" /> Saved
              </div>
            )}
            <Button variant="outline" size="sm" onClick={() => fileRef.current?.click()} disabled={uploading || recState !== "idle"}>
              <Upload className="h-3.5 w-3.5 mr-1" />
              {uploading ? "Uploading..." : "Upload"}
            </Button>
            <input ref={fileRef} type="file" accept="audio/*,.mp3,.wav,.m4a,.ogg" className="hidden" onChange={handleUpload} />
            <Button variant="outline" size="sm" onClick={loadCalls}>
              <RefreshCw className="h-3.5 w-3.5" />
            </Button>
          </div>
        </div>
        {recState === "idle" && (
          <p className="text-[11px] text-muted-foreground mt-1.5">
            Put your phone on speakerphone next to your mic, then hit Record. Stop when the call ends — it'll auto-upload.
          </p>
        )}
      </CardHeader>
      <CardContent>
        {loading ? (
          <div className="h-10 bg-muted rounded animate-pulse" />
        ) : recordings.length === 0 ? (
          <p className="text-sm text-muted-foreground text-center py-4">No call recordings yet. Upload one or wait for GHL sync.</p>
        ) : (
          <div className="space-y-2">
            {recordings.map((rec) => {
              const isExpanded = expandedId === rec.id;
              const analysis = rec.analysis;
              const transcript = rec.transcript;
              const isPlaying = playingId === rec.id;
              const isFailed = rec.status === "failed";
              return (
                <div key={rec.id} className={`border rounded-lg overflow-hidden ${rec.is_favorite ? "border-amber-300" : ""}`}>
                  <div className="px-3 py-2.5 flex items-start gap-2">
                    <button
                      onClick={(e) => { e.stopPropagation(); handleToggleFavorite(rec); }}
                      className="shrink-0 mt-0.5"
                      title={rec.is_favorite ? "Unstar" : "Star for training"}
                    >
                      <Star className={`h-4 w-4 ${rec.is_favorite ? "fill-amber-400 text-amber-400" : "text-muted-foreground hover:text-amber-400"}`} />
                    </button>
                    <button
                      onClick={() => setExpandedId(isExpanded ? null : rec.id)}
                      className="flex-1 min-w-0 text-left"
                    >
                      <div className="flex items-center gap-2 flex-wrap">
                        <span className="text-sm font-medium">{timeAgo(rec.created_at)}</span>
                        <Badge variant="outline" className="text-[10px] capitalize">{rec.call_direction}</Badge>
                        <span className="text-xs text-muted-foreground">{formatDuration(rec.duration_seconds)}</span>
                        {rec.recorded_by && (
                          <Badge variant="outline" className="text-[10px]">{rec.recorded_by}</Badge>
                        )}
                        {rec.status === "pending" && <Badge className="text-[10px] bg-blue-100 text-blue-800">Processing...</Badge>}
                        {isFailed && <Badge className="text-[10px] bg-red-100 text-red-800">Failed</Badge>}
                      </div>
                      {analysis && (
                        <>
                          <div className="flex items-center gap-2 mt-1 flex-wrap">
                            <span className={`text-xs font-bold px-1.5 py-0.5 rounded ${scoreColor(analysis.call_score)}`}>
                              {analysis.call_score}/10
                            </span>
                            <span className="text-xs text-muted-foreground capitalize">
                              Sentiment: {analysis.customer_sentiment}
                            </span>
                            <span className="text-xs text-muted-foreground capitalize">
                              Close: {(analysis.close_likelihood || "").replace(/_/g, " ")}
                            </span>
                          </div>
                          {/* Sprint 4 T4.E (2026-06-08) — Scannable summary
                              + next action inline so admin can browse past
                              calls without expanding each row. Each line is
                              clamped to 2 lines to keep the row tight. */}
                          {analysis.summary_one_line && (
                            <p className="text-xs text-foreground mt-1 line-clamp-2 whitespace-normal">
                              {analysis.summary_one_line}
                            </p>
                          )}
                          {analysis.next_action && (
                            <p className="text-xs text-violet-700 mt-0.5 line-clamp-2 whitespace-normal">
                              <span className="font-semibold">→ Next:</span> {analysis.next_action}
                            </p>
                          )}
                        </>
                      )}
                    </button>
                    <div className="flex items-center gap-0.5 shrink-0">
                      {rec.has_recording && (
                        <Button variant="ghost" size="sm" className="h-7 w-7 p-0" onClick={(e) => { e.stopPropagation(); handlePlay(rec); }} title={isPlaying ? "Pause" : "Play"}>
                          {isPlaying ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
                        </Button>
                      )}
                      {isFailed && (
                        <Button variant="ghost" size="sm" className="h-7 w-7 p-0" onClick={(e) => { e.stopPropagation(); handleRetry(rec); }} title="Retry transcription">
                          <RotateCw className="h-3.5 w-3.5" />
                        </Button>
                      )}
                      <Button variant="ghost" size="sm" className="h-7 w-7 p-0 text-muted-foreground hover:text-red-600" onClick={(e) => { e.stopPropagation(); handleArchive(rec); }} title="Archive">
                        <Archive className="h-3.5 w-3.5" />
                      </Button>
                      <button onClick={() => setExpandedId(isExpanded ? null : rec.id)} className="h-7 w-7 flex items-center justify-center text-muted-foreground">
                        {isExpanded ? <ChevronUp className="h-4 w-4" /> : <ChevronDown className="h-4 w-4" />}
                      </button>
                    </div>
                  </div>

                  {isExpanded && (
                    <div className="border-t px-3 py-3 space-y-3 bg-muted/10">
                      {rec.has_recording && (
                        <SyncedTranscriptPlayer
                          recordingId={rec.id}
                          segments={transcript?.segments || []}
                          speakerMap={transcript?.speaker_map || {}}
                          initialNotes={rec.notes || ""}
                        />
                      )}
                      {!rec.has_recording && rec.status === "pending" && (
                        <p className="text-xs text-muted-foreground text-center py-2">Transcription in progress…</p>
                      )}
                      {!rec.has_recording && isFailed && (
                        <p className="text-xs text-muted-foreground text-center py-2">
                          Transcription failed. Hit the retry icon to run it again.
                        </p>
                      )}
                      {/* Scoring/coaching analysis hidden for now to match the
                          Call Coach page. Re-enable when scoring comes back. */}
                      {/* {analysis && <CallCoachAnalysis analysis={analysis} />} */}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </CardContent>
    </Card>
  );
}


function BreakdownEditor({
  estimateId, items, tiers, onSaved,
}: {
  estimateId: string;
  items: BreakdownItem[];
  tiers: EstimateDetail["tiers"];
  onSaved: (updated: EstimateDetail) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [editItems, setEditItems] = useState<BreakdownItem[]>([]);
  const [saving, setSaving] = useState(false);
  const [savedSnapshot, setSavedSnapshot] = useState<BreakdownItem[]>([]);

  const startEdit = () => {
    // Deep clone the current items as editable
    const cloned = items.map((item) => ({
      ...item,
      rate: item.rate ?? undefined,
      qty: item.qty ?? undefined,
    }));
    setEditItems(cloned);
    setSavedSnapshot(cloned);
    setEditing(true);
  };

  const updateItem = (index: number, updates: Partial<BreakdownItem>) => {
    setEditItems((prev) =>
      prev.map((item, i) => {
        if (i !== index) return item;
        const updated = { ...item, ...updates };
        // Recalculate value if rate and qty are present
        if (updated.rate != null && updated.qty != null) {
          updated.value = Math.round(updated.rate * updated.qty * 100) / 100;
        }
        return updated;
      }),
    );
  };

  const addSurcharge = (type: "rate" | "flat") => {
    if (type === "rate") {
      setEditItems((prev) => [...prev, { label: "Surcharge", rate: 0, qty: 0, value: 0, note: "Custom surcharge" }]);
    } else {
      setEditItems((prev) => [...prev, { label: "Surcharge", value: 0, note: "Flat surcharge" }]);
    }
  };

  const removeItem = (index: number) => {
    setEditItems((prev) => prev.filter((_, i) => i !== index));
  };

  const handleSave = async () => {
    setSaving(true);
    try {
      const result = await api.overrideBreakdown(estimateId, editItems);
      onSaved(result);
      setEditing(false);
      toast.success("Breakdown updated");
    } catch {
      toast.error("Failed to save breakdown");
    } finally {
      setSaving(false);
    }
  };

  const handleUndo = () => {
    setEditItems(savedSnapshot.map((item) => ({ ...item })));
  };

  // What Save will store — the same rule as the server: each tier is its own
  // base line plus every surcharge line. Shown live so a $10 change to the
  // Essential line reads as a $10 change, not as a mystery.
  const preview = editing ? tiersFromBreakdown(editItems, tiers, items) : null;

  if (!editing) {
    return (
      <div className="pt-2 border-t space-y-1">
        <div className="flex items-center justify-between">
          <p className="text-xs font-medium text-muted-foreground">Breakdown</p>
          <button onClick={startEdit} className="text-[10px] text-primary hover:underline flex items-center gap-0.5">
            <Pencil className="h-3 w-3" /> Edit
          </button>
        </div>
        {items.map((item, i) => (
          <div key={i} className="flex justify-between rounded-md px-2 py-1 text-xs odd:bg-muted/40">
            <span className="truncate mr-2">{item.label}</span>
            <span className="font-medium tabular-nums shrink-0">{formatCurrency(item.value)}</span>
          </div>
        ))}
      </div>
    );
  }

  return (
    <div className="pt-2 border-t space-y-2">
      <div className="flex items-center justify-between">
        <p className="text-xs font-medium text-muted-foreground">Edit Breakdown</p>
        <div className="flex items-center gap-1">
          <button onClick={handleUndo} className="p-1 rounded hover:bg-muted text-muted-foreground" title="Undo changes">
            <Undo2 className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {/* The prices the customer sees. Type one and the editor works
          backwards to the line and its per-sqft rate, so the surcharge is
          never added on top of a price that already includes it. */}
      {preview ? (
        <div className="rounded-lg border border-primary/30 bg-primary/5 p-2">
          <p className="mb-1.5 text-[10px] font-bold uppercase tracking-wide text-primary">Set the price the customer sees</p>
          <div className="grid grid-cols-3 gap-1.5">
            {TIER_KEYS.map((t) => (
              <label key={t} className="space-y-0.5">
                <span className="block text-[10px] font-semibold capitalize text-muted-foreground">{t}</span>
                <Input
                  key={`${t}-${preview[t]}`}
                  type="number" step="0.01" inputMode="decimal"
                  defaultValue={preview[t].toFixed(2)}
                  className="h-8 text-sm font-semibold tabular-nums"
                  onKeyDown={(e) => { if (e.key === "Enter") (e.target as HTMLInputElement).blur(); }}
                  onBlur={(e) => {
                    const target = parseFloat(e.target.value);
                    if (!Number.isFinite(target) || Math.abs(target - preview[t]) < 0.005) return;
                    const r = setTierPrice(editItems, t as TierKey, target);
                    if ("error" in r) { toast.error(r.error); e.target.value = preview[t].toFixed(2); return; }
                    setEditItems(r.items);
                  }}
                />
              </label>
            ))}
          </div>
        </div>
      ) : null}

      <div className="space-y-2">
        {editItems.map((item, i) => (
          <div key={i} className="rounded-md border bg-muted/20 p-2 space-y-1.5">
            <div className="flex items-center gap-1.5">
              <Input
                value={item.label}
                onChange={(e) => updateItem(i, { label: e.target.value })}
                className="h-7 text-xs flex-1"
                placeholder="Label"
              />
              <button onClick={() => removeItem(i)} className="p-1 rounded hover:bg-red-100 text-muted-foreground hover:text-red-500">
                <Trash2 className="h-3.5 w-3.5" />
              </button>
            </div>
            {item.rate != null && item.qty != null ? (
              <div className="flex items-center gap-1.5 text-xs">
                <span className="text-muted-foreground shrink-0">$</span>
                <Input
                  type="number" step="0.01"
                  value={item.rate}
                  onChange={(e) => updateItem(i, { rate: parseFloat(e.target.value) || 0 })}
                  className="h-6 text-xs w-20"
                  placeholder="Rate"
                />
                <span className="text-muted-foreground shrink-0">x</span>
                <Input
                  type="number" step="1"
                  value={item.qty}
                  onChange={(e) => updateItem(i, { qty: parseFloat(e.target.value) || 0 })}
                  className="h-6 text-xs w-20"
                  placeholder="Qty"
                />
                <span className="text-muted-foreground shrink-0">=</span>
                <span className="font-medium text-xs">{formatCurrency(item.value)}</span>
              </div>
            ) : (
              <div className="flex items-center gap-1.5 text-xs">
                <span className="text-muted-foreground shrink-0">$</span>
                <Input
                  type="number" step="0.01"
                  value={item.value}
                  onChange={(e) => updateItem(i, { value: parseFloat(e.target.value) || 0 })}
                  className="h-6 text-xs w-28"
                  placeholder="Amount"
                />
              </div>
            )}
          </div>
        ))}
      </div>

      {/* Add surcharge buttons */}
      <div className="flex gap-1.5">
        <button
          onClick={() => addSurcharge("rate")}
          className="flex items-center gap-1 text-[10px] text-primary hover:underline"
        >
          <Plus className="h-3 w-3" /> Rate x Qty
        </button>
        <span className="text-muted-foreground text-[10px]">|</span>
        <button
          onClick={() => addSurcharge("flat")}
          className="flex items-center gap-1 text-[10px] text-primary hover:underline"
        >
          <Plus className="h-3 w-3" /> Flat Amount
        </button>
      </div>

      {/* Total + Save */}
      <p className="text-[10px] leading-snug text-muted-foreground">
        A package's price is its own line plus every surcharge. Set the price above and the line and rate follow.
      </p>
      <div className="flex items-center justify-between gap-2 pt-1.5 border-t">
        <div className="flex flex-wrap gap-x-3 gap-y-0.5 text-xs tabular-nums">
          {preview ? TIER_KEYS.map((t) => (
            <span key={t}>
              <span className="capitalize text-muted-foreground">{t}</span>{" "}
              <span className={cn("font-semibold", t === "signature" && "text-primary")}>{formatCurrency(preview[t])}</span>
            </span>
          )) : null}
        </div>
        <div className="flex gap-1.5">
          <Button variant="outline" size="sm" onClick={() => setEditing(false)}>
            Cancel
          </Button>
          <Button size="sm" onClick={handleSave} disabled={saving}>
            <Save className="h-3.5 w-3.5 mr-1" /> {saving ? "Saving..." : "Save"}
          </Button>
        </div>
      </div>
    </div>
  );
}


function MessageList({ messages }: { messages: MessageEntry[] }) {
  const endRef = useRef<HTMLDivElement>(null);
  // Sort oldest → newest (backend returns newest first)
  const sorted = [...messages].reverse();

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  return (
    <div className="space-y-2 max-h-[300px] overflow-y-auto">
      {sorted.map((msg) => (
        <div
          key={msg.id}
          className={`rounded-lg px-3 py-2 text-sm max-w-[85%] ${
            msg.direction === "inbound"
              ? "bg-muted mr-auto"
              : "bg-primary/10 ml-auto text-right"
          }`}
        >
          <p className="text-xs font-medium text-muted-foreground mb-0.5">
            {msg.direction === "inbound" ? "Customer" : "Sent"} — {timeAgo(msg.created_at)}
          </p>
          <p>{msg.body}</p>
        </div>
      ))}
      <div ref={endRef} />
    </div>
  );
}


function DeclineReasonsModal({
  open, onOpenChange, leadId, existingReasons, existingOtherText, onSaved,
}: {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  leadId: string;
  existingReasons: string[];
  existingOtherText: string;
  onSaved: () => Promise<void> | void;
}) {
  const [presets, setPresets] = useState<{ key: string; label: string }[]>([]);
  const [selected, setSelected] = useState<string[]>(existingReasons);
  const [otherText, setOtherText] = useState(existingOtherText);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!open) return;
    api.getDeclineReasonPresets().then(setPresets).catch(() => {});
    setSelected(existingReasons);
    setOtherText(existingOtherText);
  }, [open, existingReasons, existingOtherText]);

  const toggle = (key: string) => {
    setSelected((prev) => prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key]);
  };

  const move = (idx: number, dir: -1 | 1) => {
    const next = [...selected];
    const swap = idx + dir;
    if (swap < 0 || swap >= next.length) return;
    [next[idx], next[swap]] = [next[swap], next[idx]];
    setSelected(next);
  };

  const handleSave = async () => {
    if (selected.length === 0) {
      toast.error("Pick at least one reason");
      return;
    }
    if (selected.includes("other") && !otherText.trim()) {
      toast.error("Please describe the 'Other' reason");
      return;
    }
    setSaving(true);
    try {
      await api.setDeclineReasons(leadId, selected, otherText);
      toast.success("Decline reasons saved");
      await onSaved();
      onOpenChange(false);
    } catch {
      toast.error("Couldn't save");
    } finally {
      setSaving(false);
    }
  };

  const handleSkip = async () => {
    try {
      await api.skipDeclineReasons(leadId);
      onOpenChange(false);
    } catch { /* silent */ }
  };

  if (!open) return null;

  return (
    <div className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4" onClick={() => onOpenChange(false)}>
      <div className="bg-background rounded-lg shadow-xl w-full max-w-md max-h-[90vh] overflow-y-auto" onClick={(e) => e.stopPropagation()}>
        <div className="p-4 border-b">
          <h2 className="text-lg font-semibold">Why did this customer decline?</h2>
          <p className="text-xs text-muted-foreground mt-1">Pick all that apply. The order matters — drag the most important reason to the top.</p>
        </div>

        <div className="p-4 space-y-3">
          {/* Selected (in rank order) */}
          {selected.length > 0 && (
            <div className="space-y-1">
              <p className="text-xs font-semibold text-muted-foreground">Selected (rank order)</p>
              {selected.map((key, i) => {
                const preset = presets.find((p) => p.key === key);
                return (
                  <div key={key} className="flex items-center gap-2 p-2 rounded border bg-muted/30">
                    <span className="text-xs font-bold w-5 text-center text-muted-foreground">{i + 1}</span>
                    <span className="text-sm flex-1">{preset?.label || key}</span>
                    <button onClick={() => move(i, -1)} disabled={i === 0} className="text-muted-foreground hover:text-foreground disabled:opacity-30 px-1" title="Move up">↑</button>
                    <button onClick={() => move(i, 1)} disabled={i === selected.length - 1} className="text-muted-foreground hover:text-foreground disabled:opacity-30 px-1" title="Move down">↓</button>
                    <button onClick={() => toggle(key)} className="text-muted-foreground hover:text-red-600 px-1" title="Remove">×</button>
                  </div>
                );
              })}
            </div>
          )}

          {/* Available presets */}
          <div className="space-y-1">
            <p className="text-xs font-semibold text-muted-foreground">Reasons</p>
            {presets.map((p) => {
              const checked = selected.includes(p.key);
              return (
                <label key={p.key} className={`flex items-center gap-2 p-2 rounded cursor-pointer hover:bg-muted/50 ${checked ? "opacity-50" : ""}`}>
                  <input type="checkbox" checked={checked} onChange={() => toggle(p.key)} />
                  <span className="text-sm">{p.label}</span>
                </label>
              );
            })}
          </div>

          {/* Other text */}
          {selected.includes("other") && (
            <div>
              <label className="text-xs font-semibold text-muted-foreground">Describe the "Other" reason</label>
              <textarea
                value={otherText}
                onChange={(e) => setOtherText(e.target.value)}
                placeholder="What did the customer say?"
                className="w-full mt-1 border border-input rounded-md px-3 py-2 text-sm bg-background focus:outline-none focus:ring-2 focus:ring-ring"
                rows={3}
              />
            </div>
          )}
        </div>

        <div className="p-4 border-t flex items-center justify-between gap-2">
          <Button variant="ghost" size="sm" onClick={handleSkip}>Skip for now</Button>
          <div className="flex gap-2">
            <Button variant="outline" size="sm" onClick={() => onOpenChange(false)}>Cancel</Button>
            <Button size="sm" onClick={handleSave} disabled={saving}>
              {saving ? "Saving..." : "Save"}
            </Button>
          </div>
        </div>
      </div>
    </div>
  );
}


// Phase 2 (2026-06-08): Payment Links section. Two compact rows that live
// inside the Contact Information card — one for the $250 deposit, one for
// the full job invoice. Replaces the standalone DepositCard that used to
// sit above the tabs. The 4-state deposit logic ("" / pending / paid /
// waived) and the API calls are unchanged — only the UI footprint shrunk
// so a busy lead detail page doesn't get dominated by payment widgets.
//
// The schedule-job soft warning in ScheduleJobModal still reads
// lead.deposit_status the same way, so the gate behavior is untouched.
function DepositRow({
  lead,
  onChange,
}: {
  lead: LeadDetailType;
  onChange: () => void;
}) {
  const [sending, setSending] = useState(false);
  const [waiving, setWaiving] = useState(false);
  const [copyingLink, setCopyingLink] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [canceling, setCanceling] = useState(false);
  const [markingPaid, setMarkingPaid] = useState(false);
  const status = (lead.deposit_status || "").toLowerCase();
  const link = lead.deposit_payment_link || "";
  const sentAt = lead.deposit_invoice_sent_at || "";
  const paidAt = lead.deposit_paid_at || "";
  const amount = lead.deposit_amount || 250;

  const handleSend = async () => {
    if (!confirm(`Send a $${amount.toFixed(0)} non-refundable deposit invoice to ${lead.contact_name || "this customer"}?`)) return;
    setSending(true);
    try {
      const r = await api.sendDepositInvoice(lead.id);
      // The backend names the actual blocker (no GHL contact, no link, or a
      // QuickBooks sign-in link). Show that instead of guessing at a reason.
      const why = r.sms_skipped_reason ? ` — ${r.sms_skipped_reason}.` : ".";
      if (r.status === "sent") {
        if (r.sms_sent) toast.success("Deposit link texted to the customer.");
        else toast.warning(`Invoice created, but the text didn't send${why} Share the link manually.`, { duration: 10000 });
      } else if (r.status === "already_sent") {
        if (r.sms_sent) toast.success("Deposit link re-texted to the customer.");
        else toast.info(`Deposit invoice exists — couldn't text it${why} Share the link manually.`, { duration: 10000 });
      } else if (r.status === "already_paid") {
        toast.success("Deposit already paid.");
      } else if (r.status === "waived") {
        toast.info("Deposit was waived for this lead.");
      } else {
        toast.success("Done.");
      }
      onChange();
    } catch (e: unknown) {
      toast.error(e instanceof Error ? e.message : "Failed to send deposit invoice");
    } finally {
      setSending(false);
    }
  };

  const handleWaive = async () => {
    if (!confirm(`Waive the $${amount.toFixed(0)} deposit for ${lead.contact_name || "this customer"}? Use this for trusted repeats only — the schedule gate's warning goes away.`)) return;
    setWaiving(true);
    try {
      await api.waiveDeposit(lead.id);
      toast.success("Deposit waived.");
      onChange();
    } catch (e: unknown) {
      toast.error(e instanceof Error ? e.message : "Failed to waive deposit");
    } finally {
      setWaiving(false);
    }
  };

  const handleCopy = async () => {
    if (!link) return;
    try {
      await navigator.clipboard.writeText(link);
      toast.success("Payment link copied");
    } catch {
      toast.error("Couldn't copy — select and copy manually");
    }
  };

  // Re-pull the public pay link WITHOUT texting the customer, so admin can
  // Open + eyeball it before sending. Heals a stale/login link on the server
  // side (send-deposit-invoice refreshes a non-public link when text_customer
  // is false).
  const handleRefresh = async () => {
    setRefreshing(true);
    try {
      const r = await api.sendDepositInvoice(lead.id, false);
      const url = r.deposit_payment_link || "";
      if (!url) {
        toast.error("Couldn't get a link — try Cancel & start over.");
      } else {
        toast.success("Link refreshed. Open it to verify, then Text to customer.");
      }
      onChange();
    } catch (e: unknown) {
      toast.error(e instanceof Error ? e.message : "Failed to refresh link");
    } finally {
      setRefreshing(false);
    }
  };

  // Record the deposit as paid outside QB (Zelle/cash/check). Opens the
  // schedule gate without needing the QB link to work.
  const handleMarkPaid = async () => {
    const method = window.prompt(
      `How did ${lead.contact_name || "the customer"} pay the $${amount.toFixed(0)} deposit?`,
      "Zelle",
    );
    if (method === null) return; // canceled
    setMarkingPaid(true);
    try {
      const r = await api.markDepositPaid(lead.id, method.trim() || "offline");
      if (r.status === "already_paid") toast.info("Deposit was already marked paid.");
      else toast.success(`Deposit marked paid${r.deposit_paid_method ? ` via ${r.deposit_paid_method}` : ""}.`);
      onChange();
    } catch (e: unknown) {
      toast.error(e instanceof Error ? e.message : "Failed to mark deposit paid");
    } finally {
      setMarkingPaid(false);
    }
  };

  // Void the QB invoice + reset the deposit so admin can start fresh.
  const handleCancel = async () => {
    if (!confirm(`Cancel this deposit for ${lead.contact_name || "this customer"}? The QuickBooks invoice will be voided and you can send a new one.`)) return;
    setCanceling(true);
    try {
      const r = await api.cancelDeposit(lead.id);
      if (r.voided_in_qb) toast.success("Deposit canceled and invoice voided in QuickBooks.");
      else toast.warning("Deposit reset here, but QuickBooks didn't void the invoice — void it in QB.");
      onChange();
    } catch (e: unknown) {
      toast.error(e instanceof Error ? e.message : "Failed to cancel deposit");
    } finally {
      setCanceling(false);
    }
  };

  // Fallback: generate the deposit invoice and copy its payment link so admin
  // can paste it anywhere (WhatsApp, email) WITHOUT auto-texting the customer.
  const handleCopyLink = async () => {
    setCopyingLink(true);
    try {
      const r = await api.sendDepositInvoice(lead.id, false);
      const url = r.deposit_payment_link || "";
      if (!url) {
        toast.error("Couldn't get a payment link — try Send instead.");
        return;
      }
      try {
        await navigator.clipboard.writeText(url);
        toast.success("Deposit link copied — paste it anywhere.");
      } catch {
        toast.info("Link ready — copy it from the field below.");
      }
      onChange();
    } catch (e: unknown) {
      toast.error(e instanceof Error ? e.message : "Failed to create deposit link");
    } finally {
      setCopyingLink(false);
    }
  };

  const badgeCls =
    status === "paid"    ? "bg-emerald-600 text-white"
    : status === "pending" ? "bg-amber-600 text-white"
    : status === "waived"  ? "bg-slate-500 text-white"
                           : "bg-blue-600 text-white";
  const badgeLabel =
    status === "paid"    ? "PAID"
    : status === "pending" ? "PENDING"
    : status === "waived"  ? "WAIVED"
                           : "NOT STARTED";
  const barCls =
    status === "paid"    ? "border-l-emerald-500"
    : status === "pending" ? "border-l-amber-500"
    : status === "waived"  ? "border-l-slate-400"
                           : "border-l-blue-500";

  return (
    <div className={`rounded-xl border border-l-4 ${barCls} p-2.5 space-y-2 bg-muted/20`}>
      <div className="flex items-center gap-2 flex-wrap">
        <DollarSign className="h-3.5 w-3.5 text-muted-foreground shrink-0" />
        <span className="text-xs font-semibold">Deposit · ${amount.toFixed(0)}</span>
        <Badge className={`${badgeCls} text-[10px] h-5`}>{badgeLabel}</Badge>
        {status === "paid" && (
          <span className="text-[11px] text-emerald-700 ml-auto">
            paid{lead.deposit_paid_method ? ` via ${lead.deposit_paid_method}` : ""}{paidAt ? ` · ${timeAgo(paidAt)}` : ""}
          </span>
        )}
        {status === "pending" && sentAt && (
          <span className="text-[11px] text-amber-700 ml-auto">sent {timeAgo(sentAt)}</span>
        )}
      </div>

      {!status && (
        <div className="space-y-1.5">
          <div className="flex gap-2 flex-wrap">
            <Button size="sm" onClick={handleSend} disabled={sending || copyingLink}>
              {sending ? (
                <><Loader2 className="h-3.5 w-3.5 mr-1 animate-spin" /> Sending…</>
              ) : (
                <><Send className="h-3.5 w-3.5 mr-1" /> Send ${amount.toFixed(0)} Deposit Link</>
              )}
            </Button>
            <Button
              size="sm"
              variant="outline"
              onClick={handleCopyLink}
              disabled={copyingLink || sending}
              title="Generate the deposit link and copy it — paste it into WhatsApp/email yourself (doesn't text the customer)"
            >
              {copyingLink ? (
                <><Loader2 className="h-3.5 w-3.5 mr-1 animate-spin" /> Getting link…</>
              ) : (
                <><Copy className="h-3.5 w-3.5 mr-1" /> Copy Link</>
              )}
            </Button>
          </div>
          <div className="flex items-center gap-3">
            <button
              onClick={handleMarkPaid}
              disabled={markingPaid}
              className="text-[11px] text-emerald-700 hover:text-emerald-900 underline underline-offset-2 disabled:opacity-50"
              title="Record a deposit paid outside QuickBooks (Zelle, cash, check)"
            >
              {markingPaid ? "Marking paid…" : "Mark paid (Zelle/cash)"}
            </button>
          </div>
          <button
            onClick={handleWaive}
            disabled={waiving}
            className="text-[11px] text-muted-foreground hover:text-foreground underline underline-offset-2 disabled:opacity-50"
            title="Skip the deposit gate for trusted repeat customers"
          >
            {waiving ? "Waiving…" : "Waive for trusted repeat"}
          </button>
        </div>
      )}

      {status === "pending" && (
        <div className="space-y-2">
          {link && (
            <div className="flex items-center gap-2 flex-wrap">
              <Input
                readOnly
                value={link}
                className="text-xs flex-1 min-w-[200px] font-mono h-8"
                onFocus={(e) => e.currentTarget.select()}
              />
              <Button size="sm" variant="outline" onClick={handleCopy}>
                <Copy className="h-3.5 w-3.5 mr-1" /> Copy
              </Button>
              <a href={link} target="_blank" rel="noreferrer">
                <Button size="sm" variant="outline">
                  <ExternalLink className="h-3.5 w-3.5 mr-1" /> Open
                </Button>
              </a>
            </div>
          )}
          <p className="text-[11px] text-muted-foreground">
            Verify with <span className="font-medium">Open</span> before you text the customer. A good link starts with{" "}
            <span className="font-mono">connect.intuit.com</span>.
          </p>
          <div className="flex gap-2 flex-wrap">
            <Button size="sm" variant="outline" onClick={handleRefresh} disabled={refreshing || sending || canceling}>
              {refreshing ? (
                <><Loader2 className="h-3.5 w-3.5 mr-1 animate-spin" /> Refreshing…</>
              ) : (
                <><RefreshCw className="h-3.5 w-3.5 mr-1" /> Refresh link</>
              )}
            </Button>
            <Button size="sm" onClick={handleSend} disabled={sending || refreshing || canceling}>
              {sending ? (
                <><Loader2 className="h-3.5 w-3.5 mr-1 animate-spin" /> Texting…</>
              ) : (
                <><Send className="h-3.5 w-3.5 mr-1" /> Text to customer</>
              )}
            </Button>
            <Button size="sm" variant="outline" onClick={handleCancel} disabled={canceling || sending || refreshing}>
              {canceling ? (
                <><Loader2 className="h-3.5 w-3.5 mr-1 animate-spin" /> Canceling…</>
              ) : (
                <><X className="h-3.5 w-3.5 mr-1" /> Cancel &amp; start over</>
              )}
            </Button>
          </div>
          <div className="flex items-center gap-3">
            <button
              onClick={handleMarkPaid}
              disabled={markingPaid}
              className="text-[11px] text-emerald-700 hover:text-emerald-900 underline underline-offset-2 disabled:opacity-50"
              title="Record a deposit paid outside QuickBooks (Zelle, cash, check)"
            >
              {markingPaid ? "Marking paid…" : "Mark paid (Zelle/cash)"}
            </button>
            <button
              onClick={handleWaive}
              disabled={waiving}
              className="text-[11px] text-muted-foreground hover:text-foreground underline underline-offset-2 disabled:opacity-50"
            >
              {waiving ? "Waiving…" : "Waive instead"}
            </button>
          </div>
        </div>
      )}

      {status === "waived" && (
        <p className="text-[11px] text-slate-700">Schedule freely — no gate warning will appear.</p>
      )}
    </div>
  );
}

// Full-job invoice row. Mirrors the old standalone Generate Invoice button
// strip that used to live below the contact fields. Only meaningful once a
// ScheduledJob exists for the lead — before scheduling, the row tells admin
// to schedule first rather than disappearing silently.
function FullInvoiceRow({
  job,
  onGenerate,
}: {
  job: ScheduledJob | null;
  onGenerate: () => void;
}) {
  if (!job) {
    return (
      <div className="rounded-xl border border-l-4 border-l-slate-300 p-2.5 bg-muted/20">
        <div className="flex items-center gap-2 flex-wrap">
          <FileText className="h-3.5 w-3.5 text-muted-foreground shrink-0" />
          <span className="text-xs font-semibold">Full Invoice</span>
          <Badge className="bg-slate-300 text-slate-800 text-[10px] h-5">N/A YET</Badge>
          <span className="text-[11px] text-muted-foreground ml-auto">Schedule a job to enable.</span>
        </div>
      </div>
    );
  }
  const status = (job.payment_status || "").toLowerCase();
  const badgeCls =
    status === "paid"    ? "bg-emerald-600 text-white"
    : status === "pending" ? "bg-amber-600 text-white"
                           : "bg-blue-600 text-white";
  const badgeLabel =
    status === "paid"    ? "PAID"
    : status === "pending" ? "PENDING"
                           : (job.qb_invoice_id ? "DRAFT" : "NOT GENERATED");
  const barCls =
    status === "paid"    ? "border-l-emerald-500"
    : status === "pending" ? "border-l-amber-500"
                           : "border-l-blue-500";

  return (
    <div className={`rounded-xl border border-l-4 ${barCls} p-2.5 space-y-2 bg-muted/20`}>
      <div className="flex items-center gap-2 flex-wrap">
        <FileText className="h-3.5 w-3.5 text-muted-foreground shrink-0" />
        <span className="text-xs font-semibold">Full Invoice</span>
        <Badge className={`${badgeCls} text-[10px] h-5`}>{badgeLabel}</Badge>
        {job.qb_invoice_url && (
          <a
            href={job.qb_invoice_url}
            target="_blank"
            rel="noreferrer"
            className="ml-auto text-[11px] text-blue-700 hover:underline"
          >
            View {job.qb_invoice_status || "invoice"}
          </a>
        )}
      </div>
      {status !== "paid" && (
        <div className="flex gap-2 flex-wrap items-center">
          <Button size="sm" onClick={onGenerate}>
            {job.qb_invoice_id ? "Update Invoice" : "Generate Invoice"}
          </Button>
          <span className="text-[11px] text-muted-foreground italic">
            Tap-to-pay SMS link · auto-marks paid on payment.
          </span>
        </div>
      )}
    </div>
  );
}

// Sprint 4 T4.C — Last call intel strip. Compact AI-analysis summary
// of the most recent CALL recording on this lead. Renders the score,
// sentiment, one-line summary, and the next_action so admin sees the
// bottom-line context BEFORE calling again. Hidden until an analyzed
// call exists — fresh leads stay clean. Pending states render a
// muted 'analyzing…' line so admin knows the pipeline is running.
function LastCallIntelStrip({ leadId }: { leadId: string }) {
  const [recordings, setRecordings] = useState<CallRecordingEntry[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    api.getLeadCalls(leadId)
      .then((r) => { if (!cancelled) setRecordings(r); })
      .catch(() => { /* silent */ })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [leadId]);

  // No calls at all → render nothing. The full CallRecordingsCard below
  // handles the empty state with its own upload-prompt UI.
  if (loading || recordings.length === 0) return null;

  // Find the most recent recording that's either analyzed OR in flight.
  // Skip archived rows — those have been intentionally hidden from the
  // standard surfaces.
  const candidate = recordings.find((r) => !r.is_archived);
  if (!candidate) return null;

  // Status flavors:
  //   "analyzed" + has analysis  → render the intel
  //   "pending" / "transcribed"  → render an analyzing strip
  //   "failed"                   → render a soft failure note + retry link
  const status = (candidate.status || "").toLowerCase();
  const analysis = candidate.analysis;

  const sentColor = (s?: string) => {
    const v = (s || "").toLowerCase();
    if (v.includes("pos")) return "text-emerald-700";
    if (v.includes("neg")) return "text-red-700";
    return "text-slate-700";
  };
  const scoreColor = (n?: number) => {
    if (!n) return "text-slate-500";
    if (n >= 8) return "text-emerald-700";
    if (n >= 5) return "text-amber-700";
    return "text-red-700";
  };

  if (status === "analyzed" && analysis) {
    return (
      <Card className="border-violet-200 bg-violet-50/40">
        <CardContent className="py-3 px-4 space-y-2">
          <div className="flex items-baseline gap-2 flex-wrap text-sm">
            <Mic className="h-3.5 w-3.5 text-violet-700 shrink-0 self-center" />
            <span className="font-semibold text-violet-900">Last call intel</span>
            {(analysis.call_score ?? 0) > 0 && (
              <span className={`font-mono font-bold ${scoreColor(analysis.call_score)}`}>
                {analysis.call_score}/10
              </span>
            )}
            <span className={`text-xs ${sentColor(analysis.sentiment)}`}>
              · {analysis.sentiment || "neutral"} sentiment
            </span>
            <span className="text-xs text-muted-foreground">
              · {Math.round((candidate.duration_seconds || 0) / 60)} min
            </span>
            <span className="text-xs text-muted-foreground">· {timeAgo(candidate.created_at)}</span>
            <span className="ml-auto text-[11px] text-violet-700 capitalize">
              {analysis.close_likelihood?.replace(/_/g, " ") || ""}
            </span>
          </div>
          {analysis.summary_one_line && (
            <p className="text-sm whitespace-pre-wrap">{analysis.summary_one_line}</p>
          )}
          {analysis.next_action && (
            <p className="text-sm">
              <span className="font-semibold text-violet-900">→ Next: </span>
              {analysis.next_action}
            </p>
          )}
          {analysis.objections && analysis.objections.length > 0 && (
            <p className="text-xs">
              <span className="text-muted-foreground">Objections raised: </span>
              {analysis.objections.join(", ")}
            </p>
          )}
        </CardContent>
      </Card>
    );
  }

  if (status === "pending" || status === "transcribed") {
    return (
      <Card className="border-slate-200 bg-slate-50/60">
        <CardContent className="py-2 px-4 text-xs text-muted-foreground flex items-center gap-2">
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
          Last call captured {timeAgo(candidate.created_at)} — analyzing now ({Math.round((candidate.duration_seconds || 0) / 60)} min recording). The full transcript + analysis appear in the Call Recordings card below once ready.
        </CardContent>
      </Card>
    );
  }

  // status === "failed" — soft fail. CallRecordingsCard below has the
  // retry button so we don't duplicate it here.
  return (
    <Card className="border-amber-200 bg-amber-50/60">
      <CardContent className="py-2 px-4 text-xs text-amber-900">
        Last call (from {timeAgo(candidate.created_at)}) couldn't be transcribed. See Call Recordings below to retry.
      </CardContent>
    </Card>
  );
}


// Sprint 3 T3.C — Nearby jobs card. Surfaces existing scheduled jobs in
// the same ZIP (tier 1) and within ~15 mi (tier 2) so Alan can pitch
// route-stacking during the sales call ("we're already at 21730
// Southern Valley on Tuesday — schedule for Tuesday too and we knock
// 30 min off each drive"). Empty + collapsed states are friendly stubs
// — the card always renders so admin can see at a glance whether
// route-stacking is available.
const QB_STATUS_STYLE: Record<string, string> = {
  paid: "bg-emerald-100 text-emerald-800",
  partial: "bg-amber-100 text-amber-800",
  unpaid: "bg-rose-100 text-rose-700",
  void: "bg-gray-100 text-gray-500",
};
function qbMoney(n: number): string {
  return `$${(n || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

// QuickBooks invoices linked to this lead + a paid/balance rollup. Assignment
// mainly happens on the Revenue page; "Link invoice" here is the shortcut.
function LeadInvoicesCard({ leadId, leadName }: { leadId: string; leadName: string }) {
  const [data, setData] = useState<{ invoices: QuickbooksInvoice[]; rollup: { paid: number; total: number; balance: number; count: number } } | null>(null);
  const [loading, setLoading] = useState(true);
  const [linking, setLinking] = useState(false);

  const load = useCallback(() => {
    setLoading(true);
    api.getLeadQbInvoices(leadId)
      .then(setData)
      .catch(() => setData(null))
      .finally(() => setLoading(false));
  }, [leadId]);
  // eslint-disable-next-line react-hooks/set-state-in-effect -- deliberate: raises the loading flag when this fetch's inputs change; the data itself lands asynchronously.
  useEffect(() => { load(); }, [load]);

  const unlink = async (inv: QuickbooksInvoice) => {
    try { await api.unassignQbInvoice(inv.qb_invoice_id); load(); }
    catch { toast.error("Couldn't unlink invoice"); }
  };

  const invoices = data?.invoices ?? [];
  const roll = data?.rollup;

  return (
    <Panel
      icon={CircleDollarSign}
      title="Payments (QuickBooks)"
      sub="Invoices linked to this customer"
      accent={ACCENT.emerald}
      right={
        <Button size="sm" variant="outline" onClick={() => setLinking(true)}>
          <Plus className="h-3.5 w-3.5 mr-1" /> Link invoice
        </Button>
      }
    >
        {loading ? (
          <div className="h-12 bg-muted rounded animate-pulse" />
        ) : invoices.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            No QuickBooks invoices linked yet. Use <span className="font-medium">Link invoice</span>, or assign one from the Revenue page.
          </p>
        ) : (
          <>
            <div className="grid grid-cols-3 gap-2">
              <StatTile icon={CheckCircle2} label="Paid" accent={ACCENT.emerald}>
                <p className="font-heading text-lg font-bold tabular-nums text-emerald-700">{qbMoney(roll?.paid || 0)}</p>
              </StatTile>
              <StatTile icon={Hourglass} label="Balance" accent={ACCENT.amber}>
                <p className="font-heading text-lg font-bold tabular-nums text-amber-700">{qbMoney(roll?.balance || 0)}</p>
              </StatTile>
              <StatTile icon={Receipt} label="Total" accent={ACCENT.slate} hint={`${roll?.count} invoice${roll?.count === 1 ? "" : "s"}`}>
                <p className="font-heading text-lg font-bold tabular-nums">{qbMoney(roll?.total || 0)}</p>
              </StatTile>
            </div>
            <div className="rounded-xl border divide-y">
              {invoices.map((inv) => (
                <div key={inv.qb_invoice_id} className="flex items-center gap-3 px-3 py-2 text-sm">
                  <div className="min-w-0 flex-1">
                    <div className="font-medium">#{inv.doc_number || inv.qb_invoice_id}</div>
                    <div className="text-xs text-muted-foreground">{inv.txn_date || "—"}</div>
                  </div>
                  <div className="text-right whitespace-nowrap">
                    <div>{qbMoney(inv.total_amount)}</div>
                    <div className="text-xs text-muted-foreground">
                      paid {qbMoney(inv.amount_paid)}{inv.balance > 0 ? ` · bal ${qbMoney(inv.balance)}` : ""}
                    </div>
                  </div>
                  <span className={`inline-flex rounded-full px-2 py-0.5 text-[10px] font-medium capitalize ${QB_STATUS_STYLE[inv.status] || "bg-gray-100 text-gray-600"}`}>
                    {inv.status}
                  </span>
                  <button onClick={() => unlink(inv)} title="Unlink" className="text-muted-foreground hover:text-red-600 shrink-0">
                    <X className="h-3.5 w-3.5" />
                  </button>
                </div>
              ))}
            </div>
          </>
        )}
      {linking && (
        <LinkInvoiceModal
          leadId={leadId}
          leadName={leadName}
          onClose={() => setLinking(false)}
          onLinked={() => { setLinking(false); load(); }}
        />
      )}
    </Panel>
  );
}

function LinkInvoiceModal({ leadId, leadName, onClose, onLinked }: {
  leadId: string; leadName: string; onClose: () => void; onLinked: () => void;
}) {
  const [q, setQ] = useState(leadName);
  const [results, setResults] = useState<QuickbooksInvoice[]>([]);
  const [loading, setLoading] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);

  const search = useCallback((term: string) => {
    setLoading(true);
    api.listQbInvoices({ filter: "unassigned", q: term.trim(), limit: 25 })
      .then((r) => setResults(r.invoices))
      .catch(() => setResults([]))
      .finally(() => setLoading(false));
  }, []);
  // eslint-disable-next-line react-hooks/set-state-in-effect -- deliberate: raises the loading flag when this fetch's inputs change; the data itself lands asynchronously.
  useEffect(() => { search(leadName); }, [search, leadName]);

  const assign = async (inv: QuickbooksInvoice) => {
    setBusyId(inv.qb_invoice_id);
    try { await api.assignQbInvoice(inv.qb_invoice_id, leadId); toast.success("Invoice linked"); onLinked(); }
    catch { toast.error("Couldn't link invoice"); setBusyId(null); }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" onClick={onClose}>
      <div className="w-full max-w-lg rounded-xl border bg-background p-4 shadow-xl space-y-3 max-h-[85vh] overflow-y-auto" onClick={(e) => e.stopPropagation()}>
        <div>
          <p className="text-sm font-semibold">Link a QuickBooks invoice</p>
          <p className="text-xs text-muted-foreground">Search unassigned invoices by customer name or invoice #.</p>
        </div>
        <div className="flex gap-2">
          <input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") search(q); }}
            placeholder="Customer name or invoice #"
            className="flex-1 text-sm rounded-md border bg-background px-3 py-2 focus:outline-none focus:ring-2 focus:ring-ring"
          />
          <Button size="sm" onClick={() => search(q)} disabled={loading}>Search</Button>
        </div>
        {loading ? (
          <div className="flex justify-center py-8"><Loader2 className="h-5 w-5 animate-spin text-muted-foreground" /></div>
        ) : results.length === 0 ? (
          <p className="text-sm text-muted-foreground py-4 text-center">No unassigned invoices match. Try a different search, or sync on the Revenue page.</p>
        ) : (
          <div className="rounded-lg border divide-y">
            {results.map((inv) => (
              <div key={inv.qb_invoice_id} className="flex items-center gap-3 px-3 py-2 text-sm">
                <div className="min-w-0 flex-1">
                  <div className="font-medium truncate">#{inv.doc_number || inv.qb_invoice_id} · {inv.customer_name || "—"}</div>
                  <div className="text-xs text-muted-foreground">{inv.txn_date || "—"} · {qbMoney(inv.total_amount)} · paid {qbMoney(inv.amount_paid)}</div>
                </div>
                <Button size="sm" variant="outline" className="h-7 px-2 text-xs" disabled={busyId === inv.qb_invoice_id} onClick={() => assign(inv)}>
                  {busyId === inv.qb_invoice_id ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : "Link"}
                </Button>
              </div>
            ))}
          </div>
        )}
        <div className="flex justify-end">
          <Button size="sm" variant="ghost" onClick={onClose}>Close</Button>
        </div>
      </div>
    </div>
  );
}


function NearbyJobsCard({ leadId }: { leadId: string }) {
  const [data, setData] = useState<{ nearby_jobs: NearbyJob[]; window_days: number } | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- deliberate: raises the loading flag when this fetch's inputs change; the data itself lands asynchronously.
    setLoading(true);
    api.getNearbyJobs(leadId, 14)
      .then((r) => { if (!cancelled) setData(r); })
      .catch(() => { /* silent — empty state is fine */ })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [leadId]);

  const jobs = data?.nearby_jobs || [];
  const sameZip = jobs.filter((j) => j.same_zip);
  const nearby = jobs.filter((j) => !j.same_zip);
  const topPick = jobs[0]; // first row is already the closest same-ZIP or closest nearby

  return (
    <Panel
      icon={Route}
      title="Route-stack — nearby jobs"
      sub="Pitch a date we're already in the area"
      accent={ACCENT.cyan}
      right={<Pill accent={ACCENT.cyan}>Next {data?.window_days ?? 14} days</Pill>}
    >
        {loading && (
          <p className="text-xs text-muted-foreground italic">Loading…</p>
        )}

        {!loading && jobs.length === 0 && (
          <p className="text-xs text-muted-foreground italic">
            No scheduled jobs in this lead's ZIP or within 15 mi over the next 2 weeks.
            Schedule freely — no route-stacking opportunity here.
          </p>
        )}

        {/* Top pick highlight — only shown when there's a same-ZIP match.
            The 'pitch this date' callout is a one-line shortcut admin
            can read mid-call. */}
        {!loading && topPick?.same_zip && (
          <div className="rounded-xl border border-emerald-300 bg-gradient-to-r from-emerald-50 to-teal-50 p-2.5">
            <p className="text-xs font-semibold text-emerald-900 mb-0.5">
              💡 Route-stack suggestion
            </p>
            <p className="text-sm">
              Schedule for <span className="font-semibold">{formatDate(topPick.job_date)}</span> —
              {" "}we're already at <span className="font-semibold">{topPick.customer_name || topPick.address}</span>
              {topPick.distance_miles !== null && (
                <> ({topPick.distance_miles} mi away)</>
              )}.
            </p>
          </div>
        )}

        {/* Same-ZIP tier */}
        {!loading && sameZip.length > 0 && (
          <div>
            <p className="text-[11px] font-semibold text-emerald-800 uppercase tracking-wide mb-1">
              Same ZIP ({sameZip.length})
            </p>
            <ul className="space-y-1">
              {sameZip.map((j) => <NearbyJobRow key={j.job_id} job={j} />)}
            </ul>
          </div>
        )}

        {/* Within-15-mi tier */}
        {!loading && nearby.length > 0 && (
          <div>
            <p className="text-[11px] font-semibold text-cyan-800 uppercase tracking-wide mb-1">
              Nearby ({nearby.length})
            </p>
            <ul className="space-y-1">
              {nearby.map((j) => <NearbyJobRow key={j.job_id} job={j} />)}
            </ul>
          </div>
        )}
    </Panel>
  );
}

function NearbyJobRow({ job }: { job: NearbyJob }) {
  return (
    <li className="text-xs bg-card border rounded-lg px-2.5 py-1.5 flex items-baseline gap-2 flex-wrap">
      <span className="font-semibold">{job.customer_name || "(no name)"}</span>
      <span className="text-muted-foreground">·</span>
      <span>{formatDate(job.job_date)}</span>
      {job.distance_miles !== null && (
        <>
          <span className="text-muted-foreground">·</span>
          <span className="font-mono">{job.distance_miles} mi</span>
        </>
      )}
      {job.zip_code && (
        <>
          <span className="text-muted-foreground">·</span>
          <span className="text-muted-foreground">{job.zip_code}</span>
        </>
      )}
      {job.address && (
        <span className="text-muted-foreground truncate ml-auto" title={job.address}>
          {job.address}
        </span>
      )}
    </li>
  );
}


// Sprint 2 T2.E — Follow-up flag badge for the lead detail header.
// Fetches the rule-engine output via /follow-up-flag and renders the
// label in a color appropriate to the kind. Hot leads pulse to draw the
// eye; cold leads are muted so they don't distract.
/** The header's one line of context: the location, how often the proposal
 *  was opened and when last, when the estimate went out. Green with a flame
 *  while they're looking at it right now (the last hour). */
function HeaderMeta({
  location, viewCount, lastViewedAt, sentAt, declined,
}: {
  location?: string | null;
  viewCount: number;
  lastViewedAt?: string | null;
  sentAt?: string | null;
  declined: number;
}) {
  const now = useNow();
  const hot = !!lastViewedAt && (now - new Date(lastViewedAt).getTime()) / 60000 <= 60;
  const sep = <span className="text-muted-foreground/40">·</span>;
  return (
    <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-[12px] text-muted-foreground">
      {location ? <Pill accent={ACCENT.ink}>{location}</Pill> : null}
      {viewCount > 0 ? (
        <span className={cn("inline-flex items-center gap-1 font-medium", hot ? "text-emerald-700" : "text-foreground")}>
          <Eye className="h-3.5 w-3.5" />
          Viewed {viewCount}×{lastViewedAt ? `, last ${timeAgo(lastViewedAt)}` : ""}{hot ? " 🔥" : ""}
        </span>
      ) : (
        <span className="inline-flex items-center gap-1"><Eye className="h-3.5 w-3.5 opacity-60" />Not viewed yet</span>
      )}
      {sep}
      {sentAt ? (
        <span className="inline-flex items-center gap-1"><Send className="h-3.5 w-3.5 opacity-60" />Estimate sent {timeAgo(sentAt)}</span>
      ) : (
        <span className="inline-flex items-center gap-1"><Send className="h-3.5 w-3.5 opacity-60" />No estimate sent yet</span>
      )}
      {declined ? (
        <>
          {sep}
          <Pill accent={ACCENT.slate}>Declined · {declined} reason{declined === 1 ? "" : "s"}</Pill>
        </>
      ) : null}
    </div>
  );
}


// Sprint 2 T2.D — Recent conversation preview. Compact at-a-glance view
// of the last 3 messages so Alan never has to tab-switch to GHL during a
// sales call. Shares the `messages` state with the deeper Messages card
// further down the page — when one updates (via SSE or manual Check),
// both update together. Empty + v1-pipeline states are friendly stubs.
function RecentConversationCard({
  messages,
  leadPipelineVersion,
  checking,
  onCheck,
}: {
  messages: MessageEntry[];
  leadPipelineVersion: string;
  checking: boolean;
  onCheck: () => void;
}) {
  const last = useMemo(() => {
    // Backend returns newest-first. Slice to 3, then re-reverse to render
    // chronologically (oldest at top, newest at bottom) like a real chat.
    return [...messages.slice(0, 3)].reverse();
  }, [messages]);

  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="text-sm sm:text-base flex items-center gap-2">
          <MessageSquare className="h-4 w-4" /> Recent Conversation
          {messages.length > 3 && (
            <span className="text-[11px] font-normal text-muted-foreground ml-1">
              (last 3 of {messages.length}, full history below)
            </span>
          )}
          <Button
            variant="outline"
            size="sm"
            onClick={onCheck}
            disabled={checking || leadPipelineVersion === "v1"}
            className="ml-auto"
            title={leadPipelineVersion === "v1" ? "Old pipeline — export to load messages" : "Pull latest from GHL"}
          >
            <RefreshCw className={`h-3.5 w-3.5 mr-1 ${checking ? "animate-spin" : ""}`} />
            Check
          </Button>
        </CardTitle>
      </CardHeader>
      <CardContent>
        {leadPipelineVersion === "v1" ? (
          <p className="text-xs text-muted-foreground italic">
            Messages won't load — the old GHL account is no longer reachable.
            Export this lead to the new pipeline to enable message sync.
          </p>
        ) : messages.length === 0 ? (
          <p className="text-xs text-muted-foreground italic">
            No messages yet. When the customer texts (or you reply through GHL), it shows up here automatically.
          </p>
        ) : (
          <div className="space-y-2">
            {last.map((msg) => (
              <div
                key={msg.id}
                className={`rounded-lg px-3 py-1.5 text-sm max-w-[85%] ${
                  msg.direction === "inbound"
                    ? "bg-muted mr-auto"
                    : "bg-primary/10 ml-auto text-right"
                }`}
              >
                <p className="text-[10px] font-medium text-muted-foreground mb-0.5">
                  {msg.direction === "inbound" ? "Customer" : "Sent"} — {timeAgo(msg.created_at)}
                </p>
                <p className="whitespace-pre-wrap break-words">{msg.body}</p>
              </div>
            ))}
          </div>
        )}
      </CardContent>
    </Card>
  );
}


// Sprint 2 T2.C — Last contact line for the lead detail header. Composes
// the most recent touch across (call disposition, estimate sent, proposal
// view). Shows up to 2 touchpoints so admin can see "called 14 min ago ·
// estimate sent 2d ago" at a glance — the call answers 'did anyone
// already work this?', the estimate answers 'how stale is it?'.
// Sprint 2 T2.A — Call disposition picker. One-tap after every call so
// we finally have why-didn't-this-close data. Renders the option grid +
// optional notes input + a compact timeline of past dispositions for
// this lead.
const DISPOSITION_OPTIONS: Array<{
  value: CallDispositionOutcome;
  label: string;
  icon: string;
  cls: string;
}> = [
  { value: "closed",           label: "Closed",            icon: "✅", cls: "bg-emerald-600 hover:bg-emerald-700 text-white" },
  { value: "objection_price",  label: "Objection: Price",  icon: "💵", cls: "bg-amber-600 hover:bg-amber-700 text-white" },
  { value: "objection_timing", label: "Objection: Timing", icon: "⏳", cls: "bg-amber-600 hover:bg-amber-700 text-white" },
  { value: "objection_spouse", label: "Objection: Spouse", icon: "👫", cls: "bg-amber-600 hover:bg-amber-700 text-white" },
  { value: "objection_hoa",    label: "Objection: HOA",    icon: "🏘️", cls: "bg-amber-600 hover:bg-amber-700 text-white" },
  { value: "objection_more_estimates", label: "Objection: More estimates", icon: "📝", cls: "bg-amber-600 hover:bg-amber-700 text-white" },
  { value: "callback",         label: "Call back",         icon: "📞", cls: "bg-blue-600 hover:bg-blue-700 text-white" },
  { value: "voicemail",        label: "Voicemail",         icon: "📭", cls: "bg-slate-500 hover:bg-slate-600 text-white" },
  { value: "voicemail_texted", label: "Voicemail & texted", icon: "📨", cls: "bg-slate-500 hover:bg-slate-600 text-white" },
  { value: "no_answer",        label: "No answer",         icon: "🤷", cls: "bg-slate-500 hover:bg-slate-600 text-white" },
  { value: "other",            label: "Other",             icon: "✏️", cls: "bg-slate-500 hover:bg-slate-600 text-white" },
];

function CallDispositionCard({ leadId, contactName }: { leadId: string; contactName: string }) {
  const [history, setHistory] = useState<CallDispositionEntry[]>([]);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [picked, setPicked] = useState<CallDispositionOutcome | null>(null);
  const [notes, setNotes] = useState("");
  const [callbackAt, setCallbackAt] = useState("");
  const [showHistory, setShowHistory] = useState(false);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const r = await api.listCallDispositions(leadId);
      setHistory(r.dispositions);
    } catch {
      // Silent — empty history is a fine default.
    } finally {
      setLoading(false);
    }
  }, [leadId]);

  useEffect(() => { refresh(); }, [refresh]);

  const save = async () => {
    if (!picked) return;
    setSaving(true);
    try {
      await api.logCallDisposition(leadId, {
        outcome: picked,
        notes: notes.trim(),
        callback_at: picked === "callback" && callbackAt ? new Date(callbackAt).toISOString() : null,
      });
      toast.success("Call logged");
      setPicked(null);
      setNotes("");
      setCallbackAt("");
      await refresh();
    } catch (e: unknown) {
      toast.error(e instanceof Error ? e.message : "Failed to log call");
    } finally {
      setSaving(false);
    }
  };

  const lastCall = history[0];
  const optionLabel = (o: CallDispositionOutcome) =>
    DISPOSITION_OPTIONS.find((d) => d.value === o)?.label || o;
  const optionIcon = (o: CallDispositionOutcome) =>
    DISPOSITION_OPTIONS.find((d) => d.value === o)?.icon || "•";

  return (
    <Card className="border-blue-200 bg-blue-50/30">
      <CardHeader className="pb-2">
        <CardTitle className="text-sm sm:text-base flex items-center gap-2">
          <Phone className="h-4 w-4" /> Log a Call
          {lastCall && (
            <span className="ml-auto text-[11px] font-normal text-muted-foreground">
              Last: {optionIcon(lastCall.outcome)} {optionLabel(lastCall.outcome)} · {timeAgo(lastCall.disposed_at)}
            </span>
          )}
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        {/* Picker row */}
        <div className="flex flex-wrap gap-1.5">
          {DISPOSITION_OPTIONS.map((opt) => (
            <button
              key={opt.value}
              type="button"
              onClick={() => setPicked(opt.value === picked ? null : opt.value)}
              className={`text-xs px-2.5 py-1.5 rounded-md font-medium transition-all border ${
                picked === opt.value
                  ? `${opt.cls} border-transparent shadow-sm`
                  : "bg-white hover:bg-muted/40 border-input text-foreground"
              }`}
            >
              <span className="mr-1">{opt.icon}</span>
              {opt.label}
            </button>
          ))}
        </div>

        {/* Conditional inputs once an outcome is picked */}
        {picked && (
          <div className="space-y-2 pt-1">
            <textarea
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              rows={2}
              placeholder={picked === "closed"
                ? `Optional: how ${contactName.split(" ")[0] || "they"} decided to close (price, sides, etc.)`
                : "Optional: notes for follow-up context"}
              className="w-full border border-input rounded-md px-2.5 py-1.5 text-sm bg-background resize-none"
            />
            {picked === "callback" && (
              <div className="flex items-center gap-2">
                <label className="text-xs font-semibold text-muted-foreground">Callback when:</label>
                <input
                  type="datetime-local"
                  value={callbackAt}
                  onChange={(e) => setCallbackAt(e.target.value)}
                  className="border border-input rounded-md px-2 py-1 text-xs bg-background"
                />
              </div>
            )}
            <div className="flex justify-end gap-2">
              <Button size="sm" variant="outline" onClick={() => { setPicked(null); setNotes(""); setCallbackAt(""); }}>
                Cancel
              </Button>
              <Button size="sm" onClick={save} disabled={saving}>
                {saving ? <><Loader2 className="h-3.5 w-3.5 mr-1 animate-spin" /> Logging…</> : "Log call"}
              </Button>
            </div>
          </div>
        )}

        {/* History toggle */}
        {history.length > 0 && (
          <div className="pt-1 border-t">
            <button
              type="button"
              onClick={() => setShowHistory((v) => !v)}
              className="text-[11px] text-muted-foreground hover:text-foreground flex items-center gap-1"
            >
              {showHistory ? <ChevronUp className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />}
              {showHistory ? "Hide" : "Show"} call history ({history.length})
            </button>
            {showHistory && (
              <ul className="mt-2 space-y-1.5">
                {history.map((d) => (
                  <li key={d.id} className="text-xs bg-white border rounded-md px-2.5 py-1.5">
                    <div className="flex items-baseline gap-1.5 flex-wrap">
                      <span>{optionIcon(d.outcome)}</span>
                      <span className="font-semibold">{optionLabel(d.outcome)}</span>
                      <span className="text-muted-foreground">·</span>
                      <span className="text-muted-foreground">{timeAgo(d.disposed_at)}</span>
                      {d.disposed_by && (
                        <>
                          <span className="text-muted-foreground">·</span>
                          <span className="text-muted-foreground">by {d.disposed_by}</span>
                        </>
                      )}
                      {d.callback_at && (
                        <>
                          <span className="text-muted-foreground">·</span>
                          <span className="text-blue-700">callback {formatDateTime(d.callback_at)}</span>
                        </>
                      )}
                    </div>
                    {d.notes && (
                      <p className="text-muted-foreground mt-0.5 whitespace-pre-wrap">{d.notes}</p>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}

        {!loading && history.length === 0 && !picked && (
          <p className="text-[11px] text-muted-foreground italic">
            No calls logged yet for this lead. Tap an outcome above after your next call — it takes 5 seconds and finally gives us the data to ask "why don't calls close?"
          </p>
        )}
      </CardContent>
    </Card>
  );
}
