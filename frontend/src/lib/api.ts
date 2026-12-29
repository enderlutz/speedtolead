import { toast } from "sonner";
import type { CommandCenter as CommandCenterData } from "@/components/command/types";

import { API_BASE } from "@/lib/apiBase";
import { sendCrewLocation } from "@/lib/crewLocation";
import { markTeamDevice } from "@/lib/staffView";

const BASE = API_BASE;

// --- Training mode mutation guard ----------------------------------------
// When the rep flips on Training Mode (see lib/training_mode_context.tsx),
// we read the localStorage flag synchronously from inside request() and
// reject any call that would contact a real customer (SMS, payment link,
// estimate-approve, deposit invoice, immediate follow-up send). Safer than
// touching every send button individually.
//
// Hybrid posture: block customer-facing sends, allow internal mutations
// (notes, drafts, status updates) because reps still need to navigate
// real lead detail pages while practicing.

const TRAINING_BLOCKED_PATTERNS: { method: string; pattern: RegExp; label: string }[] = [
  // Estimate approve sends customer SMS + email + PDF
  { method: "POST", pattern: /\/api\/estimates\/[^/]+\/approve$/, label: "Approve & Send" },
  { method: "POST", pattern: /\/api\/estimates\/[^/]+\/request-review$/, label: "Send Review Link" },
  // Deposit + invoice SMS sends payment link to the customer
  { method: "POST", pattern: /\/api\/quickbooks\/leads\/[^/]+\/send-deposit-invoice$/, label: "Send Deposit Invoice" },
  { method: "POST", pattern: /\/api\/quickbooks\/jobs\/[^/]+\/send-invoice-sms$/, label: "Send Invoice SMS" },
  // Follow-up engine immediate send fires SMS/iMessage
  { method: "POST", pattern: /\/api\/followups\/runs\/[^/]+\/send-now$/, label: "Send Follow-up Now" },
];

function isTrainingModeOn(): boolean {
  if (typeof window === "undefined") return false;
  try {
    return window.localStorage.getItem("at_training_mode") === "1";
  } catch {
    return false;
  }
}

function trainingBlocks(path: string, method: string): string | null {
  const m = (method || "GET").toUpperCase();
  for (const { method: bm, pattern, label } of TRAINING_BLOCKED_PATTERNS) {
    if (bm === m && pattern.test(path)) return label;
  }
  return null;
}

// --- Auth helpers ---

export function getToken(): string | null {
  if (typeof document === "undefined") return null;
  const match = document.cookie.match(/(?:^|;\s*)at_auth=([^;]*)/);
  return match ? decodeURIComponent(match[1]) : null;
}

export function setToken(token: string) {
  document.cookie = `at_auth=${encodeURIComponent(token)}; path=/; max-age=604800; SameSite=Lax`;
  markTeamDevice(token);
}
// A device already logged in gets its team mark the next time the dashboard loads.
markTeamDevice(getToken());

export function clearToken() {
  document.cookie = "at_auth=; max-age=0; path=/";
  // Logging out forgets the Contacts search, so the next login starts on everyone.
  try { sessionStorage.removeItem("contacts_view_v1"); } catch { /* fine */ }
}

// --- Division scoping (Sterling Fence Staining ⟷ Sterling Brick Staining) ---
// The whole dashboard can operate as either division. The active one rides on
// every API request as the X-Division header. Gated to the `fragned` account
// for now — everyone else is always "fence" (the switcher only shows for them).
export type Division = "fence" | "brick";
const DIVISIONS: readonly string[] = ["fence", "brick"];

export function getDivision(): Division {
  const u = getCurrentUser();
  if (!u || u.sub !== "fragned") return "fence";
  if (typeof document === "undefined") return "fence";
  const m = document.cookie.match(/(?:^|;\s*)at_division=([^;]*)/);
  const v = m ? decodeURIComponent(m[1]) : "fence";
  return DIVISIONS.includes(v) ? (v as Division) : "fence";
}

export function setDivision(d: Division) {
  document.cookie = `at_division=${d}; path=/; max-age=31536000; SameSite=Lax`;
}

// --- Account switching (admin impersonation) ---
// Stash the admin's own token so they can return after switching accounts.
function getImpersonatorToken(): string | null {
  if (typeof document === "undefined") return null;
  const m = document.cookie.match(/(?:^|;\s*)at_auth_admin=([^;]*)/);
  return m ? decodeURIComponent(m[1]) : null;
}
/** Switch into another account: stash the current (admin) token, set the new one.
 *  Only stashes if there isn't one already, so chained switches still return to
 *  the ORIGINAL admin account. */
export function startImpersonation(newToken: string) {
  const current = getToken();
  if (current && !getImpersonatorToken()) {
    document.cookie = `at_auth_admin=${encodeURIComponent(current)}; path=/; max-age=604800; SameSite=Lax`;
  }
  setToken(newToken);
}
/** Return to the admin account. Returns true if a stashed token was restored. */
export function stopImpersonation(): boolean {
  const admin = getImpersonatorToken();
  if (!admin) return false;
  setToken(admin);
  document.cookie = "at_auth_admin=; max-age=0; path=/";
  return true;
}
export function isImpersonating(): boolean {
  return !!getCurrentUser()?.impersonated_by;
}

export function getCurrentUser(): { sub: string; name: string; role: string; employee_id?: string; see_all_jobs?: boolean; lang?: "en" | "es"; perms?: string[]; impersonated_by?: { sub: string; name: string } } | null {
  const token = getToken();
  if (!token) return null;
  try {
    const payload = JSON.parse(atob(token.split(".")[1]));
    if (payload.exp && payload.exp * 1000 < Date.now()) return null;
    return payload;
  } catch {
    return null;
  }
}

export function isAuthenticated(): boolean {
  return getCurrentUser() !== null;
}

// Role-default permission keys — mirrors the backend ROLE_BASELINE. Used only
// as a fallback for tokens issued before `perms` existed; once a user logs in
// again their token carries the resolved `perms` list and this isn't consulted.
const ROLE_DEFAULT_PERMS: Record<string, string[]> = {
  admin: [
    "dashboard", "leads", "painting_upsell", "analytics", "calls", "training",
    "payroll", "stain_inventory", "fence_photos", "social_media", "accounting", "calendar", "my_schedule", "invoice_queue",
    "pricing", "settings", "agents",
    "manage_users", "see_prices", "assign_crew", "mark_paid", "delete_jobs",
  ],
  va: [
    "dashboard", "leads", "painting_upsell", "analytics", "calls", "training",
    "calendar", "invoice_queue", "pricing", "settings", "stain_inventory", "fence_photos", "social_media",
    "see_prices", "assign_crew", "mark_paid", "delete_jobs",
  ],
  worker: ["calendar", "my_schedule"],
  // The content editor: the library and the fence photo gallery, nothing else.
  social: ["social_media", "fence_photos"],
  estimator: ["estimator"],
};

/** True if the current user has the given permission key (view or action).
 * Admins always pass. Falls back to role defaults for legacy tokens. */
export function hasPerm(key: string): boolean {
  const u = getCurrentUser();
  if (!u) return false;
  if (u.role === "admin") return true;
  if (Array.isArray(u.perms)) return u.perms.includes(key);
  return (ROLE_DEFAULT_PERMS[u.role] || []).includes(key);
}

/** Revenue / QuickBooks-invoice pages are a restricted preview — only these
 * specific accounts may see them (expand later on approval). The backend
 * enforces the same allowlist (require_revenue); this just hides the UI. */
const REVENUE_USERS = ["fragned", "alanbonner"];
export function canSeeRevenue(): boolean {
  const u = getCurrentUser();
  return !!u && REVENUE_USERS.includes((u.sub || "").toLowerCase());
}

// --- Types ---

export interface AdminUser {
  id: string;
  username: string;
  display_name: string;
  /** Cosmetic label shown instead of the role name. Never affects access. */
  job_title: string;
  role: string;                          // admin | va | worker
  see_all_jobs: boolean;
  /** Paid per job, so no daily clock-in. */
  no_clock_in?: boolean;
  spanish?: boolean;
  /** The worker's usual rate; job pay defaults to it. */
  hourly_rate?: number;
  /** Paid by the day (0 = no): Start my day / End my day at the storage unit. */
  day_rate?: number;
  /** "07:00-17:00": what the storage taps are checked against. */
  day_hours?: string;
  overrides: Record<string, boolean>;    // per-account permission overrides
  effective: Record<string, boolean>;    // resolved effective permissions
  created_at: string;
  /** Account turned off: can't log in, and a logged-in phone is signed out. */
  disabled?: boolean;
  /** Last time they logged in or opened the app themselves ("" = never recorded). */
  last_login_at?: string;
}

/** One login try or app open (Settings → Users → Login history). */
export interface LoginEventRow {
  id: string;
  username: string;
  typed: string;
  name: string;
  kind: "login" | "wrong_password" | "blocked" | "unknown_user" | "app_open" | "admin_switch" | string;
  ok: boolean;
  ip: string;
  device: string;
  by_admin: string;
  at: string;
}

/** Minimal crew shape for the assign picker — no pay/contact data. */
export interface AssignableEmployee {
  id: string;
  first_name: string;
  last_name: string;
  display_name: string;
  status: string;
}

export interface PermissionCatalog {
  views: { key: string; label: string }[];
  actions: { key: string; label: string }[];
  roles: string[];
  role_defaults: Record<string, Record<string, boolean>>;
}

// --- Estimator feature ---
export interface EstimatorVisit {
  id: string;
  lead_id: string;
  estimator_user_id: string;
  visit_date: string;
  start_time: string;
  duration_minutes: number;
  visit_order: number;
  customer_name: string;
  address: string;
  lat: number | null;
  lng: number | null;
  drive_minutes_from_prev: number | null;
  status: string;
  notes: string;
  created_at: string;
}

export interface EstimatorScheduleDay {
  date: string;
  weekday: string;
  visits: EstimatorVisit[];
  worked_hours: number;
}

export interface EstimatorSchedule {
  estimator_user_id: string;
  estimator_name: string;
  week_start: string;
  days: EstimatorScheduleDay[];
}

export interface EstimatorTimeEntry {
  id: string;
  estimator_user_id: string;
  work_date: string;
  clock_in: string;
  clock_out: string | null;
  is_open: boolean;
}

/** A worker's daily check-in/check-out (general day clock). */
/** One day-rate worker's storage-unit taps (2026-12-20). The *_where and
 *  *_map fields are office-only. */
export interface CrewDay {
  work_date: string; username: string; name: string; day_hours: string;
  start_at: string; start_time: string; end_at: string; end_time: string;
  late_min: number; early_min: number;
  start_where?: string; end_where?: string; start_map?: string; end_map?: string;
  day_rate?: number;
}
export interface CrewDayToday { on: boolean; work_date?: string; day_hours?: string; day?: CrewDay | null }

export interface WorkerShift {
  id: string;
  employee_id: string;
  work_date: string;
  clock_in: string;
  clock_out: string | null;
  is_open: boolean;
}

export interface EstimatorAvailability {
  estimator_user_id: string;
  date: string;
  slots: { start_time: string; available: boolean }[];
  visits: EstimatorVisit[];
  last_stop: EstimatorVisit | null;
}

/** A registered estimator account (for the scheduler's assignment dropdown). */
export interface Estimator {
  user_id: string;
  name: string;
}

export interface EstimatorDrivePath {
  estimator_user_id: string;
  date: string;
  maps_api_key: string;
  can_see_actual: boolean;
  pings: { ts: string; lat: number; lng: number; accuracy_m: number | null }[];
  visits: EstimatorVisit[];
}

export interface EstimatorLeadSummary {
  id: string;
  contact_name: string;
  contact_phone: string;
  address: string;
  estimator_notes: string;
  visit: EstimatorVisit | null;
}

export interface EstimatorPhotoMeta {
  id: string;
  lead_id: string;
  filename: string;
  mime: string;
  uploaded_at: string;
  uploaded_by: string;
  media_url: string; // CDN URL when stored in Supabase Storage; "" for legacy DB-blob rows
}

export interface EstimatorRecordingMeta {
  id: string;
  lead_id: string;
  mime: string;
  duration_seconds: number | null;
  filename: string;
  recorded_at: string;
  recorded_by: string;
  audio_url: string; // CDN URL when stored in Supabase Storage; "" for legacy DB-blob rows
}

export interface EstimatorCaptures {
  notes: string;
  photos: EstimatorPhotoMeta[];
  recordings: EstimatorRecordingMeta[];
  additional_services?: string;
}

// --- Lead Map (Company Map) ---
export interface LeadMapStop {
  lead_id: string;
  visit_order: number;
  customer_name: string;
  address: string;
  start_time: string;
  lat: number | null;
  lng: number | null;
}
export interface LeadMapPin {
  id: string;
  contact_name: string;
  address: string;
  lat: number;
  lng: number;
  stage_id: string;
  group: "pre" | "sent" | "completed" | "closed_scheduled" | "closed_unscheduled" | "other";
  /** Which pipeline the lead is on ("v2" = Sterling A, "v2b" = Sterling B). */
  pipeline_version?: string;
  /** Signature-tier quote, whole dollars — present on estimate-sent pins. */
  signature_price?: number;
  /** Full job card — present on Closed & Scheduled pins (shown on hover). */
  schedule?: LeadMapSchedule;
  /** True when this lead has paid us (any QB invoice with money paid). */
  paid?: boolean;
  /** Total paid across their QB invoices, whole dollars. */
  paid_amount?: number;
}
export interface LeadMapSchedule {
  job_date: string;
  arrival_time: string;
  package_tier: string;
  color_choice: string;
  closed_price: number;
  crew: string[];
}
export interface LeadMapData {
  date: string;
  maps_api_key: string;
  route_dates: { date: string; count: number }[];
  stops: LeadMapStop[];
  leads: LeadMapPin[];
  /** Count of leads that have paid us at least once. */
  paid_customers?: number;
  /** ZIP-code leaderboard by paying customers, most first. */
  zip_stats?: { zip: string; customers: number; total_paid: number }[];
  diag?: {
    v2_rows: number;
    candidates: number;
    returned: number;
    geocode_attempts: number;
    geocode_ok: number;
    has_key: boolean;
  };
}


export interface Lead {
  /** New-customer pricing: every price for this lead is this percent higher (0 = today's prices). */
  price_uplift_pct?: number;
  id: string;
  ghl_contact_id: string;
  ghl_location_id: string;
  location_label: string;
  contact_name: string;
  contact_phone: string;
  contact_email: string;
  address: string;
  zip_code: string;
  /** The house's saved map point; 0 when it hasn't been found yet. Sent by
   *  Lead.to_dict since 2026-12-18 (before that the lead page never got it
   *  and the measuring map looked the typed address up again). */
  lat: number;
  lng: number;
  area?: string | null;
  service_type: string;
  status: string;
  kanban_column: string;
  priority: string;
  /** Manual "top priority" star, admin-toggled. Visual flag only. */
  starred?: boolean;
  pipeline_version: "v1" | "v2" | "v2b";
  ghl_pipeline_stage_id: string;
  /** Internal-only estimator routing: "" | "needed" | "scheduled". Not a GHL stage. */
  estimator_status?: string;
  ghl_opportunity_id: string;
  form_data: Record<string, string>;
  customer_responded: boolean;
  customer_response_text: string;
  precall_done: boolean;
  viewed_at: string | null;
  proposal_viewed_at: string | null;
  proposal_last_viewed_at: string | null;
  proposal_view_count: number;
  ghl_created_at: string;
  dashboard_synced_at: string;
  created_at: string;
  updated_at: string;
  measurement_uploaded?: boolean;
  measurement_filename?: string;
  measurement_uploaded_at?: string | null;
  measurement_uploaded_by?: string;
  fence_scope_has_source?: boolean;
  fence_scope_has_export?: boolean;
  fence_scope_updated_at?: string | null;
  fence_scope_updated_by?: string;
  lead_source?: LeadSource;
  /** Deposit flow ($250 down to schedule). Empty when not started.
   *  States: "" | "pending" | "paid" | "waived" */
  deposit_status?: string;
  deposit_amount?: number;
  deposit_invoice_sent_at?: string | null;
  deposit_paid_at?: string | null;
  /** Hosted QB payment-link URL the customer taps to pay. */
  deposit_payment_link?: string;
  deposit_qb_invoice_id?: string;
  /** How the deposit was paid when recorded manually (Zelle/Cash/Check).
   *  Empty for the normal QB-link payment. */
  deposit_paid_method?: string;
  /** Exterior painting AI estimate fields. Populated only for leads
   *  where the rep clicked "Send capture link" or ran the estimator. */
  exterior_capture_token?: string;
  exterior_photos?: ExteriorPhoto[];
  exterior_estimate?: ExteriorEstimate;
  exterior_activity?: ExteriorActivity;
}

// Fence Staining Scope tool — normalized (0-1) coordinates so a traced path
// survives re-export at any resolution. No field here is AI-derived; every
// point is exactly where the VA clicked or dragged.
export interface FenceScopePoint {
  x: number;
  y: number;
}
/** What a marked run means. Blue and green are single-faced and carry arrows
 * on the side being stained; red is both faces. */
export type FenceColor = "blue" | "green" | "red";

export interface FenceScopeSegment {
  id: string;
  /** blue = inside face only, green = outside face only, red = both faces. */
  color: FenceColor;
  points: FenceScopePoint[];
  /** Which perpendicular side the arrows point to, for the single-faced
   * colours. Meaningless for red, which is always double-sided. Flipped by
   * the editor's "Flip Arrows". */
  arrowDirection: 1 | -1;
}
export interface FenceScopeState {
  has_source: boolean;
  has_export: boolean;
  segments: FenceScopeSegment[];
  /** Display orientation of the aerial screenshot — rotation is 0/90/180/270,
   * applied after the mirror. The traced points move with it, so orientation
   * and segments always travel together. */
  rotation: number;
  mirrored: boolean;
  /** Sharpen + contrast + colour lift on the photo. */
  enhanced: boolean;
  /** A photorealistic re-render of the screenshot exists on the server. */
  has_ai: boolean;
  /** The scope is currently using that re-render rather than the original. */
  use_ai: boolean;
  ai_generated_at: string | null;
  /** Whether the server has an OpenAI key, so the editor can say so up front. */
  ai_configured: boolean;
  updated_at: string | null;
  updated_by: string;
  address: string;
  contact_name: string;
}

/** Everything the send dialog needs before anything leaves the building. */
export interface FenceScopeSendPreview {
  can_send: boolean;
  /** Plain-English reasons it can't go — an opt-out, no phone, no export. */
  blockers: string[];
  contact_name: string;
  contact_phone: string;
  /** Both wordings, so switching between them needs no round trip. */
  messages: { new: string; returning: string };
  /** Which one to offer first, based on whether they were quoted before. */
  suggested_template: ScopeTemplate;
  last_sent_at: string | null;
  /** "flipped upside down", "turned 90°" … "" when the photo matches reality. */
  reoriented: string;
}

/** One scope of work already texted to the customer, kept as a record. */
export interface FenceScopeVersion {
  id: string;
  lead_id: string;
  version_no: number;
  segment_count: number;
  rotation: number;
  mirrored: boolean;
  used_ai: boolean;
  sent_at: string | null;
  archived_at: string | null;
  archived_by: string;
  has_image: boolean;
}

/** "new" = never quoted. "returning" = quoted before and never booked. */
export type ScopeTemplate = "new" | "returning";

export type LeadSource = "ad" | "referral" | "google_my_business" | "repeat_customer" | "yard_sign" | "other";

export const LEAD_SOURCE_OPTIONS: { value: LeadSource; label: string }[] = [
  { value: "ad", label: "Ad (Facebook / Google / etc.)" },
  { value: "referral", label: "Referral" },
  { value: "google_my_business", label: "Google Business" },
  { value: "repeat_customer", label: "Repeat customer" },
  { value: "yard_sign", label: "Yard sign" },
  { value: "other", label: "Other" },
];

/** One retained measurement view. `linear_feet` is what was traced in this
 *  photo; the job's figure is the sum across all of them. */
export interface MeasurementPhoto {
  id: string;
  lead_id: string;
  seq: number;
  label: string;
  has_image: boolean;
  mime: string;
  linear_feet: number | null;
  center_lat: number | null;
  center_lng: number | null;
  zoom: number | null;
  source: string;
  /** The estimate this photo was taken for, and its place in the lead's
   *  history ("Estimate 2"). Empty when the lead has no estimates yet. */
  estimate_id?: string | null;
  estimate_seq?: number | null;
  estimate_label?: string;
  created_at: string;
  created_by: string;
}

export interface BookingRepair { name: string; qty: number; unit_price: number }

export interface BookingDraft {
  date?: string;
  tier?: "" | "essential" | "signature" | "legacy" | "none";
  /** The other package when they pick on the day; `tier` is the higher one. */
  tier_or?: "" | "essential" | "signature" | "legacy";
  color?: string;
  notes?: string;
  /** Offer Klarna for the whole job beside the $250. */
  klarna?: boolean;
  /** A discount on the package: dollars or a percent, and why. */
  discount_type?: "" | "amount" | "percent";
  discount_value?: number;
  discount_label?: string;
  /** Repairs, one line each, plus what the picker needs to reopen them. */
  repairs?: BookingRepair[];
  repair_counts?: Record<string, number>;
  picket_type?: string;
  post_type?: string;
  /** A discount on the repairs total: dollars or a percent, and why. */
  repairs_discount_type?: "" | "amount" | "percent";
  repairs_discount_value?: number;
  repairs_discount_label?: string;
  /** Other services booked with the fence, each with its price. */
  services?: BookingService[];
  /** Which estimate's prices; blank = the one they closed on, then the sent one. */
  estimate_id?: string;
  /** Our own price for the package; 0 = the estimate's (2026-11-03). */
  price?: number;
  updated_at?: string;
  updated_by?: string;
}

/** A service booked alongside the fence: house wash, driveway, patio… */
export interface BookingService { name: string; price: number; description?: string }

export interface BookingSent {
  token: string; url: string; date: string;
  /** Sent with no day, just getting quotes (2026-11-05): their price page. */
  no_date?: boolean;
  tier: string; color: string; notes: string; total: number;
  /** The other package when they pick on the day, and the job at it. */
  tier_or?: string; total_or?: number;
  status: "held" | "confirmed" | "cancelled"; sent_at: string | null; sent_by: string; sent_count: number;
  first_viewed_at: string | null; last_viewed_at: string | null; view_count: number; hold_until: string;
  /** On Alan's Google Calendar (never with the customer as a guest). */
  on_calendar: boolean;
  klarna: boolean;
  /** The package before the discount; `total` is after it. */
  price: number;
  discount: number;
  discount_label: string;
  repairs: BookingRepair[];
  repairs_discount: number;
  repairs_discount_label: string;
  services?: BookingService[];
}

export interface BookingState {
  draft: BookingDraft;
  booking: BookingSent | null;
  /** The preset text, with [link] where their link goes. */
  message: string;
  has_email: boolean;
  has_phone: boolean;
  /** Already paid, e.g. a deposit sent from Payment links: the text confirms the day. */
  deposit_paid?: { amount: number; kind: string; paid_at: string | null } | null;
  /** Who the text is from: the person sending it (Olga = Amy, Gioconda = Lily). */
  sender_name?: string;
  /** The no-date text: their price and our reviews, no day (2026-11-05). */
  quote_message?: string;
  /** Our call-back, never on their page. */
  callback?: { at: string; note: string; owner: string; source: string } | null;
}

export interface LeadDetail extends Lead {
  division?: Division;
  do_not_contact?: boolean;
  estimates: EstimateDetail[];
  estimate?: EstimateDetail;
  estimated_in_person?: boolean;      // effective: manual override if set, else auto-detected
  estimated_in_person_auto?: boolean; // whether estimator activity was detected for this lead
  /** First time a fence scope was texted to the customer, across redraws. */
  fence_scope_first_sent_at?: string | null;
  /** The latest, for a customer who came back and restarted the journey. */
  fence_scope_last_sent_at?: string | null;
  /** When they came in, and how many times. `restarts` means the journey
   *  is measured from the latest form fill (there is a GHL card for it);
   *  older leads with no card keep their whole history. */
  intake?: { at: string | null; first_at: string | null; count: number; restarts: boolean } | null;
  /** Did we talk to them on the phone before the first estimate went out
   *  (including the call the estimate was sent on)? Measured within the
   *  current cycle — since their latest form fill. */
  discovery_call?: {
    done: boolean; at: string | null; seconds: number; mid_call_send: boolean;
    intake_at: string | null; estimate_sent: boolean;
    /** How long after the form the first real conversation started. */
    minutes_from_intake: number | null;
  } | null;
  /** Since the latest estimate send. Null until one has gone out. */
  after_estimate?: {
    first_sent_at: string;
    last_sent_at: string;
    /** running = tag on + still in ESTIMATE SENT; stopped = the opportunity
     *  moved; not_started = sent without the tag; waiting = scheduled send. */
    status: "running" | "stopped" | "not_started" | "waiting";
    stage_name: string;
    auto_texts: number;
    last_auto_text_at: string | null;
    calls_tried: number;
    calls_connected: number;
    last_call_at: string | null;
    /** On the phone with them when the estimate went out, 30s+ after it. */
    on_call_at_send?: boolean;
  } | null;
  /** Where the lead came from: website, Facebook ad (with the ad), called in… */
  source?: { channel: string; label: string; campaign: string; ad_set: string; ad: string } | null;
  /** Company Cam progress, read only. Photo counts per section. */
  job_progress?: {
    photos: Record<string, number>;
    color_rows: number;
    color_confirmed: number;
    final_color: string;
    /** Our booking invite's day, once it has been sent. */
    booking_date?: string;
    /** A deposit (or full payment) has been paid. */
    reserved?: boolean;
    /** The crew's first job photo (anything but the scope). */
    started_at?: string;
    /** The crew tapped "Job done". */
    completed_at?: string;
    /** A final invoice (balance / full / job-complete link) exists. */
    invoiced?: boolean;
    invoice_paid?: boolean;
  };
}

export interface EstimateDetail {
  id: string;
  lead_id: string;
  service_type: string;
  status: string;
  inputs: Record<string, unknown>;
  breakdown: BreakdownItem[];
  estimate_low: number;
  estimate_high: number;
  tiers: { essential: number; signature: number; legacy: number };
  approval_status: string;
  approval_reason: string;
  approval_token: string | null;
  created_at: string;
  sent_at: string | null;
  proposal_url?: string;
  proposal_token?: string;
  same_day_sms?: { status: string; send_at: string; sent_at: string | null };
  precall_done?: boolean;
  precall_at?: string | null;
  precall_notes?: string;
  label?: string;
}

export interface EstimateHistoryItem extends EstimateDetail {
  estimate_number: number;
}

export interface BreakdownItem {
  label: string;
  value: number;
  note?: string;
  rate?: number;
  qty?: number;
  /** "essential" | "signature" | "legacy" on a tier's base line. Absent on
   *  a surcharge, which applies to every tier. */
  tier?: string;
}

// --- Call Recording types ---
/** Sprint 2 T2.A — Call disposition enum. Server-side enforced. */
export type CallDispositionOutcome =
  | "closed"
  | "objection_price"
  | "objection_timing"
  | "objection_spouse"
  | "objection_hoa"
  | "objection_more_estimates"
  | "no_answer"
  | "voicemail"
  | "voicemail_texted"
  | "hung_up"
  | "callback"
  | "estimate_sent_follow_up"
  | "other";

export interface CallDispositionEntry {
  id: string;
  lead_id: string;
  outcome: CallDispositionOutcome;
  notes: string;
  disposed_at: string;
  disposed_by: string;
  disposed_by_sub: string;
  callback_at: string | null;
}

export interface DailyTaskDisposition {
  id: string;
  outcome: string;
  notes: string;
  disposed_by: string;
  disposed_at: string;
}
export interface DailyTaskFollowUp {
  id: string;
  due_at: string;
  all_day?: boolean; // no set time — do it any point that day
  action_type: string; // call | text | other
  note: string;
}
// FenceScope guided video-estimate capture (see fencescope.md).
export interface VideoCaptureActivity {
  link_sent_at?: string; link_sent_count?: number; link_sent_by?: string;
  first_opened_at?: string; opened_at?: string;
  recording_started_at?: string; submitted_at?: string; quoted_at?: string;
  redo_count?: number; last_redo_at?: string;
}
export interface VideoSubmission {
  id: string;
  lead_id: string;
  created_at: string;
  video_url: string;
  video_mime: string;
  video_duration_seconds: number | null;
  video_bytes: number | null;
  video_purged_at: string | null;
  damage: Partial<Record<"rotten_boards" | "leaning_posts" | "damaged_caps" | "loose_rails", number>>;
  damage_photos: { id: string; url: string; label: string }[];
  both_sides_requested: boolean;
  back_side_accessible: boolean;
  status: string; // submitted | quoted | redo_requested | unusable | recording
  reviewed_by: string;
  reviewed_at: string | null;
  ai_linear_feet_draft: number | null;
  ai_confidence: number | null;
  contact_name?: string;
  address?: string;
}

export interface DailyTask {
  id: string;
  contact_name: string;
  address: string;
  stage_key: "new_lead" | "hot" | "estimate_sent" | "responded" | "nurture" | "nurture_responded" | "other";
  stage_id: string; // raw GHL pipeline stage id (drives the stage picker)
  stage_label: string;
  is_top_priority: boolean;
  /** Manual "top priority" star, admin-toggled. Visual flag only. */
  starred?: boolean;
  task_status: string; // "" | "waiting_updated_estimate"
  client_note: string; // connected to the lead's form_data.additional_notes
  called: boolean;
  call_count: number;
  last_called_at: string | null;
  last_action_at: string | null;
  last_action_by: string; // who last worked this lead (mainly Alan or Olga)
  dispositions: DailyTaskDisposition[];
  next_follow_up?: DailyTaskFollowUp | null;
  signature_price: number;
  tier_prices: { essential: number; signature: number; legacy: number };
  carried_over: boolean; // unfinished from a prior day — rolled into today's queue
  days_waiting: number;  // days since last worked (Central time)
  is_new: boolean;       // arrived today & never worked — pin to top with a star
  created_at: string;    // ISO-UTC lead creation timestamp
  pipeline_version: string; // "v2" = Sterling A, "v2b" = Sterling B
  touched_by: TouchedActor[]; // distinct people who worked this lead, newest first
}
export interface TouchedActor {
  name: string;
  sub: string;
  at: string;
}
export interface DailyActivityEvent {
  id: string;
  lead_id: string;
  lead_name?: string;
  at: string;
  actor_name: string;
  actor_sub: string;
  action: string;   // call | follow_up | stage_changed | note_edited | call_note_edited | estimate_sent | proposal_sent
  summary: string;
}
/** Per-person call count for the task-list header. */
export interface CallTallyPerson {
  name: string;
  sub: string;
  today: number;
  week: number;
  last_week: number;
}
export interface CallTally {
  date: string;
  week_start: string;
  last_week_start: string;
  today_total: number;
  week_total: number;
  last_week_total: number;
  revenue_today: number;
  revenue_week: number;
  revenue_last_week: number;
  people: CallTallyPerson[];
}

/** Sprint 2 T2.E — Follow-up rule engine output. Surfaces on the lead
 *  detail badge + boosts the call list panel sort order. */
export type FollowUpFlagKind = "hot" | "callback_due" | "warm" | "stale" | "cold";
export interface FollowUpFlag {
  kind: FollowUpFlagKind;
  label: string;
  priority_boost: number;
  since: string;
}

/** Sprint 3 T3.B — Route-stack candidate. One scheduled job that
 *  would share a route with this lead if booked. */
export interface NearbyJob {
  job_id: string;
  customer_name: string;
  address: string;
  zip_code: string;
  job_date: string;         // YYYY-MM-DD
  arrival_time: string;     // HH:MM
  lat: number;
  lng: number;
  /** Miles to the target lead. null when one side has no coords (same-ZIP
   *  rows can still surface this way — ZIP match alone is enough). */
  distance_miles: number | null;
  same_zip: boolean;
}

export interface NearbyJobsResponse {
  target: {
    lead_id: string;
    zip_code: string;
    lat: number;
    lng: number;
    address: string;
  };
  window_days: number;
  nearby_jobs: NearbyJob[];
}

export interface CallRecordingEntry {
  id: string;
  lead_id: string | null;
  contact_name?: string;
  duration_seconds: number;
  call_direction: string;
  caller_name: string;
  recorded_by?: string;
  status: string;
  is_archived?: boolean;
  archived_at?: string | null;
  is_favorite?: boolean;
  notes?: string;
  transcript_preview?: string;
  created_at: string;
  transcribed_at: string | null;
  analyzed_at: string | null;
  has_recording: boolean;
  transcript?: {
    id: string;
    full_text: string;
    segments: { speaker: number; text: string; start: number; end: number }[];
    speaker_map: Record<string, string>;
    confidence: number;
  } | null;
  analysis?: {
    id: string;
    summary: string;
    summary_one_line?: string;
    stage_evaluation?: { stage: string; status: "passed" | "missed" | "skipped_okay"; evidence: string; feedback?: string }[];
    boundary_violations?: { type: string; evidence: string; severity: "high" | "medium" | "low" }[];
    what_went_well?: string;
    next_action?: string;
    coaching_tips: string[];
    sentiment: string;
    customer_sentiment: string;
    objections: string[];
    key_topics: string[];
    customer_data_extracted: Record<string, unknown>;
    call_score: number;
    close_likelihood: string;
  } | null;
}

export interface CallReview {
  id: string;
  recording_id: string;
  lead_id: string | null;
  reviewer_user_id: string;
  reviewer_name: string;
  text: string;
  has_audio: boolean;
  audio_mime: string;
  created_at: string;
}

export interface CallPatterns {
  total_calls: number;
  closed_calls: number;
  lost_calls: number;
  avg_score_closed: number;
  avg_score_lost: number;
  avg_duration_closed: number;
  avg_duration_lost: number;
  top_objections: [string, number][];
  top_topics_closed: [string, number][];
  top_coaching_tips: [string, number][];
  sentiment_closed: Record<string, number>;
  sentiment_lost: Record<string, number>;
}

export interface ChatbotMessage {
  id: string;
  direction: "user" | "assistant" | "human";
  content: string;
  is_escalated?: boolean;
  escalation_reason?: string;
  created_at: string;
}

export interface ChatbotPublicConfig {
  enabled: boolean;
  bot_name: string;
  has_profile_picture: boolean;
  google_review_link: string;
  google_review_stars: number;
  google_review_count: number;
  preset_questions: ({ question: string; answer: string } | null)[];
  test_only_lead_ids: string[];
}

export interface ChatbotConfig {
  enabled: boolean;
  bot_name: string;
  has_profile_picture: boolean;
  google_review_link: string;
  google_review_stars: number;
  google_review_count: number;
  preset_q1: string;
  preset_a1: string;
  preset_q2: string;
  preset_a2: string;
  preset_q3: string;
  preset_a3: string;
  system_prompt: string;
  test_only_lead_ids: string;
}

export interface KPIs {
  leads_this_month: number;
  leads_last_month: number;
  leads_change_pct: number;
  estimates_sent: number;
  estimates_sent_last_month: number;
  estimates_sent_change_pct: number;
  close_rate: number;
  close_rate_last_month: number;
  close_rate_change: number;
  revenue_pipeline: number;
  avg_response_minutes: number;
  goal_target: number;
  goal_current: number;
  goal_progress_pct: number;
}

export interface FunnelData {
  total_leads: number;
  estimated: number;
  sent: number;
  estimated_rate: number;
  sent_rate: number;
}

export interface WeeklyCloseRate {
  week_start: string;
  leads: number;
  sent: number;
  close_rate: number;
}

export interface LocationStats {
  [key: string]: { leads: number; sent: number; close_rate: number };
}

export interface SentLogEntry {
  id: string;
  lead_id: string;
  contact_name: string;
  contact_phone: string;
  address: string;
  zip_code: string;
  location_label: string;
  service_type: string;
  sent_at: string;
  created_at: string;
  sqft: number;
  zone: string;
  zone_surcharge: number;
  height: number;
  age_bracket: string;
  size_surcharge_applied: boolean;
  approval_status: string;
  approval_reason: string;
  tiers: { essential: number; signature: number; legacy: number };
  breakdown: BreakdownItem[];
  estimate_low: number;
  estimate_high: number;
  linear_feet: string;
  fence_height: string;
  fence_age: string;
  priority: string;
  closed_tier: string | null;
  closed_at: string | null;
  closed_price: number | null;
  closed_actual_sqft: number | null;
  closed_upsell_per_sqft: number | null;
  closed_discounts: { amount: number; type: "dollar" | "percent"; reason: string }[];
  closed_upsell_notes: string;
  closed_notes: string;
  precall_done: boolean;
  precall_at: string | null;
  precall_notes: string;
  time_to_call_minutes: number | null;
  time_to_send_minutes: number | null;
  time_to_view_minutes: number | null;
  proposal_viewed: boolean;
}

export interface PendingEstimate extends EstimateDetail {
  contact_name: string;
  contact_phone: string;
  address: string;
  location_label: string;
  kanban_column: string;
  priority: string;
  pipeline_version: "v1" | "v2" | "v2b";
}

export interface MessageEntry {
  id: string;
  direction: string;
  body: string;
  message_type: string;
  created_at: string;
}

export interface ActivityEvent {
  id: string;
  lead_id: string | null;
  event_type: string;
  detail: string;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface CustomProposalItem {
  estimate_id: string;
  token: string;
  created_at: string;
  page_count: number;
  header_variant: string;
  status: string;
  proposal_url: string;
}

export interface ProposalData {
  token: string;
  lead_id: string;
  status: string;
  /** Header brand override: "" = Sterling Fence Staining (+ sides list),
   *  "brick" = Sterling Brick Staining (sides list hidden). */
  header_variant?: string;
  customer_name: string;
  address: string;
  service_type: string;
  tiers: { essential: number; signature: number; legacy: number };
  breakdown: BreakdownItem[];
  pricing_includes: string[];
  has_pdf: boolean;
  page_count: number;
  // Absolute URLs (Supabase Storage CDN) or relative paths starting with
  // "/api/..." that the frontend prepends BASE to. Length matches page_count.
  page_urls?: string[];
  created_at: string;
  correction_pending: boolean;
  correction_requests: CorrectionRequest[];
}

export interface CorrectionRequest {
  id: string;
  estimate_id: string;
  lead_id: string;
  text: string;
  requested_at: string;
  resolved_at: string | null;
  resolved_by: string | null;
  escalated_at: string | null;
  status: "pending" | "resolved";
  contact_name?: string;
  contact_phone?: string;
  address?: string;
}

export interface QuickApproveInfo {
  estimate_id: string;
  contact_name: string;
  address: string;
  location_label: string;
  approval_status: string;
  approval_reason: string;
  tiers: { essential: number; signature: number; legacy: number };
  sqft: number;
  zone: string;
}

// --- API client ---

/** Sequence B on one lead, for the Estimate sent card's switch. */
export interface FollowupsSwitchState {
  on: boolean;
  state: "running" | "starting" | "off" | "finished" | "held" | "none";
  why: string;
  next_due_at: string;
  can_switch: boolean;
}

export interface SpamItem {
  id: string;
  loc: string;
  account: string;
  name: string;
  phone: string;
  why: string;
  said: string;
  found_at?: string;
  sure?: boolean;
  by?: string;
  at?: string;
}

export interface SpamScanState {
  running?: boolean;
  account?: string;
  read?: number;
  found?: number;
  added?: number;
  started?: string;
  finished?: string;
  error?: string;
}

export interface SpamOverview {
  review: SpamItem[];
  deleted: SpamItem[];
  on: boolean;
  scan: SpamScanState;
}

export async function request<T>(path: string, options?: RequestInit): Promise<T> {
  // Training-mode mutation guard — fail fast before hitting the network
  // for customer-contacting endpoints.
  if (isTrainingModeOn()) {
    const blocked = trainingBlocks(path, options?.method || "GET");
    if (blocked) {
      toast.error(`Disabled in training mode — would have sent "${blocked}" to a real customer.`);
      throw new Error(`Blocked in training mode: ${blocked}`);
    }
  }

  const token = getToken();
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (token) headers["Authorization"] = `Bearer ${token}`;
  headers["X-Division"] = getDivision();   // active dashboard division scope
  const res = await fetch(`${BASE}${path}`, {
    headers: { ...headers, ...(options?.headers || {}) },
    ...options,
  });
  if (res.status === 401) {
    clearToken();
    window.location.href = "/login";
    throw new Error("Unauthorized");
  }
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    throw new Error(`${res.status}: ${text}`);
  }
  return res.json();
}

export interface PdfFieldMapPreset {
  id: string;
  name: string;
  field_count: number;
  created_at: string;
  updated_at: string;
}

export interface QuickbooksInvoice {
  id: string;
  qb_invoice_id: string;
  doc_number: string;
  customer_ref_id: string;
  customer_name: string;
  customer_email: string;
  total_amount: number;
  balance: number;
  amount_paid: number;
  status: "paid" | "partial" | "unpaid" | "void";
  /** "sales_receipt" = paid via a payment link, no invoice behind it. */
  txn_type: "invoice" | "sales_receipt" | "payment_link";
  txn_date: string;
  due_date: string;
  lead_id: string | null;
  lead_name?: string;
  assigned_by: string;
  assigned_at: string;
  synced_at: string;
}
export interface QbInvoiceRollup {
  invoiced: number;
  collected: number;
  outstanding: number;
  unassigned: number;
}
/** One month of the year in the Revenue-by-month breakdown. Keyed on the
 * invoice date (txn_date) — quickbooks_invoices carries no paid-at date. */
export interface QbMonthRow {
  month: number;            // 1-12
  label: string;            // "Jan"
  invoiced: number;
  collected: number;
  outstanding: number;
  count: number;
}
export interface QbMonthlyRevenue {
  year: number;
  available_years: number[];
  months: QbMonthRow[];     // always 12, Jan → Dec, zero-filled
  totals: { invoiced: number; collected: number; outstanding: number; count: number };
}
export interface QbInvoiceSyncStatus {
  status: "never_run" | "running" | "completed" | "error";
  synced?: number;
  new?: number;
  auto_linked?: number;
  started_at?: string;
  completed_at?: string | null;
  error?: string | null;
}

// ── Crew App ────────────────────────────────────────────────────────────────
export interface CrewCard {
  job_task_id: string;
  scheduled_job_id: string;
  lead_id: string;
  task_type: "clean" | "stain" | "powerwash";
  emoji: string;
  task_label: string;
  status: "pending" | "in_progress" | "interrupted" | "complete";
  customer_name: string;
  /** So the crew can ring the customer on the way or on site. */
  customer_phone: string;
  address: string;
  maps_url: string;
  package: string;
  stain_color: string;
  sides: string;
  linear_feet: number | null;
  height: string;
  pm_note: string;
  budgeted_hours: number | null;
  is_backup: boolean;
  wrapping_up_at: string | null;
  running: boolean;
}
export interface CrewSegment {
  id: string; employee_id: string; kind: "travel" | "work" | "shop";
  job_task_id: string | null; started_at: string; ended_at: string | null; end_reason: string;
}
export interface CrewToday {
  worker: { id: string; name: string; first_name: string };
  date: string;
  day_started: boolean;
  open_segment: CrewSegment | null;
  primary: CrewCard[];
  backup: CrewCard[];
}
export interface CrewTask {
  id: string; scheduled_job_id: string; lead_id: string; task_type: string;
  budgeted_hours: number | null; status: string; progress_note: string;
  bleach_gallons: number | null; stain_gallons: number | null; stain_color: string;
  wrapping_up_at: string | null; completed_at: string | null; sort_order: number;
}
export interface CrewAssignmentRow {
  id: string; job_task_id: string; employee_id: string; work_date: string;
  sort_order: number; is_backup: boolean;
  task: CrewTask & { emoji: string; task_label: string; customer_name: string; address: string; package: string; job_date: string };
}
/** Project Manager HQ board — jobs with job-level crew + per-task assignments. */
export interface PmBoardAssignment { assignment_id: string; employee_id: string; work_date: string }
export interface PmBoardTask {
  id: string;
  task_type: string;
  task_label: string;
  emoji: string;
  status: string;
  budgeted_hours: number | null;
  assignees: PmBoardAssignment[];   // multiple workers can be on a task
}
export interface PmBoardJob {
  id: string;
  lead_id: string;
  customer_name: string;
  job_date: string;
  arrival_time: string;
  address: string;
  status: string;
  color_choice: string;             // comma-separated for multiple colors
  fence_sides_override: string;     // CSV of sides (PM's override)
  estimate_sides: string[];         // customer's quoted sides (from the estimate)
  additional_sides_text: string;    // "additional info" addendum
  gallons_estimate: number | null;  // stain assigned
  stain_gallons_used: number | null;
  bleach_gallons: number | null;
  color_gallons: Record<string, number>;  // per-color gallons (multi-color jobs)
  assigned_employee_ids: string[];
  tasks: PmBoardTask[];
}
export interface PmService { key: string; label: string; emoji: string }
export interface PmBoard {
  employees: { id: string; name: string }[];
  jobs: PmBoardJob[];
  services: PmService[];            // the service checklist catalog
}

export interface CrewBoard {
  week_start: string;
  days: string[];
  workers: { id: string; name: string; first_name: string; has_token: boolean }[];
  assignments: CrewAssignmentRow[];
  unassigned: CrewAssignmentRow["task"][];
  interrupted: CrewAssignmentRow["task"][];
  needs_tasks: { scheduled_job_id: string; job_date: string; package: string; customer_name: string; address: string }[];
}
export interface CrewStats {
  range: { start: string; end: string };
  by_worker: { employee_id: string; name: string; travel_hours: number; work_hours: number; shop_hours: number; total_hours: number }[];
  by_task: { job_task_id: string; task_label: string; customer_name: string; actual_hours: number; budgeted_hours: number | null; status: string }[];
  materials: { bleach_gallons: number; stain_by_color: { color: string; gallons: number }[] };
}

export const api = {
  // Auth
  login: (username: string, password: string) =>
    request<{ token: string; user: { username: string; name: string; role: string } }>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    }),
  getMe: () => request<{ sub: string; name: string; role: string; employee_id?: string }>("/api/auth/me"),
  /** Re-issue a token with freshly-resolved permissions (so admin changes
   * apply without a manual logout). Called on app startup. */
  refreshSession: () => request<{ token: string; user: { username: string; name: string; role: string; perms: string[] } }>("/api/auth/refresh", { method: "POST" }),

  // Permissions / user management (admin / manage_users)
  getPermissionCatalog: () => request<PermissionCatalog>("/api/admin/permissions/catalog"),
  listUsers: () => request<{ users: AdminUser[] }>("/api/admin/users"),
  createUser: (body: {
    username: string; password: string; display_name?: string;
    role?: string; see_all_jobs?: boolean; permissions?: Record<string, boolean>;
  }) => request<AdminUser>("/api/admin/users", { method: "POST", body: JSON.stringify(body) }),
  updateUser: (id: string, body: {
    display_name?: string; job_title?: string; role?: string; see_all_jobs?: boolean; no_clock_in?: boolean; spanish?: boolean; hourly_rate?: number;
    day_rate?: number; day_hours?: string;
    password?: string; permissions?: Record<string, boolean>;
  }) => request<AdminUser>(`/api/admin/users/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteUser: (id: string) => request<{ status: string }>(`/api/admin/users/${id}`, { method: "DELETE" }),
  /** Kick off transcription for recordings stranded at "pending" — the ones
   * the old ingest bug never sent to Deepgram. Batched on purpose: Deepgram
   * bills per minute, so run a few hundred and check before doing the rest. */
  startTranscribeBacklog: (limit = 200) =>
    request<{ status: string; limit?: number }>(
      `/api/calls/transcribe-backlog?limit=${limit}`, { method: "POST" },
    ),
  transcribeBacklogStatus: () =>
    request<{
      running: boolean; total: number; done: number; transcribed: number;
      failed: number; remaining: number; pending_total: number; error: string | null;
    }>("/api/calls/transcribe-backlog/status"),

  /** Login history, newest first (admin only). */
  loginHistory: (username = "", limit = 200) =>
    request<{ events: LoginEventRow[] }>(
      `/api/admin/login-history?username=${encodeURIComponent(username)}&limit=${limit}`,
    ),
  /** Mint a token to switch into another account (admin only). */
  impersonateUser: (id: string) =>
    request<{ token: string; user: { username: string; name: string; role: string } }>(
      `/api/admin/users/${id}/impersonate`, { method: "POST" },
    ),
  setRoleDefaults: (role: string, permissions: Record<string, boolean>) =>
    request<{ role: string; defaults: Record<string, boolean> }>(`/api/admin/permissions/roles/${role}`, {
      method: "PUT", body: JSON.stringify({ permissions }),
    }),

  // Leads
  getLeads: (params?: Record<string, string>) => {
    const qs = params ? "?" + new URLSearchParams(params).toString() : "";
    return request<Lead[]>(`/api/leads${qs}`);
  },
  getArchivedLeads: (search?: string, pipeline_version?: string) => {
    const params = new URLSearchParams({ status: "archived" });
    if (search) params.set("search", search);
    if (pipeline_version) params.set("pipeline_version", pipeline_version);
    return request<Lead[]>(`/api/leads?${params.toString()}`);
  },
  getLead: (id: string) => request<LeadDetail>(`/api/leads/${id}`),

  // Stripe pay links (backend api/stripe_pay.py). Staff only; the customer
  // pages at /pay and /after use raw fetch so a 401 can't bounce them here.
  listPayLinks: (leadId: string) => request<PayLinksResponse>(`/api/leads/${leadId}/pay-links`),
  createPayLink: (leadId: string, body: { kind: PayLinkKind; amount?: number; description?: string; tier?: string; job_total?: number; items?: InvoiceLine[]; credit?: number; financing?: boolean; ask_review?: boolean; due_date?: string | null }) =>
    request<PayLinkEntry>(`/api/leads/${leadId}/pay-links`, { method: "POST", body: JSON.stringify(body) }),
  voidPayLink: (token: string) => request<PayLinkEntry>(`/api/pay-links/${token}/void`, { method: "POST" }),
  /** Paid by check, cash, Zelle… : books it like a Stripe payment. */
  markPayLinkPaid: (token: string, how: string) =>
    request<PayLinkEntry>(`/api/pay-links/${token}/mark-paid`, { method: "POST", body: JSON.stringify({ how }) }),
  /** Change an unpaid itemized invoice in place; the link stays the same. */
  editInvoice: (token: string, body: { items: InvoiceLine[]; credit?: number; financing: boolean; ask_review: boolean; due_date?: string | null }) =>
    request<PayLinkEntry>(`/api/pay-links/${token}`, { method: "PUT", body: JSON.stringify(body) }),
  setPayLinkReview: (token: string, on: boolean) =>
    request<PayLinkEntry>(`/api/pay-links/${token}/ask-review`, { method: "POST", body: JSON.stringify({ on }) }),
  /** message: the text as edited before sending; leave out for the preset. */
  sendPayLink: (token: string, message?: string) =>
    request<PayLinkEntry>(`/api/pay-links/${token}/send`, { method: "POST", body: JSON.stringify({ message: message ?? null }) }),
  /** The preset text for a link, to edit before sending. other: the version for someone else on the job. */
  /** GHL daily API allowance used today (2026-11-13). Admin. */
  getGhlUsage: () => request<GhlUsage>("/api/ghl/usage"),
  getPayLinkMessage: (token: string, opts: { name?: string; other?: boolean } = {}) =>
    request<{ message: string; link: string; from_reply?: boolean; their_words?: string[] }>(`/api/pay-links/${token}/message?name=${encodeURIComponent(opts.name || "")}&other=${opts.other ? 1 : 0}`),
  /** A friendly reminder for an unpaid bill (2026-10-30): the text to check, then send. */
  getPayReminder: (token: string) =>
    request<{ message: string; link: string; can_remind: boolean; reminder_count: number; reminded_at: string; from_reply?: boolean; their_words?: string[] }>(`/api/pay-links/${token}/reminder`),
  sendPayReminder: (token: string, message?: string) =>
    request<{ ok: boolean; reminder_count: number; reminded_at: string }>(`/api/pay-links/${token}/remind`, { method: "POST", body: JSON.stringify({ message: message ?? null }) }),
  /** Contacts to send a pay link to, by name or phone. */
  payLinkContactSearch: (q: string) => request<PayLinkContact[]>(`/api/pay-links/contact-search?q=${encodeURIComponent(q)}`),
  /** Text the link to someone else on the job (a spouse): a picked contact, or a number (create makes the contact in GHL when nobody has it). */
  sendPayLinkTo: (token: string, body: { contact_id?: string; phone?: string; name?: string; create?: boolean; message?: string }) =>
    request<PayLinkEntry & { sent_to: string }>(`/api/pay-links/${token}/send-to`, { method: "POST", body: JSON.stringify(body) }),
  getStripeSettings: () => request<StripeSettings>(`/api/stripe/settings`),
  /** Ask Stripe about a link's last Checkout session; books it if paid. */
  checkPayLink: (token: string) => request<PayLinkCheck>(`/api/pay-links/${token}/check`, { method: "POST" }),
  /** The webhook destinations, payment methods and last Checkout events Stripe reports. */
  getStripeHealth: () => request<StripeHealth>(`/api/stripe/health`),
  /** Invoice lines starred for reuse, shared by everyone. */
  listSavedLines: () => request<InvoiceLine[]>(`/api/stripe/saved-lines`),
  saveLine: (line: InvoiceLine) => request<InvoiceLine[]>(`/api/stripe/saved-lines`, { method: "POST", body: JSON.stringify(line) }),
  deleteSavedLine: (name: string) => request<InvoiceLine[]>(`/api/stripe/saved-lines?name=${encodeURIComponent(name)}`, { method: "DELETE" }),
  updateStripeSettings: (body: { auto_balance_link: boolean }) =>
    request<StripeSettings>(`/api/stripe/settings`, { method: "PUT", body: JSON.stringify(body) }),
  // The interactive proposal: per-lead switch (admin), the price window, the extension.
  getProposalLive: (leadId: string) => request<ProposalLiveState>(`/api/leads/${leadId}/proposal/live`),
  /** The SF number the next send will most likely get (a preview; taken for real at send). */
  getNextProposalNumber: () => request<{ number: string }>(`/api/proposal-number/next`),
  // One proposal, several options: freeze the estimate + drawing as they are now.
  listProposalOptions: (leadId: string) => request<ProposalOptionsState>(`/api/leads/${leadId}/proposal-options`),
  saveProposalOption: (leadId: string, body: { label: string; note?: string; drawing?: string }) =>
    request<ProposalOptionEntry>(`/api/leads/${leadId}/proposal-options`, { method: "POST", body: JSON.stringify(body) }),
  editProposalOption: (id: string, body: { label: string; note?: string }) =>
    request<ProposalOptionEntry>(`/api/proposal-options/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteProposalOption: (id: string) => request<{ ok: boolean }>(`/api/proposal-options/${id}`, { method: "DELETE" }),
  /** A saved option's frozen drawing as an object URL (needs the auth header). Caller revokes. */
  fetchProposalOptionScopeUrl: async (leadId: string, optionId: string) => {
    const token = getToken();
    const res = await fetch(`${BASE}/api/leads/${leadId}/proposal-options/${optionId}/scope`, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
    if (!res.ok) return null;
    return URL.createObjectURL(await res.blob());
  },
  setProposalInteractive: (leadId: string, on: boolean) =>
    request<ProposalLiveState>(`/api/leads/${leadId}/proposal/interactive`, { method: "POST", body: JSON.stringify({ on }) }),
  extendProposalPrice: (leadId: string, days = 7) =>
    request<ProposalLiveState>(`/api/leads/${leadId}/proposal/extend`, { method: "POST", body: JSON.stringify({ days }) }),
  updateColumn: (id: string, kanban_column: string) =>
    request<Lead>(`/api/leads/${id}/column`, {
      method: "PUT",
      body: JSON.stringify({ kanban_column }),
    }),
  updateStage: (id: string, stage_id: string) =>
    request<Lead & { ghl_sync_status?: "synced" | "deferred_rate_limit" | "failed" | "skipped_no_opportunity" }>(`/api/leads/${id}/stage`, {
      method: "PUT",
      body: JSON.stringify({ stage_id }),
    }),
  exportToV2: (id: string, stage_id?: string) =>
    request<Lead>(`/api/leads/${id}/export-to-v2`, {
      method: "POST",
      body: JSON.stringify({ stage_id: stage_id || null }),
    }),
  bulkExportToV2: (lead_ids: string[], stage_id?: string) =>
    request<{ succeeded: string[]; failed: { lead_id: string; reason: string; name?: string }[]; total: number }>(
      `/api/leads/export-to-v2/bulk`,
      { method: "POST", body: JSON.stringify({ lead_ids, stage_id: stage_id || null }) }
    ),
  updateFormData: (id: string, form_data: Record<string, unknown>, estimate_id?: string) =>
    request<LeadDetail>(`/api/leads/${id}/form-data`, {
      method: "PUT",
      body: JSON.stringify(estimate_id ? { form_data, estimate_id } : { form_data }),
    }),
  /** Owner only: put this customer on (or off) new-customer pricing (+10%)
   * by hand. Re-prices the latest unsent estimate; sent ones stay frozen. */
  setLeadCustomerPricing: (id: string, on: boolean) =>
    request<{ price_uplift_pct: number; changed: boolean; recalculated?: boolean }>(
      `/api/leads/${id}/new-customer-pricing`,
      { method: "PUT", body: JSON.stringify({ on }) },
    ),
  /** Create a new pending Estimate on this lead (multi-estimate flow). Inputs
   * are seeded from the most-recent estimate so the VA tweaks instead of
   * starts blank. */
  createNewEstimate: (leadId: string) =>
    request<EstimateDetail>(`/api/leads/${leadId}/estimates/new`, { method: "POST" }),
  /** email_ok false = the email was saved but can't work (a typo we couldn't fix). */
  updateContact: (id: string, data: Record<string, string>) =>
    request<Lead & { email_ok?: boolean }>(`/api/leads/${id}/contact`, {
      method: "PUT",
      body: JSON.stringify(data),
    }),
  backfillTags: () =>
    request<{ checked: number; archived: number; total_leads: number }>("/api/leads/backfill-tags", { method: "POST" }),
  askForAddress: (id: string) =>
    request<{ status: string; tagged: boolean; tag?: string }>(`/api/leads/${id}/ask-address`, { method: "POST" }),
  newBuild: (id: string) =>
    request<{ status: string; sms_sent: boolean }>(`/api/leads/${id}/new-build`, { method: "POST" }),
  archiveLead: (id: string) =>
    request<Lead>(`/api/leads/${id}/archive`, { method: "POST" }),
  unarchiveLead: (id: string) =>
    request<Lead>(`/api/leads/${id}/unarchive`, { method: "POST" }),
  /** Toggle a lead's top-priority star. Admin-only (server-enforced). */
  setLeadStarred: (id: string, starred: boolean) =>
    request<Lead>(`/api/leads/${id}/starred`, { method: "POST", body: JSON.stringify({ starred }) }),
  /** The "Did they mean ...?" address box: "use" takes Google's address
   *  (lead + GHL contact), "keep" says the one on file is right. */
  addressCheck: (id: string, action: "use" | "keep") =>
    request<Lead>(`/api/leads/${id}/address-check`, { method: "POST", body: JSON.stringify({ action }) }),

  // FenceScope guided video-estimate capture.
  issueVideoLink: (leadId: string) =>
    request<{ token: string; url: string }>(`/api/leads/${leadId}/video-capture/link`, { method: "POST" }),
  sendVideoLink: (leadId: string) =>
    request<{ token: string; url: string; sent: boolean; body: string }>(`/api/leads/${leadId}/video-capture/send`, { method: "POST" }),
  reissueVideoLink: (leadId: string) =>
    request<{ token: string; url: string }>(`/api/leads/${leadId}/video-capture/reissue`, { method: "POST" }),
  getLeadVideoCapture: (leadId: string) =>
    request<{ token: string; url: string; activity: VideoCaptureActivity; submissions: VideoSubmission[] }>(`/api/leads/${leadId}/video-capture`),
  getVideoQueue: () =>
    request<{ submissions: VideoSubmission[] }>(`/api/video-estimate/queue`),
  requestVideoRedo: (submissionId: string, unusable: boolean) =>
    request<{ ok: boolean; status: string; redo_count: number; routed_to_estimator: boolean }>(`/api/video-estimate/${submissionId}/request-redo`, { method: "POST", body: JSON.stringify({ unusable }) }),
  markVideoQuoted: (submissionId: string) =>
    request<{ ok: boolean }>(`/api/video-estimate/${submissionId}/mark-quoted`, { method: "POST" }),
  checkResponse: (id: string) =>
    request<{ new_count: number; messages: { direction: string; body: string }[] }>(
      `/api/leads/${id}/check-response`, { method: "POST" }
    ),
  getMessages: (id: string) => request<MessageEntry[]>(`/api/leads/${id}/messages`),

  // Estimates
  getEstimates: () => request<EstimateDetail[]>("/api/estimates"),
  getSentLog: () => request<SentLogEntry[]>("/api/estimates/sent-log"),
  getPendingAction: (pipelineVersion?: string) => {
    const qs = pipelineVersion ? `?pipeline_version=${pipelineVersion}` : "";
    return request<PendingEstimate[]>(`/api/estimates/pending-action${qs}`);
  },
  approveEstimate: (id: string, opts?: {
    scheduledSendAt?: string; alsoEmail?: boolean; sendSms?: boolean; applyTag?: boolean; followups?: boolean;
    interactive?: boolean; scopeDrawing?: string; unconfirmedSections?: boolean; tenMinutePreset?: boolean;
  }) => {
    const body: Record<string, unknown> = {};
    if (opts?.unconfirmedSections === true) body.unconfirmed_sections = true;
    if (opts?.tenMinutePreset === true) body.ten_minute_preset = true;
    // The numbered scope drawing confirmed for this send (interactive freezes it).
    if (opts?.scopeDrawing) body.scope_drawing = opts.scopeDrawing;
    // The interactive page or the PDF. Left out, the backend carries the
    // lead's last choice forward, else the Settings default.
    if (opts && typeof opts.interactive === "boolean") body.interactive = opts.interactive;
    if (opts?.scheduledSendAt) body.scheduled_send_at = opts.scheduledSendAt;
    if (opts?.alsoEmail) body.also_email = true;
    // Only include send_sms when caller wants to flip it off — backend
    // defaults to true so omitting it preserves the legacy SMS-only behavior.
    if (opts && opts.sendSms === false) body.send_sms = false;
    // Same pattern for apply_tag: only send when caller wants to flip OFF
    // the GHL "estimate sent" tag (which would otherwise trigger P1 / P04
    // automations). Default behavior unchanged.
    if (opts && opts.applyTag === false) body.apply_tag = false;
    // The lead page's Follow-ups On/Off switch (2026-12-10).
    if (opts && typeof opts.followups === "boolean") body.followups = opts.followups;
    return request<EstimateDetail & { proposal_url?: string; sms_sent?: boolean; sms_scheduled?: boolean; scheduled_send_at?: string; opportunity_created?: boolean }>(
      `/api/estimates/${id}/approve`,
      {
        method: "POST",
        body: Object.keys(body).length ? JSON.stringify(body) : undefined,
      }
    );
  },
  saveEstimatePdf: (id: string, fields: Record<string, unknown>[]) =>
    request<EstimateDetail>(`/api/estimates/${id}/save-pdf`, {
      method: "POST",
      body: JSON.stringify({ fields, send: false }),
    }),
  saveAndSendEstimate: (id: string, fields: Record<string, unknown>[], opts?: { alsoEmail?: boolean; sendSms?: boolean }) =>
    request<EstimateDetail & { proposal_url?: string }>(`/api/estimates/${id}/save-pdf`, {
      method: "POST",
      body: JSON.stringify({
        fields,
        send: true,
        send_sms: opts?.sendSms !== false,
        also_email: !!opts?.alsoEmail,
      }),
    }),
  overrideBreakdown: (id: string, items: BreakdownItem[]) =>
    request<EstimateDetail>(`/api/estimates/${id}/breakdown`, {
      method: "PUT",
      body: JSON.stringify({ items }),
    }),
  closeEstimate: (id: string, data: {
    tier: string;
    closed_at: string;
    closed_price?: number;
    actual_sqft?: number;
    upsell_per_sqft?: number;
    discounts?: { amount: number; type: string; reason: string }[];
    upsell_notes?: string;
    close_notes?: string;
  }) =>
    request<EstimateDetail>(`/api/estimates/${id}/close`, {
      method: "POST",
      body: JSON.stringify(data),
    }),
  logPrecall: (id: string, done: boolean, notes?: string) =>
    request<EstimateDetail>(`/api/estimates/${id}/precall`, {
      method: "POST",
      body: JSON.stringify({ done, notes }),
    }),
  reopenEstimate: (id: string) =>
    request<EstimateDetail>(`/api/estimates/${id}/reopen`, { method: "POST" }),
  cancelEstimate: (id: string) =>
    request<EstimateDetail>(`/api/estimates/${id}/cancel`, { method: "POST" }),
  requestReview: (id: string) =>
    request<{ status: string; approval_token: string }>(`/api/estimates/${id}/request-review`, { method: "POST" }),
  getEstimatePdfUrl: (id: string) => `${BASE}/api/estimates/${id}/pdf`,

  // Estimate history (sent estimates only) + freeform local label
  getEstimateHistory: (leadId: string) =>
    request<{ history: EstimateHistoryItem[] }>(`/api/leads/${leadId}/estimate-history`),
  updateEstimateLabel: (id: string, label: string) =>
    request<EstimateDetail>(`/api/estimates/${id}/label`, {
      method: "PUT",
      body: JSON.stringify({ label }),
    }),

  /** Alan's Plaud recordings and nightly briefs (2026-10-31). */
  plaud: () => request<{ address: string; notes: { id: string; title: string; at: string; summary: string; transcript: string }[]; briefs: { day: string; body: string; text: string }[] }>(`/api/plaud`),
  plaudBriefNow: () => request<{ ok: boolean; message: string }>(`/api/plaud/brief`, { method: "POST" }),
  /** The crew line (2026-10-30): text and call the crew on the Twilio number. */
  crewLine: () => request<{ ready: boolean; missing: string[]; number: string; crew: CrewLineRow[] }>(`/api/crew-line`),
  crewThread: (id: string) => request<{ employee: { id: string; name: string; phone: string }; items: CrewLineItem[] }>(`/api/crew-line/${encodeURIComponent(id)}`),
  crewText: (id: string, body: string, media: string[] = []) => request<{ ok: boolean }>(`/api/crew-line/${encodeURIComponent(id)}/text`, { method: "POST", body: JSON.stringify({ body, media }) }),
  /** Photos for the crew line (2026-11-13): shrunk + stored, links come back to send. */
  crewPhotos: async (id: string, files: File[]) => {
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f));
    const token = getToken();
    const res = await fetch(`${BASE}/api/crew-line/${encodeURIComponent(id)}/photo`, {
      method: "POST", body: fd, headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    const d = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error((d as { detail?: string }).detail || "Couldn't add the photo");
    return d as { urls: string[] };
  },
  crewSetPhone: (id: string, phone: string) => request<{ ok: boolean; phone: string }>(`/api/crew-line/${encodeURIComponent(id)}/phone`, { method: "PUT", body: JSON.stringify({ phone }) }),
  crewCall: (id: string) => request<{ ok: boolean; message: string }>(`/api/crew-line/${encodeURIComponent(id)}/call`, { method: "POST" }),
  /** Alan's ideas playbook (2026-10-30). */
  listIdeas: () => request<{ ideas: IdeaRow[]; areas: IdeaPick[]; stages: IdeaPick[]; timeframes: IdeaPick[] }>(`/api/ideas`),
  addIdea: (b: IdeaPatch) => request<IdeaRow>(`/api/ideas`, { method: "POST", body: JSON.stringify(b) }),
  editIdea: (id: string, b: IdeaPatch) => request<IdeaRow>(`/api/ideas/${id}`, { method: "PATCH", body: JSON.stringify(b) }),
  deleteIdea: (id: string) => request<{ ok: boolean }>(`/api/ideas/${id}`, { method: "DELETE" }),
  addIdeaLog: (id: string, body: string) => request<IdeaRow>(`/api/ideas/${id}/log`, { method: "POST", body: JSON.stringify({ body }) }),
  deleteIdeaLog: (id: string, logId: string) => request<{ ok: boolean }>(`/api/ideas/${id}/log/${logId}`, { method: "DELETE" }),
  /** David's rules (2026-11-11): the rulebook the Claude app and the 9 PM check read. Alan only. */
  davidRules: () => request<{ rules: DavidRule[] }>(`/api/david-rules`),
  addDavidRule: (text: string) => request<{ rules: DavidRule[]; added: boolean }>(`/api/david-rules`, { method: "POST", body: JSON.stringify({ text }) }),
  editDavidRule: (n: number, text: string) => request<{ rules: DavidRule[] }>(`/api/david-rules/${n}`, { method: "PUT", body: JSON.stringify({ text }) }),
  deleteDavidRule: (n: number) => request<{ rules: DavidRule[] }>(`/api/david-rules/${n}`, { method: "DELETE" }),
  /** A caller from a screenshot (Alan, 2026-10-29): the AI reads the contact
   *  card / texts; nothing is saved until createManualLead. */
  readCallerScreenshots: async (files: File[]) => {
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f));
    const token = getToken();
    const res = await fetch(`${BASE}/api/leads/from-screenshot/read`, {
      method: "POST", body: fd, headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    const d = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error((d as { detail?: string }).detail || "Couldn't read the screenshot");
    return d as CallerFields & { existing: { lead_id: string; name: string } | null };
  },
  createManualLead: async (b: CallerFields) => {
    const token = getToken();
    const res = await fetch(`${BASE}/api/leads/manual`, {
      method: "POST", body: JSON.stringify(b),
      headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    });
    const d = await res.json().catch(() => ({}));
    if (!res.ok) {
      const det = (d as { detail?: string | { message: string; lead_id: string } }).detail;
      const err = new Error(typeof det === "string" ? det : det?.message || "Couldn't add them") as Error & { leadId?: string };
      if (det && typeof det !== "string") err.leadId = det.lead_id;
      throw err;
    }
    return d as { lead_id: string; ghl_contact_id: string; ghl_ok: boolean };
  },

  // Measurement screenshot (Google Maps) — single image per lead
  uploadMeasurement: async (leadId: string, file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    const token = getToken();
    const res = await fetch(`${BASE}/api/leads/${leadId}/measurement`, {
      method: "POST",
      body: fd,
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) throw new Error((await res.text()) || "Measurement upload failed");
    return res.json() as Promise<{
      measurement_uploaded: boolean;
      /** The upload is also a photo in the lead's list (2026-10-08). */
      measurement_id?: string;
      seq?: number;
      label?: string;
      measurement_filename: string;
      measurement_uploaded_at: string;
      measurement_uploaded_by: string;
    }>;
  },
  deleteMeasurement: (leadId: string) =>
    request<{ status: string }>(`/api/leads/${leadId}/measurement`, { method: "DELETE" }),
  /** The browser Maps key on its own. `getLeadMap` also returns it, but that
   *  endpoint loads every lead and lazily geocodes a batch — too much work
   *  to spend on reading one string per page view. */
  /** Asks Google, per API, what this project is actually allowed to do, and
   *  returns Google's own wording. The capture and the map use different
   *  keys, so "map works but capture refuses" is diagnosable here and
   *  nowhere else. Never returns a key. */
  getMapsKeySelftest: () =>
    request<{
      key_source: "browser_key" | "server_key" | "none";
      has_separate_browser_key: boolean;
      checks: Record<string, { ok: boolean; http?: number; google_status?: string; detail?: string }>;
      note: string;
    }>(`/api/maps-key/selftest`),
  getMapsKey: () =>
    request<{
      maps_api_key: string;
      /** Which key the backend fell back to. "server_key" is the usual
       *  cause of a grey map — that key is server-side only. */
      key_source: "browser_key" | "server_key" | "none";
    }>(`/api/maps-key`),
  /** Capture the embedded satellite view server-side, into both the
   *  measurement slot and the fence-scope source. The browser cannot
   *  screenshot a Google map (cross-origin tiles taint the canvas), so the
   *  backend re-fetches the same centre/zoom from the Static Maps API. */
  captureSatelliteMeasurement: (
    leadId: string,
    body: {
      lat: number; lng: number;
      /** May be fractional — the map has a fine zoom. */
      zoom: number;
      /** Degrees clockwise the view was turned; 0 = north up. */
      rotation?: number;
      /** "520x520" — match the on-screen map so the capture frames the same
       *  ground area the VA just measured. Max 640 per side. */
      size?: string;
      also_scope?: boolean;
      /** "job": the office's final measurement (Company Cam), kept apart. */
      purpose?: "" | "job";
      /** Footage traced in THIS view; the backend sums the views. */
      linear_feet?: number | null;
      /** Re-shoot an existing photo instead of adding one. */
      replace_id?: string | null;
      /** The traced runs, so the saved photo carries the lines. The map's
       *  own polylines are browser overlays and can't be in the image —
       *  Static Maps redraws them server-side at the same centre and zoom. */
      paths?: { color: string; closed: boolean; points: { lat: number; lng: number }[] }[];
      /** The house itself, marked in the saved photo so an aerial of a street
       *  of near-identical roofs can still be matched to a customer. */
      pin?: { lat: number; lng: number } | null;
    },
  ) =>
    request<{
      measurement_uploaded: boolean;
      measurement_id: string;
      seq: number;
      label: string;
      measurement_filename: string;
      measurement_uploaded_at: string;
      measurement_uploaded_by: string;
      scope_source_set: boolean;
      linear_feet: number | null;
      total_linear_feet: number | null;
      /** What Google was asked for. A `zoom` below `requested_zoom` means
       *  the saved image is wider than what was on screen. */
      zoom: number;
      requested_zoom: number;
    }>(`/api/leads/${leadId}/measurement/capture`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  /** Every retained measurement photo, oldest first, without the bytes. */
  listMeasurements: (leadId: string, purpose: "" | "job" = "") =>
    request<{
      measurements: MeasurementPhoto[];
      total_linear_feet: number | null;
    }>(`/api/leads/${leadId}/measurements${purpose ? `?purpose=${purpose}` : ""}`),
  deleteMeasurementPhoto: (leadId: string, measurementId: string) =>
    request<{ deleted: boolean; total_linear_feet: number | null }>(
      `/api/leads/${leadId}/measurements/${measurementId}`,
      { method: "DELETE" },
    ),
  /** One photo's bytes as an object URL. Needs the auth header, so it can't
   *  be an <img src> straight to the endpoint. Caller revokes. */
  fetchMeasurementPhotoUrl: async (leadId: string, measurementId: string) => {
    const token = getToken();
    const res = await fetch(
      `${BASE}/api/leads/${leadId}/measurements/${measurementId}/image`,
      { headers: token ? { Authorization: `Bearer ${token}` } : {} },
    );
    if (!res.ok) return null;
    return URL.createObjectURL(await res.blob());
  },
  /** Upload a pre-made PDF and send it to the customer as a proposal — same
   * /proposal link + viewer + SMS as a generated estimate. */
  sendCustomProposal: async (leadId: string, file: File, brick: boolean = false) => {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("brick", brick ? "true" : "false");
    const token = getToken();
    const res = await fetch(`${BASE}/api/leads/${leadId}/custom-proposal`, {
      method: "POST",
      body: fd,
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) throw new Error((await res.text()) || "Custom proposal send failed");
    return res.json() as Promise<{
      proposal_url: string;
      proposal_token: string;
      estimate_id: string;
      page_count: number;
      sms_sent: boolean;
    }>;
  },
  /** Active custom-PDF proposals already sent for a lead (manage/cancel list). */
  getCustomProposals: (leadId: string) =>
    request<{ proposals: CustomProposalItem[] }>(`/api/leads/${leadId}/custom-proposals`),
  /** Fetch the measurement image with auth and return an object URL the
   * caller is responsible for revoking. Returns null when there's no image
   * (or auth fails). */
  fetchMeasurementBlobUrl: async (leadId: string): Promise<string | null> => {
    const token = getToken();
    const res = await fetch(`${BASE}/api/leads/${leadId}/measurement`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) return null;
    return URL.createObjectURL(await res.blob());
  },

  // Fence Staining Scope tool — VA-traced blue/red markup, no AI geometry.
  getFenceScope: (leadId: string) =>
    request<FenceScopeState>(`/api/leads/${leadId}/fence-scope`),
  saveFenceScopeSegments: (
    leadId: string,
    segments: FenceScopeSegment[],
    rotation = 0,
    mirrored = false,
    enhanced = false,
    useAi = false
  ) =>
    request<{ saved: boolean; segment_count: number; updated_at: string }>(`/api/leads/${leadId}/fence-scope`, {
      method: "PUT",
      body: JSON.stringify({
        segments_json: JSON.stringify(segments),
        rotation, mirrored, enhanced, use_ai: useAi,
      }),
    }),
  uploadFenceScopeSource: async (leadId: string, file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    const token = getToken();
    const res = await fetch(`${BASE}/api/leads/${leadId}/fence-scope/source`, {
      method: "POST", body: fd,
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) throw new Error((await res.text()) || "Upload failed");
    return res.json() as Promise<{ uploaded: boolean; updated_at?: string }>;
  },
  fetchFenceScopeSourceBlobUrl: async (leadId: string): Promise<string | null> => {
    const token = getToken();
    const res = await fetch(`${BASE}/api/leads/${leadId}/fence-scope/source`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) return null;
    return URL.createObjectURL(await res.blob());
  },
  /** `pngBlob` comes from the editor's own Konva Stage.toDataURL() export —
   * this call just persists it, nothing server-side touches the pixels. */
  uploadFenceScopeExport: async (leadId: string, pngBlob: Blob) => {
    const fd = new FormData();
    fd.append("file", pngBlob, "fence-scope.png");
    const token = getToken();
    const res = await fetch(`${BASE}/api/leads/${leadId}/fence-scope/export`, {
      method: "POST", body: fd,
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) throw new Error((await res.text()) || "Export upload failed");
    return res.json() as Promise<{ uploaded: boolean; updated_at?: string }>;
  },
  fetchFenceScopeExportBlobUrl: async (leadId: string): Promise<string | null> => {
    const token = getToken();
    const res = await fetch(`${BASE}/api/leads/${leadId}/fence-scope/export`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) return null;
    return URL.createObjectURL(await res.blob());
  },
  deleteFenceScope: (leadId: string) =>
    request<{ deleted: boolean }>(`/api/leads/${leadId}/fence-scope`, { method: "DELETE" }),

  /** Re-renders the screenshot as a photorealistic aerial via OpenAI. Slow
   * (tens of seconds) and billed per call, so it only ever runs on a click. */
  generateFenceScopeAi: async (leadId: string) => {
    const token = getToken();
    const res = await fetch(`${BASE}/api/leads/${leadId}/fence-scope/ai`, {
      method: "POST",
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) {
      // The backend writes these messages for whoever pressed the button.
      let detail = "";
      try {
        detail = ((await res.json()) as { detail?: string }).detail || "";
      } catch {
        detail = await res.text();
      }
      throw new Error(detail || "Drone view failed");
    }
    return res.json() as Promise<{
      generated: boolean; model: string; quality: string;
      requested_size: string; source_size: string; bytes: number;
      updated_at?: string; usage?: Record<string, unknown>;
    }>;
  },
  fetchFenceScopeAiBlobUrl: async (leadId: string): Promise<string | null> => {
    const token = getToken();
    const res = await fetch(`${BASE}/api/leads/${leadId}/fence-scope/ai`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) return null;
    return URL.createObjectURL(await res.blob());
  },
  getFenceScopeSendPreview: (leadId: string) =>
    request<FenceScopeSendPreview>(`/api/leads/${leadId}/fence-scope/send-preview`),
  /** Texts the exported scope image to the customer as an MMS. */
  sendFenceScope: (
    leadId: string,
    message: string,
    template: ScopeTemplate = "new",
    // Only true when someone has been shown the photo is turned and said they
    // meant it. The server refuses a reoriented scope without it.
    orientationOk = false,
  ) =>
    request<{ sent: boolean; to: string; updated_at: string }>(
      `/api/leads/${leadId}/fence-scope/send`,
      { method: "POST", body: JSON.stringify({ message, template, orientation_ok: orientationOk }) }
    ),
  /** Every scope already sent to this customer, newest first. */
  getFenceScopeVersions: (leadId: string) =>
    request<{ versions: FenceScopeVersion[]; active_version_no: number; active_sent_at: string | null }>(
      `/api/leads/${leadId}/fence-scope/versions`),
  /** Files the current drawing under its number and opens the next: same photo (markings carried) or a new one. */
  newFenceScopeDrawing: (leadId: string, newPhoto: boolean) =>
    request<{ filed_drawing_no: number; editing_drawing_no: number; updated_at: string }>(
      `/api/leads/${leadId}/fence-scope/new-drawing`, { method: "POST", body: JSON.stringify({ new_photo: newPhoto }) }),
  /** Puts a filed photo back in the editor; the open one is filed first. */
  openFenceScopeDrawing: (leadId: string, versionId: string) =>
    request<{ editing_drawing_no: number; updated_at: string }>(
      `/api/leads/${leadId}/fence-scope/open/${versionId}`, { method: "POST" }),
  /** Files the sent scope away and opens a fresh one, reusing the drone render. */
  reviseFenceScope: (leadId: string) =>
    request<{ archived_version_no: number; editing_version_no: number; updated_at: string }>(
      `/api/leads/${leadId}/fence-scope/revise`, { method: "POST" }),
  fenceScopeVersionImageUrl: (leadId: string, versionId: string) =>
    `${BASE}/api/leads/${leadId}/fence-scope/versions/${versionId}/image`,
  /** The sent scope image as an object URL (caller revokes), fetched with
   *  auth so it can sit in an <img> on a staff page. Null when missing. */
  fetchFenceScopeVersionBlobUrl: async (leadId: string, versionId: string): Promise<string | null> => {
    const token = getToken();
    const res = await fetch(`${BASE}/api/leads/${leadId}/fence-scope/versions/${versionId}/image`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) return null;
    return URL.createObjectURL(await res.blob());
  },
  deleteFenceScopeAi: (leadId: string) =>
    request<{ deleted: boolean }>(`/api/leads/${leadId}/fence-scope/ai`, { method: "DELETE" }),

  // Company branding — stored server-side so the logo can be swapped from
  // the dashboard (or a phone) without a code change or a deploy.
  getLogoStatus: () =>
    request<{ has_logo: boolean; filename: string; updated_at: string | null; updated_by: string }>(
      "/api/branding/logo/status"
    ),
  // ── Documents: the business's PDFs (owner-only) ──
  listContent: (params: { status?: string; lead_id?: string; q?: string } = {}) => {
    const qs = new URLSearchParams(Object.entries(params).filter(([, v]) => v) as [string, string][]).toString();
    return request<{ items: ContentItem[]; storage_ready: boolean; can_see_price: boolean }>(`/api/content${qs ? `?${qs}` : ""}`);
  },
  searchContentCustomers: (q: string) =>
    request<{ results: { id: string; name: string; address: string }[] }>(`/api/content/customers?q=${encodeURIComponent(q)}`),
  signContentUpload: (body: { filename: string; mime: string; size: number; kind: string; lead_id?: string; shot_on?: string }) =>
    request<{ id: string; upload_url: string; public_url: string }>(`/api/content/sign`, { method: "POST", body: JSON.stringify(body) }),
  contentUploaded: (id: string, body: { width?: number; height?: number; duration_seconds?: number }) =>
    request<ContentItem>(`/api/content/${id}/uploaded`, { method: "POST", body: JSON.stringify(body) }),
  updateContent: (id: string, patch: ContentPatch) =>
    request<ContentItem>(`/api/content/${id}`, { method: "PATCH", body: JSON.stringify(patch) }),
  removeContent: (id: string) => request<{ ok: boolean }>(`/api/content/${id}`, { method: "DELETE" }),
  moneyAudit: (start: string, end: string) => request<MoneyAudit>(`/api/money/audit?start=${start}&end=${end}`),
  // Money → Overview (2026-10-27): booked, collected and owed from Stripe + QuickBooks.
  moneyOverview: () => request<MoneyOverview>(`/api/money/overview`),
  jobMargins: (since = "", until = "") => request<JobMargins>(`/api/money/job-margins?since=${since}&until=${until}`),
  /** The Dashboard command center (Alan, 2026-11-14). Money people only. */
  commandCenter: (fresh = false) => request<CommandCenterData>(`/api/dashboard/command${fresh ? "?fresh=true" : ""}`),
  /** The three numbers + the money watch, saved every day (Alan, 2026-10-29). */
  getScoreboard: () => request<Scoreboard>(`/api/scoreboard`),
  saveScoreboard: () => request<Scoreboard>(`/api/scoreboard/save`, { method: "POST" }),
  setStainCost: (dollars: number) => request<Scoreboard>(`/api/scoreboard/stain-cost`, { method: "PUT", body: JSON.stringify({ dollars }) }),
  bankStatus: () => request<BankStatus>("/api/bank/status"),
  bankLinkToken: (itemId = "") => request<{ link_token: string }>("/api/bank/link-token", { method: "POST", body: JSON.stringify({ item_id: itemId }) }),
  bankExchange: (publicToken: string, institutionName: string) =>
    request<{ id: string; institution_name: string }>("/api/bank/exchange", { method: "POST", body: JSON.stringify({ public_token: publicToken, institution_name: institutionName }) }),
  bankSync: () => request<{ unsorted?: number; skipped?: string }>("/api/bank/sync", { method: "POST" }),
  bankSummary: (start: string, end: string) => request<BankSummary>(`/api/bank/summary?start=${start}&end=${end}`),
  bankTransactions: (q: { start?: string; end?: string; category?: string; needsReview?: boolean }) =>
    request<BankTx[]>(`/api/bank/transactions?start=${q.start || ""}&end=${q.end || ""}&category=${encodeURIComponent(q.category || "")}&needs_review=${q.needsReview ? "true" : "false"}`),
  bankSetCategory: (id: string, category: string, remember: boolean) =>
    request<{ transaction: BankTx; also_moved: number }>(`/api/bank/transactions/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify({ category, remember }) }),
  bankRemove: (id: string) => request<{ ok: boolean }>(`/api/bank/items/${id}`, { method: "DELETE" }),
  metaStatus: () => request<MetaStatus>(`/api/meta/status`),
  metaInsights: (level: MetaLevel, days: number) =>
    request<MetaInsights>(`/api/meta/insights?level=${level}&days=${days}`),
  metaCac: (days: number) => request<MetaCac>(`/api/meta/cac?days=${days}`),
  listDocuments: () => request<{ documents: DocumentRow[]; categories: DocCategory[] }>(`/api/documents`),
  uploadDocuments: async (files: File[]) => {
    const fd = new FormData();
    for (const f of files) fd.append("files", f);
    const token = getToken();
    const res = await fetch(`${BASE}/api/documents`, {
      method: "POST", body: fd,
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) {
      const j = (await res.json().catch(() => ({}))) as { detail?: string };
      throw new Error(j.detail || "Upload failed");
    }
    return res.json() as Promise<{ documents: DocumentRow[] }>;
  },
  /** The file as a blob: URL, to open in a new tab. */
  documentBlobUrl: async (id: string) => {
    const token = getToken();
    const res = await fetch(`${BASE}/api/documents/${id}/file`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) throw new Error("Couldn't open it");
    return URL.createObjectURL(await res.blob());
  },
  updateDocument: (id: string, patch: { title?: string; category?: string; blurb?: string }) =>
    request<DocumentRow>(`/api/documents/${id}`, { method: "PATCH", body: JSON.stringify(patch) }),
  removeDocument: (id: string) => request<{ ok: boolean }>(`/api/documents/${id}`, { method: "DELETE" }),
  uploadLogo: async (file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    const token = getToken();
    const res = await fetch(`${BASE}/api/branding/logo`, {
      method: "POST", body: fd,
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) throw new Error((await res.text()) || "Logo upload failed");
    return res.json() as Promise<{ uploaded: boolean; filename: string; updated_at: string }>;
  },
  fetchLogoBlobUrl: async (): Promise<string | null> => {
    const token = getToken();
    const res = await fetch(`${BASE}/api/branding/logo`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) return null;
    return URL.createObjectURL(await res.blob());
  },
  deleteLogo: () => request<{ deleted: boolean }>("/api/branding/logo", { method: "DELETE" }),

  previewEstimatePdf: (id: string, fieldOverrides?: Record<string, unknown>, extraFields?: Record<string, unknown>[]) =>
    request<{ pages: { page_num: number; image_data: string }[] }>(`/api/estimates/${id}/preview-pdf`, {
      method: "POST",
      body: JSON.stringify({ field_overrides: fieldOverrides, extra_fields: extraFields }),
    }),
  approveWithOverrides: (
    id: string,
    fieldOverrides?: Record<string, unknown>,
    extraFields?: Record<string, unknown>[],
    opts?: { alsoEmail?: boolean; sendSms?: boolean },
  ) =>
    request<EstimateDetail & { proposal_url?: string }>(`/api/estimates/${id}/approve`, {
      method: "POST",
      body: JSON.stringify({
        field_overrides: fieldOverrides,
        extra_fields: extraFields,
        send_sms: opts?.sendSms !== false,
        also_email: !!opts?.alsoEmail,
      }),
    }),

  // Quick approve (public)
  getQuickApproveInfo: (token: string) => request<QuickApproveInfo>(`/api/estimates/quick-approve/${token}/info`),
  quickApprove: (token: string) =>
    request<EstimateDetail>(`/api/estimates/quick-approve/${token}`, { method: "POST" }),

  // Proposals (public)
  getProposal: (token: string) => request<ProposalData>(`/api/proposal/${token}`),
  getProposalPdfUrl: (token: string) => `${BASE}/api/proposal/${token}/pdf`,
  getProposalPageUrl: (token: string, page: number) => `${BASE}/api/proposal/${token}/page/${page}`,
  requestProposalCorrection: (token: string, text: string) =>
    request<{ status: string; request_id: string; requested_at: string }>(
      `/api/proposal/${token}/request-correction`,
      { method: "POST", body: JSON.stringify({ text }) }
    ),

  // Correction requests (internal dashboard)
  listCorrectionRequests: (status: "pending" | "resolved" | "all" = "pending") =>
    request<CorrectionRequest[]>(`/api/correction-requests?status=${status}`),
  resolveCorrectionRequest: (id: string) =>
    request<CorrectionRequest>(`/api/correction-requests/${id}/resolve`, { method: "POST" }),

  // Analytics
  // Booked this month (Alan, 2026-10-22): jobs whose customer first paid this month, at full value.
  getBooked: () => request<BookedMonth>(`/api/analytics/booked`),
  setBookedGoal: (goal: number) => request<BookedMonth>(`/api/analytics/booked-goal`, { method: "PUT", body: JSON.stringify({ goal }) }),
  getKPIs: (pipelineVersion?: string) => {
    const qs = pipelineVersion ? `?pipeline_version=${pipelineVersion}` : "";
    return request<KPIs>(`/api/analytics/kpis${qs}`);
  },
  getFunnel: (pv?: string) => request<FunnelData>(`/api/analytics/funnel${pv ? `?pipeline_version=${pv}` : ""}`),
  getWeeklyCloseRate: (pv?: string) => request<WeeklyCloseRate[]>(`/api/analytics/weekly-close-rate${pv ? `?pipeline_version=${pv}` : ""}`),
  getByLocation: (pv?: string) => request<LocationStats>(`/api/analytics/by-location${pv ? `?pipeline_version=${pv}` : ""}`),
  getSpeedMetrics: (pv?: string) => request<Record<string, unknown>>(`/api/analytics/speed${pv ? `?pipeline_version=${pv}` : ""}`),
  getClosePatterns: (pv?: string) => request<Record<string, unknown>>(`/api/analytics/close-patterns${pv ? `?pipeline_version=${pv}` : ""}`),
  getCohorts: (pv?: string) => request<Record<string, unknown>[]>(`/api/analytics/cohorts${pv ? `?pipeline_version=${pv}` : ""}`),
  getRevenueInsights: (pv?: string) => request<Record<string, unknown>>(`/api/analytics/revenue-insights${pv ? `?pipeline_version=${pv}` : ""}`),
  getDealStats: (pv?: string) => request<Record<string, unknown>>(`/api/analytics/deal-stats${pv ? `?pipeline_version=${pv}` : ""}`),
  getTimingAnalytics: (pv?: string, opts?: { start_date?: string; end_date?: string }) => {
    const params = new URLSearchParams();
    if (pv) params.set("pipeline_version", pv);
    if (opts?.start_date) params.set("start_date", opts.start_date);
    if (opts?.end_date) params.set("end_date", opts.end_date);
    const qs = params.toString();
    return request<Record<string, unknown>>(`/api/analytics/timing${qs ? `?${qs}` : ""}`);
  },

  // AI Fence Estimation
  analyzeFence: (address: string, force?: boolean) =>
    request<{
      id: string;
      address: string;
      lat: number;
      lng: number;
      zip_code: string;
      images?: { zoom: number; label: string; base64: string }[];
      analysis: {
        property_description?: string;
        fence_detected?: boolean;
        fence_material?: string;
        fence_color?: string;
        segments: { label: string; side: string; length_ft: number; confidence: string; notes: string }[];
        total_linear_feet: number;
        overall_confidence: string;
        obstructions?: string;
        measurement_notes?: string;
        sanity_warning?: string;
        input_tokens?: number;
        output_tokens?: number;
      };
      total_linear_feet: number;
      overall_confidence: string;
      cached: boolean;
      created_at: string;
    }>("/api/fence-ai/analyze", {
      method: "POST",
      body: JSON.stringify({ address, force: force || false }),
    }),
  applyFenceMeasurement: (leadId: string, linearFeet: number) =>
    request<{ status: string; tiers: Record<string, number>; approval_status: string }>(
      `/api/fence-ai/apply/${leadId}`,
      { method: "POST", body: JSON.stringify({ linear_feet: linearFeet }) }
    ),
  getFenceAiHistory: () =>
    request<{ id: string; address: string; total_linear_feet: number; overall_confidence: string; created_at: string }[]>(
      "/api/fence-ai/history"
    ),

  // Notifications
  getRecentActivity: (limit?: number, pipelineVersion?: string) => {
    const params = new URLSearchParams();
    if (limit) params.set("limit", String(limit));
    if (pipelineVersion) params.set("pipeline_version", pipelineVersion);
    const qs = params.toString();
    return request<ActivityEvent[]>(`/api/notifications/recent${qs ? `?${qs}` : ""}`);
  },
  getNotificationCount: () => request<{ count: number }>("/api/notifications/count"),

  // Settings
  getGhlPipelines: () => request<Record<string, unknown[]>>("/api/settings/ghl-pipelines"),
  getGhlStageDiff: () => request<GhlStageDiff>("/api/settings/ghl-stage-diff"),
  getCallList: (nearZip?: string) => {
    const qs = nearZip && nearZip.trim() ? `?near_zip=${encodeURIComponent(nearZip.trim())}` : "";
    return request<CallListResponse>(`/api/call-list${qs}`);
  },
  // 2026-06-08 — one-shot Sterling backfill the owner asked for. Kicks
  // off a BackgroundTask; UI polls /status until running flips to false.
  startSterlingBackfill: (lookbackDays: number = 90) =>
    request<{ status: string; lookback_days?: number; sleep_between_leads?: number; message: string }>(
      `/api/calls/backfill-sterling?lookback_days=${lookbackDays}`,
      { method: "POST" },
    ),
  getSterlingBackfillStatus: () =>
    request<SterlingBackfillStatus>("/api/calls/backfill-sterling/status"),
  markCalled: (leadId: string) =>
    request<CallTouchResult>(`/api/call-list/${leadId}/touch`, { method: "POST" }),
  startOppValueBackfill: () =>
    request<OppValueBackfillStartResult>("/api/settings/backfill-opportunity-values", { method: "POST" }),
  getOppValueBackfillStatus: () =>
    request<OppValueBackfillStatus>("/api/settings/backfill-opportunity-values/status"),
  getGhlFields: () => request<Record<string, unknown[]>>("/api/settings/ghl-fields"),
  syncGhlFields: () => request<{ synced: number; fields: { ghl_field_id: string; ghl_field_name: string; ghl_field_key: string; field_type: string; options: string[]; location: string }[] }>("/api/settings/ghl-fields/sync", { method: "POST" }),
  getFieldMappings: () => request<{ mappings: { ghl_field_id: string; ghl_field_key: string; ghl_field_name: string; our_field_name: string }[]; our_field_options: { value: string; label: string }[] }>("/api/settings/ghl-fields/mappings"),
  updateFieldMapping: (ghlFieldId: string, ourFieldName: string) => request("/api/settings/ghl-fields/mapping", { method: "PUT", body: JSON.stringify({ ghl_field_id: ghlFieldId, our_field_name: ourFieldName }) }),
  getPricing: () => request<Record<string, unknown>>("/api/settings/pricing"),
  updatePricing: (service_type: string, config: Record<string, unknown>) =>
    request("/api/settings/pricing", {
      method: "PUT",
      body: JSON.stringify({ service_type, config }),
    }),
  // Promotion / slashed-price control. Markup % applied on top of the
  // actual tier price to render the strikethrough "original" on proposals.
  /** Settings: do new Sterling proposals go out as the interactive page? */
  /** Google reviews on the proposal (backend api/reviews.py). */
  listReviews: () => request<ReviewsAdmin>(`/api/reviews`),
  refreshReviews: () => request<ReviewsSummary>(`/api/reviews/refresh`, { method: "POST" }),
  hideReview: (id: string, hidden: boolean) =>
    request<GoogleReviewRow>(`/api/reviews/${id}/hide`, { method: "POST", body: JSON.stringify({ hidden }) }),
  /** Reviews typed in from the listing: one block each, "name | stars | when" then the words. */
  addManualReviews: (text: string) =>
    request<{ added: number; parsed: number; summary: ReviewsSummary }>(`/api/reviews/manual`, { method: "POST", body: JSON.stringify({ text }) }),
  /** The reviews pulled off the listing with a browser on 2026-10-12, loaded again. */
  importReviewSeed: () => request<ReviewsSummary>(`/api/reviews/import-seed`, { method: "POST" }),
  setReviewsSummary: (body: { rating?: number | null; total?: number | null; five_star?: number | null }) =>
    request<ReviewsSummary>(`/api/reviews/summary`, { method: "POST", body: JSON.stringify(body) }),
  getProposalInteractiveDefault: () => request<{ on: boolean }>(`/api/settings/proposal-interactive`),
  setProposalInteractiveDefault: (on: boolean) =>
    request<{ on: boolean }>(`/api/settings/proposal-interactive`, { method: "PUT", body: JSON.stringify({ on }) }),
  getPromotionMarkup: () =>
    request<{ markup_percent: number }>("/api/settings/promotion"),
  setPromotionMarkup: (markup_percent: number) =>
    request<{ markup_percent: number }>("/api/settings/promotion", {
      method: "PUT",
      body: JSON.stringify({ markup_percent }),
    }),
  getNewCustomerPricing: () =>
    request<{ percent: number; leads_on_new_pricing: number }>("/api/settings/new-customer-pricing"),
  setNewCustomerPricing: (percent: number) =>
    request<{ percent: number }>("/api/settings/new-customer-pricing", {
      method: "PUT",
      body: JSON.stringify({ percent }),
    }),
  /** The repair price list in cents (public: it's on every proposal). */
  getRepairPrices: () =>
    request<{ prices: Record<string, number>; defaults: Record<string, number>; updated_at: string }>("/api/public/repair-prices"),
  /** Admin only. Every price in cents. */
  setRepairPrices: (prices: Record<string, number>) =>
    request<{ prices: Record<string, number>; defaults: Record<string, number>; updated_at: string; changed: Record<string, { old: number; new: number }> }>("/api/settings/repair-prices", {
      method: "PUT",
      body: JSON.stringify({ prices }),
    }),
  getStats: () => request<{ total_leads: number; total_estimates: number; sent_estimates: number }>("/api/settings/stats"),

  // PDF Templates
  uploadPdfTemplate: async (file: File) => {
    const formData = new FormData();
    formData.append("file", file);
    const token = getToken();
    const headers: Record<string, string> = {};
    if (token) headers["Authorization"] = `Bearer ${token}`;
    const res = await fetch(`${BASE}/api/pdf-templates/upload`, { method: "POST", body: formData, headers });
    if (!res.ok) throw new Error("Upload failed");
    return res.json();
  },
  getPdfTemplate: () => request<{ id: string; filename: string; page_count: number; field_map: Record<string, unknown> }>("/api/pdf-templates/current"),
  getTemplatePageUrl: (pageNum: number, bust?: string) => `${BASE}/api/pdf-templates/page/${pageNum}${bust ? `?v=${bust}` : ""}`,
  updateFieldMap: (field_map: Record<string, unknown>) =>
    request("/api/pdf-templates/field-map", {
      method: "PUT",
      body: JSON.stringify({ field_map }),
    }),
  // Saved mapping "versions" — snapshot a field mapping and re-apply it to any
  // background PDF so swapping artwork never means re-mapping.
  listFieldMapPresets: () =>
    request<{ presets: PdfFieldMapPreset[] }>("/api/pdf-templates/presets"),
  saveFieldMapPreset: (name: string, field_map: Record<string, unknown>) =>
    request<{ status: string; id: string; name: string; field_count: number }>("/api/pdf-templates/presets", {
      method: "POST",
      body: JSON.stringify({ name, field_map }),
    }),
  applyFieldMapPreset: (presetId: string) =>
    request<{ status: string; field_map: Record<string, unknown> }>(`/api/pdf-templates/presets/${presetId}/apply`, {
      method: "POST",
    }),
  deleteFieldMapPreset: (presetId: string) =>
    request<{ status: string }>(`/api/pdf-templates/presets/${presetId}`, { method: "DELETE" }),

  // --- Chatbot ---
  getChatbotConfigPublic: () => request<ChatbotPublicConfig>("/api/chatbot/config/public"),
  getChatbotConfig: () => request<ChatbotConfig>("/api/chatbot/config"),
  updateChatbotConfig: (config: Partial<ChatbotConfig>) =>
    request("/api/chatbot/config", { method: "PUT", body: JSON.stringify(config) }),
  getChatbotProfilePictureUrl: () => `${BASE}/api/chatbot/profile-picture`,
  uploadChatbotProfilePicture: async (file: File) => {
    const formData = new FormData();
    formData.append("file", file);
    const token = localStorage.getItem("at_token");
    const res = await fetch(`${BASE}/api/chatbot/profile-picture`, {
      method: "POST",
      body: formData,
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) throw new Error("Upload failed");
    return res.json();
  },
  sendChatbotMessage: (token: string, message: string) =>
    request<{ response: string; message_id: string; escalated: boolean }>("/api/chatbot/message", {
      method: "POST",
      body: JSON.stringify({ token, message }),
    }),
  getChatbotMessages: (token: string) => request<ChatbotMessage[]>(`/api/chatbot/messages/${token}`),
  getChatbotLeadMessages: (leadId: string) => request<ChatbotMessage[]>(`/api/chatbot/lead-messages/${leadId}`),
  chatbotReply: (leadId: string, message: string) =>
    request<{ id: string; status: string; nudge_scheduled: boolean }>("/api/chatbot/reply", {
      method: "POST", body: JSON.stringify({ lead_id: leadId, message }),
    }),
  getChatbotSummary: (leadId: string) =>
    request<{ summary: string }>(`/api/chatbot/summary/${leadId}`),
  chatbotHeartbeat: (token: string) =>
    request<{ status: string }>(`/api/chatbot/heartbeat/${token}`, { method: "POST" }),

  clearLeadBadge: (leadId: string, badge: "asked_for_address" | "new_build" | "not_confident") =>
    request<{ status: string }>(`/api/leads/${leadId}/clear-badge`, {
      method: "POST",
      body: JSON.stringify({ badge }),
    }),

  getDeclineReasonPresets: () =>
    request<{ key: string; label: string }[]>("/api/lead-decline-reason-presets"),
  backfillDashboardLinkNotes: (pipelineVersion = "v2") =>
    request<{ total: number; succeeded: number; failed: number; skipped: number }>(
      `/api/leads/backfill-dashboard-link-notes?pipeline_version=${pipelineVersion}`,
      { method: "POST" },
    ),
  resyncStageFromGHL: (leadId: string) =>
    request<{ status: string; changed: boolean; stage_id: string; previous_stage_id?: string }>(
      `/api/leads/${leadId}/resync-stage`,
      { method: "POST" },
    ),
  listObjections: (leadId: string) =>
    request<{ objections: LeadObjectionEntry[]; categories: Record<string, { label: string; winnable: boolean }> }>(
      `/api/leads/${leadId}/objections`),
  scanObjections: (leadId: string) =>
    request<{ ok: boolean; scanned: number; found: number }>(`/api/leads/${leadId}/objections/scan`, { method: "POST" }),
  removeObjection: (leadId: string, objectionId: string) =>
    request<{ ok: boolean }>(`/api/leads/${leadId}/objections/${objectionId}`, { method: "DELETE" }),
  /** The booking invite drafted on the lead (date, package, colour, notes). */
  getBookingDraft: (leadId: string) => request<BookingDraft>(`/api/leads/${leadId}/booking-draft`),
  saveBookingDraft: (leadId: string, d: Pick<BookingDraft, "date" | "tier" | "tier_or" | "color" | "notes" | "klarna" | "discount_type" | "discount_value" | "discount_label" | "repairs" | "repair_counts" | "picket_type" | "post_type" | "repairs_discount_type" | "repairs_discount_value" | "repairs_discount_label" | "services" | "estimate_id" | "price">) =>
    request<BookingDraft>(`/api/leads/${leadId}/booking-draft`, { method: "PUT", body: JSON.stringify(d) }),
  clearBookingDraft: (leadId: string) => request<Record<string, never>>(`/api/leads/${leadId}/booking-draft`, { method: "DELETE" }),
  getBooking: (leadId: string) => request<BookingState>(`/api/leads/${leadId}/booking`),
  sendBooking: (leadId: string, message: string, email: boolean, noDate = false) =>
    request<BookingState & { emailed: boolean; calendar: boolean }>(`/api/leads/${leadId}/booking/send`, { method: "POST", body: JSON.stringify({ message, email, no_date: noDate }) }),
  /** After the call: when we call them back about their other quotes. "" clears it. */
  bookCallback: (leadId: string, at: string) =>
    request<BookingState>(`/api/leads/${leadId}/booking/callback`, { method: "POST", body: JSON.stringify({ at }) }),
  /** Change a sent booking (the date, a price) without texting or emailing them. */
  updateBooking: (leadId: string, noDate = false) =>
    request<BookingState & { calendar: boolean }>(`/api/leads/${leadId}/booking/send`, { method: "POST", body: JSON.stringify({ notify: false, no_date: noDate }) }),
  /** The invite as the calls and texts say (2026-10-30); send=true also updates the calendar. */
  inviteFromCall: (leadId: string, send = false) =>
    request<{ summary: string; text: string; sent: boolean; to_customer: boolean }>(`/api/leads/${leadId}/booking/from-call?send=${send ? 1 : 0}`, { method: "POST" }),
  cancelBooking: (leadId: string) => request<BookingState>(`/api/leads/${leadId}/booking/cancel`, { method: "POST" }),
  /** One tap (Alan and Olga, 2026-10-27): text the $250 link that opens straight
   *  into Stripe, no package needed, and hold the day the call settled on. */
  quickDeposit: (leadId: string) =>
    request<{ link: PayLinkEntry; held: { date: string; day: string; tier: string; color: string; source: string; already: boolean } | null; message: string; note: string }>(
      `/api/leads/${leadId}/deposit/quick`, { method: "POST" }),
  /** Every referred friend, newest first, with who sent them. */
  // The quick $250s, for a look-over (Alan, 2026-10-27): every one, paid or not.
  getBookingReviewQueue: () => request<{ rows: BookingReviewRow[] }>(`/api/bookings/review`),
  markBookingReviewed: (leadId: string, reviewed = true) =>
    request<{ ok: boolean }>(`/api/bookings/review/${encodeURIComponent(leadId)}`, { method: "POST", body: JSON.stringify({ reviewed }) }),
  listReferrals: () =>
    request<{ referrals: { name: string; phone: string; address: string; created_at: string; lead_id: string | null; referrer_name: string; referrer_lead_id: string; texted: boolean; stage: string; paid: boolean }[] }>(`/api/referrals`),
  /** Who this customer has referred, and their own referral link. */
  getReferrals: (leadId: string) =>
    request<{ url: string; claims: { name: string; phone: string; address: string; lead_id: string | null; created_at: string }[] }>(`/api/leads/${leadId}/referrals`),
  /** Mark whether the customer left a Google review. Its own endpoint, so it
   *  never re-prices the estimate the way the form-data save does. */
  setGoogleReview: (leadId: string, left: boolean) =>
    request<{ google_review_left_at: string | null }>(`/api/leads/${leadId}/google-review`, {
      method: "PUT",
      body: JSON.stringify({ left }),
    }),
  setDeclineReasons: (leadId: string, reasons: string[], otherText: string) =>
    request<{ status: string; reasons: string[] }>(`/api/leads/${leadId}/decline-reasons`, {
      method: "POST",
      body: JSON.stringify({ reasons, other_text: otherText }),
    }),
  skipDeclineReasons: (leadId: string) =>
    request<{ status: string }>(`/api/leads/${leadId}/decline-skipped`, { method: "POST" }),
  getDeclineReasonsAnalytics: (days = 90, pipelineVersion?: string) => {
    const params = new URLSearchParams({ days: String(days) });
    if (pipelineVersion) params.set("pipeline_version", pipelineVersion);
    return request<{
      total_declined: number;
      days: number;
      breakdown: { key: string; label: string; count: number; leads: { lead_id: string; contact_name: string; address: string; declined_at: string; rank: number | null; other_text: string }[] }[];
    }>(`/api/analytics/decline-reasons?${params}`);
  },

  // --- Call Recordings ---
  getLeadCalls: (leadId: string, includeArchived = false) =>
    request<CallRecordingEntry[]>(`/api/calls/lead/${leadId}?include_archived=${includeArchived}`),
  // How a call sounded (Alan, 2026-10-25): talk numbers + Gemini's listen.
  getCallTone: (recordingId: string) => request<CallTone>(`/api/call-tone/${recordingId}`),
  callOpeners: (days = 30) => request<{ days: number; people: OpenerPerson[] }>(`/api/call-tone-openers?days=${days}`),
  listenToCall: (recordingId: string) => request<CallTone>(`/api/call-tone/${recordingId}`, { method: "POST" }),
  getCall: (recordingId: string) => request<CallRecordingEntry>(`/api/calls/${recordingId}`),
  getAllCalls: (opts: { limit?: number; offset?: number; archived?: boolean; favoritesOnly?: boolean } = {}) => {
    const { limit = 50, offset = 0, archived = false, favoritesOnly = false } = opts;
    const params = new URLSearchParams({
      limit: String(limit),
      offset: String(offset),
      archived: String(archived),
      favorites_only: String(favoritesOnly),
    });
    return request<{ calls: CallRecordingEntry[]; total: number }>(`/api/calls/all?${params}`);
  },
  getCallStorage: () => request<{ total_bytes: number; active_count: number; archived_count: number }>("/api/calls/storage"),
  getCallAudioUrl: (recordingId: string) => `${BASE}/api/calls/${recordingId}/audio`,
  getCallPatterns: () => request<CallPatterns>("/api/calls/patterns"),
  reanalyzeCall: (recordingId: string) =>
    request<{ status: string }>(`/api/calls/${recordingId}/analyze`, { method: "POST" }),
  archiveCall: (recordingId: string) =>
    request<{ status: string }>(`/api/calls/${recordingId}/archive`, { method: "POST" }),
  unarchiveCall: (recordingId: string) =>
    request<{ status: string }>(`/api/calls/${recordingId}/unarchive`, { method: "POST" }),
  setCallFavorite: (recordingId: string, favorite: boolean) =>
    request<{ is_favorite: boolean }>(`/api/calls/${recordingId}/favorite`, {
      method: "POST",
      body: JSON.stringify({ favorite }),
    }),
  setCallNotes: (recordingId: string, notes: string) =>
    request<{ notes: string }>(`/api/calls/${recordingId}/notes`, {
      method: "PUT",
      body: JSON.stringify({ notes }),
    }),
  hardDeleteCall: (recordingId: string) =>
    request<{ status: string }>(`/api/calls/${recordingId}`, { method: "DELETE" }),
  retryCallTranscription: (recordingId: string) =>
    request<{ status: string }>(`/api/calls/${recordingId}/retry`, { method: "POST" }),
  getCallReviews: (recordingId: string) =>
    request<CallReview[]>(`/api/calls/${recordingId}/reviews`),
  createCallReview: async (recordingId: string, text: string, audio?: Blob, audioFilename = "review.webm") => {
    const formData = new FormData();
    formData.append("text", text);
    if (audio) formData.append("audio", audio, audioFilename);
    const token = getToken();
    const res = await fetch(`${BASE}/api/calls/${recordingId}/reviews`, {
      method: "POST",
      body: formData,
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) throw new Error((await res.text()) || "Review failed");
    return res.json() as Promise<CallReview>;
  },
  getReviewAudioUrl: (reviewId: string) => `${BASE}/api/calls/reviews/${reviewId}/audio`,
  getCoachingProfile: () =>
    request<{ id: string; profile_text: string; reviews_count_at_gen: number; generated_by: string; created_at: string } | null>(
      "/api/calls/coaching-profile",
    ),
  regenerateCoachingProfile: () =>
    request<{ id: string; profile_text: string; reviews_count_at_gen: number; generated_by: string; created_at: string }>(
      "/api/calls/coaching-profile/regenerate",
      { method: "POST" },
    ),
  uploadCallRecording: async (file: File, leadId: string, direction = "outbound", recordedBy?: string) => {
    const formData = new FormData();
    formData.append("file", file);
    formData.append("lead_id", leadId);
    formData.append("call_direction", direction);
    const name = recordedBy ?? getCurrentUser()?.name ?? "";
    if (name) formData.append("recorded_by", name);
    const token = getToken();
    const res = await fetch(`${BASE}/api/calls/upload`, {
      method: "POST",
      body: formData,
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) throw new Error("Upload failed");
    return res.json() as Promise<{ id: string; status: string }>;
  },

  // --- Crew (admin-only) ---
  listCrew: (rangeKey: "this_week" | "last_week" | "month" | "ytd" = "this_week", includeInactive = false) => {
    const params = new URLSearchParams({ range: rangeKey, include_inactive: String(includeInactive) });
    return request<{
      range: string; start: string; end: string;
      employees: (Employee & { range_totals: RangeTotals; lifetime: LifetimeTotals })[];
    }>(`/api/crew/employees?${params}`);
  },
  getEmployee: (id: string) =>
    request<Employee & { this_week: RangeTotals; last_week: RangeTotals; month: RangeTotals; ytd: RangeTotals; lifetime: LifetimeTotals }>(
      `/api/crew/employees/${id}`,
    ),
  createEmployee: (body: EmployeeBody) =>
    request<Employee>("/api/crew/employees", { method: "POST", body: JSON.stringify(body) }),
  updateEmployee: (id: string, body: EmployeeBody) =>
    request<Employee>(`/api/crew/employees/${id}`, { method: "PUT", body: JSON.stringify(body) }),
  setEmployeeStatus: (id: string, status: "active" | "inactive") =>
    request<Employee>(`/api/crew/employees/${id}/status`, { method: "POST", body: JSON.stringify({ status }) }),
  uploadW9: async (id: string, file: File) => {
    const formData = new FormData();
    formData.append("file", file);
    const token = getToken();
    const res = await fetch(`${BASE}/api/crew/employees/${id}/w9`, {
      method: "POST",
      body: formData,
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) throw new Error((await res.text()) || "W9 upload failed");
    return res.json() as Promise<Employee>;
  },
  getW9Url: (id: string) => `${BASE}/api/crew/employees/${id}/w9`,
  listTimeEntries: (employeeId: string, year?: number) => {
    const qs = year ? `?year=${year}` : "";
    return request<TimeEntry[]>(`/api/crew/employees/${employeeId}/time-entries${qs}`);
  },
  createTimeEntry: (body: TimeEntryBody) =>
    request<TimeEntry>("/api/crew/time-entries", { method: "POST", body: JSON.stringify(body) }),
  updateTimeEntry: (id: string, body: Partial<TimeEntryBody>) =>
    request<TimeEntry>(`/api/crew/time-entries/${id}`, { method: "PUT", body: JSON.stringify(body) }),
  deleteTimeEntry: (id: string) =>
    request<{ status: string }>(`/api/crew/time-entries/${id}`, { method: "DELETE" }),
  listPayments: (employeeId: string, year?: number) => {
    const qs = year ? `?year=${year}` : "";
    return request<Payment[]>(`/api/crew/employees/${employeeId}/payments${qs}`);
  },
  createPayment: (body: PaymentBody) =>
    request<Payment>("/api/crew/payments", { method: "POST", body: JSON.stringify(body) }),
  updatePayment: (id: string, body: PaymentBody) =>
    request<Payment>(`/api/crew/payments/${id}`, { method: "PUT", body: JSON.stringify(body) }),
  deletePayment: (id: string) =>
    request<{ status: string }>(`/api/crew/payments/${id}`, { method: "DELETE" }),
  getCrewSummary: () =>
    request<{ active_count: number; total_unpaid_balance: number; w9_missing_count: number; w9_missing_30d_count: number }>("/api/crew/summary"),
  getEmployeeYtdExportUrl: (id: string, year?: number) =>
    `${BASE}/api/crew/employees/${id}/export${year ? `?year=${year}` : ""}`,
  getRosterExportUrl: () => `${BASE}/api/crew/export-roster`,

  // Worker login provisioning
  getWorkerLogin: (employeeId: string) =>
    request<{ has_login: boolean; username?: string; created_at?: string }>(`/api/crew/employees/${employeeId}/login`),
  upsertWorkerLogin: (employeeId: string, body: { username: string; password?: string }) =>
    request<{ status: string; username: string }>(
      `/api/crew/employees/${employeeId}/login`,
      { method: "POST", body: JSON.stringify(body) },
    ),
  revokeWorkerLogin: (employeeId: string) =>
    request<{ status: string }>(`/api/crew/employees/${employeeId}/login`, { method: "DELETE" }),

  // Scheduling
  createScheduledJob: (body: ScheduleJobBody) =>
    request<ScheduledJob>("/api/schedule/jobs", { method: "POST", body: JSON.stringify(body) }),
  // Service catalog for the schedule modal's line-item picker + the Service
  // Descriptions editor. GET returns current (possibly admin-edited) copy.
  getServiceCatalog: () =>
    request<{ services: ServiceCatalogItem[] }>("/api/settings/service-catalog"),
  // Every proposal link generated for a lead — for the schedule modal's
  // on-the-fly proposal-link picker.
  getProposalLinks: (leadId: string) =>
    request<{ links: ProposalLink[] }>(`/api/schedule/leads/${leadId}/proposal-links`),
  updateServiceCatalog: (descriptions: Record<string, string>) =>
    request<{ status: string; services: ServiceCatalogItem[] }>("/api/settings/service-catalog", {
      method: "PUT",
      body: JSON.stringify({ descriptions }),
    }),
  listScheduledJobs: (params: { start?: string; end?: string; employee_id?: string } = {}) => {
    const qs = new URLSearchParams();
    if (params.start) qs.set("start", params.start);
    if (params.end) qs.set("end", params.end);
    if (params.employee_id) qs.set("employee_id", params.employee_id);
    return request<{ jobs: ScheduledJob[] }>(`/api/schedule/jobs${qs.toString() ? "?" + qs : ""}`);
  },
  getScheduledJob: (id: string) =>
    request<ScheduledJob>(`/api/schedule/jobs/${id}`),
  updateScheduledJob: (id: string, body: UpdateJobBody) =>
    request<ScheduledJob>(`/api/schedule/jobs/${id}`, { method: "PUT", body: JSON.stringify(body) }),
  deleteScheduledJob: (id: string) =>
    request<{ status: string }>(`/api/schedule/jobs/${id}`, { method: "DELETE" }),

  // Google-booked event → job. Lookup finds the backing job (null if none);
  // ensure imports the event into a real job so crew can be assigned.
  getJobByGoogleEvent: (googleEventId: string) =>
    request<{ job: ScheduledJob | null; assigned_employee_ids: string[] }>(
      `/api/schedule/jobs/by-google-event/${encodeURIComponent(googleEventId)}`,
    ),
  ensureJobFromGoogleEvent: (body: {
    google_event_id: string;
    summary?: string;
    location?: string;
    start?: string;
    end?: string;
    all_day?: boolean;
  }) =>
    request<ScheduledJob>("/api/schedule/jobs/ensure-from-google-event", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  /** Assign / unassign crew on a job — replaces the assignment set (omit
   * someone to unassign them; empty list clears all). Gated on the assign_crew
   * permission, so the project manager can manage crews too. */
  /** Active crew for the assign picker (names + id only). Reachable by anyone
   * with assign_crew (admin/VA/project manager) — no pay/contact exposed. */
  getAssignableCrew: () => request<{ employees: AssignableEmployee[] }>("/api/schedule/assignable-crew"),
  setJobCrew: (jobId: string, employeeIds: string[]) =>
    request<ScheduledJob & { assigned_employee_ids: string[] }>(`/api/schedule/jobs/${jobId}/crew`, {
      method: "PUT",
      body: JSON.stringify({ employee_ids: employeeIds }),
    }),
  /** Link an existing lead/customer to a job (e.g. a Google-booked job that
   * was imported without one). Returns the updated job. */
  linkJobLead: (jobId: string, leadId: string) =>
    request<ScheduledJob & { lead_name?: string }>(`/api/schedule/jobs/${jobId}/link-lead`, {
      method: "POST",
      body: JSON.stringify({ lead_id: leadId }),
    }),

  // Job photos — worker-uploaded site photos in three fixed categories
  // (inspection | post_cleanup | post_staining). Egress-safe: list returns
  // metadata only; thumbnails load on-demand via fetchJobPhotoBlobUrl.
  listJobPhotos: (jobId: string) =>
    request<{ photos: JobPhotoMeta[] }>(`/api/schedule/jobs/${jobId}/photos`),
  uploadJobPhoto: async (
    jobId: string,
    category: string,
    file: File,
    opts?: { jobTaskId?: string; phase?: "before" | "after" },
  ) => {
    const fd = new FormData();
    if (category) fd.append("category", category);
    if (opts?.jobTaskId) fd.append("job_task_id", opts.jobTaskId);
    if (opts?.phase) fd.append("phase", opts.phase);
    fd.append("file", file);
    const token = getToken();
    const res = await fetch(`${BASE}/api/schedule/jobs/${jobId}/photos`, {
      method: "POST",
      body: fd,
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) throw new Error((await res.text()) || "Photo upload failed");
    return res.json() as Promise<JobPhotoMeta>;
  },
  /** Services on a job that the calling worker is assigned to, with before/after
   *  photo status. Admin/VA get every service. */
  getMyJobTasks: (jobId: string) =>
    request<{ tasks: MyJobTask[] }>(`/api/schedule/jobs/${jobId}/my-tasks`),
  /** Crew taps "30-minute notification" → SMS Alan + Edward. */
  notifyAlmostDone: (jobId: string) =>
    request<{ status: string; recipients: number }>(`/api/schedule/jobs/${jobId}/almost-done`, { method: "POST" }),
  /** PM "Completed Jobs" — completed jobs with per-service before/after photos. */
  getPmCompletedJobs: (start?: string, end?: string) =>
    request<{ jobs: PmCompletedJob[] }>(`/api/schedule/pm-completed${start || end ? `?start=${start || ""}&end=${end || ""}` : ""}`),
  fetchJobPhotoBlobUrl: async (jobId: string, photoId: string): Promise<string | null> => {
    const token = getToken();
    const res = await fetch(`${BASE}/api/schedule/jobs/${jobId}/photos/${photoId}`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) return null;
    return URL.createObjectURL(await res.blob());
  },
  deleteJobPhoto: (jobId: string, photoId: string) =>
    request<{ status: string }>(`/api/schedule/jobs/${jobId}/photos/${photoId}`, { method: "DELETE" }),

  // Google OAuth
  getGoogleAuthUrl: () => request<{ url: string }>("/api/google/auth-url"),
  getGoogleStatus: () => request<{ connected: boolean; healthy?: boolean; error?: string; email?: string; calendar_id?: string; connected_at?: string }>("/api/google/status"),
  disconnectGoogle: () => request<{ status: string }>("/api/google/disconnect", { method: "POST" }),
  /** Read Alan's Google Calendar events for the given date range. Returns
   * an empty array when Google isn't connected so the caller doesn't crash. */
  getGoogleEvents: (start: string, end: string) =>
    request<{ events: GoogleEvent[] }>(`/api/google/events?start=${start}&end=${end}`),
  /** Employee View — admin-curated, worker-facing description for a calendar
   *  event (keyed by google_event_id). Workers never see the price; the
   *  curated text is re-sanitized server-side before it reaches them. */
  getEmployeeView: (googleEventId: string, rawFallback?: string) =>
    request<EmployeeView>(
      `/api/schedule/employee-view/${encodeURIComponent(googleEventId)}${rawFallback ? `?raw_fallback=${encodeURIComponent(rawFallback)}` : ""}`,
    ),
  saveEmployeeView: (googleEventId: string, description: string) =>
    request<{ google_event_id: string; description: string; updated_at: string; updated_by: string }>(
      `/api/schedule/employee-view/${encodeURIComponent(googleEventId)}`,
      { method: "PUT", body: JSON.stringify({ description }) },
    ),
  revertEmployeeView: (googleEventId: string) =>
    request<{ status: string }>(
      `/api/schedule/employee-view/${encodeURIComponent(googleEventId)}`,
      { method: "DELETE" },
    ),
  /** One-shot backfill: add an email as a guest to every yellow (or
   *  color_id-matched) job event in the date window. Used to migrate
   *  past events from the personal calendar onto a business calendar. */
  backfillGoogleAttendee: (body: GCalAttendeeBackfillBody) =>
    request<GCalAttendeeBackfillResult>("/api/google/backfill-attendee", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  // Accounting
  getAccountingSummary: (period: string) =>
    request<AccountingSummary>(`/api/accounting/summary?period=${encodeURIComponent(period)}`),
  getJobProfitability: (period: string) =>
    request<{ jobs: JobProfitabilityRow[]; period: string; start: string; end: string }>(
      `/api/accounting/jobs?period=${encodeURIComponent(period)}`,
    ),
  getOutstanding: () =>
    request<{ jobs: OutstandingJob[]; total_outstanding: number }>("/api/accounting/outstanding"),
  getEmployeeRevenue: (period: string) =>
    request<{ period: string; start: string; end: string; total_company_revenue: number; employees: EmployeeRevenueRow[] }>(
      `/api/accounting/employee-revenue?period=${encodeURIComponent(period)}`,
    ),
  // W2 (2026-06-08) — Recent payment activity for the Dashboard widget.
  // Merges job invoices + deposit payments, newest first, plus a
  // collected-today running total.
  getRecentPayments: (limit: number = 10) =>
    request<{ events: PaymentEvent[]; collected_today: number; today_iso: string }>(
      `/api/payments/recent?limit=${limit}`,
    ),
  // Leads with a deposit invoice sent but not yet paid (oldest first).
  getPendingDeposits: () =>
    request<{ count: number; total: number; deposits: PendingDeposit[] }>(
      `/api/quickbooks/deposits/pending`,
    ),
  // W3 (2026-06-08) — manual reconciliation safety-net trigger.
  // Returns per-pass stats. Skipped_mock=true means QB_MODE isn't 'live'
  // and nothing was checked — caller should surface that to the user.
  reconcileQuickBooks: () =>
    request<{
      jobs: { checked: number; updated: number; errors: number; skipped_mock: boolean };
      deposits: { checked: number; updated: number; errors: number; skipped_mock: boolean };
      skipped_mock?: boolean;
    }>("/api/quickbooks/reconcile", { method: "POST" }),
  // Per-job force refresh — for the per-row sync button.
  refreshJobFromQB: (jobId: string) =>
    request<{
      status: string;
      changed?: boolean;
      payment_status?: string;
      qb_invoice_status?: string;
      amount_collected?: number;
    }>(`/api/quickbooks/jobs/${jobId}/refresh-from-qb`, { method: "POST" }),
  listOverhead: () => request<{ entries: OverheadEntry[] }>("/api/accounting/overhead"),
  createOverhead: (body: OverheadBody) =>
    request<OverheadEntry>("/api/accounting/overhead", { method: "POST", body: JSON.stringify(body) }),
  updateOverhead: (id: string, body: OverheadBody) =>
    request<OverheadEntry>(`/api/accounting/overhead/${id}`, { method: "PUT", body: JSON.stringify(body) }),
  deleteOverhead: (id: string) =>
    request<{ status: string }>(`/api/accounting/overhead/${id}`, { method: "DELETE" }),

  // Stain Inventory — one row per stain, one number on it
  listStainInventory: (params?: { q?: string; finish_type?: string }) => {
    const qs = new URLSearchParams();
    if (params?.q) qs.set("q", params.q);
    if (params?.finish_type) qs.set("finish_type", params.finish_type);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return request<{ items: StainInventoryItem[]; total_gallons: number }>(
      `/api/stain-inventory${suffix}`,
    );
  },
  createStain: (body: StainBody) =>
    request<StainInventoryItem>("/api/stain-inventory", { method: "POST", body: JSON.stringify(body) }),
  updateStain: (id: string, body: StainBody) =>
    request<StainInventoryItem>(`/api/stain-inventory/${id}`, { method: "PUT", body: JSON.stringify(body) }),
  deleteStain: (id: string) =>
    request<{ status: string }>(`/api/stain-inventory/${id}`, { method: "DELETE" }),

  /** Generate the pre-call brief for a lead. Regenerated every call — takes a
   * few seconds and reads the customer's full history. */
  generateCallPrep: (leadId: string) =>
    request<CallPrep>(`/api/leads/${leadId}/call-prep`, { method: "POST" }),

  // Fence Photos — galleries hanging off the stain colours above
  // --- Identity ---
  resolveName: (body: {
    kind: "employee" | "customer";
    text: string;
    address_hint?: string;
    phone_hint?: string;
  }) => request<IdentityResolution>("/api/identity/resolve", {
    method: "POST",
    body: JSON.stringify(body),
  }),
  resolveDay: (phrase: string) =>
    request<ResolvedDay>(`/api/time/resolve-day?phrase=${encodeURIComponent(phrase)}`),
  listDuplicates: () =>
    request<{ count: number; groups: DuplicateGroup[] }>("/api/identity/duplicates"),
  markSamePerson: (canonical_id: string, duplicate_id: string) =>
    request<{ canonical_id: string; duplicate_id: string }>(
      "/api/identity/duplicates/same-person",
      { method: "POST", body: JSON.stringify({ canonical_id, duplicate_id }) },
    ),
  markDifferentPeople: (lead_id_a: string, lead_id_b: string, note = "") =>
    request<{ recorded: boolean }>(
      "/api/identity/duplicates/different-people",
      { method: "POST", body: JSON.stringify({ lead_id_a, lead_id_b, note }) },
    ),
  addLeadAlias: (leadId: string, alias: string) =>
    request<{ lead_id: string; aliases: string[] }>(
      `/api/identity/leads/${leadId}/aliases`,
      { method: "POST", body: JSON.stringify({ alias }) },
    ),

  listFencePhotos: (params?: { q?: string; finish_type?: string }) => {
    const sp = new URLSearchParams();
    if (params?.q) sp.set("q", params.q);
    if (params?.finish_type) sp.set("finish_type", params.finish_type);
    const qs = sp.toString();
    return request<{ items: FencePhotoStain[]; total_photos: number; finish_types: string[] }>(
      `/api/fence-photos${qs ? `?${qs}` : ""}`,
    );
  },
  /** Multipart upload — deliberately NOT via request(), which forces
   * Content-Type: application/json and would strip the boundary. Same shape
   * as uploadJobPhoto. One photo per call; the caller loops for multi-select. */
  uploadFencePhoto: async (
    stainId: string,
    file: File,
    opts?: { note?: string; leadId?: string },
  ): Promise<FencePhoto> => {
    const fd = new FormData();
    fd.append("file", file);
    if (opts?.note) fd.append("note", opts.note);
    if (opts?.leadId) fd.append("lead_id", opts.leadId);
    const token = getToken();
    const res = await fetch(`${BASE}/api/fence-photos/${stainId}`, {
      method: "POST",
      body: fd,
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) {
      // Surface FastAPI's `detail` rather than the raw JSON envelope — the
      // 503 for a missing Storage bucket says exactly what to do, and it's
      // useless if the UI only ever shows "failed".
      const body = await res.text().catch(() => "");
      let detail = body;
      try {
        const parsed = JSON.parse(body);
        if (parsed && typeof parsed.detail === "string") detail = parsed.detail;
      } catch { /* not JSON — use the raw text */ }
      throw new Error(detail || `Photo upload failed (${res.status})`);
    }
    return res.json() as Promise<FencePhoto>;
  },
  updateFencePhoto: (
    photoId: string,
    body: { note: string; lead_id: string; completed_on: string; share_phone: boolean },
  ) =>
    request<FencePhoto>(`/api/fence-photos/${photoId}`, { method: "PUT", body: JSON.stringify(body) }),
  deleteFencePhoto: (photoId: string) =>
    request<{ status: string }>(`/api/fence-photos/${photoId}`, { method: "DELETE" }),
  fencePhotoStorageStatus: () =>
    request<Record<string, unknown>>("/api/fence-photos/storage-status"),

  // --- On call for new leads (2026-10-19) ---
  onCallNow: () => request<{ in_hours: boolean; on_call: OnCallPerson[]; me?: OnCallMyShift }>("/api/on-call/now"),
  onCallBreaks: () => request<{ breaks: OnCallBreak[] }>("/api/on-call/breaks"),
  onCallAskBreak: (minutes: number) => request<OnCallBreak>("/api/on-call/breaks", { method: "POST", body: JSON.stringify({ minutes }) }),
  onCallTakeBreak: (id: string) => request<OnCallBreak>(`/api/on-call/breaks/${id}/take`, { method: "POST" }),
  onCallCancelBreak: (id: string) => request<{ ok: boolean }>(`/api/on-call/breaks/${id}/cancel`, { method: "POST" }),
  onCallNotALead: (leadId: string) => request<{ ok: boolean }>(`/api/on-call/leads/${leadId}/not-a-lead`, { method: "POST" }),
  onCallTodo: () => request<{ estimates: OnCallTodoRow[]; follow_ups: OnCallTodoRow[] }>("/api/on-call/todo"),
  onCallCallCounts: () => request<OnCallCallCounts>("/api/on-call/call-counts"),
  /** Each VA's call-backs due today (Alan, 2026-11-12). A VA gets only hers. */
  onCallVaCallbacks: () => request<{ people: VaCallbackPerson[] }>("/api/on-call/callbacks"),
  /** Call-backs due today for the whole phone team (Hit List, Alan 2026-12-10). */
  getCallbacksToday: () => request<{ items: CallbackToday[] }>("/api/daily-tasks/callbacks-today"),
  callbackTodayDone: (leadId: string) =>
    request<{ ok: boolean; done: number }>(`/api/daily-tasks/callbacks/${leadId}/done`, { method: "POST" }),
  onCallVaCallbackDone: (leadId: string) =>
    request<{ ok: boolean }>(`/api/on-call/callbacks/${leadId}/done`, { method: "POST" }),
  /** Every priced lead in a bucket (Alan, 2026-11-01). */
  onCallBuckets: () => request<{ a: BucketRow[]; b: BucketRow[]; c: BucketRow[]; d: BucketRow[]; customers: BucketRow[]; reasons: Record<string, string> }>("/api/on-call/buckets"),
  bucketDone: (leadId: string, reason: string) =>
    request<{ ok: boolean }>(`/api/on-call/buckets/${leadId}/done`, { method: "POST", body: JSON.stringify({ reason }) }),
  /** Back out of Done, or (with text_at) wave off a Done suggestion. */
  bucketNotDone: (leadId: string, textAt = "") =>
    request<{ ok: boolean }>(`/api/on-call/buckets/${leadId}/not-done`, { method: "POST", body: JSON.stringify({ text_at: textAt }) }),
  /** Wanted Legacy on a call, didn't pay: Alan's call-backs (2026-11-08). Admin only. */
  legacyCallbacks: () => request<{ open: LegacyRow[]; closed: LegacyRow[]; offer_line: string; offer_note?: string; offers: number; offers_closed: number; outcomes: Record<string, string> }>("/api/on-call/legacy"),
  legacyOffer: (leadId: string, outcome: string) =>
    request<{ ok: boolean }>(`/api/on-call/legacy/${leadId}/offer`, { method: "POST", body: JSON.stringify({ outcome }) }),
  onCallQueue: () => request<{ leads: OnCallLead[] }>("/api/on-call/queue"),
  onCallCalled: (leadId: string) => request<{ ok: boolean }>(`/api/on-call/leads/${leadId}/called`, { method: "POST" }),
  // --- Listen button: say the customer's name + address (2026-11-11) ---
  sayText: (leadId: string) => request<SayText>(`/api/leads/${leadId}/say-text`),
  saveSayIt: (leadId: string, body: { say_name?: string; say_address?: string }) =>
    request<SayText>(`/api/leads/${leadId}/say`, { method: "PUT", body: JSON.stringify(body) }),
  /** The spoken name + address as an object URL, or null when there's no voice
   *  (the caller then speaks sayText with the browser). Caller revokes. */
  fetchSayAudioUrl: async (leadId: string) => {
    const token = getToken();
    const res = await fetch(`${BASE}/api/leads/${leadId}/say`, {
      headers: { ...(token ? { Authorization: `Bearer ${token}` } : {}), "X-Division": getDivision() },
    });
    if (!res.ok) return null;
    const blob = await res.blob();
    return blob.size ? URL.createObjectURL(blob) : null;
  },
  onCallSchedule: (start: string, end: string) =>
    request<{ shifts: OnCallShift[]; people: OnCallPerson[]; open_min: number; close_min: number }>(`/api/on-call/schedule?start=${start}&end=${end}`),
  onCallSetDay: (date: string, shifts: { username: string; start_min: number; end_min: number }[]) =>
    request<{ date: string; shifts: OnCallShift[] }>(`/api/on-call/schedule/${date}`, { method: "PUT", body: JSON.stringify({ shifts }) }),
  onCallCopyWeek: (from_start: string, to_start: string) =>
    request<{ copied: number }>("/api/on-call/schedule/copy-week", { method: "POST", body: JSON.stringify({ from_start, to_start }) }),
  onCallPeople: () => request<{ people: OnCallPerson[] }>("/api/on-call/people"),
  onCallSetPerson: (username: string, body: { phone: string; alert_channel: string; ghl_user_id: string }) =>
    request<OnCallPerson>(`/api/on-call/people/${encodeURIComponent(username)}`, { method: "PUT", body: JSON.stringify(body) }),
  onCallGhlUsers: () => request<{ users: { id: string; name: string; email: string; phone: string }[]; error?: string }>("/api/on-call/ghl-users"),
  onCallTest: (username: string) => request<{ ok: boolean }>(`/api/on-call/people/${encodeURIComponent(username)}/test`, { method: "POST" }),
  onCallReport: (start: string, end: string) => request<{ leads: OnCallLogRow[] }>(`/api/on-call/report?start=${start}&end=${end}`),
  onCallScorecard: (start: string, end: string) => request<{ rows: OnCallScore[] }>(`/api/on-call/scorecard?start=${start}&end=${end}`),
  // --- Materials: receipts, shelf count, prices, job costing (2026-10-19) ---
  logMaterialPurchase: async (form: FormData) => {
    const token = getToken();
    const res = await fetch(`${BASE}/api/material-purchases`, {
      method: "POST", body: form, headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) {
      const text = await res.text().catch(() => "");
      let msg = text;
      try { msg = JSON.parse(text).detail || text; } catch { /* plain text */ }
      throw new Error(msg || `Couldn't save (${res.status})`);
    }
    return (await res.json()) as MaterialPurchase & { avg_cost: number };
  },
  listMaterialPurchases: (month?: string) =>
    request<{ purchases: MaterialPurchase[]; total: number }>(`/api/material-purchases${month ? `?month=${month}` : ""}`),
  deleteMaterialPurchase: (id: string) => request<{ ok: boolean }>(`/api/material-purchases/${id}`, { method: "DELETE" }),
  /** The receipt as an object URL (needs the auth header). Caller revokes. */
  fetchReceiptUrl: async (id: string) => {
    const token = getToken();
    const res = await fetch(`${BASE}/api/material-purchases/${id}/receipt`, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
    if (!res.ok) return null;
    return URL.createObjectURL(await res.blob());
  },
  getMaterialPrices: () => request<{ prices: MaterialPrice[] }>("/api/material-prices"),
  shelfCount: (counts: { id: string; gallons: number }[], note = "") =>
    request<{ counted: number; differences: { id: string; label: string; difference: number; value: number }[]; difference_value: number }>(
      "/api/stain-inventory/count", { method: "POST", body: JSON.stringify({ counts, note }) }),
  getJobCosting: (month: string) => request<JobCosting>(`/api/job-costing?month=${month}`),
  listStainMovements: (params?: { stain_id?: string; limit?: number }) => {
    const qs = new URLSearchParams();
    if (params?.stain_id) qs.set("stain_id", params.stain_id);
    if (params?.limit) qs.set("limit", String(params.limit));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return request<{ movements: StainMovement[] }>(`/api/stain-movements${suffix}`);
  },

  // Mark Paid (manual payment entry)
  markScheduledJobPaid: (jobId: string, body: MarkPaidBody) =>
    request<ScheduledJob>(`/api/schedule/jobs/${jobId}/mark-paid`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  // Job lifecycle — worker hits these from the My Day view
  startScheduledJob: (jobId: string) =>
    request<ScheduledJob>(`/api/schedule/jobs/${jobId}/start`, { method: "POST" }),
  completeScheduledJob: (jobId: string) =>
    request<ScheduledJob>(`/api/schedule/jobs/${jobId}/complete`, { method: "POST" }),
  /** Worker (or staff) submits actual stain + bleach gallons used on a job.
   *  Either field can be omitted to leave it unchanged. */
  updateJobMaterials: (
    jobId: string,
    body: { stain_gallons?: number; bleach_gallons?: number; inspection_notes?: string; color_choice?: string; stain_assigned?: number; package_tier?: string; customer_question_notes?: string },
  ) =>
    request<ScheduledJob>(`/api/schedule/jobs/${jobId}/materials`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  /** PM/admin only — set the crew's internal date/time/duration (never touches
   *  the Google invite) and the private admin↔PM notes. */
  updateJobPmInternal: (
    jobId: string,
    body: { internal_job_date?: string; internal_arrival_time?: string; internal_duration_hours?: number; pm_private_notes?: string },
  ) =>
    request<ScheduledJob>(`/api/schedule/jobs/${jobId}/pm-internal`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),

  // --- Estimator feature ---
  getEstimatorSchedule: (weekStart: string, estimatorUserId?: string) =>
    request<EstimatorSchedule>(
      `/api/estimator/schedule?week_start=${weekStart}${estimatorUserId ? `&estimator_user_id=${encodeURIComponent(estimatorUserId)}` : ""}`,
    ),
  // Worker daily check-in / check-out (general day clock).
  // Start my day / End my day at the storage unit (day-rate workers, 2026-12-20).
  getCrewDayToday: () => request<CrewDayToday>(`/api/crew/day/today`),
  startCrewDay: (p: { lat?: number; lng?: number; accuracy?: number }) =>
    request<CrewDayToday>(`/api/crew/day/start`, { method: "POST", body: JSON.stringify(p) }),
  endCrewDay: (p: { lat?: number; lng?: number; accuracy?: number }) =>
    request<CrewDayToday>(`/api/crew/day/end`, { method: "POST", body: JSON.stringify(p) }),
  getCrewDays: (start: string, end: string) =>
    request<{ days: CrewDay[] }>(`/api/crew/days?start=${start}&end=${end}`),
  getWorkerShiftToday: () =>
    request<{ work_date: string; shift: WorkerShift | null; clock_in?: boolean }>(`/api/worker/shift/today`),
  workerCheckIn: () =>
    request<{ work_date: string; shift: WorkerShift }>(`/api/worker/shift/check-in`, { method: "POST" }),
  workerCheckOut: () =>
    request<{ work_date: string; shift: WorkerShift }>(`/api/worker/shift/check-out`, { method: "POST" }),
  getEstimatorClockStatus: () =>
    request<{ is_open: boolean; entry: EstimatorTimeEntry | null }>(`/api/estimator/clock-status`),
  estimatorClockIn: () =>
    request<EstimatorTimeEntry>(`/api/estimator/clock-in`, { method: "POST" }),
  estimatorClockOut: () =>
    request<EstimatorTimeEntry>(`/api/estimator/clock-out`, { method: "POST" }),
  postEstimatorLocation: (body: { lat: number; lng: number; accuracy_m?: number }) =>
    request<{ ok: boolean }>(`/api/estimator/location`, { method: "POST", body: JSON.stringify(body) }),
  getEstimatorAvailability: (date: string, estimatorUserId?: string) =>
    request<EstimatorAvailability>(
      `/api/estimator/availability?date=${date}${estimatorUserId ? `&estimator_user_id=${encodeURIComponent(estimatorUserId)}` : ""}`,
    ),
  createEstimatorVisit: (body: { lead_id: string; visit_date: string; start_time: string; duration_minutes?: number; estimator_user_id?: string }) =>
    request<{ visit: EstimatorVisit; day: EstimatorVisit[] }>(`/api/estimator/visits`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  updateEstimatorVisit: (visitId: string, body: { visit_date?: string; start_time?: string; estimator_user_id?: string }) =>
    request<{ visit: EstimatorVisit; day: EstimatorVisit[] }>(`/api/estimator/visits/${visitId}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  // Active estimator accounts for the admin scheduler's assignment dropdown.
  getEstimators: () =>
    request<{ estimators: Estimator[]; default_estimator_id: string }>(`/api/estimator/estimators`),
  cancelEstimatorVisit: (visitId: string) =>
    request<{ ok: boolean; day: EstimatorVisit[] }>(`/api/estimator/visits/${visitId}`, { method: "DELETE" }),
  flagLeadEstimator: (leadId: string, status: "needed" | "") =>
    request<{ ok: boolean; lead_id: string; estimator_status: string }>(`/api/estimator/leads/${leadId}/flag`, {
      method: "POST",
      body: JSON.stringify({ status }),
    }),
  getEstimatorDrivePath: (date: string, estimatorUserId?: string) =>
    request<EstimatorDrivePath>(
      `/api/estimator/drive-path?date=${date}${estimatorUserId ? `&estimator_user_id=${encodeURIComponent(estimatorUserId)}` : ""}`,
    ),

  // Company / Lead Map — pins for all active leads always; a day's estimator
  // route + stops when a date is passed.
  getLeadMap: (date?: string, skipGeocode?: boolean) => {
    const q = new URLSearchParams();
    if (date) q.set("date", date);
    if (skipGeocode) q.set("skip_geocode", "true");
    const qs = q.toString();
    return request<LeadMapData>(`/api/leads-map${qs ? `?${qs}` : ""}`);
  },
  // Closed jobs map: only customers who paid the $250 or the whole job.
  getClosedJobsMap: () =>
    request<{
      jobs: { id: string; contact_name: string; address: string; lat: number; lng: number;
              group: "done" | "paid"; job_date: string }[];
      paid_total: number; no_location: number; maps_api_key: string;
    }>(`/api/closed-jobs-map`),
  startLeadMapBackfill: (force?: boolean) =>
    request<{ status: string }>(`/api/leads-map/backfill${force ? "?force=true" : ""}`, { method: "POST" }),
  getLeadMapBackfillStatus: () =>
    request<{ running: boolean; total: number; done: number; ok: number }>(`/api/leads-map/backfill-status`),

  // Estimator lead captures (notes / photos / recordings) — Estimator tab.
  getEstimatorLead: (leadId: string) =>
    request<EstimatorLeadSummary>(`/api/estimator/leads/${leadId}`),
  getLeadCaptures: (leadId: string) =>
    request<EstimatorCaptures>(`/api/estimator/leads/${leadId}/captures`),
  saveLeadNotes: (leadId: string, notes: string) =>
    request<{ ok: boolean; notes: string }>(`/api/estimator/leads/${leadId}/notes`, {
      method: "PUT",
      body: JSON.stringify({ notes }),
    }),
  uploadEstimatorPhoto: async (leadId: string, file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    const token = getToken();
    const res = await fetch(`${BASE}/api/estimator/leads/${leadId}/photos`, {
      method: "POST", body: fd,
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) throw new Error((await res.text()) || "Photo upload failed");
    return res.json() as Promise<EstimatorPhotoMeta>;
  },
  fetchEstimatorPhotoBlobUrl: async (photoId: string): Promise<string | null> => {
    const token = getToken();
    const res = await fetch(`${BASE}/api/estimator/photos/${photoId}`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) return null;
    return URL.createObjectURL(await res.blob());
  },
  deleteEstimatorPhoto: (photoId: string) =>
    request<{ ok: boolean }>(`/api/estimator/photos/${photoId}`, { method: "DELETE" }),
  uploadEstimatorRecording: async (leadId: string, blob: Blob, durationSeconds: number) => {
    const fd = new FormData();
    // Match the extension to the real recorded type (iOS records mp4/aac).
    const t = blob.type || "audio/webm";
    const ext = t.includes("mp4") ? "mp4" : t.includes("mpeg") ? "mp3" : t.includes("ogg") ? "ogg" : "webm";
    fd.append("file", blob, `estimate.${ext}`);
    fd.append("duration_seconds", String(Math.round(durationSeconds)));
    const token = getToken();
    const res = await fetch(`${BASE}/api/estimator/leads/${leadId}/recordings`, {
      method: "POST", body: fd,
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) throw new Error((await res.text()) || "Recording upload failed");
    return res.json() as Promise<EstimatorRecordingMeta>;
  },
  fetchEstimatorRecordingBlobUrl: async (recId: string): Promise<string | null> => {
    const token = getToken();
    const res = await fetch(`${BASE}/api/estimator/recordings/${recId}`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) return null;
    return URL.createObjectURL(await res.blob());
  },
  deleteEstimatorRecording: (recId: string) =>
    request<{ ok: boolean }>(`/api/estimator/recordings/${recId}`, { method: "DELETE" }),

  // Linked-lead estimate photos surfaced into a job's pre-inspection bucket.
  listJobEstimatorPhotos: (jobId: string) =>
    request<{ photos: EstimatorPhotoMeta[] }>(`/api/schedule/jobs/${jobId}/estimator-photos`),
  fetchJobEstimatorPhotoBlobUrl: async (jobId: string, photoId: string): Promise<string | null> => {
    const token = getToken();
    const res = await fetch(`${BASE}/api/schedule/jobs/${jobId}/estimator-photos/${photoId}`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) return null;
    return URL.createObjectURL(await res.blob());
  },

  // Autocomplete — typeahead + recent. Used by CustomerSearchInput +
  // EmployeeSearchInput across reimbursements, time logs, etc.
  searchLeads: (q: string, limit: number = 10) =>
    request<{ results: LeanLead[] }>(
      `/api/leads/search?q=${encodeURIComponent(q)}&limit=${limit}`,
    ),
  recentLeads: (limit: number = 10) =>
    request<{ results: LeanLead[] }>(`/api/leads/recent?limit=${limit}`),
  searchEmployees: (q: string, limit: number = 10) =>
    request<{ results: LeanEmployee[] }>(
      `/api/crew/employees/search?q=${encodeURIComponent(q)}&limit=${limit}`,
    ),
  recentEmployees: (limit: number = 10) =>
    request<{ results: LeanEmployee[] }>(`/api/crew/employees/recent?limit=${limit}`),

  // --- QuickBooks invoices → leads (Revenue page + Lead Detail payments) ---
  syncQbInvoices: () =>
    request<{ status: string }>("/api/quickbooks/invoices/sync", { method: "POST" }),
  getQbInvoiceSyncStatus: () =>
    request<QbInvoiceSyncStatus>("/api/quickbooks/invoices/sync-status"),
  listQbInvoices: (params: { filter?: string; q?: string; limit?: number; offset?: number } = {}) => {
    const sp = new URLSearchParams();
    if (params.filter) sp.set("filter", params.filter);
    if (params.q) sp.set("q", params.q);
    if (params.limit != null) sp.set("limit", String(params.limit));
    if (params.offset != null) sp.set("offset", String(params.offset));
    const qs = sp.toString();
    return request<{ invoices: QuickbooksInvoice[]; total: number; rollup: QbInvoiceRollup }>(
      `/api/quickbooks/invoices${qs ? `?${qs}` : ""}`,
    );
  },
  /** Revenue broken out by month for one calendar year. Omit `year` for the
   * most recent year that has invoices. */
  getQbMonthlyRevenue: (year?: number) => {
    const sp = new URLSearchParams();
    if (year != null) sp.set("year", String(year));
    const qs = sp.toString();
    return request<QbMonthlyRevenue>(`/api/quickbooks/invoices/monthly${qs ? `?${qs}` : ""}`);
  },
  assignQbInvoice: (qbInvoiceId: string, leadId: string) =>
    request<QuickbooksInvoice>(`/api/quickbooks/invoices/${encodeURIComponent(qbInvoiceId)}/assign`, {
      method: "POST",
      body: JSON.stringify({ lead_id: leadId }),
    }),
  unassignQbInvoice: (qbInvoiceId: string) =>
    request<QuickbooksInvoice>(`/api/quickbooks/invoices/${encodeURIComponent(qbInvoiceId)}/unassign`, {
      method: "POST",
    }),
  getLeadQbInvoices: (leadId: string) =>
    request<{ invoices: QuickbooksInvoice[]; rollup: { paid: number; total: number; balance: number; count: number } }>(
      `/api/quickbooks/leads/${leadId}/invoices`,
    ),

  // QuickBooks
  getQuickBooksStatus: () => request<QuickBooksStatus>("/api/quickbooks/status"),
  getQuickBooksAuthUrl: () => request<{ url: string; mode: string; note?: string }>("/api/quickbooks/auth-url"),
  disconnectQuickBooks: () => request<{ status: string }>("/api/quickbooks/disconnect", { method: "POST" }),
  refreshQuickBooksDiscovery: () =>
    request<{ authorization_endpoint: string; token_endpoint: string; revocation_endpoint: string }>(
      "/api/quickbooks/refresh-discovery",
      { method: "POST" },
    ),
  generateInvoice: (jobId: string, body: { amount: number; description?: string; due_in_days?: number; line_items?: { description: string; qty: number; rate: number }[] }) =>
    request<GenerateInvoiceResult>(`/api/quickbooks/jobs/${jobId}/generate-invoice`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  sendInvoiceSms: (jobId: string) =>
    request<{ status: string; to_phone: string }>(`/api/quickbooks/jobs/${jobId}/send-invoice-sms`, {
      method: "POST",
    }),
  /** Send the $250 non-refundable scheduling deposit invoice for a Lead.
   *  Returns the hosted QB payment link. Idempotent — re-calling on a
   *  lead that already has one returns the existing record. Pass
   *  textCustomer=false to create/return the link WITHOUT auto-texting the
   *  customer (the "Copy Link" fallback — admin pastes it manually). */
  sendDepositInvoice: (leadId: string, textCustomer = true) =>
    request<DepositInvoiceResult>(
      `/api/quickbooks/leads/${leadId}/send-deposit-invoice${textCustomer ? "" : "?text_customer=false"}`,
      { method: "POST" },
    ),
  /** Mark a lead's deposit as waived (Alan's call for trusted repeat
   *  customers). Frees the soft schedule gate without taking payment. */
  waiveDeposit: (leadId: string) =>
    request<{ status: string; lead: Lead }>(`/api/quickbooks/leads/${leadId}/waive-deposit`, {
      method: "POST",
    }),

  /** Cancel a pending deposit: voids the QB invoice and resets the lead's
   *  deposit to not-started so admin can send a fresh one. Refused if the
   *  deposit is already paid. voided_in_qb=false means the dashboard reset but
   *  QB rejected the void (clean it up in QB). */
  cancelDeposit: (leadId: string) =>
    request<{ status: string; voided_in_qb: boolean; invoice_id: string; lead: Lead }>(
      `/api/quickbooks/leads/${leadId}/cancel-deposit`,
      { method: "POST" },
    ),

  /** Manually record the deposit as paid when the customer pays outside QB
   *  (Zelle/cash/check). Opens the schedule gate like a QB-link payment. */
  markDepositPaid: (leadId: string, method: string) =>
    request<{ status: string; deposit_paid_at: string | null; deposit_paid_method: string; lead: Lead }>(
      `/api/quickbooks/leads/${leadId}/mark-deposit-paid`,
      { method: "POST", body: JSON.stringify({ method }) },
    ),

  /** Sprint 2 — Call dispositions. Log the outcome of a sales call so the
   *  funnel finally has why-didn't-this-close data. Append-only history. */
  logCallDisposition: (
    leadId: string,
    body: { outcome: CallDispositionOutcome; notes?: string; callback_at?: string | null; sale_amount?: number | null },
  ) =>
    request<CallDispositionEntry>(`/api/leads/${leadId}/call-dispositions`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  listCallDispositions: (leadId: string) =>
    request<{ dispositions: CallDispositionEntry[] }>(`/api/leads/${leadId}/call-dispositions`),
  updateCallDispositionNotes: (leadId: string, dispositionId: string, notes: string) =>
    request<{ id: string; notes: string }>(`/api/leads/${leadId}/call-dispositions/${dispositionId}/notes`, {
      method: "POST",
      body: JSON.stringify({ notes }),
    }),
  getDailyTasks: () => request<{ tasks: DailyTask[] }>("/api/daily-tasks"),
  getDailyActivity: (params: { q?: string; actor?: string; from_ts?: string; to_ts?: string; limit?: number; offset?: number } = {}) => {
    const sp = new URLSearchParams();
    if (params.q) sp.set("q", params.q);
    if (params.actor) sp.set("actor", params.actor);
    if (params.from_ts) sp.set("from_ts", params.from_ts);
    if (params.to_ts) sp.set("to_ts", params.to_ts);
    if (params.limit != null) sp.set("limit", String(params.limit));
    if (params.offset != null) sp.set("offset", String(params.offset));
    const qs = sp.toString();
    return request<{ events: DailyActivityEvent[]; total: number; actors: { name: string; sub: string }[] }>(
      `/api/daily-tasks/activity${qs ? `?${qs}` : ""}`,
    );
  },
  getLeadActivity: (leadId: string) =>
    request<{ events: DailyActivityEvent[] }>(`/api/leads/${leadId}/activity`),
  getCallTally: (date?: string) =>
    request<CallTally>(`/api/daily-tasks/call-tally${date ? `?date=${encodeURIComponent(date)}` : ""}`),
  createFollowUp: (
    leadId: string,
    body: { due_date: string; time?: string; all_day?: boolean; action_type: string; note?: string },
  ) =>
    request<DailyTaskFollowUp>(`/api/daily-tasks/${leadId}/follow-up`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  completeFollowUp: (followUpId: string) =>
    request<{ id: string; status: string }>(`/api/daily-tasks/follow-up/${followUpId}/complete`, { method: "POST" }),
  setTaskStatus: (leadId: string, status: string) =>
    request<{ lead_id: string; task_status: string }>(`/api/daily-tasks/${leadId}/task-status`, {
      method: "POST",
      body: JSON.stringify({ status }),
    }),
  setClientNote: (leadId: string, note: string) =>
    request<{ lead_id: string; client_note: string }>(`/api/daily-tasks/${leadId}/client-note`, {
      method: "POST",
      body: JSON.stringify({ note }),
    }),
  /** Sprint 2 T2.E — Compute the current follow-up flag for a lead.
   *  Returns null when no rule fires. */
  getFollowUpFlag: (leadId: string) =>
    request<{ flag: FollowUpFlag | null }>(`/api/leads/${leadId}/follow-up-flag`),
  /** Sprint 3 T3.B — Route-stack candidates near a lead. Returns scheduled
   *  jobs in the next N days (default 14) ranked same-ZIP-first then by
   *  distance. Lazy-geocodes the lead on first call. */
  getNearbyJobs: (leadId: string, days = 14) =>
    request<NearbyJobsResponse>(`/api/leads/${leadId}/nearby-jobs?days=${days}`),
  /** Admin "Ready to Invoice" queue — jobs that started or completed
   * but haven't been invoiced yet. Feeds the dedicated queue page. */
  getReadyToInvoice: () =>
    request<{
      count: number;
      in_progress_count: number;
      completed_count: number;
      jobs: ReadyToInvoiceJob[];
    }>("/api/quickbooks/ready-to-invoice"),

  /** The Invoice Queue's five stages (Alan, 2026-10-23). */
  invoiceQueue: () => request<InvoiceQueueResponse>("/api/invoice-queue"),
  /** Paid some other way: moves the customer to Paid & closed. */
  invoiceQueueClose: (leadId: string, how: string) =>
    request<{ ok: boolean }>(`/api/invoice-queue/${leadId}/close`, { method: "POST", body: JSON.stringify({ how }) }),
  invoiceQueueReopen: (leadId: string) =>
    request<{ ok: boolean }>(`/api/invoice-queue/${leadId}/reopen`, { method: "POST" }),
  /** Take the card off the queue. The customer, payments and calendar stay. */
  invoiceQueueRemove: (leadId: string) =>
    request<{ ok: boolean }>(`/api/invoice-queue/${leadId}/remove`, { method: "POST" }),
  invoiceQueueRestore: (leadId: string) =>
    request<{ ok: boolean }>(`/api/invoice-queue/${leadId}/restore`, { method: "POST" }),

  /** Mock-mode helper: pretend Intuit just told us a payment came in. */
  triggerMockQbPayment: (qbInvoiceId: string, amount: number) =>
    request<{ status: string; marked_paid?: string; reason?: string }>("/api/quickbooks/webhook", {
      method: "POST",
      body: JSON.stringify({ qb_invoice_id: qbInvoiceId, amount }),
    }),

  // QuickBooks Time (separate developer app at api.tsheets.com)
  getQBTimeStatus: () => request<QBTimeStatus>("/api/quickbooks/qbtime/status"),
  getQBTimeAuthUrl: () =>
    request<{ url: string; mode: string; note?: string; state?: string }>("/api/quickbooks/qbtime/auth-url"),
  disconnectQBTime: () =>
    request<{ status: string }>("/api/quickbooks/qbtime/disconnect", { method: "POST" }),

  // Marketing source analytics
  getLeadSources: (days: number = 90, pipelineVersion?: string) => {
    const params = new URLSearchParams({ days: String(days) });
    if (pipelineVersion) params.set("pipeline_version", pipelineVersion);
    return request<{ days: number; total_leads: number; total_revenue: number; sources: LeadSourceRow[] }>(
      `/api/analytics/lead-sources?${params.toString()}`,
    );
  },

  // SOPs (Standard Operating Procedures)
  listSopTemplates: (params: { service_type?: string; include_inactive?: boolean } = {}) => {
    const qs = new URLSearchParams();
    if (params.service_type) qs.set("service_type", params.service_type);
    if (params.include_inactive) qs.set("include_inactive", "true");
    return request<{ templates: SopTemplate[] }>(`/api/sops/templates${qs.toString() ? "?" + qs.toString() : ""}`);
  },
  getSopTemplate: (id: string) =>
    request<SopTemplate & { steps: SopTemplateStep[] }>(`/api/sops/templates/${id}`),
  createSopTemplate: (body: SopTemplateBody) =>
    request<SopTemplate & { steps: SopTemplateStep[] }>("/api/sops/templates", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  updateSopTemplate: (id: string, body: SopTemplateBody) =>
    request<SopTemplate & { steps: SopTemplateStep[] }>(`/api/sops/templates/${id}`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  deleteSopTemplate: (id: string) =>
    request<{ status: string }>(`/api/sops/templates/${id}`, { method: "DELETE" }),
  addSopStep: (templateId: string, body: SopStepBody) =>
    request<SopTemplateStep>(`/api/sops/templates/${templateId}/steps`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  updateSopStep: (stepId: string, body: SopStepBody) =>
    request<SopTemplateStep>(`/api/sops/steps/${stepId}`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  deleteSopStep: (stepId: string) =>
    request<{ status: string }>(`/api/sops/steps/${stepId}`, { method: "DELETE" }),
  reorderSopSteps: (templateId: string, step_ids: string[]) =>
    request<{ status: string }>(`/api/sops/templates/${templateId}/reorder`, {
      method: "POST",
      body: JSON.stringify({ step_ids }),
    }),
  backfillSopRuns: () =>
    request<{ attached: number; skipped_no_template: number; total_jobs: number }>(
      "/api/sops/backfill", { method: "POST" }
    ),
  /** One-click import of the CrewClock Fence Staining template (23 steps,
   * reference data, bleach-vs-power-wash branch). Idempotent — refuses
   * to overwrite an existing template named "Fence Staining SOP". */
  importCrewClockTemplate: () =>
    request<{ status: "imported" | "exists"; template_id: string; step_count?: number; message: string }>(
      "/api/sops/import/crewclock", { method: "POST" }
    ),
  selectSopBranch: (runId: string, branchKey: string) =>
    request<SopRun>(`/api/sops/runs/${runId}/select-branch`, {
      method: "POST",
      body: JSON.stringify({ branch_key: branchKey }),
    }),

  /** Worker (or admin) loads the SOP run for a specific job. Returns
   * `{ run: null }` when no template is configured for the job's service yet. */
  getSopRunByJob: (scheduledJobId: string) =>
    request<{ run: SopRun | null; job_date?: string; editable?: boolean }>(`/api/sops/runs/by-job/${scheduledJobId}`),
  startSopRun: (runId: string) =>
    request<SopRun>(`/api/sops/runs/${runId}/start`, { method: "POST" }),
  checkSopStep: (runId: string, stepId: string, completed: boolean, note: string = "") =>
    request<SopRun>(`/api/sops/runs/${runId}/steps/${stepId}/check`, {
      method: "PUT",
      body: JSON.stringify({ completed, note }),
    }),
  setSopStepNote: (runId: string, stepId: string, note: string) =>
    request<SopRun>(`/api/sops/runs/${runId}/steps/${stepId}/note`, {
      method: "PUT",
      body: JSON.stringify({ note }),
    }),
  requestSopStepHelp: (runId: string, stepId: string, helpNote: string) =>
    request<SopRun>(`/api/sops/runs/${runId}/steps/${stepId}/help`, {
      method: "POST",
      body: JSON.stringify({ help_note: helpNote }),
    }),
  uploadSopStepPhoto: async (runId: string, stepId: string, file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    const token = getToken();
    const res = await fetch(`${BASE}/api/sops/runs/${runId}/steps/${stepId}/photo`, {
      method: "POST",
      body: fd,
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) throw new Error((await res.text()) || "Photo upload failed");
    return res.json() as Promise<SopRun>;
  },
  deleteSopStepPhoto: (runId: string, stepId: string) =>
    request<SopRun>(`/api/sops/runs/${runId}/steps/${stepId}/photo`, { method: "DELETE" }),
  getSopStepPhotoUrl: (runId: string, stepId: string) =>
    `${BASE}/api/sops/runs/${runId}/steps/${stepId}/photo`,
  /** Fetch the photo with auth and return a blob URL the caller revokes. */
  fetchSopStepPhotoBlobUrl: async (runId: string, stepId: string): Promise<string | null> => {
    const token = getToken();
    const res = await fetch(`${BASE}/api/sops/runs/${runId}/steps/${stepId}/photo`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) return null;
    return URL.createObjectURL(await res.blob());
  },

  // SOP V3 — multi-photo + multiselect_alert + worker hours-logging
  listSopStepPhotos: (runId: string, stepId: string) =>
    request<{ photos: SopRunPhotoMeta[] }>(`/api/sops/runs/${runId}/steps/${stepId}/photos`),
  fetchSopRunPhotoBlobUrl: async (runId: string, photoId: string): Promise<string | null> => {
    const token = getToken();
    const res = await fetch(`${BASE}/api/sops/runs/${runId}/photos/${photoId}`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) return null;
    return URL.createObjectURL(await res.blob());
  },
  deleteSopRunPhoto: (runId: string, photoId: string) =>
    request<SopRun>(`/api/sops/runs/${runId}/photos/${photoId}`, { method: "DELETE" }),
  submitSopMultiselect: (runId: string, stepId: string, selectedOptions: string[]) =>
    request<SopRun & { _alert?: { selected: string[]; sms_sent: boolean; skipped_reason?: string | null } }>(
      `/api/sops/runs/${runId}/steps/${stepId}/multiselect`, {
        method: "POST",
        body: JSON.stringify({ selected_options: selectedOptions }),
      },
    ),
  logSopHours: (runId: string, body: { hours: number; task_name?: string; notes?: string }) =>
    request<{ status: string; hours_logged: number; today_total_hours: number; allocation_id: string; time_entry_id: string }>(
      `/api/sops/runs/${runId}/log-hours`, {
        method: "POST",
        body: JSON.stringify(body),
      },
    ),

  // Call Script library (shared, admin-managed named scripts)
  listCallScripts: () => request<{ scripts: CallScript[] }>("/api/call-scripts"),
  createCallScript: (name: string, content = "") =>
    request<CallScript>("/api/call-scripts", {
      method: "POST",
      body: JSON.stringify({ name, content }),
    }),
  updateCallScriptById: (id: string, patch: { name?: string; content?: string }) =>
    request<CallScript>(`/api/call-scripts/${id}`, {
      method: "PUT",
      body: JSON.stringify(patch),
    }),
  deleteCallScript: (id: string) =>
    request<{ deleted: string }>(`/api/call-scripts/${id}`, { method: "DELETE" }),
  // Back-compat single-script read (returns the default/first script).
  getCallScript: () => request<CallScript>("/api/call-script"),
  // Extract text from an uploaded PDF / Word .docx / .txt/.md file
  // (doesn't save — caller reviews first, then saves into a script).
  extractCallScriptFile: async (file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    const token = getToken();
    const res = await fetch(`${BASE}/api/call-scripts/extract`, {
      method: "POST",
      body: fd,
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) throw new Error((await res.text()) || "Couldn't read that file");
    return res.json() as Promise<{ text: string }>;
  },

  // Wrapped (CEO digest) — cached. Reads hit cache; force=true triggers
  // a regenerate (re-spends Claude tokens).
  getWeeklyWrapped: (weekEnd?: string) => {
    const qs = weekEnd ? `?week_end=${encodeURIComponent(weekEnd)}` : "";
    return request<WrappedDigest>(`/api/wrapped/weekly${qs}`);
  },
  getMonthlyWrapped: (month?: string) => {
    const qs = month ? `?month=${encodeURIComponent(month)}` : "";
    return request<WrappedDigest>(`/api/wrapped/monthly${qs}`);
  },
  regenerateWeeklyWrapped: (weekEnd?: string) => {
    const qs = weekEnd ? `?week_end=${encodeURIComponent(weekEnd)}` : "";
    return request<WrappedDigest>(`/api/wrapped/weekly/regenerate${qs}`, { method: "POST" });
  },
  regenerateMonthlyWrapped: (month?: string) => {
    const qs = month ? `?month=${encodeURIComponent(month)}` : "";
    return request<WrappedDigest>(`/api/wrapped/monthly/regenerate${qs}`, { method: "POST" });
  },

  // Weather
  getWeather: (zip: string) => request<WeatherForecast>(`/api/weather/${encodeURIComponent(zip)}`),

  // Time logs (TaskAllocations + Reimbursements)
  getCustomersToLog: (employeeId: string) =>
    request<{ unlogged: UnloggedJob[]; all_customers: SearchableCustomer[] }>(
      `/api/time-logs/customers-to-log?employee_id=${encodeURIComponent(employeeId)}`,
    ),
  getDayLog: (employeeId: string, workDate: string) =>
    request<DayLog>(`/api/time-logs/employees/${employeeId}/day?work_date=${encodeURIComponent(workDate)}`),
  createAllocation: (body: AllocationBody) =>
    request<TaskAllocationRow>("/api/time-logs/allocations", { method: "POST", body: JSON.stringify(body) }),
  updateAllocation: (id: string, body: Partial<AllocationBody>) =>
    request<TaskAllocationRow>(`/api/time-logs/allocations/${id}`, { method: "PUT", body: JSON.stringify(body) }),
  deleteAllocation: (id: string) =>
    request<{ status: string }>(`/api/time-logs/allocations/${id}`, { method: "DELETE" }),
  listTaskNames: () =>
    request<{ names: { name: string; count: number }[] }>("/api/time-logs/task-names"),
  uploadReimbursement: async (form: FormData) => {
    const res = await fetch(`${BASE}/api/time-logs/reimbursements`, {
      method: "POST",
      headers: { Authorization: `Bearer ${getToken()}` },
      body: form,
    });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || "Failed to upload reimbursement");
    return res.json() as Promise<ReimbursementRow>;
  },
  listReimbursements: (params: { employee_id?: string; lead_id?: string; status?: string } = {}) => {
    const qs = new URLSearchParams();
    if (params.employee_id) qs.set("employee_id", params.employee_id);
    if (params.lead_id) qs.set("lead_id", params.lead_id);
    if (params.status) qs.set("status", params.status);
    return request<{ reimbursements: ReimbursementRow[] }>(`/api/time-logs/reimbursements${qs.toString() ? "?" + qs : ""}`);
  },
  updateReimbursement: (id: string, body: { amount?: number; description?: string; notes?: string; status?: "pending" | "approved" | "rejected" }) =>
    request<ReimbursementRow>(`/api/time-logs/reimbursements/${id}`, { method: "PUT", body: JSON.stringify(body) }),
  deleteReimbursement: (id: string) =>
    request<{ status: string }>(`/api/time-logs/reimbursements/${id}`, { method: "DELETE" }),
  getReceiptUrl: (id: string) => `${BASE}/api/time-logs/reimbursements/${id}/receipt`,
  getLeadTimeLogs: (leadId: string) =>
    request<{
      allocations: (TaskAllocationRow & { employee_name: string })[];
      reimbursements: (ReimbursementRow & { employee_name: string })[];
      total_hours: number;
      total_reimbursements: number;
      pending_reimbursements: number;
    }>(`/api/leads/${leadId}/time-logs`),

  // Estimate delays (24h alert)
  listOpenDelays: () =>
    request<{ delays: EstimateDelayRow[]; preset_reasons: string[] }>("/api/estimate-delays/open"),
  getLeadDelay: (leadId: string) =>
    request<{ delay: EstimateDelayRow | null; preset_reasons?: string[] }>(`/api/leads/${leadId}/estimate-delay`),
  setDelayReason: (leadId: string, body: { reason_code: string; reason_other_text?: string }) =>
    request<EstimateDelayRow>(
      `/api/leads/${leadId}/estimate-delay/reason`,
      { method: "POST", body: JSON.stringify(body) },
    ),
  clearDelayBadge: (leadId: string) =>
    request<{ status: string }>(`/api/leads/${leadId}/estimate-delay/clear`, { method: "POST" }),

  // Operator AI — Diagnosis Feed (admin-only)
  listAIThoughts: (params?: { status?: string; source?: string; limit?: number }) => {
    const qs = new URLSearchParams();
    if (params?.status) qs.set("status", params.status);
    if (params?.source) qs.set("source", params.source);
    if (params?.limit) qs.set("limit", String(params.limit));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return request<{ thoughts: AIThought[]; active_count: number }>(`/api/operator/thoughts${suffix}`);
  },
  getAIThought: (id: string) => request<AIThought>(`/api/operator/thoughts/${id}`),
  approveAIThought: (id: string, note?: string) =>
    request<{ status: string; result: unknown; error?: string }>(`/api/operator/thoughts/${id}/approve`, {
      method: "POST",
      body: JSON.stringify({ note: note || "" }),
    }),
  dismissAIThought: (id: string, note?: string) =>
    request<{ status: string }>(`/api/operator/thoughts/${id}/dismiss`, {
      method: "POST",
      body: JSON.stringify({ note: note || "" }),
    }),
  snoozeAIThought: (id: string, until: string) =>
    request<{ status: string; until: string }>(`/api/operator/thoughts/${id}/snooze`, {
      method: "POST",
      body: JSON.stringify({ until }),
    }),
  dropTestAIThought: (body: { title: string; summary: string; severity: string; category: string }) =>
    request<{ id: string }>(`/api/operator/thoughts/_test`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  // Follow-up Engine — admin-only
  getFollowupConfig: () => request<FollowUpConfig>("/api/followups/config"),
  fencePhotoCustomers: () => request<{ customers: PhotoCustomer[] }>("/api/fence-photos/customers"),
  fencePhotoCustomer: (leadId: string) => request<PhotoCustomerDetail>(`/api/fence-photos/customers/${leadId}`),
  getBoardOverlap: (refresh = false) =>
    request<BoardOverlap>(`/api/followups/board-overlap${refresh ? "?refresh=true" : ""}`),
  updateFollowupConfig: (body: Partial<FollowUpConfig>) =>
    request<FollowUpConfig>("/api/followups/config", { method: "PUT", body: JSON.stringify(body) }),
  listFollowupSequences: () =>
    request<{ sequences: FollowUpSequence[] }>("/api/followups/sequences"),
  getFollowupSequence: (id: string) =>
    request<{ sequence: FollowUpSequence; steps: FollowUpStep[] }>(`/api/followups/sequences/${id}`),
  createFollowupSequence: (body: { name: string; description?: string; trigger_event?: string; pause_on_events?: string }) =>
    request<FollowUpSequence>("/api/followups/sequences", { method: "POST", body: JSON.stringify(body) }),
  updateFollowupSequence: (id: string, body: { name: string; description?: string; trigger_event?: string; pause_on_events?: string }) =>
    request<FollowUpSequence>(`/api/followups/sequences/${id}`, { method: "PUT", body: JSON.stringify(body) }),
  toggleFollowupSequence: (id: string) =>
    request<{ id: string; active: boolean }>(`/api/followups/sequences/${id}/toggle`, { method: "POST" }),
  deleteFollowupSequence: (id: string) =>
    request<{ status: string }>(`/api/followups/sequences/${id}`, { method: "DELETE" }),
  addFollowupStep: (seqId: string, body: { position: number; delay_hours: number; channel: string; message_template: string; use_ai_personalization?: boolean }) =>
    request<FollowUpStep>(`/api/followups/sequences/${seqId}/steps`, { method: "POST", body: JSON.stringify(body) }),
  updateFollowupStep: (stepId: string, body: { position: number; delay_hours: number; channel: string; message_template: string; use_ai_personalization?: boolean }) =>
    request<FollowUpStep>(`/api/followups/steps/${stepId}`, { method: "PUT", body: JSON.stringify(body) }),
  deleteFollowupStep: (stepId: string) =>
    request<{ status: string }>(`/api/followups/steps/${stepId}`, { method: "DELETE" }),
  getFollowupRunsByLead: (leadId: string) =>
    request<{ runs: FollowUpRun[] }>(`/api/followups/runs/by-lead/${leadId}`),
  getFollowupRunEvents: (runId: string) =>
    request<{ events: FollowUpEvent[] }>(`/api/followups/runs/${runId}/events`),
  pauseFollowupRun: (runId: string) =>
    request<FollowUpRun>(`/api/followups/runs/${runId}/pause`, { method: "POST" }),
  resumeFollowupRun: (runId: string) =>
    request<FollowUpRun>(`/api/followups/runs/${runId}/resume`, { method: "POST" }),
  stopFollowupRun: (runId: string) =>
    request<FollowUpRun>(`/api/followups/runs/${runId}/stop`, { method: "POST" }),
  // The Estimate sent card's follow-ups switch (Alan, 2026-12-19).
  getFollowupsSwitch: (leadId: string) =>
    request<FollowupsSwitchState>(`/api/followups/leads/${leadId}/switch`),
  setFollowupsSwitch: (leadId: string, on: boolean) =>
    request<FollowupsSwitchState>(`/api/followups/leads/${leadId}/switch`, {
      method: "POST", body: JSON.stringify({ on }),
    }),
  startFollowupTestRun: (body: { sequence_id: string; lead_id?: string }) =>
    request<{ run_id: string; lead_id: string; lead_name: string; master_on: boolean; hint: string }>("/api/followups/test-run", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  startSequenceOnLead: (leadId: string, sequenceId: string) =>
    request<{ run_id: string; master_on: boolean }>(`/api/followups/leads/${leadId}/start-sequence`, {
      method: "POST",
      body: JSON.stringify({ sequence_id: sequenceId }),
    }),
  sendFollowupNow: (runId: string) =>
    request<FollowUpRun>(`/api/followups/runs/${runId}/send-now`, { method: "POST" }),
  skipFollowupStep: (runId: string) =>
    request<FollowUpRun>(`/api/followups/runs/${runId}/skip-step`, { method: "POST" }),
  clearLeadDoNotContact: (leadId: string) =>
    request<{ status: string; do_not_contact: boolean }>(`/api/followups/leads/${leadId}/clear-dnc`, { method: "POST" }),
  compileSequenceInstruction: (seqId: string, instruction: string) =>
    request<{ current: SequencePlan; proposed: SequencePlan; diff: SequenceDiffEntry[] }>(
      `/api/followups/sequences/${seqId}/compile`,
      { method: "POST", body: JSON.stringify({ instruction }) },
    ),
  applySequencePlan: (seqId: string, plan: SequencePlan) =>
    request<{ sequence: FollowUpSequence; step_count: number }>(
      `/api/followups/sequences/${seqId}/apply-plan`,
      { method: "POST", body: JSON.stringify({ plan }) },
    ),

  // Internal value dashboard (fragned only)
  getInternalDashboard: (range: InternalRange) =>
    request<InternalDashboard>(`/api/internal/dashboard?range=${range}`),
  getInternalBaselines: () =>
    request<InternalBaselines>(`/api/internal/baselines`),
  setInternalBaselines: (body: Partial<InternalBaselines>) =>
    request<InternalBaselines>(`/api/internal/baselines`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),

  // Voice sales training simulator
  listTrainingPersonas: () =>
    request<{
      curated: TrainingPersona[];
      bank: TrainingPersona[];
      moods: TrainingMood[];
      tts_configured: boolean;
    }>(`/api/training/personas`),
  seedTrainingPersonaBank: (count: number) =>
    request<{ created: number; skipped: number; errors: string[] }>(
      `/api/training/personas/seed-from-db`,
      { method: "POST", body: JSON.stringify({ count }) },
    ),
  createTrainingSession: (persona_id: string, mood?: string) =>
    request<{ id: string; ws_path: string; persona: TrainingPersona; tts_configured: boolean }>(
      `/api/training/session`,
      { method: "POST", body: JSON.stringify({ persona_id, mood: mood || "" }) },
    ),
  // Real-lead simulator — builds a fresh persona from a specific real lead
  createTrainingSessionFromLead: (lead_id: string, mood?: string) =>
    request<{ id: string; ws_path: string; persona: TrainingPersona; tts_configured: boolean }>(
      `/api/training/session/from-lead`,
      { method: "POST", body: JSON.stringify({ lead_id, mood: mood || "" }) },
    ),
  // Hard-mode call — random challenging customer who'll grill the rep
  createGrillTrainingSession: () =>
    request<{ id: string; ws_path: string; persona: TrainingPersona; tts_configured: boolean }>(
      `/api/training/session/grill`,
      { method: "POST" },
    ),
  // Spitfire drill — coach runs through the full ~130-question bank
  // back-to-back, no evaluation. Just for answer practice + listen-back.
  createSpitfireTrainingSession: () =>
    request<{ id: string; ws_path: string; persona: TrainingPersona; tts_configured: boolean }>(
      `/api/training/session/spitfire`,
      { method: "POST" },
    ),
  getRandomTrainingLead: () =>
    request<{ lead_id: string; name: string; address: string }>(`/api/training/random-lead`),

  // Coaching-note + baseline endpoints (corvette sandwich + Alan baseline)
  getTrainingCoachingNotes: () =>
    request<{ items: TrainingCoachingNote[] }>(`/api/training/coaching-notes`),
  toggleTrainingCoachingNote: (noteId: string) =>
    request<TrainingCoachingNote>(
      `/api/training/coaching-notes/${noteId}/toggle`,
      { method: "POST" },
    ),
  getTrainingBaselineStatus: () =>
    request<{
      exists: boolean;
      session_id?: string;
      captured_at?: string;
      turns?: number;
      duration_seconds?: number;
    }>(`/api/training/baseline-status`),

  // Exterior painting AI estimate
  issueExteriorCaptureLink: (leadId: string) =>
    request<{ token: string; url: string }>(
      `/api/leads/${leadId}/exterior/capture-link`,
      { method: "POST" },
    ),
  issueExteriorCaptureLinkAndSendSms: (leadId: string) =>
    request<{ token: string; url: string; sent: boolean; body: string }>(
      `/api/leads/${leadId}/exterior/capture-link/send-sms`,
      { method: "POST" },
    ),
  cancelExteriorCaptureLink: (leadId: string) =>
    request<{
      ok: boolean;
      had_token: boolean;
      photos_attempted: number;
      photos_removed: number;
      canceled_by: string;
    }>(`/api/leads/${leadId}/exterior/cancel-link`, { method: "POST" }),
  deleteExteriorPhoto: (leadId: string, photoId: string) =>
    request<{ photos: ExteriorPhoto[] }>(
      `/api/leads/${leadId}/exterior/photos/${photoId}`,
      { method: "DELETE" },
    ),
  runExteriorEstimate: (leadId: string) =>
    request<ExteriorEstimate>(`/api/leads/${leadId}/exterior/run-estimate`, {
      method: "POST",
    }),
  updateExteriorOverrides: (leadId: string, body: Partial<ExteriorOverrides>) =>
    request<ExteriorEstimate>(`/api/leads/${leadId}/exterior/estimate`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  getExteriorCaptureInfo: (token: string) =>
    request<ExteriorCaptureInfo>(`/api/exterior/capture/${token}/info`),
  submitExteriorCapture: (token: string, note?: string) =>
    request<{ ok: boolean }>(`/api/exterior/capture/${token}/submit`, {
      method: "POST",
      body: JSON.stringify({ note: note || "" }),
    }),
  endTrainingSession: (id: string) =>
    request<TrainingSessionRecord>(`/api/training/session/${id}/end`, { method: "POST" }),
  // ── VA training course (modules: video, steps, checklist, quiz) ──
  listCourse: () => request<{ modules: CourseModuleRow[]; is_admin: boolean }>(`/api/training-course`),
  getCourseModule: (id: string) => request<CourseModule>(`/api/training-course/${id}`),
  createCourseModule: (body: Partial<CourseModuleEdit>) =>
    request<CourseModule>(`/api/training-course`, { method: "POST", body: JSON.stringify(body) }),
  saveCourseModule: (id: string, body: Partial<CourseModuleEdit>) =>
    request<CourseModule>(`/api/training-course/${id}`, { method: "PUT", body: JSON.stringify(body) }),
  moveCourseModule: (id: string, direction: number) =>
    request<{ ok: boolean }>(`/api/training-course/${id}/move`, { method: "POST", body: JSON.stringify({ direction }) }),
  draftCourseModule: (id: string, transcript: string) =>
    request<CourseDraft>(`/api/training-course/${id}/draft`, { method: "POST", body: JSON.stringify({ transcript }) }),
  saveCourseProgress: (id: string, body: { watched?: boolean; checked?: number[]; answers?: number[] }) =>
    request<{ progress: CourseProgress; quiz_result: { score: number; wrong: number[] } | null }>(
      `/api/training-course/${id}/progress`, { method: "POST", body: JSON.stringify(body) }),
  courseTeam: () => request<{ total: number; people: { user: string; done: number; last: string }[] }>(`/api/training-course/team`),
  listTrainingSessions: () =>
    request<{ items: TrainingSessionRecord[] }>(`/api/training/sessions`),
  getTrainingSession: (id: string) =>
    request<TrainingSessionRecord>(`/api/training/sessions/${id}`),

  // Customer upsell brief — Claude analysis + SMS sends. Lives on
  // the UpsellTab on the lead detail page.
  getUpsellAnalysis: (leadId: string) =>
    request<UpsellAnalysis>(`/api/leads/${leadId}/upsell-analysis`),
  sendReviewSms: (leadId: string) =>
    request<{ ok: boolean; message_sent: string }>(
      `/api/leads/${leadId}/upsell/send-review-sms`,
      { method: "POST" },
    ),
  /** Did they leave the Google review? (Alan, 2026-10-31) The mark, whether
   *  they tapped the button, and the reminder he presses himself. */
  reviewState: (leadId: string) => request<GoogleReviewState>(`/api/leads/${leadId}/review`),
  setReviewStatus: (leadId: string, status: GoogleReviewStatus) =>
    request<GoogleReviewState>(`/api/leads/${leadId}/review`, { method: "PUT", body: JSON.stringify({ status }) }),
  sendReviewReminder: (leadId: string, message: string) =>
    request<GoogleReviewState>(`/api/leads/${leadId}/review/remind`, { method: "POST", body: JSON.stringify({ message }) }),
  sendUpsellSms: (leadId: string, message: string) =>
    request<{ ok: boolean; message_sent: string }>(
      `/api/leads/${leadId}/upsell/send-draft-sms`,
      { method: "POST", body: JSON.stringify({ message }) },
    ),

  // Painting Upsell pipeline — one-shot import from the old GHL account
  // plus the kanban + push-to-v2 flow for the dedicated pipeline view.
  // Paste-and-go import: API key passed in the request body, not stored.
  getPaintingUpsellPreview: (apiKey: string) =>
    request<{ count: number; samples: PaintingUpsellSample[]; error: string | null }>(
      "/api/painting-upsell/preview",
      { method: "POST", body: JSON.stringify({ api_key: apiKey }) },
    ),
  runPaintingUpsellImport: (apiKey: string) =>
    request<{ imported: number; skipped: number; errors: string[] }>(
      "/api/painting-upsell/import",
      { method: "POST", body: JSON.stringify({ api_key: apiKey }) },
    ),
  wipePaintingUpsell: () =>
    request<{ deleted_leads: number; deleted_messages: number; deleted_estimates: number }>(
      "/api/painting-upsell/wipe",
      { method: "POST" },
    ),
  // New-account pipeline discovery (one-time setup so push-to-v2 knows
  // where to drop opportunities in the new GHL account).
  listV2Pipelines: () =>
    request<{ pipelines: { id: string; name: string; stages: { id: string; name: string }[] }[] }>(
      "/api/painting-upsell/v2-pipelines",
    ),
  getPaintingUpsellV2Config: () =>
    request<{ pipeline_id: string; new_stage_id: string; configured: boolean }>(
      "/api/painting-upsell/v2-config",
    ),
  savePaintingUpsellV2Config: (pipelineId: string, newStageId: string) =>
    request<{ pipeline_id: string; new_stage_id: string; configured: boolean }>(
      "/api/painting-upsell/v2-config",
      { method: "PUT", body: JSON.stringify({ pipeline_id: pipelineId, new_stage_id: newStageId }) },
    ),
  getPaintingUpsellStages: () =>
    request<{ stages: PaintingUpsellStage[] }>("/api/painting-upsell/stages"),
  listPaintingUpsellLeads: () =>
    request<{ stages: PaintingUpsellStage[]; leads: LeadDetail[] }>(
      "/api/painting-upsell/leads",
    ),
  movePaintingUpsellStage: (leadId: string, stageId: string) =>
    request<LeadDetail>(`/api/painting-upsell/leads/${leadId}/stage`, {
      method: "PUT",
      body: JSON.stringify({ stage_id: stageId }),
    }),
  pushPaintingUpsellToV2: (leadId: string) =>
    request<LeadDetail>(`/api/painting-upsell/leads/${leadId}/push-to-v2-ghl`, {
      method: "POST",
    }),
  pushAllPaintingUpsellToV2: () =>
    request<{
      pushed: number;
      skipped_already_pushed: number;
      failures: { lead_id: string; name: string; error: string }[];
    }>(`/api/painting-upsell/push-all-to-v2-ghl`, { method: "POST" }),

  // ── Crew App — public crew page (token-keyed, no auth) ──
  getCrewToday: (token: string) => request<CrewToday>(`/api/crew-app/${token}/today`),
  crewStartDay: (token: string) => request<{ status: string; open_segment: CrewSegment }>(`/api/crew-app/${token}/start-day`, { method: "POST" }),
  crewArrive: (token: string, jobTaskId: string) =>
    request<{ status: string; open_segment: CrewSegment; task: CrewTask }>(`/api/crew-app/${token}/arrive`, { method: "POST", body: JSON.stringify({ job_task_id: jobTaskId }) }),
  crewWrappingUp: (token: string, jobTaskId: string) =>
    request<{ status: string; wrapping_up_at: string }>(`/api/crew-app/${token}/wrapping-up`, { method: "POST", body: JSON.stringify({ job_task_id: jobTaskId }) }),
  crewFinish: (token: string, body: { job_task_id: string; outcome: "done" | "rain" | "other"; gallons?: number; stain_color?: string; progress_note?: string }) =>
    request<{ status: string; task: CrewTask; open_segment: CrewSegment | null }>(`/api/crew-app/${token}/finish`, { method: "POST", body: JSON.stringify(body) }),
  crewEndDay: (token: string) => request<{ status: string; segments_closed: number }>(`/api/crew-app/${token}/end-day`, { method: "POST" }),

  // ── Crew App — PM board + reports (staff) ──
  getCrewBoard: (weekStart?: string) => request<CrewBoard>(`/api/crew-app/board${weekStart ? `?week_start=${weekStart}` : ""}`),
  // Project Manager HQ — job-centric board (job-level crew + per-task assignments).
  getPmBoard: (start?: string, end?: string) =>
    request<PmBoard>(`/api/crew-app/pm-board${start || end ? `?start=${start || ""}&end=${end || ""}` : ""}`),
  // PM edits to a job's field details (color/sides/additional info/gallons).
  updateJobDetails: (jobId: string, body: { color_choice?: string; fence_sides_override?: string; additional_sides_text?: string; color_gallons?: Record<string, number>; stain_gallons_used?: number; bleach_gallons?: number }) =>
    request<{ id: string; color_choice: string; fence_sides_override: string; additional_sides_text: string; color_gallons: Record<string, number>; stain_gallons_used: number; bleach_gallons: number }>(
      `/api/crew-app/jobs/${jobId}/details`, { method: "PUT", body: JSON.stringify(body) },
    ),
  genCrewToken: (employeeId: string) => request<{ employee_id: string; crew_token: string; path: string }>(`/api/crew-app/employees/${employeeId}/crew-token`, { method: "POST" }),
  createCrewTask: (body: { scheduled_job_id: string; task_type: string; budgeted_hours?: number }) =>
    request<CrewTask>(`/api/crew-app/tasks`, { method: "POST", body: JSON.stringify(body) }),
  createCrewDefaultTasks: (scheduledJobId: string) =>
    request<{ status: string }>(`/api/crew-app/jobs/${scheduledJobId}/default-tasks`, { method: "POST" }),
  updateCrewTask: (taskId: string, body: { budgeted_hours?: number; task_type?: string; status?: string; progress_note?: string }) =>
    request<CrewTask>(`/api/crew-app/tasks/${taskId}`, { method: "PUT", body: JSON.stringify(body) }),
  deleteCrewTask: (taskId: string) => request<{ status: string }>(`/api/crew-app/tasks/${taskId}`, { method: "DELETE" }),
  upsertCrewAssignment: (body: { job_task_id: string; employee_id: string; work_date: string; is_backup?: boolean; sort_order?: number; exclusive?: boolean }) =>
    request<CrewAssignmentRow>(`/api/crew-app/assignments`, { method: "PUT", body: JSON.stringify(body) }),
  /** Move a step's whole crew to a different working day. Never touches the
   * customer's calendar invite — cleaning and staining routinely happen on
   * days the customer never sees. */
  setTaskWorkDate: (taskId: string, workDate: string) =>
    request<{ status: string; work_date: string; moved: number }>(
      `/api/crew-app/tasks/${taskId}/work-date`,
      { method: "PUT", body: JSON.stringify({ work_date: workDate }) },
    ),
  deleteCrewAssignment: (id: string) => request<{ status: string }>(`/api/crew-app/assignments/${id}`, { method: "DELETE" }),
  crewShiftDay: (date: string) => request<{ status: string; moved_to: string; moved: number; promoted: number }>(`/api/crew-app/board/shift-day`, { method: "POST", body: JSON.stringify({ date }) }),
  getCrewStats: (start?: string, end?: string) => request<CrewStats>(`/api/crew-app/stats${start || end ? `?start=${start || ""}&end=${end || ""}` : ""}`),

  // --- Contacts (mirror of the GHL contact list) ---
  /** Admin only. Deletes the contact in GHL (its conversations and
   *  opportunities go with it there), then archives the lead here. */
  deleteContact: (contactRowId: string) =>
    request<{ ok: boolean; lead_archived: boolean }>(`/api/contacts/${contactRowId}`, { method: "DELETE" }),
  listContacts: (params: {
    q?: string; estimate?: "sent" | "not_sent"; has_lead?: boolean;
    /** Leave out the June 2026 fence-company outreach batch. */
    customers_only?: boolean;
    /** intake — newest form fill first (default) | added — GHL's own order */
    sort?: "intake" | "added";
    /** Whose contacts: Sterling's (default) or A&T's Pressure Washing. */
    account?: "sterling" | "at";
    /** A&T's only: fence staining or pressure washing. */
    service?: "fence" | "pressure";
    limit?: number; offset?: number;
  } = {}) => {
    const qs = new URLSearchParams();
    if (params.account) qs.set("account", params.account);
    if (params.service) qs.set("service", params.service);
    if (params.q) qs.set("q", params.q);
    if (params.estimate) qs.set("estimate", params.estimate);
    if (params.sort) qs.set("sort", params.sort);
    if (params.has_lead !== undefined) qs.set("has_lead", String(params.has_lead));
    if (params.customers_only) qs.set("customers_only", "true");
    qs.set("limit", String(params.limit ?? 100));
    qs.set("offset", String(params.offset ?? 0));
    return request<ContactPage>(`/api/contacts?${qs.toString()}`);
  },
  /** Pull one customer's texts and calls from GHL right now, instead of
   *  waiting out the poller rotation (median ~2h). Returns fresh tallies. */
  refreshContactHistory: (leadId: string) =>
    request<{
      lead_id: string;
      new_messages: number;
      new_recordings: number;
      errors: string[];
      conversation_count: number;
      voicemail_count: number;
      attempt_count: number;
    }>(`/api/contacts/${leadId}/refresh`, { method: "POST" }),
  /** Multipart, so it bypasses request() and its JSON content-type. */
  uploadCompanyCamPhoto: async (
    leadId: string,
    file: File,
    opts: { section: string; side?: string; note?: string; isDamage?: boolean; takenAt?: string; timeTyped?: boolean; signal?: AbortSignal },
  ) => {
    const fd = new FormData();
    fd.append("taken_at", opts.takenAt || "");
    if (opts.timeTyped) fd.append("time_typed", "true");
    fd.append("file", file);
    fd.append("section", opts.section);
    fd.append("side", opts.side || "");
    fd.append("note", opts.note || "");
    fd.append("is_damage", opts.isDamage ? "true" : "false");
    const token = getToken();
    const res = await fetch(`${BASE}/api/company-cam/${leadId}/photos`, {
      method: "POST",
      body: fd,
      signal: opts.signal,
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) throw new Error((await res.text()) || "Photo upload failed");
    // A live before photo is the check-in: note where the phone is (2026-11-28).
    if (!opts.timeTyped && opts.section.endsWith("_before")) sendCrewLocation(leadId, "arrive", token);
    return res.json() as Promise<CompanyCamPhoto>;
  },
  /** Fetch a non-Storage Company Cam photo as a blob url.
   *
   *  An <img src> sends no Authorization header and the backend reads no
   *  cookie, so pointing an <img> straight at the image endpoint 401s and
   *  renders broken — which is exactly why the imported fence-scope drawing
   *  showed a caption and no picture. Same approach as the measurement
   *  photos. Storage-backed photos are public CDN urls and need none of
   *  this. */
  fetchCompanyCamPhotoUrl: async (leadId: string, photoId: string, size: "image" | "thumb" = "image") => {
    const token = getToken();
    const res = await fetch(`${BASE}/api/company-cam/${leadId}/photos/${photoId}/${size}`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) return null;
    return URL.createObjectURL(await res.blob());
  },
  /** Every picture we already hold for the customer (scope drawings, drone
   *  views, Measure & capture), to drop into a section. */
  getCompanyCamLibrary: (leadId: string) =>
    request<{ key: string; label: string; group: string }[]>(`/api/company-cam/${leadId}/library`),
  fetchCompanyCamLibraryImage: async (leadId: string, key: string) => {
    const token = getToken();
    const res = await fetch(`${BASE}/api/company-cam/${leadId}/library/image?key=${encodeURIComponent(key)}`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) return null;
    return URL.createObjectURL(await res.blob());
  },
  addCompanyCamFromLibrary: (leadId: string, key: string, section: string) =>
    request<CompanyCamPhoto>(`/api/company-cam/${leadId}/photos/from-library`, { method: "POST", body: JSON.stringify({ key, section }) }),
  /** The coverage file: sq ft a gallon per stain, wood, fence age, prior stain. */
  getStainCoverage: () => request<StainCoverageFile>("/api/stain-coverage"),
  /** The crew's Company Cam list: booked customers, or a search. No prices. */
  // PM HQ (Alan, 2026-10-18): the project manager's job calendar.
  getPmHqCalendar: (start: string, end: string) =>
    request<{ days: PmDay[]; fixes: FixJob[]; crew_options: { username: string; name: string }[]; pw_options?: { key: string; label: string }[]; can_edit: boolean; today: string;
              availability?: Record<string, Record<string, PmOff>>; needs_day?: PmNeedsDay[] }>(
      `/api/pm-hq/calendar?start=${start}&end=${end}`),
  getPmHqToday: () => request<{ today: string; jobs: PmTodayJob[]; fixes: FixJob[] }>(`/api/pm-hq/today`),
  // Jobs to fix (Alan, 2026-10-27): the go-backs beside the calendar.
  pmHqFixAdd: (b: { lead_id?: string; name?: string; description: string; date?: string; username?: string }) =>
    request<FixJob>(`/api/pm-hq/fixes`, { method: "POST", body: JSON.stringify(b) }),
  pmHqFixUpdate: (id: string, patch: { description?: string; date?: string; username?: string; done?: boolean; lead_id?: string; name?: string }) =>
    request<FixJob>(`/api/pm-hq/fixes/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(patch) }),
  pmHqFixDelete: (id: string) =>
    request<{ ok: boolean }>(`/api/pm-hq/fixes/${encodeURIComponent(id)}`, { method: "DELETE" }),
  getPmHqPast: () => request<PmPastJob[]>(`/api/pm-hq/past`),
  pmHqAssign: (b: { lead_id: string; date: string; username: string; task: CrewDayTask; helper?: boolean }) =>
    request<{ ok: boolean }>(`/api/pm-hq/assign`, { method: "POST", body: JSON.stringify(b) }),
  pmHqOrder: (date: string, lead_ids: string[], username = "") =>
    request<{ ok: boolean }>(`/api/pm-hq/order`, { method: "POST", body: JSON.stringify({ date, lead_ids, username }) }),
  pmHqMove: (b: { lead_id: string; username: string; task: string; from_date: string; to_date: string }) =>
    request<{ ok: boolean; moved: number }>(`/api/pm-hq/move`, { method: "POST", body: JSON.stringify(b) }),
  // The week map under the calendar (Alan, 2026-10-25).
  getPmHqMap: (start: string, end: string) =>
    request<{ pins: PmMapPin[]; can_edit: boolean }>(`/api/pm-hq/map?start=${start}&end=${end}`),
  pmHqMapAdd: (lead_id: string) =>
    request<{ ok: boolean }>(`/api/pm-hq/map/pins`, { method: "POST", body: JSON.stringify({ lead_id }) }),
  pmHqMapRemove: (lead_id: string) =>
    request<{ ok: boolean }>(`/api/pm-hq/map/pins/${encodeURIComponent(lead_id)}`, { method: "DELETE" }),
  /** Take any pin off one week's map (start = that Monday), or put it back. */
  pmHqMapHide: (lead_id: string, start: string, hidden = true) =>
    request<{ ok: boolean }>(`/api/pm-hq/map/hide`, { method: "POST", body: JSON.stringify({ lead_id, start, hidden }) }),
  // What to buy for the coming days (Alan, 2026-10-26).
  getPmHqShopping: (start = "", end = "") =>
    request<PmShopping>(`/api/pm-hq/shopping?start=${start}&end=${end}`),
  pmHqShoppingHave: (b: { lead_id: string; key: string; label: string; have: boolean }) =>
    request<{ ok: boolean }>(`/api/pm-hq/shopping/have`, { method: "POST", body: JSON.stringify(b) }),
  /** Alan's yes/no question to one person, shown big the next time they open the dashboard (2026-11-01). */
  getStaffQuestion: () =>
    request<{ question: { id: string; question: string } | null }>(`/api/staff-question`),
  answerStaffQuestion: (b: { id: string; answer: "yes" | "no"; note: string }) =>
    request<{ ok: boolean }>(`/api/staff-question/answer`, { method: "POST", body: JSON.stringify(b) }),
  /** Friday's "How did the week go?" (Alan, 2026-10-28): this person's card for the week. */
  getWeekCheckin: () =>
    request<{ week_ending: string; due: boolean; truck: boolean; truck_items: string[]; questions: { key: WeekCheckinKey; text: string }[]; mine: WeekCheckin | null }>(`/api/my-schedule/week-checkin`),
  sendWeekCheckin: (b: { lost: string; customer_said: string; improve: string; truck?: Record<string, "ok" | "needs"> }) =>
    request<{ ok: boolean; mine: WeekCheckin }>(`/api/my-schedule/week-checkin`, { method: "POST", body: JSON.stringify(b) }),
  /** Every Friday answer, newest week first (office only). */
  getWeekCheckins: (weeks = 8) =>
    request<{ checkins: WeekCheckin[]; questions: { key: WeekCheckinKey; text: string }[]; truck_items: string[] }>(`/api/pm-hq/week-checkins?weeks=${weeks}`),
  pmHqUnassign: (b: { lead_id: string; date: string; username: string; task: string }) =>
    request<{ ok: boolean }>(`/api/pm-hq/unassign`, { method: "POST", body: JSON.stringify(b) }),
  getCompanyCamJobs: (q = "") =>
    request<{ lead_id: string; name: string; address: string; date: string; task?: string; order?: number; pay_type?: CrewPay["pay_type"]; pay?: number;
      pay_extra?: number; pay_extra_label?: string; pay_extra_earned?: boolean;
      task_id?: string; task_note?: string; task_done?: boolean }[]>(`/api/company-cam-jobs?q=${encodeURIComponent(q)}`),
  /** A crew stop that isn't a customer (Inventory, 2026-12-13): mark it done / not done. */
  crewTaskDone: (taskId: string) =>
    request<{ id: string; done_at: string }>(`/api/crew-tasks/${taskId}/done`, { method: "POST" }),
  getCompanyCam: (leadId: string) =>
    request<CompanyCamPayload>(`/api/company-cam/${leadId}`),
  /** Save the runs, and/or verify the measurements / confirm the finish. */
  saveJobRuns: (leadId: string, body: { runs?: JobRun[]; verify?: boolean; confirm_finish?: boolean }) =>
    request<{ runs: JobRunsPayload; job: CompanyCamJob }>(`/api/company-cam/${leadId}/runs`, { method: "PUT", body: JSON.stringify(body) }),
  /** Every change to anyone's pay on this job, newest first (office only). */
  getCrewPayHistory: (leadId: string) =>
    request<{ history: CrewPayHistoryRow[] }>(`/api/company-cam/${leadId}/pay-history`),
  /** One worker's (or everyone's) pay changes by the day worked (office only). */
  getPmPayHistory: (q: { username?: string; start?: string; end?: string }) =>
    request<{ history: CrewPayHistoryRow[] }>(`/api/pm-hq/pay-history?username=${encodeURIComponent(q.username || "")}&start=${q.start || ""}&end=${q.end || ""}`),
  updateCompanyCam: (
    leadId: string,
    patch: Partial<CompanyCamJob> & {
      /** What's being washed, with a note each; a label not on the list becomes a typed service. */
      pw_items?: { key?: string; label: string; note?: string }[];
      upsells?: string[];
      pickets_marked?: boolean;
      extras_confirmed?: boolean;
      fence_sides?: string[];
      neighbor_send?: boolean;
      crew?: CrewEntry[];
      crew_pay?: { username: string; date?: string; task?: CrewDayTask } & CrewPay;
      recalc_gallons?: boolean;
      color_plan?: ColorPlanRow[];
      cleaner_checklist?: string[];
      stainer_checklist?: string[];
    },
  ) =>
    request<{ job: CompanyCamJob; blockers: string[]; estimate_sides?: string[]; crew_pay?: Record<string, CrewPay>;
              pw_mode?: boolean; pw_sections?: CompanyCamSection[] }>(`/api/company-cam/${leadId}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),
  /** Walked it with the customer, or texted them from the crew's own phone. */
  markCompanyCamAlmostDone: (leadId: string, how: "walked" | "texted") =>
    request<{ job: CompanyCamJob }>(`/api/company-cam/${leadId}/almost-done/mark`, { method: "POST", body: JSON.stringify({ how }) }),
  markCompanyCamColorShown: (leadId: string) =>
    request<{ job: CompanyCamJob }>(`/api/company-cam/${leadId}/color-shown`, { method: "POST" }),
  sendCompanyCamAlmostDone: (leadId: string, message?: string) =>
    request<{ ok: boolean; message: string; job: CompanyCamJob }>(
      `/api/company-cam/${leadId}/almost-done`,
      { method: "POST", body: JSON.stringify({ message: message || null }) }),
  resetCompanyCamAlmostDone: (leadId: string) =>
    request<{ job: CompanyCamJob }>(`/api/company-cam/${leadId}/almost-done/reset`, { method: "POST" }),
  /** Office: mark a job HOA / commercial (the short card) or a house job. */
  setHoaCard: (leadId: string, on: boolean) =>
    request<{ hoa_card: boolean }>(`/api/company-cam/${leadId}/hoa-card`, { method: "POST", body: JSON.stringify({ on }) }),
  /** `how` is required on a pressure-washing job: how the customer signed off. */
  markCompanyCamDone: (leadId: string, how?: PwFinishHow) =>
    request<{ job: CompanyCamJob; blockers: string[] }>(`/api/company-cam/${leadId}/done`,
      how ? { method: "POST", body: JSON.stringify({ how }) } : { method: "POST" }),
  /** The hours a worker logs at the end of the day (2026-11-02). */
  /** photo_times: their first and last job photo each day, to fill in the form (2026-11-02). */
  getMyHours: () => request<{ today: string; back_days: number; entries: HoursEntry[]; photo_times?: Record<string, { first: string; last: string }>;
    /** Their pay week (2026-11-02): only it can be changed. pay_day: Monday = 0. */
    week_start?: string; week_end?: string; pay_day?: number }>("/api/my-hours"),
  saveMyHours: (day: string, b: { start: string; end: string; note: string }) =>
    request<HoursEntry>(`/api/my-hours/${day}`, { method: "PUT", body: JSON.stringify(b) }),
  getCrewHours: (start = "", end = "") =>
    request<{ start: string; end: string; entries: HoursEntry[]; totals: { name: string; hours: number }[];
      /** Days with job photos but no hours logged: first and last photo, Houston "HH:MM". */
      missing?: { username: string; name: string; date: string; first: string; last: string }[];
      /** Flat pays on the crew list, per worker per day (2026-11-05). */
      flat?: { username: string; name: string; date: string; total: number; lines: { job: string; task: string; pay: number }[] }[];
      /** Each worker's pay day: "sat", "sun", "tue"… */
      pay_days?: Record<string, string>;
      /** What each worker is owed this week: hours × rate, flat pay, receipts (2026-11-07). */
      owed?: { username: string; name: string; hours: number; hours_in_flat: number; hourly_rate: number; hourly_pay: number; flat_pay: number;
        receipts: { id: string; date: string; amount: number; what: string; paid_at: string }[]; receipt_total: number; owed: number;
        /** The office marked this week paid (2026-11-08). Never shown to the crew. */
        paid?: { id: string; amount: number; method: string; paid_on: string } | null }[] }>(
      `/api/crew-hours?start=${start}&end=${end}`),
  /** The office writes down a receipt a worker is owed, marks it paid, or removes it (2026-11-07). */
  addCrewReceipt: (b: { username: string; date: string; amount: number; what: string }) =>
    request<{ id: string }>(`/api/crew-receipts`, { method: "POST", body: JSON.stringify(b) }),
  crewReceiptPaid: (id: string) => request<{ ok: boolean }>(`/api/crew-receipts/${id}/paid`, { method: "POST" }),
  deleteCrewReceipt: (id: string) => request<{ ok: boolean }>(`/api/crew-receipts/${id}`, { method: "DELETE" }),
  /** Mark a worker's week paid, or undo it (2026-11-08). Office only. */
  markWeekPaid: (b: { username: string; week_start: string; week_end: string; amount: number; method: string; paid_on?: string }) =>
    request<{ ok: boolean; id: string }>(`/api/crew-week-paid`, { method: "POST", body: JSON.stringify(b) }),
  unmarkWeekPaid: (id: string) => request<{ ok: boolean }>(`/api/crew-week-paid/${id}`, { method: "DELETE" }),
  /** The worker it's on marks a job to fix done (2026-11-02). */
  myFixDone: (fixId: string, leftAt = "") =>
    request<{ ok: boolean }>(`/api/my-fixes/${fixId}/done`, { method: "POST", body: JSON.stringify({ left_at: leftAt }) }),
  /** A job to fix's "I'm here" and "I'm leaving" photos (2026-11-02). */
  getMyFixPhotos: (fixId: string) =>
    request<{ fix: FixJob; before: CompanyCamPhoto[]; after: CompanyCamPhoto[] }>(`/api/my-fixes/${fixId}/photos`),
  /** A fix photo kept in the database, as a blob url (an <img> sends no token). */
  fetchMyFixImage: async (fixId: string, photoId: string) => {
    const token = getToken();
    const res = await fetch(`${BASE}/api/my-fixes/${fixId}/photos/${photoId}/image`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) return null;
    return URL.createObjectURL(await res.blob());
  },
  uploadMyFixPhoto: async (fixId: string, file: File, which: "before" | "after", takenAt: string, timeTyped = false) => {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("which", which);
    fd.append("taken_at", takenAt || "");
    if (timeTyped) fd.append("time_typed", "true");
    const token = getToken();
    const res = await fetch(`${BASE}/api/my-fixes/${fixId}/photos`, {
      method: "POST", body: fd, headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) throw new Error((await res.text()) || "Photo upload failed");
    return res.json() as Promise<CompanyCamPhoto>;
  },
  /** Each worker's check-in and check-out on a job (2026-11-02). */
  getJobVisits: (leadId: string) => request<JobVisitsPayload>(`/api/company-cam/${leadId}/visits`),
  /** `left_at`: checking out later, the time they left, typed (2026-11-02). */
  leaveJob: (leadId: string, b: { reason: string; note?: string; done?: Record<string, number>; task?: string; left_at?: string }) => {
    // Checking out now (not a time typed in later): note where the phone is.
    if (!b.left_at) sendCrewLocation(leadId, "leave", getToken());
    return request<{ ok: boolean; job_done: boolean }>(`/api/company-cam/${leadId}/visits/leave`, { method: "POST", body: JSON.stringify(b) });
  },
  resetCompanyCamDone: (leadId: string) =>
    request<{ job: CompanyCamJob }>(`/api/company-cam/${leadId}/done/reset`, { method: "POST" }),
  updateCompanyCamPhoto: (leadId: string, photoId: string,
                          patch: { side?: string; note?: string; is_damage?: boolean; customer_hidden?: boolean; customer_shown?: boolean;
                                   /** Fractions of the photo; {} = the whole photo again. */
                                   customer_crop?: { x: number; y: number; w: number; h: number } | Record<string, never> }) =>
    request<CompanyCamPhoto>(`/api/company-cam/${leadId}/photos/${photoId}`, {
      method: "PATCH", body: JSON.stringify(patch),
    }),
  deleteCompanyCamPhoto: (leadId: string, photoId: string) =>
    request<{ ok: boolean }>(`/api/company-cam/${leadId}/photos/${photoId}`, { method: "DELETE" }),
  getContactStats: (account: "sterling" | "at" = "sterling") => request<ContactStats>(`/api/contacts/stats?account=${account}`),
  /** Whether A&T's GHL accounts are connected (their tokens are in Railway). */
  contactAccounts: () => request<{ at_connected: boolean; at_accounts: string[] }>("/api/contacts/accounts"),
  syncContacts: () => request<Record<string, ContactSyncResult>>("/api/contacts/sync", { method: "POST" }),
  // Spam (2026-12-21): review list, delete, keep, scan, automatic switch.
  spamOverview: () => request<SpamOverview>("/api/spam"),
  spamDelete: (ids: string[]) =>
    request<{ results: { id: string; ok: boolean; reason: string }[]; deleted: number }>("/api/spam/delete", {
      method: "POST", body: JSON.stringify({ ids }),
    }),
  spamKeep: (ids: string[]) => request<{ kept: number }>("/api/spam/keep", { method: "POST", body: JSON.stringify({ ids }) }),
  spamScan: (account: "sterling" | "at") =>
    request<{ started: boolean; scan: SpamScanState }>("/api/spam/scan", { method: "POST", body: JSON.stringify({ account }) }),
  spamSwitch: (on: boolean) => request<{ on: boolean }>("/api/spam/switch", { method: "POST", body: JSON.stringify({ on }) }),
};

// --- Contacts ---

export interface ContactRow {
  id: string;
  ghl_contact_id: string;
  /** A&T's rows only. */
  also_sterling?: boolean;
  service?: string;
  ghl_url?: string;
  name: string;
  phone: string;
  email: string;
  address: string;
  source: string;
  tags: string[];
  dnd: boolean;
  date_added: string;
  /** null = in GHL but never a lead, so nothing has ever been sent. */
  lead_id: string | null;
  link_method: string;
  estimate_sent: boolean;
  /** A scheduled send still in flight — counts as sent, but worth showing
   *  differently so "sent" and "going out in ten minutes" stay distinct. */
  estimate_scheduled: boolean;
  /** Queued but still unsent well past its send time: the worker is stalled
   *  and this customer is NOT getting a price until someone looks. */
  estimate_send_overdue: boolean;
  /** Where they are in the journey and what to do next, measured from their
   *  latest form fill (services/next_step.py). Null for a contact with no lead. */
  next_step: { key: string; stage: string; next: string; tone: "hot" | "warm" | "cold" | "off"; journey?: string } | null;
  message_count: number;
  inbound_count: number;
  /** Calls where we actually spoke to someone — a recording whose transcript
   *  is not a voicemail greeting. */
  conversation_count: number;
  /** Rang out to voicemail and the rep left a message. Audio exists, so this
   *  used to be counted as a conversation; 39% of all recordings are these. */
  voicemail_count: number;
  /** Every dial — the union of call ids across messages and recordings, so
   *  it is right whichever poller is further ahead. Subtract talked and
   *  voicemails to get the dials nobody picked up. */
  attempt_count: number;
  /** @deprecated same as conversation_count; kept for deploy skew. */
  call_count: number;
  /** GHL's per-channel SMS block (dndSettings.SMS) and GHL's note on why. */
  dnd_sms: boolean;
  dnd_note: string;
  /** Told us to stop — "stop texting me", tagged by the objection scanner. */
  asked_to_stop: boolean;
  /** Can't be texted on purpose: GHL opt-out on any channel, told us to
   *  stop, or flagged do-not-contact on the lead. */
  opted_out: boolean;
  /** GHL's SMS block is a Twilio error — the number is dead, nobody opted out. */
  texts_bouncing: boolean;
  /** When they last filled the form (falls back to the GHL added date). */
  last_intake_at: string;
  /** How many times they've come in. 2+ means they came back. */
  intake_count: number;
  /** "" when nobody ever made an opportunity card for them. */
  pipeline: string;
  stage: string;
}


// --- Company Cam: the job-site record for one customer ---

export type IdeaLog = { id: string; body: string; stage: string; created_at: string };
export type IdeaRow = { id: string; area: string; title: string; details: string; stage: string; timeframe: string; source: string; sort: number; created_at: string; updated_at: string; logs: IdeaLog[] };
export type IdeaPick = { key: string; label: string };
/** One of David's rules; n is 1-based, added is the Houston date. */
export type DavidRule = { n: number; text: string; added: string };
export type IdeaPatch = { title?: string; details?: string; area?: string; stage?: string; timeframe?: string; source?: string };

export type CallerFields = { name: string; phone: string; email: string; address: string; notes: string };

export interface CompanyCamPhoto {
  id: string;
  section: string;
  seq: number;
  side: string;
  note: string;
  /** Who wrote the note, and when. Empty on a photo with no note. */
  note_by?: string;
  note_at?: string;
  is_damage: boolean;
  /** Left off the customer's job-done page (unticked on the invoice). */
  customer_hidden?: boolean;
  /** Ticked onto the job-done page from outside the after photos. */
  customer_shown?: boolean;
  /** The customer's crop as JSON {x,y,w,h} fractions; "" = the whole photo. */
  customer_crop?: string;
  /** CDN url when Storage is configured, otherwise our own image endpoint. */
  url: string;
  from_storage: boolean;
  uploaded_at: string;
  uploaded_by: string;
  /** When the camera took it (falls back to uploaded_at on older photos). */
  taken_at?: string;
  /** The worker typed the time (photos they forgot, added later). */
  time_typed?: boolean;
}

/** Where the customer is on colour, per area of the fence. A single colour
 *  field can't say "front gates settled, insides still between three". */
/** One objection the scanner found. `timing` is computed from timestamps
 *  against the first estimate send, never by the AI. */
export interface LeadObjectionEntry {
  id: string;
  lead_id: string;
  category: string;
  source: "text" | "call" | string;
  source_id: string;
  line: number | null;
  quote: string;
  said_at: string;
  timing: "before_estimate" | "after_estimate" | string;
  mid_call_send: boolean;
  confidence: "high" | "low" | string;
  created_at: string;
}

export interface ColorPlanRow {
  /** Derived from `sides` on the server ("All insides", "Inside: Front, Left").
   *  Free text only on rows written before the sides map existed. */
  area: string;
  /** "Inside Front"-style names — the same strings as the estimator's fence_sides. */
  sides: string[];
  status: "confirmed" | "choosing" | "not_chosen";
  colors: string[];
  /** Only while status is not_chosen: "browns, nothing reddish". */
  leaning: string;
}

export interface CompanyCamJob {
  lead_id: string;
  /** Brand-new or already clean fence: no cleaning step (Alan, 2026-10-18). */
  no_cleaning?: boolean;
  sqft: number;
  sqft_edited: boolean;
  gallons_needed: number;
  gallons_edited: boolean;
  /** Square feet one gallon covers — shown so the maths is never a mystery. */
  sqft_per_gallon: number;
  package: string;
  color_plan: ColorPlanRow[];
  color: string;
  color_confirmed: boolean;
  color_shown_at: string;
  color_shown_by: string;
  scope_explanation: string;
  cleaning_notes: string;
  staining_notes: string;
  /** The morning briefing from the office: what to pick up and where, what to protect, the gate code. */
  briefing?: string;
  upsells: string[];
  upsell_notes: string;
  /** What actually happened. The gap from the estimates above is the number
   *  worth knowing — for pricing and for the stain inventory. */
  actual_sqft: number;
  stain_gallons_used: number;
  /** Other stains used besides the main one: mixed in, or a different stain on part of the fence. */
  extra_stains?: { stain_id: string; gallons: number }[];
  stain_gallons_bought: number;
  bleach_gallons_used: number;
  /** What the office wants the cleaner to bring. */
  bleach_gallons_to_bring?: number;
  final_color: string;
  /** The stain they went with (a Stain Inventory id), prior stain confirmed
   *  on site ("yes" | "no" | ""), and the wood the cleaner saw. */
  final_stain_id: string; previously_stained: string; wood_type: string;
  /** "walked" | "texted" | "ghl" | "" */
  almost_done_how?: string;
  completed_at?: string;
  completed_by?: string;
  /** "yes" = the chosen stain goes on every side in the scope; "no" = some differ. */
  color_all_sides?: string;
  /** Someone else wants a quote: "none" | "details" | "no_details" | "". */
  neighbor_status?: string; neighbor_sent_at?: string;
  /** Crew on this job, each with a day and a task; the crew sees only jobs they're on. */
  crew?: CrewEntry[];
  /** Repairs set by the office: counts per part, picket wood, post height. */
  repairs?: { counts: Record<string, number>; picket_type: string; post_type: string; prices?: Record<string, number>; mode?: string };
  /** The office's note to the crew about the repairs. */
  repair_notes?: string;
  /** The cleaner agreed the exact pickets with the customer and marked them. */
  pickets_marked_at?: string; pickets_marked_by?: string;
  /** The picket length the cleaner measured on site, feet. 0 = not measured yet. */
  picket_ft?: number;
  /** Extra repairs the customer agreed to on site, and when they said yes. */
  extras?: { counts: Record<string, number>; picket_type: string; post_type: string; prices?: Record<string, number>; mode?: string };
  extras_confirmed_at?: string; extras_confirmed_by?: string;
  measure_feet?: number; measure_height?: number; measure_confirmed_at?: string; measure_confirmed_by?: string;
  cleaner_checklist: string[];
  stainer_checklist: string[];
  neighbor_interested: boolean;
  neighbor_first_name: string;
  neighbor_last_name: string;
  neighbor_phone: string;
  neighbor_project: string;
  neighbor_notes: string;
  almost_done_sent_at: string;
  almost_done_sent_by: string;
  /** Pressure washing (Alan, 2026-10-19): the services the office ticked
   *  (keys of pw_service_options), and how the customer signed off when the
   *  crew tapped "I'm finished". */
  pw_services?: string[];
  /** Services the office typed that aren't on the list: key (x_…) → label. */
  pw_custom?: Record<string, string>;
  /** The office's note per service, for the crew. */
  pw_notes?: Record<string, string>;
  pw_finished_how?: PwFinishHow | "";
  pw_bleach_gallons?: number;
  updated_at: string;
}

export type PwFinishHow = "home_happy" | "called_sent_photos";

export interface CompanyCamSection {
  key: string;
  label: string;
  who: string;
  hint: string;
  wants_damage: boolean;
  /** Washing sections only: which service, and before or after. */
  service?: string;
  phase?: "before" | "after";
  /** The office's note on that service, for the crew ("all the pavers in the back"). */
  note?: string;
}

export interface CompanyCamPayload {
  job: CompanyCamJob;
  /** Pay per person on the job: every line for the office, only your own for crew. */
  crew_pay?: Record<string, CrewPay>;
  sections: CompanyCamSection[];
  photos: Record<string, CompanyCamPhoto[]>;
  upsell_options: { key: string; label: string }[];
  color_statuses: { key: string; label: string; hint: string; wants_colors: number }[];
  color_areas: string[];
  /** What's on the shelf first, then the colours we usually use. */
  color_options: string[];
  /** The sides the customer bought, as the estimator last saved them. */
  estimate_sides: string[];
  cleaner_checklist: { key: string; label: string; hint?: string }[];
  stainer_checklist: { key: string; label: string; hint?: string }[];
  /** The preset "almost done" text, editable before sending. */
  almost_done_default: string;
  /** What the cleaner has to settle on site. Derived, never stored. */
  cleaner_actions: string[];
  /** What still has to happen before the job is properly documented. */
  /** How old the fence is, from the estimate ("6-15 years"); empty if they never said. */
  fence_age?: string;
  /** Square feet a gallon covered on our jobs: all of them, and fences this old. */
  coverage?: CoverageStats;
  /** Sq ft a gallon of bleach cleans, and how much to bring once learned (Alan, 2026-10-19). */
  bleach?: BleachStats;
  /** Every stain in the inventory, to pick the one they went with. */
  stain_options?: StainOption[];
  /** The customer's form answer to "previously stained?". */
  customer_previously_stained?: string;
  /** Crew accounts the office can put on this job. */
  crew_options?: { username: string; name: string }[];
  /** Each estimate we sent and its square footage, to pick the job's from. */
  estimate_options?: { id: string; sent: boolean; sent_at: string; when: string; sqft: number; linear_feet: number | null; height: string }[];
  /** Feet traced on Measure & capture, and the fence height to start from. */
  measure_options?: { captures: { id: string; label: string; linear_feet: number }[]; height_ft: number };
  /** Per-run, per-face measurements; only a confirmed job gets the editor. */
  runs?: JobRunsPayload;
  blockers: string[];
  customer: { name: string; phone: string; address: string; do_not_contact: boolean };
  /** Every washing service the office can tick. */
  pw_service_options?: { key: string; label: string }[];
  /** Before/after photo sections of the ticked services. */
  pw_sections?: CompanyCamSection[];
  /** This person gets the pressure-washing screen. */
  pw_mode?: boolean;
  pw_finish_choices?: { key: PwFinishHow; label: string }[];
  /** HOA / commercial job: the short card (2026-12-22). */
  hoa_card?: boolean;
  /** Its four photo steps: storage, at the job, leaving, storage. */
  hoa_sections?: CompanyCamSection[];
}

export interface ContactPage {
  total: number;
  limit: number;
  offset: number;
  contacts: ContactRow[];
}

export interface ContactStats {
  total: number;
  with_lead: number;
  without_lead: number;
  estimate_sent: number;
  no_estimate: number;
  send_overdue: number;
  no_phone: number;
  /** Do not contact: GHL opt-outs + told us to stop + the lead flag. */
  dnd: number;
  /** Numbers Twilio can't deliver to. Not opt-outs. */
  texts_bouncing: number;
  newest: string;
  oldest: string;
  last_sync: string;
}

export interface ContactSyncResult {
  fetched?: number;
  created?: number;
  updated?: number;
  leads_created?: number;
  names_corrected?: number;
  linked_by_phone?: number;
  not_seen_this_sweep?: number;
  error?: string;
}

// --- Training simulator types ---

export interface TrainingPersona {
  id: string;
  name: string;
  headline: string;
  age: number;
  gender: string;
  location: string;
  fence_context: string;
  default_mood: string;
  available_moods: string[];
  traits: string[];
  source: string;
}

export interface TrainingMood {
  id: string;
  label: string;
  subtitle: string;
}

export interface TrainingTranscriptTurn {
  role: "user" | "assistant";
  content: string;
  ts?: string;
}

// --- Exterior painting estimate ---

export interface ExteriorPhoto {
  id: string;
  url: string;
  source: "customer" | "va" | "admin";
  label: string;
  content_type: string;
  bytes?: number;
  uploaded_at: string;
}

export interface ExteriorOverrides {
  perimeter_ft?: number;
  stories?: number;
  wall_height_ft?: number;
  opening_sqft?: number;
  applied_sqft?: number;
  confidence_note?: string;
}

export interface ExteriorEstimate {
  status: "ok" | "skipped" | "";
  skip_reason?: string;
  generated_at?: string;
  perimeter_ft?: number;
  stories?: number;
  wall_height_ft?: number;
  windows_count?: number;
  doors_count?: number;
  gross_wall_sqft?: number;
  opening_sqft?: number;
  paintable_sqft?: number;
  sqft_min?: number;
  sqft_max?: number;
  confidence?: "high" | "medium" | "low";
  /** How many photos this estimate was computed from — drives the
   *  confidence floor (1-2 photos = forced "low" regardless of what
   *  Claude self-reported). */
  photo_count?: number;
  /** False when the lead's address couldn't be geocoded and the
   *  estimator ran in photos-only mode (no Google Satellite tile).
   *  Used to widen the confidence band + warn the VA in the UI. */
  had_satellite?: boolean;
  vision_notes?: string;
  satellite_url?: string;
  va_overrides?: ExteriorOverrides;
  applied_sqft?: number;
  overridden_at?: string;
  overridden_by?: string;
  customer_submitted_at?: string;
  customer_note?: string;
}

export interface ExteriorCaptureInfo {
  first_name: string;
  address: string;
  photos_submitted: number;
  min_photos_required: number;
  recommended_photos: number;
}

/** Customer's capture-page activity timeline. All ISO timestamps;
 *  fields are populated lazily as the customer progresses. */
export interface ExteriorActivity {
  link_sent_at?: string;
  link_sent_count?: number;
  link_sent_by?: string;
  first_opened_at?: string;
  last_opened_at?: string;
  first_upload_at?: string;
  last_upload_at?: string;
  upload_count?: number;
  submitted_at?: string;
  canceled_at?: string;
  canceled_by?: string;
}

export interface TrainingAudioSegment {
  turn_index: number;
  role: "rep" | "persona";
  url: string;
  content_type: string;
  bytes?: number;
}

export interface TrainingSessionRecord {
  id: string;
  rep_user_id: string;
  rep_display_name: string;
  persona_id: string;
  persona_source: string;
  persona: Partial<TrainingPersona>;
  mood: string;
  started_at: string;
  ended_at: string;
  duration_seconds: number;
  transcript: TrainingTranscriptTurn[];
  score: Record<string, unknown>;
  audio_seconds: number;
  audio_segments: TrainingAudioSegment[];
}

export interface PaintingUpsellSample {
  name: string;
  phone: string;
  monetary_value: number;
  created_at: string;
}

export interface PaintingUpsellStage {
  id: string;
  label: string;
  short: string;
  header_cls: string;
  bg_cls: string;
  dot_cls: string;
}

export interface UpsellAnalysis {
  status: "ok" | "error";
  skip_reason?: string;
  what_they_bought: string;
  pain_points: string[];
  things_mentioned: string[];
  recommended_upsell: {
    type: string;
    why: string;
    hook: string;
  };
  suggested_opening: string;
  draft_upsell_sms: string;
  source_summary: {
    transcripts: number;
    sms: number;
    has_exterior_photos: boolean;
    has_estimate: boolean;
  };
}

export interface TrainingCoachingNote {
  id: string;
  created_at: string;
  note_text: string;
  captured_in_session_id: string;
  captured_by_user_id: string;
  captured_by_name: string;
  active: boolean;
}

// --- Internal dashboard types ---

export type InternalRange = "this_month" | "last_month" | "last_90_days" | "last_7_days" | "all_time";

export interface InternalBaselines {
  baseline_avg_response_minutes: number | null;
  baseline_close_rate_pct: number | null;
  baseline_monthly_revenue: number | null;
  system_launch_date: string | null;
}

export interface InternalDashboard {
  range: InternalRange;
  range_label: string;
  start: string;
  end: string;
  generated_at: string;
  baselines: InternalBaselines;
  hero: {
    total_revenue_closed: number;
    current_close_rate_pct: number;
    attribution_pct: number;
    attribution_method: "conservative_50pct" | "baseline_delta" | "below_baseline";
    attributable_revenue: number;
    recovered_revenue_from_sequences: number;
  };
  speed: {
    total_quotes_sent: number;
    avg_response_minutes: number;
    median_response_minutes: number;
    under_5_min_count: number;
    under_5_min_pct: number;
    after_hours_count: number;
  };
  persistence: {
    recovered_leads_count: number;
    recovered_revenue: number;
    sequence_runs_started: number;
    sequence_reply_count: number;
    sequence_reply_rate_pct: number;
    avg_touches_per_close: number;
    active_sequences_now: number;
    opt_outs_respected_total: number;
  };
  labor: {
    auto_quotes_generated: number;
    followup_sms_sent: number;
    chatbot_resolved_count: number;
    corrections_routed: number;
    estimated_hours_saved: number;
    labor_dollars_saved: number;
    multipliers: {
      auto_quote_min: number;
      followup_sms_min: number;
      chatbot_reply_min: number;
      correction_route_min: number;
      hourly_rate_usd: number;
    };
  };
  owner_time: {
    decisions_autonomous: number;
    delays_caught_count: number;
    after_hours_revenue: number;
    avg_gross_margin_pct: number;
    completed_jobs_in_range: number;
  };
}

// --- Workflow editor types ---

export interface SequenceStepPlan {
  position: number;
  delay_hours: number;
  channel: string;
  message_template: string;
  use_ai_personalization: boolean;
  wait_kind?: FollowUpWaitKind;
  window_start_hour?: number | null;
  window_start_minute?: number;
  window_end_hour?: number | null;
  window_end_minute?: number;
  action_kind?: FollowUpActionKind;
  tag_value?: string;
  column_value?: string;
  branch_field?: string;
  variants?: Record<string, string>;
  attachment_url?: string;
}

export interface SequencePlan {
  sequence_name: string;
  sequence_description: string;
  trigger_event: string;
  pause_on_events: string;
  send_window_start_hour?: number;
  send_window_end_hour?: number;
  timezone?: string;
  steps: SequenceStepPlan[];
  reasoning?: string;
  _compiler_unavailable?: boolean;
  _error?: string;
  _parse_error?: string;
  _instruction?: string;
}

export interface SequenceDiffEntry {
  kind: "added" | "removed" | "changed" | "unchanged" | "meta";
  position?: number;
  before?: SequenceStepPlan | Record<string, string>;
  after?: SequenceStepPlan | Record<string, string>;
  changes?: string[];
}

// --- Operator AI types ---

export type AIThoughtSeverity = "low" | "medium" | "high";
export type AIThoughtStatus = "active" | "approved" | "dismissed" | "snoozed" | "executed" | "superseded";

export interface AIThought {
  id: string;
  created_at: string;
  source: string;
  source_ref_id: string;
  severity: AIThoughtSeverity;
  category: string;
  title: string;
  summary: string;
  proposed_action_text: string;
  proposed_action_payload: Record<string, unknown>;
  confidence_pct: number;
  status: AIThoughtStatus;
  snooze_until: string;
  decided_at: string;
  decided_by: string;
  decision_note: string;
}

// --- Follow-up Engine types ---

export interface FollowUpSequence {
  id: string;
  name: string;
  description: string;
  trigger_event: string;
  pause_on_events: string;
  active: boolean;
  version: number;
  send_window_start_hour?: number;
  send_window_end_hour?: number;
  timezone?: string;
  created_at: string;
  updated_at: string;
  created_by: string;
}

export type FollowUpWaitKind = "seconds" | "minutes" | "hours" | "calendar_day";
export type FollowUpActionKind = "send_message" | "add_tag" | "move_column" | "notify_internal";

export interface FollowUpStep {
  id: string;
  sequence_id: string;
  position: number;
  delay_hours: number;
  channel: "sms" | "email";
  message_template: string;
  use_ai_personalization: boolean;
  skip_if_conditions: Record<string, unknown>;
  wait_kind?: FollowUpWaitKind;
  window_start_hour?: number | null;
  window_start_minute?: number;
  window_end_hour?: number | null;
  window_end_minute?: number;
  action_kind?: FollowUpActionKind;
  tag_value?: string;
  column_value?: string;
  branch_field?: string;
  variants?: Record<string, string>;
  attachment_url?: string;
  created_at: string;
  updated_at: string;
}

export type FollowUpRunStatus = "active" | "paused" | "stopped" | "completed" | "failed";

export interface FollowUpRun {
  id: string;
  lead_id: string;
  sequence_id: string;
  current_step: number;
  status: FollowUpRunStatus;
  paused_reason: string;
  next_due_at: string;
  last_sent_at: string;
  started_at: string;
  started_by: string;
  completed_at: string;
  test_mode: boolean;
  sequence_name?: string;
}

export interface FollowUpEvent {
  id: string;
  run_id: string;
  event_type: string;
  payload: Record<string, unknown>;
  actor: string;
  created_at: string;
}

export interface FollowUpConfig {
  master_on: boolean;
  /** GHL Custom Conversation Provider ID for MyCRMSim (iMessage routing). */
  mycrmsim_provider_id: string;
  /** Legacy — retained so admin can see + clear old values. Not routed through. */
  imessage_from_number: string;
  sms_from_number: string;
  test_lead_id: string;
}


// --- Scheduling types ---

/** One schedulable service from the catalog, with its editable customer-facing
 *  description. `is_tier` marks the three staining tiers (essential / signature
 *  / legacy) whose price the schedule modal pre-fills from the estimate. */
export interface ServiceCatalogItem {
  key: string;
  label: string;
  is_tier: boolean;
  description: string;
}

/** An invoice-style service line item on a scheduled job. */
export interface JobService {
  key: string;
  label: string;
  price: number;
  description: string;
  /** "OR" choice line — the customer is deciding between this and the other
   *  choice-flagged lines. Rendered as a "Choosing between …" group; not
   *  summed as a firm charge. */
  is_choice?: boolean;
}

/** A proposal link generated for a lead — shown in the schedule modal's
 *  on-the-fly link picker. */
export interface ProposalLink {
  id: string;
  url: string;
  status: string;
  view_count: number;
  last_viewed_at: string | null;
  created_at: string;
}

export interface ScheduleJobBody {
  lead_id: string;
  job_date: string;
  arrival_time?: string;
  estimated_duration_hours?: number;
  package_tier?: string;
  closed_price?: number;
  /** Invoice-style line items. When set, closed_price + package_tier are
   *  derived from these server-side. */
  services?: JobService[];
  /** When true, the invite price line renders "Price: X + Tax". Default off. */
  closed_price_plus_tax?: boolean;
  /** Admin-pasted override for the proposal URL on the Google invite. When
   *  set, the invite uses this instead of the auto-resolved Proposal URL. */
  custom_proposal_url?: string;
  /** CSV of selected fence sides. When set, overrides lead.form_data.fence_sides
   *  on both the invite "Sides:" line and the worker view label. */
  fence_sides_override?: string;
  /** Free-form addendum appended to the Sides line on the invite + worker view. */
  additional_sides_text?: string;
  /** Free-form fence description that REPLACES the Sides line entirely when set. */
  sides_custom_text?: string;
  /** Free text — supports multiple colors (e.g. "Cabot Cedar, Behr Padre"). */
  color_choice?: string;
  needs_test_spots?: boolean;
  gallons_estimate?: number;
  /** Cleaning step. Admin-input, no auto-formula. */
  bleach_gallons?: number;
  address?: string;
  zip_code?: string;
  customer_email?: string;
  customer_phone?: string;
  customer_name?: string;
  /** Visit label for multi-visit sales: "Clean" | "Stain" | "Finish-up" | free text. */
  job_label?: string;
  /** Legacy single-text field — kept for back-compat; new flows use worker/customer notes. */
  job_description?: string;
  /** Worker-facing notes. Sanitized server-side before workers read it. */
  worker_notes?: string;
  /** Customer-facing notes — rendered into the Google invite description block. */
  customer_notes?: string;
  admin_notes?: string;
  materials_cost?: number;
  materials_notes?: string;
  employee_ids?: string[];
  send_thank_you?: boolean;
  send_calendar_invite?: boolean;
}

export interface UpdateJobBody {
  job_date?: string;
  arrival_time?: string;
  estimated_duration_hours?: number;
  package_tier?: string;
  closed_price?: number;
  /** Invoice-style line items. null/undefined leaves them unchanged; an
   *  array (even empty) replaces them and re-derives closed_price + package_tier. */
  services?: JobService[];
  closed_price_plus_tax?: boolean;
  custom_proposal_url?: string;
  fence_sides_override?: string;
  additional_sides_text?: string;
  sides_custom_text?: string;
  color_choice?: string;
  needs_test_spots?: boolean;
  gallons_estimate?: number;
  bleach_gallons?: number;
  address?: string;
  zip_code?: string;
  customer_email?: string;
  customer_phone?: string;
  customer_name?: string;
  job_label?: string;
  job_description?: string;
  worker_notes?: string;
  customer_notes?: string;
  admin_notes?: string;
  materials_cost?: number;
  materials_notes?: string;
  employee_ids?: string[];
  status?: string;
  /** Edit-time invite control: true = create/refresh event, false = retract
   *  (delete event), undefined = legacy refresh-only. */
  send_calendar_invite?: boolean;
}

export type PaymentStatus = "unpaid" | "paid" | "bnpl_financed";

export interface MarkPaidBody {
  payment_status: PaymentStatus;
  amount_collected?: number;
  payment_method?: string;
  bnpl_vendor?: string;
}

/** An event read from Alan's Google Calendar — purely informational, not
 * editable in our app. Used to show jobs Alan booked on his phone alongside
 * the ones scheduled in the dashboard. Only Banana (yellow → fence) and
 * Tomato (red → pressure washing) events come through; the backend filters
 * out everything else. */
export interface GoogleEvent {
  google_event_id: string;
  summary: string;
  description: string;
  location: string;
  start: string;       // RFC 3339 timestamp OR YYYY-MM-DD for all-day
  end: string;
  all_day: boolean;
  html_link: string;   // Open this to edit in Google Calendar
  status: string;
  color_id: string;            // "5" = banana, "11" = tomato
  service_type: string;        // "fence_staining" | "power_washing"
}

/** Employee View — admin-curated, worker-facing description for a calendar
 * event. `custom_description` is Alan's saved text (empty when none);
 * `default_description` is the live event copy with the price/proposal
 * auto-stripped — what the editor pre-fills with when no custom text exists. */
export interface EmployeeView {
  google_event_id: string;
  is_custom: boolean;
  custom_description: string;
  default_description: string;
  has_backing_job: boolean;
  scheduled_job_id: string;   // linked job (if any) — for showing crew photos
  customer_name: string;
  customer_phone: string;
  updated_at: string | null;
  updated_by: string;
}

/** One worker-uploaded job-site photo (metadata only — bytes load via
 * api.fetchJobPhotoBlobUrl). `category` is one of the three fixed buckets:
 * "inspection" | "post_cleanup" | "post_staining". */
export interface JobPhotoMeta {
  id: string;
  scheduled_job_id: string;
  category: string;
  job_task_id: string;       // set for per-service before/after photos
  phase: string;             // "before" | "after" | "" (legacy bucket)
  filename: string;
  mime: string;
  uploaded_at: string;
  uploaded_by: string;
}

/** A service on a job that the current worker is assigned to, plus its
 *  before/after photo status. Done = has >=1 before and >=1 after photo. */
export interface MyJobTask {
  id: string;
  task_type: string;
  task_label: string;
  emoji: string;
  status: string;
  before_count: number;
  after_count: number;
  done: boolean;
  started_at: string;   // first photo timestamp (ISO)
  ended_at: string;     // last photo timestamp (ISO)
}

/** PM "Completed Jobs" — a finished job with per-service before/after photos. */
export interface PmCompletedPhoto { id: string; uploaded_at: string; uploaded_by: string; mime: string }
export interface PmCompletedService {
  task_id: string;
  task_type: string;
  task_label: string;
  emoji: string;
  before: PmCompletedPhoto[];
  after: PmCompletedPhoto[];
  started_at: string;
  ended_at: string;
  by: string[];
  done: boolean;
}
export interface PmCompletedJob {
  id: string;
  customer_name: string;
  address: string;
  job_date: string;
  completed_at: string;
  crew: string[];
  started_at: string;
  ended_at: string;
  services: PmCompletedService[];
}

export interface GCalAttendeeBackfillBody {
  attendee_email: string;
  from_date?: string;          // YYYY-MM-DD, defaults to 2026-05-01
  to_date?: string;            // YYYY-MM-DD, defaults to today (Central Time)
  color_id?: string;           // defaults to "5" (yellow / fence staining)
  send_updates?: "none" | "all" | "externalOnly";  // defaults to "none"
}

export interface GCalAttendeeBackfillResult {
  scanned: number;
  matched_color: number;
  updated: number;
  skipped_already: number;
  failed: number;
  details: Array<{
    event_id: string;
    summary: string;
    start: string;
    outcome: "updated" | "skipped_already" | "failed";
    error?: string;
  }>;
  window?: { from: string; to: string };
  attendee_email?: string;
  error?: string;
}

export interface ScheduledJob {
  id: string;
  lead_id: string;
  job_date: string;
  arrival_time: string;
  estimated_duration_hours: number;
  // PM internal-schedule override (crew works to these when set; the customer
  // invite keeps job_date/arrival_time). "" / 0 = no override.
  internal_job_date?: string;
  internal_arrival_time?: string;
  internal_duration_hours?: number;
  pm_private_notes?: string;   // admin ↔ PM only (absent for workers)
  address: string;
  zip_code: string;
  lat?: number;
  lng?: number;
  weather_today?: WeatherDay | null;
  // Formatted fence-sides label from the lead's form_data, e.g.
  // "Inside Fences, Outside Front, Back". Empty string when not set.
  // Workers need this on the calendar so they know which surfaces to stain.
  fence_sides_label?: string;
  customer_name: string;
  /** essential | signature | legacy | custom — workers also see this now */
  package_tier?: string;
  /** Visit label for multi-visit sales: "Clean" | "Stain" | "Finish-up" | free text. */
  job_label?: string;
  /** Invoice-style service line items (admin/VA only — carries price). */
  services?: JobService[];
  color_choice: string;
  needs_test_spots: boolean;
  gallons_estimate: number;          // stain assigned (admin)
  bleach_gallons?: number;           // bleach used (crew)
  stain_gallons_used?: number;       // stain used (crew)
  inspection_notes?: string;         // crew inspection notes
  customer_question_notes?: string;  // "Customer Question checklist" free text
  job_description: string;
  /** Worker-facing notes (sanitized when role=worker on backend). */
  worker_notes?: string;
  /** Customer-facing notes — only returned for admin/va, never to workers. */
  customer_notes?: string;
  status: string;  // scheduled | in_progress | completed | cancelled
  started_at?: string | null;
  completed_at?: string | null;
  started_by?: string;
  completed_by?: string;
  google_event_id: string;
  service_type?: string;  // "fence_staining" | "power_washing" — drives calendar chip color
  // Admin/VA only (package_tier is now in the worker-visible block above)
  closed_price?: number;
  /** Only sent for admin/va. True = invite shows "Price: X + Tax". */
  closed_price_plus_tax?: boolean;
  /** Admin-only. When set, overrides the auto-resolved proposal URL on the invite. */
  custom_proposal_url?: string;
  /** Admin-only. CSV of selected fence sides; overrides lead.form_data on display. */
  fence_sides_override?: string;
  /** Admin-only. Free-form addendum appended to Sides on the invite + worker view. */
  additional_sides_text?: string;
  /** Admin-only. Free-form text that REPLACES the Sides line entirely when set. */
  sides_custom_text?: string;
  /** Admin-only. Viewable Google Calendar URL captured at event-create time. */
  google_event_html_link?: string;
  customer_email?: string;
  customer_phone?: string;
  admin_notes?: string;
  materials_cost?: number;
  materials_notes?: string;
  payment_status?: PaymentStatus;
  amount_collected?: number;
  payment_method?: string;
  bnpl_vendor?: string;
  paid_at?: string | null;
  paid_marked_by?: string;
  qb_invoice_id?: string;
  qb_invoice_url?: string;
  qb_invoice_status?: string;
  qb_invoice_amount?: number;
  qb_invoice_sent_at?: string | null;
  qb_invoice_paid_at?: string | null;
  customer_invited?: boolean;
  customer_thank_you_sent?: boolean;
  created_at?: string;
  created_by?: string;
  updated_at?: string;
  assigned_employee_ids?: string[];
}

export interface WeatherDay {
  date: string;
  high_f: number | null;
  low_f: number | null;
  precip_in: number;
  precip_chance_pct: number | null;
  summary: string;
}

export interface WeatherForecast {
  zip_code: string;
  days: WeatherDay[];
  accurate_through: string;
  note: string;
}

export interface GhlStageEntry {
  id: string;
  name: string;
}

export interface GhlStageDiff {
  pipeline_name: string;
  pipeline_id: string;
  matched: number;
  missing_from_dashboard: GhlStageEntry[];
  extra_in_dashboard: GhlStageEntry[];
  all_live_stages_in_order: GhlStageEntry[];
}

/** What the customer said on their most recent call, read off the transcript.
 *  Distinct from the call analysis, which grades the rep's intake technique —
 *  this is the customer's side, and it's what lifts a row in the queue. */
export interface CallIntentRead {
  temperature: "hot" | "warm" | "cold" | "unknown";
  blocker: string;
  blocker_detail: string;
  /** One line to read before dialling. */
  one_line: string;
  /** Three to five sentences for the person making the next call. Empty
   *  on reads made before the brief existed; those are re-read. */
  brief: string;
  /** Something the customer said THEY would do, close to verbatim. */
  commitment: string;
  /** Absolute Houston date, or "" when they never named one. Never guessed. */
  callback_at: string;
  /** Their own words, kept so a date can be traced back to what was said. */
  callback_phrase: string;
  /** They asked to be called by now — the strongest reason to dial today. */
  callback_due: boolean;
  /** Voicemails and dropped rings since this conversation. */
  attempts_since?: number;
  read_at: string;
}

/** The same read, off the lead's TEXT thread. `awaiting_reply` is a fact
 *  computed from the messages — their text is the last one in the thread —
 *  not the model's impression. */
export interface TextIntentRead {
  temperature: "hot" | "warm" | "cold" | "unknown";
  blocker: string;
  blocker_detail: string;
  one_line: string;
  brief: string;
  commitment: string;
  callback_at: string;
  callback_phrase: string;
  callback_due: boolean;
  awaiting_reply: boolean;
  last_inbound_at: string;
  last_outbound_at: string;
  message_count: number;
  read_at: string;
}

/** One headline per row, from whichever conversation happened last, with
 *  the other filling in anything the newer one left blank. */
export interface FollowUpSummary {
  source: "call" | "text";
  about: string;
  /** The written brief from the most recent conversation, or the other
   *  one's when the newer read has none. */
  brief: string;
  blocker: string;
  blocker_detail: string;
  commitment: string;
  temperature: "hot" | "warm" | "cold" | "unknown";
  callback_due: boolean;
  awaiting_reply: boolean;
  last_contact_at: string;
  deal_state?: "open" | "booked";
}

export interface CallListItem {
  lead_id: string;
  /** "booked" when a deposit is paid or a job is on the calendar but the
   *  lead never moved stage in GHL. Sinks to the bottom; not a call to make. */
  deal_state?: "open" | "booked";
  /** "Deposit paid 2026-08-28" / "Job scheduled 2026-09-12" when booked. */
  booked_note?: string;
  contact_name: string;
  contact_phone: string;
  address: string;
  zip_code?: string;
  signature_price: number;
  stage_id: string;
  stage_label: string;
  is_priority: boolean;
  ghl_opportunity_id: string;
  came_in_at: string;  // ISO datetime — when the lead first arrived (ghl_created_at preferred)
  /** Sprint 2 T2.E — Follow-up flag boosts this row in the queue sort + drives a UI badge. */
  follow_up_flag?: FollowUpFlag | null;
  /** Sprint 3 T3.E — Set when this lead's ZIP matches an upcoming scheduled
   *  job. Lifts the row in the sort and drives an inline 'near Smith Tue'
   *  hint so admin sees why this lead is ranked high. */
  nearby_match?: CallListNearbyMatch | null;
  /** Populated when the panel's near_zip filter is active; distance from
   *  the input ZIP's centroid in miles. null when the lead can't be
   *  geocoded (no coords + no zip). */
  distance_from_near_zip_miles?: number | null;
  /** Null for most leads — only calls that have been transcribed AND had
   *  intent extracted carry this. A row without it still appears. */
  call_intent?: CallIntentRead | null;
  /** Null until the lead's text thread has been read. */
  text_intent?: TextIntentRead | null;
  /** Null when neither a call nor a thread has been read. */
  follow_up?: FollowUpSummary | null;
  intent_boost?: number;
}

export interface CallListNearbyMatch {
  match_kind: "same_zip";
  job_id: string;
  customer_name: string;
  job_date: string;
  distance_miles: number | null;
  zip_code: string;
}

export interface CallListResponse {
  items: CallListItem[];
  priority_threshold: number;
  suppression_hours: number;
  /** Echoes the ZIP the rep filtered by — empty when no filter active. */
  near_zip?: string;
  /** True when the ZIP filter resolved to coords; false when geocoding
   *  failed (invalid ZIP, missing Maps key) — UI surfaces this so the
   *  rep knows the filter silently didn't apply. */
  near_zip_resolved?: boolean;
}

export interface CallTouchResult {
  status: string;
  touch_id: string;
  marked_at: string;
  marked_by: string;
}

// 2026-06-08 one-shot Sterling backfill state polled by the Settings card.
// `collected_leads` is the answer to "give me a list of names" — only
// leads that contributed at least one new recording show up here.
export interface SterlingBackfillCollectedLead {
  lead_id: string;
  contact_name: string;
  new_recordings: number;
  calls_found: number;
}

export interface SterlingBackfillStatus {
  running: boolean;
  started_at: string | null;
  completed_at: string | null;
  scanned: number;
  total: number;
  new_recordings: number;
  collected_leads: SterlingBackfillCollectedLead[];
  error: string | null;
}

export interface OppValueBackfillStartResult {
  status: string;
  in_scope_leads: number;
  note: string;
}

export interface OppValueBackfillStatus {
  status: "never_run" | "running" | "completed";
  started_at?: string;
  completed_at?: string | null;
  total?: number;
  processed?: number;
  pushed?: number;
  skipped_existing?: number;
  skipped_no_estimate?: number;
  skipped_no_opportunity?: number;
  failed_read?: number;
  failed_write?: number;
}

export interface UnloggedJob {
  scheduled_job_id: string;
  lead_id: string;
  job_date: string;
  customer_name: string;
  address: string;
}

export interface SearchableCustomer {
  lead_id: string;
  name: string;
  address: string;
}

export interface AllocationBody {
  employee_id: string;
  work_date: string;
  lead_id: string;
  task_name: string;
  hours: number;
  notes?: string;
  /** Pay-for-performance override. > 0 = fixed-pay allocation; 0 = hourly. */
  flat_pay_amount?: number;
}

export interface TaskAllocationRow {
  id: string;
  employee_id: string;
  time_entry_id: string;
  work_date: string;
  lead_id: string;
  task_name: string;
  hours: number;
  notes: string;
  flat_pay_amount?: number;
  customer_name?: string;
  created_at: string;
  created_by: string;
  updated_at: string;
}

export interface ReimbursementRow {
  id: string;
  employee_id: string;
  lead_id: string;
  expense_date: string;
  amount: number;
  description: string;
  receipt_uploaded: boolean;
  receipt_filename: string;
  status: "pending" | "approved" | "rejected";
  notes: string;
  created_at: string;
  created_by: string;
  approved_at: string | null;
  approved_by: string;
  employee_name?: string;
  customer_name?: string;
}

export interface DayLog {
  employee: Employee;
  time_entry: TimeEntry | null;
  allocations: (TaskAllocationRow & { customer_name: string })[];
  allocated_total: number;
  day_total: number;
  mismatch: number;
}

export interface EstimateDelayRow {
  id: string;
  lead_id: string;
  detected_at: string;
  reason_code: string;
  reason_other_text: string;
  reason_added_at: string | null;
  reason_added_by: string;
  alan_notified_at: string | null;
  alan_reason_notified_at: string | null;
  resolved_at: string | null;
  resolved_by: string;
  created_at: string;
  is_resolved: boolean;
  lead_name?: string;
  lead_phone?: string;
}


// --- Crew types (defined after the api object since it references them) ---

export interface Employee {
  id: string;
  first_name: string;
  last_name: string;
  display_name: string;
  role: string;
  pay_type: "hourly" | "daily" | "per_job" | "salary";
  pay_rate: number;
  phone: string;
  email: string;
  address: string;
  start_date: string;
  status: "active" | "inactive";
  w9_uploaded: boolean;
  w9_file_name: string;
  w9_uploaded_at: string | null;
  w9_missing: boolean;
  notes: string;
  created_at: string;
  updated_at: string;
}

export interface EmployeeBody {
  first_name: string;
  last_name: string;
  display_name?: string;
  role?: string;
  pay_type?: "hourly" | "daily" | "per_job" | "salary";
  pay_rate: number;
  phone?: string;
  email?: string;
  address?: string;
  start_date?: string;
  status?: "active" | "inactive";
  notes?: string;
}

export interface RangeTotals {
  hours: number;
  earned: number;
  paid: number;
  wage_paid: number;
  reimbursement_paid: number;
  bonus_paid: number;
  balance: number;
}

export interface LifetimeTotals {
  lifetime_earned: number;
  lifetime_paid: number;
  unpaid_balance: number;
}

export interface TimeEntry {
  id: string;
  employee_id: string;
  work_date: string;
  hours: number;
  rate_at_entry: number;
  earnings: number;
  job_reference: string;
  notes: string;
  created_at: string;
  created_by: string;
}

export interface TimeEntryBody {
  employee_id: string;
  work_date: string;
  hours: number;
  job_reference?: string;
  notes?: string;
}

export type PaymentMethod = "cash" | "zelle" | "check" | "venmo" | "cashapp" | "other";

export interface Payment {
  id: string;
  employee_id: string;
  payment_date: string;
  wage_amount: number;
  reimbursement_amount: number;
  reimbursement_note: string;
  bonus_amount: number;
  bonus_note: string;
  total_paid: number;
  payment_method: PaymentMethod;
  payment_method_other: string;
  notes: string;
  created_at: string;
  created_by: string;
}

export interface PaymentBody {
  employee_id: string;
  payment_date: string;
  wage_amount: number;
  reimbursement_amount: number;
  reimbursement_note: string;
  bonus_amount: number;
  bonus_note: string;
  payment_method: PaymentMethod;
  payment_method_other: string;
  notes: string;
}

// --- Accounting ---

export interface AccountingSummary {
  period: string;
  start: string;
  end: string;
  months_in_period: number;
  jobs_count: number;
  /** W1 (2026-06-08): collected cash this period (jobs + deposits). The
   *  honest revenue number. */
  revenue: number;
  /** Subtotal: collected against scheduled-job invoices. */
  revenue_from_jobs: number;
  /** Subtotal: $250 (or custom) deposits paid this period. */
  revenue_from_deposits: number;
  /** Pipeline / future money — sum of closed_price across jobs in period. */
  contracted_revenue: number;
  /** revenue_from_jobs ÷ contracted_revenue × 100. */
  collection_rate_pct: number;
  labor_cost: number;
  reimbursement_cost: number;
  materials_cost: number;
  /** Contracted − collected on jobs that aren't fully paid yet (period scope). */
  outstanding_revenue: number;
  overhead_monthly: number;
  overhead_cost: number;
  /** Computed against collected revenue (honest margin). */
  gross_profit: number;
  net_profit: number;
  gross_margin_pct: number;
  net_margin_pct: number;
}

export interface JobProfitabilityRow {
  scheduled_job_id: string;
  lead_id: string;
  customer_name: string;
  job_date: string;
  service_type: string;
  package_tier: string;
  address: string;
  /** W1: collected cash on this job (0 when unpaid). */
  revenue: number;
  /** What the customer agreed to pay — the pipeline number. */
  contracted_price: number;
  labor_cost: number;
  reimbursement_cost: number;
  materials_cost: number;
  /** Collected − costs. Unpaid jobs that already ran show as a loss. */
  profit: number;
  margin_pct: number;
  payment_status: PaymentStatus;
  amount_collected: number;
  qb_invoice_status: string;
  qb_invoice_url: string;
}

/** W2 (2026-06-08) — One payment event in the Dashboard's Recent Payments
 *  widget. Source distinguishes a full job invoice from a $250 deposit. */
export interface PaymentEvent {
  /** Composite id: "job:<scheduled_job_id>" | "deposit:<lead_id>" */
  id: string;
  source: "job" | "deposit";
  lead_id: string;
  customer_name: string;
  amount: number;
  /** ISO timestamp. Sort descending = newest first. */
  paid_at: string;
  /** "quickbooks_invoice" | "cash" | "zelle" | "check" | "bnpl" | ... */
  payment_method: string;
}

/** A lead whose deposit invoice was sent but isn't paid yet. */
export interface PendingDeposit {
  lead_id: string;
  contact_name: string;
  contact_phone: string;
  amount: number;
  /** ISO timestamp the invoice was sent, or null. */
  sent_at: string | null;
  payment_link: string;
  /** "quickbooks" (the deposit invoice) or "stripe" (a 7-day deposit link). */
  source?: "quickbooks" | "stripe";
  token?: string; tier?: string; job_total?: number | null; days_left?: number; created_by?: string;
}

export interface OutstandingJob {
  scheduled_job_id: string;
  lead_id: string;
  customer_name: string;
  customer_phone: string;
  job_date: string;
  address: string;
  amount_due: number;
  payment_status: PaymentStatus;
  qb_invoice_status: string;
  qb_invoice_url: string;
  status: string;
}

export interface EmployeeRevenueRow {
  employee_id: string;
  name: string;
  labor_cost: number;
  hours: number;
  revenue_share: number;
  pay_pct_of_revenue: number;
}

export interface LeadSourceRow {
  key: string;
  label: string;
  leads: number;
  sent: number;
  closed: number;
  revenue: number;
  examples: { lead_id: string; contact_name: string; address: string; created_at: string }[];
  close_rate: number;
  send_rate: number;
  share_pct: number;
}

export interface QuickBooksStatus {
  mode: "mock" | "live";
  connected: boolean;
  company_name: string;
  realm_id: string;
  environment: string;
  connected_at: string;
  access_token_expires_at: string;
  refresh_token_expires_at: string;
  needs_reconnect: boolean;
  reconnect_reason: string;
  ready_to_test: boolean;
  /** W4 (2026-06-08) — ISO timestamp of the last signature-verified
   *  webhook receipt. Empty string when none has arrived yet. Powers
   *  the health pill on the QB status card. */
  last_webhook_received_at?: string;
  /** Count of ScheduledJob rows that have a QB invoice id but aren't
   *  marked paid locally yet. If this is > 0 and the webhook has been
   *  quiet for a long time, the pill goes yellow / red. */
  outstanding_invoices?: number;
}

export interface QBTimeStatus {
  mode: "mock" | "live";
  connected: boolean;
  company_name: string;
  company_id: string;
  user_id: string;
  current_user: { first_name?: string; last_name?: string; email?: string } | null;
  connected_at: string;
  access_token_expires_at: string;
  needs_reconnect: boolean;
  reconnect_reason: string;
  credentials_configured: boolean;
}

export interface GenerateInvoiceResult {
  mode: "mock" | "live";
  invoice_id: string;
  invoice_url: string;
  amount: number;
  status: string;
  job: ScheduledJob;
}

export interface DepositInvoiceResult {
  mode?: "mock" | "live";
  /** "sent" (new), "already_sent" (idempotent return), "already_paid",
   *  "waived". Frontend uses this to decide whether to re-show the link. */
  status: string;
  /** Whether the payment link was texted to the customer via GHL SMS. */
  sms_sent?: boolean;
  /** Why the text was skipped, phrased for the person holding the phone.
   *  Empty when it sent, or when this was a copy-only call. */
  sms_skipped_reason?: string;
  deposit_qb_invoice_id?: string;
  deposit_payment_link?: string;
  deposit_invoice_sent_at?: string | null;
  deposit_paid_at?: string | null;
  amount?: number;
  invoice_number?: string;
  lead?: Lead;
}

// Lean payloads used by the autocomplete components — much smaller than
// the full Lead / Employee types so typeahead can fire on every
// keystroke without measurable cost.
export interface LeanLead {
  id: string;
  contact_name: string;
  contact_phone: string;
  contact_email: string;
  address: string;
  zip_code: string;
  status: string;
  kanban_column: string;
  location_label: string;
}

export interface LeanEmployee {
  id: string;
  first_name: string;
  last_name: string;
  full_name: string;
  phone: string;
  email: string;
  pay_type: string;
  pay_rate: number;
  status: string;
}

export type InvoiceStageKey = "deposit_sent" | "deposit_paid" | "ready" | "invoice_sent" | "closed";
export interface InvoiceQueueLink {
  token: string; kind: string; status: string; amount: number;
  created_at: string; sent_at: string; paid_at: string;
  view_count: number; last_viewed_at: string; expired: boolean;
  reminder_count?: number; reminded_at?: string; needs_reminder?: boolean;
  /** Paid from their bank, still clearing. */
  bank_pending?: boolean;
}
export type GoogleReviewStatus = "" | "not_yet" | "posted";
export interface GoogleReviewSummary {
  status: GoogleReviewStatus; marked_by: string; marked_at: string;
  /** Times the reminder text went out. */
  reminded: number;
  /** They tapped "Write us a Google review" on the paid-in-full page. */
  clicked: boolean;
}
export interface GoogleReviewState {
  status: GoogleReviewStatus; marked_by: string; marked_at: string;
  reminders: { at: string; by: string; message: string }[];
  after_url: string; clicked: boolean;
  /** The reminder text, ready to edit. */
  draft: string;
}
export interface InvoiceQueueRow {
  lead_id: string; stage: InvoiceStageKey; when: string;
  name: string; address: string; phone: string;
  total: number; extras: number; paid: number; due: number;
  /** Where the job total came from: the booking, the total we texted them, or a guess from the call. */
  total_source?: "booking" | "texted" | "guess" | ""; total_why?: string; quick?: boolean;
  deposit: "paid" | "open" | "none";
  deposit_link: InvoiceQueueLink | null; bill: InvoiceQueueLink | null;
  booked_date: string; done_at: string; done_by: string;
  closed_at: string; closed_by: string; closed_how: string;
  paid_in_full_up_front: boolean;
  removed_by?: string;
  review?: GoogleReviewSummary;
}
export interface InvoiceQueueResponse {
  stages: { key: InvoiceStageKey; count: number; money: number; rows: InvoiceQueueRow[] }[];
  /** Taken off the queue by hand; each can be put back. */
  removed?: InvoiceQueueRow[];
  close_how: { key: string; label: string }[];
}

export interface ReadyToInvoiceJob {
  id: string;
  lead_id: string;
  customer_name: string;
  address: string;
  job_date: string;
  arrival_time: string;
  status: "in_progress" | "completed";
  started_at: string | null;
  completed_at: string | null;
  closed_price: number;
  package_tier: string;
  customer_email: string;
  customer_phone: string;
  qb_invoice_id: string;
  qb_invoice_url: string;
}

export interface WrappedDigest {
  cadence: "weekly" | "monthly";
  label: string;
  start: string;
  end: string;
  week_end?: string;
  month?: string;
  revenue: number;
  revenue_change_pct: number | null;
  prev_revenue: number;
  new_leads: number;
  new_leads_change_pct: number | null;
  estimates_sent: number;
  close_rate: number;
  jobs_completed: number;
  jobs_scheduled: number;
  outstanding_total: number;
  outstanding_count: number;
  top_source: { key: string; count: number };
  top_employee: { name: string; labor_cost: number; hours: number } | null;
  most_profitable_job: { lead_id: string; scheduled_job_id: string; customer_name: string; revenue: number; profit: number; margin_pct: number; job_date: string } | null;
  biggest_deal: { lead_id: string; customer_name: string; amount: number; tier: string; closed_at: string | null } | null;
  busiest_day: { date: string; jobs: number } | null;
  top_tier: { name: string; count: number } | null;
  anomalies: { type: string; severity: "warn" | "info"; title: string; detail: string }[];

  // V2 additions
  score?: { value: number; grade: string; reason: string };
  bottleneck?: {
    stage_key: string;
    stage_label: string;
    severity: "low" | "medium" | "high";
    stuck_count: number;
    evidence: string;
    stuck_leads: { lead_id: string; name: string; address: string; days_stuck: number; phone: string }[];
  } | null;
  briefing?: {
    opening: string;
    situation: string;
    watch: string;
    profanity_used: boolean;
    generated_at: string;
  };
  recommended_action?: {
    text: string;
    button_label: string;
    link: string | null;
  };
  changelog?: { sha: string; subject: string; date: string }[];
  _from_cache?: boolean;
}

export interface OverheadEntry {
  id: string;
  category: string;
  description: string;
  monthly_amount: number;
  active: boolean;
  created_at: string;
  updated_at: string;
}

export interface OverheadBody {
  category: string;
  description: string;
  monthly_amount: number;
  active: boolean;
}

// --- Identity: resolving a name to a stable id, or refusing to ---
//
// The contract to respect: `person` is non-null ONLY when status is
// "resolved". Never read a candidate as an answer — two plausible people is
// how the wrong Chris gets the job.

export interface IdentityCandidate {
  kind: "employee" | "customer";
  id: string;
  display: string;
  /** What tells two same-named people apart — a role, or an address. */
  detail: string;
  score: number;
  matched_on: string;
}

export interface IdentityResolution {
  status: "resolved" | "ambiguous" | "not_found";
  person: IdentityCandidate | null;
  candidates: IdentityCandidate[];
  query: string;
  /** Empty unless the caller has to ask. Phrased server-side so every
   *  surface asks the same way. */
  question: string;
}

export interface DuplicateGroupLead {
  id: string;
  contact_name: string;
  address: string;
  phone: string;
  created_at: string;
  status: string;
}

export interface DuplicateGroup {
  reason: string;
  leads: DuplicateGroupLead[];
}

export interface ResolvedDay {
  confident: boolean;
  date: string | null;
  weekday?: string;
  /** "Thursday, September 3, 2026" — show this back before acting on it. */
  label?: string;
  phrase: string;
  basis_date: string;
  /** True when the phrase named a weekday that disagrees with the date it
   *  resolved to. The date wins; the weekday was only ever a checksum. */
  conflict?: boolean;
  question: string;
}

// --- Stain Inventory ---
/** Finish types the backend accepts (api/stain_inventory.py FINISH_TYPES),
 * in the same order — most opaque first, oil-based last. That order drives
 * both the dropdown and the order the sections render in. */
export const STAIN_FINISH_TYPES: { value: string; label: string }[] = [
  { value: "solid", label: "Solid" },
  { value: "semi_solid", label: "Semi-Solid" },
  { value: "semi_transparent", label: "Semi-Transparent" },
  { value: "transparent", label: "Transparent" },
  { value: "clear", label: "Clear" },
  { value: "oil_based", label: "Oil-Based" },
  { value: "bleach", label: "Bleach" },
];

export function stainFinishLabel(value: string): string {
  return STAIN_FINISH_TYPES.find((f) => f.value === value)?.label || value || "—";
}

/** One stain on the shelf and how many gallons of it we have. */
export interface StainInventoryItem {
  id: string;
  brand: string;
  finish_type: string;
  color_name: string;
  gallons: number;
  /** Running average $ per gallon from receipts. */
  avg_cost: number;
  last_counted_at: string;
  notes: string;
  active: boolean;
  created_at: string;
  updated_at: string;
}

/** One receipt: stain, bleach or shop supplies (Alan, 2026-10-19). */
export interface MaterialPurchase {
  id: string;
  category: "stain" | "bleach" | "supplies";
  stain_id: string;
  item_label: string;
  store: string;
  store_label: string;
  gallons: number;
  total_cost: number;
  cost_per_gallon: number;
  purchased_on: string;
  description: string;
  lead_id: string;
  customer?: string;
  has_receipt: boolean;
  created_by: string;
  created_at: string;
}

export const MATERIAL_STORES: { value: string; label: string }[] = [
  { value: "lowes", label: "Lowe's" },
  { value: "home_depot", label: "Home Depot" },
  { value: "sherwin_williams", label: "Sherwin-Williams" },
  { value: "gulf_coast", label: "Gulf Coast Wood Products" },
  { value: "other", label: "Other" },
];

export interface MaterialPrice {
  stain_id: string;
  item_label: string;
  store: string;
  store_label: string;
  receipts: number;
  gallons: number;
  avg_per_gallon: number;
  last_per_gallon: number;
  last_date: string;
}

export interface JobCostRow {
  lead_id: string;
  customer: string;
  completed_on: string;
  package: string;
  price: number;
  crew_pay: number;
  hourly_crew: string[];
  stain_gallons: number;
  stain_cost: number;
  bleach_gallons: number;
  bleach_cost: number;
  supplies: number;
  fees: number;
  gross_profit: number;
  margin_pct: number;
  estimated: boolean;
}

export interface JobCosting {
  month: string;
  jobs: JobCostRow[];
  totals: { price: number; crew_pay: number; stain_cost: number; bleach_cost: number; supplies: number; fees: number; gross_profit: number; margin_pct: number };
  supplies_total: number;
  card_fee_rate: number;
}

export interface StainBody {
  brand: string;
  finish_type: string;
  color_name: string;
  gallons: number;
  notes?: string;
  active?: boolean;
  /** Optional reason for the change — shows up in the history. */
  note?: string;
}

/** Audit row — every gallon in or out, with who did it. */
export interface StainMovement {
  id: string;
  stain_id: string;
  stain_label: string;
  action: string;              // added | updated | removed | purchased | used | returned | counted
  lead_id?: string;
  unit_cost?: number;
  previous_gallons: number;
  delta_gallons: number;       // signed
  resulting_gallons: number;
  actor: string;
  note: string;
  created_at: string;
}

// --- Call Prep ---
/** Pre-call brief generated from a customer's whole history. */
export interface CallPrepMessage {
  angle: string;        // short label for the approach
  rationale: string;    // why this angle for this customer
  text: string;         // the SMS, ready to copy
}
export interface CallPrep {
  headline: string;
  where_it_stands: string;
  talking_points: { point: string; detail: string }[];
  questions_to_ask: string[];
  watch_out: string;
  messages: CallPrepMessage[];
  evidence: {
    texts: number;
    calls_recorded: number;
    calls_transcribed: number;
    estimates: number;
    last_contact: string;
    days_since_contact: number | null;
    thin: boolean;
  };
  generated_at: string;
}

// --- Fence Photos ---
/** One reference photo of a finished fence, filed under a stain colour.
 * `url` is the full-size derivative (what fills the screen); `thumb_url` is
 * the grid tile. Both are public Supabase CDN URLs, so a plain <img src>
 * works — no auth blob fetch needed. */
export interface FencePhoto {
  id: string;
  stain_id: string;
  url: string;
  thumb_url: string;
  note: string;
  lead_id: string;
  /** Live from the linked lead — never stored on the photo, so fixing a
   *  customer's address updates every photo of their fence. */
  lead_name: string;
  lead_address: string;
  lead_phone: string;
  area: string;              // "Katy", "Spring" — derived from the address
  completed_on: string;      // YYYY-MM-DD, blank = unknown
  share_phone: boolean;      // may we give this number to a prospect?
  width: number;
  height: number;
  bytes: number;
  mime: string;
  uploaded_by: string;
  uploaded_at: string;
}

/** A stain colour with its gallery. Colours with no photos are included. */
export interface FencePhotoStain {
  id: string;
  brand: string;
  finish_type: string;
  color_name: string;
  photo_count: number;
  cover: string;
  photos: FencePhoto[];
}

// --- Call Script ---

export interface CallScript {
  id: string;
  name: string;
  content: string;
  sort_order: number;
  updated_at: string;
  updated_by: string;
}

// --- SOPs ---

export type SopCategory = "pre-arrival" | "setup" | "execution" | "cleanup" | "wrap-up";

export const SOP_CATEGORIES: { key: SopCategory; label: string; emoji: string }[] = [
  { key: "pre-arrival", label: "Pre-arrival", emoji: "📞" },
  { key: "setup", label: "Setup", emoji: "🛠️" },
  { key: "execution", label: "Execution", emoji: "🎨" },
  { key: "cleanup", label: "Cleanup", emoji: "🧹" },
  { key: "wrap-up", label: "Wrap-up", emoji: "✅" },
];

export interface SopReferenceItem {
  label: string;
  value: string;
}

export interface SopBranch {
  key: string;
  label: string;
  subtitle?: string;
  icon?: string;
}

export interface SopTemplate {
  id: string;
  name: string;
  service_type: string;
  description: string;
  is_default: boolean;
  active: boolean;
  reference_data: SopReferenceItem[];
  branches: SopBranch[];
  created_at: string;
  updated_at: string;
  created_by: string;
}

export type SopStepKind = "checkbox" | "multiselect_alert";

export interface SopMultiselectConfig {
  options?: string[];
  alert_text?: string;
}

export interface SopTemplateStep {
  id: string;
  sop_template_id: string;
  order_index: number;
  title: string;
  description: string;
  required: boolean;
  category: SopCategory;
  /** Free-text section heading shown on the worker view (e.g. "Bleach
   * / Chemical Wash"). When empty, falls back to the category label. */
  section_name: string;
  /** Branch this step belongs to. Empty = always show. Otherwise must
   * match a key in the parent template's `branches` list. */
  branch_key: string;
  /** Legacy single-photo gate. photo_min_count is the source of truth
   * on V3. */
  photo_required: boolean;
  /** Worker must attach at least N photos before this step can be
   * checked off. 0 = no photo gate. > 1 enables the multi-photo gallery. */
  photo_min_count: number;
  /** Step kind. "checkbox" is the default; "multiselect_alert" shows
   * an option list and SMS-es Alan when any are selected. */
  kind: SopStepKind;
  config: SopMultiselectConfig | Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface SopTemplateBody {
  name: string;
  service_type?: string;
  description?: string;
  is_default?: boolean;
  active?: boolean;
  reference_data?: SopReferenceItem[];
  branches?: SopBranch[];
}

export interface SopStepBody {
  title: string;
  description?: string;
  required?: boolean;
  category?: SopCategory;
  section_name?: string;
  branch_key?: string;
  photo_required?: boolean;
  photo_min_count?: number;
  kind?: SopStepKind;
  config?: SopMultiselectConfig | Record<string, unknown> | null;
  order_index?: number | null;
}

/** A snapshotted step on a SopRun — has the template-step fields PLUS
 * the worker's progress + per-step note + photo + help-request state. */
export interface SopRunStep {
  step_id: string;
  order_index: number;
  title: string;
  description: string;
  required: boolean;
  category: SopCategory;
  section_name: string;
  branch_key: string;
  photo_required: boolean;
  photo_min_count: number;
  kind: SopStepKind;
  config: SopMultiselectConfig | Record<string, unknown>;
  completed: boolean;
  completed_at: string | null;
  completed_by: string | null;
  note: string;
  /** Legacy pointer to the most-recent uploaded photo. Multi-photo
   * gallery uses listSopStepPhotos() to enumerate all of them. */
  photo_id: string | null;
  /** multiselect_alert state: null = unanswered, [] = answered "none",
   * [...] = answered with picks. */
  selected_options: string[] | null;
  submitted_at: string | null;
  submitted_by: string | null;
  help_requested_at: string | null;
  help_requested_by: string | null;
  help_note: string;
}

export interface SopRunPhotoMeta {
  id: string;
  filename: string;
  mime: string;
  photo_kind: string;
  uploaded_at: string;
  uploaded_by: string;
}

export interface SopRun {
  id: string;
  scheduled_job_id: string;
  sop_template_id: string;
  template_name_snapshot: string;
  reference_data: SopReferenceItem[];
  branches: SopBranch[];
  selected_branch: string;
  steps: SopRunStep[];
  status: "pending" | "in_progress" | "completed";
  started_at: string | null;
  started_by: string;
  completed_at: string | null;
  snapshot_at: string;
  created_at: string;
  updated_at: string;
  total_steps: number;
  completed_steps: number;
  required_total: number;
  required_completed: number;
  completion_pct: number;
}

// ── Stripe pay links ─────────────────────────────────────────────────────
export type PayLinkKind = "deposit" | "full" | "balance" | "extra" | "done";
export interface PayLinkEntry {
  /** Friendly reminders texted for this bill. */
  reminder_count?: number; reminded_at?: string;
  /** Paid from their bank, still clearing: the bill is locked. */
  bank_pending_at?: string | null;
  token: string; lead_id: string; kind: PayLinkKind; label: string; amount: number; description: string;
  status: "open" | "paid" | "void"; url: string; after_url: string; created_by: string;
  /** False: the thank-you screens don't ask for a Google review. */
  ask_review?: boolean;
  /** YYYY-MM-DD; null = due upon receipt. */
  due_date?: string | null;
  created_at: string; sent_at: string | null; paid_at: string | null;
  answers: Record<string, unknown>; answered_at: string | null;
  /** Deposit: the package sold and the job total the sale is booked at. */
  job_tier: string; job_total: number | null;
  /** Klarna offered at checkout. Always false on a deposit. */
  financing?: boolean;
  /** The customer opening the pay page; staff previews and bots don't count. */
  first_viewed_at?: string | null; last_viewed_at?: string | null; view_count?: number;
  /** The thank-you screens after paying: opened when, how often, and the furthest screen reached. */
  after_first_viewed_at?: string | null; after_last_viewed_at?: string | null; after_view_count?: number;
  after_furthest?: { step: number; of: number; screen: string } | null;
  /** Someone opened the pay page, so Stripe holds a Checkout session for it. */
  opened: boolean;
  /** An itemized invoice: each line, and what they'd already paid. */
  items: InvoiceLine[]; credit: number;
}
export interface PayLinkContact { id: string; name: string; phone: string; location_id: string; has_lead: boolean }
export interface InvoiceLine {
  name: string; description: string;
  /** The line total (quantity × price each). */
  amount: number;
  discount?: number; discount_label?: string; total_discount?: boolean;
  /** Quantity × price each, like any invoice (Alan, 2026-10-15). */
  quantity?: number; unit_price?: number;
  /** As stored and read back. */
  qty?: number;
}
export interface PayLinkCheck {
  link: PayLinkEntry;
  stripe: { session_id: string; payment_status: string; status: string; amount: number; livemode: boolean; matches: boolean } | null;
  error: string | null;
}
export interface StripeHealth {
  configured: boolean;
  webhook_ok: boolean;
  webhooks: { url: string; status: string; livemode: boolean; api_version: string | null; events: string[]; ours: boolean; events_ok: boolean }[];
  methods: { name: string; available: boolean; on: boolean }[];
  events: { id: string; type: string; created: string; pending_webhooks: number; livemode: boolean; pay_link: string | null; payment_status: string; amount: number }[];
  errors: string[];
}
export interface CustomerPaymentEntry {
  id: string; lead_id: string; pay_link_token: string | null; kind: string; amount: number; currency: string;
  method: string; stripe_session_id: string | null; stripe_payment_intent_id: string | null; created_at: string;
}
export interface PayLinksResponse {
  links: PayLinkEntry[]; payments: CustomerPaymentEntry[]; paid_total: number; configured: boolean;
  offline_methods?: { key: string; label: string }[];
  bill_to?: { name: string; address: string; invoice_number: string };
  /** Extra repairs the customer agreed to on site (Company Cam). */
  site_extras?: { name: string; qty: number; unit_price: number }[];
  /** Other services on the booking, to add to the final invoice. */
  booked_services?: { name: string; qty: number; unit_price: number; description?: string }[];
  /** The itemized invoice filled in from what was sold, counted and paid. */
  suggested_invoice?: SuggestedInvoice;
  /** The three packages at the latest estimate's prices, named like the
   *  invoice's fence line, to swap one package for another (Alan, 2026-12-10). */
  package_lines?: PackageLine[];
}
export interface PackageLine { tier: "essential" | "signature" | "legacy"; name: string; description: string; qty: number; unit_price: number }
export interface SuggestedInvoice {
  items: { name: string; description: string; qty: number; unit_price: number; discount?: number; discount_label?: string }[];
  credit: number;
  whole_discount: { label: string; amount: number } | null;
  /** Set when the bill follows the itemized total texted to the customer
   *  instead of the job record (Alan, 2026-10-29). */
  source?: { kind: "texted"; sent_at: string; total: number; records_total: number } | null;
}
export interface StripeSettings { auto_balance_link: boolean; configured: boolean }

export interface GoogleReviewRow {
  id: string; author: string; photo: string; rating: number; text: string; when: string; date: string; link: string; photos: string[]; hidden: boolean;
}
export interface ReviewsSummary { rating: number | null; total: number; five_star: number; fetched_at: string | null }
export interface ReviewsAdmin { configured: boolean; seed_available?: boolean; summary: ReviewsSummary; reviews: GoogleReviewRow[] }

/** The lead page's view of its latest proposal as the interactive page. */
export interface ProposalOptionEntry {
  id: string; label: string; note: string; feet: number; sides: string[];
  tiers: { essential: number; signature: number; legacy: number } | null;
  has_scope: boolean; position: number; proposal_id: string | null; created_at: string; created_by: string;
}
export interface ProposalOptionsState { drafts: ProposalOptionEntry[]; sent: ProposalOptionEntry[]; sent_number: string }
export interface ProposalLiveState {
  proposal: {
    token: string; interactive: boolean; url: string; number: string; created_at: string;
    good_through: string; expired: boolean; price_ends?: boolean; extended_until: string | null;
    view_count: number; last_viewed_at: string | null;
  } | null;
}

export type CoverageStats = { all_jobs: number; all_avg: number | null; age_jobs: number; age_avg: number | null; match_jobs?: number; match_avg?: number | null };
export type StainOption = { id: string; label: string; color_name: string; brand: string; finish_type: string; active: boolean };
/** One physical fence run, traced once (Alan, 2026-11-23). */
export type RunFaceState = "coat" | "pending" | "skip";
export interface RunFace { state: RunFaceState; stain_id: string }
export interface JobRun {
  id: string; label: string; group: "Front" | "Back" | "Left" | "Right" | "Other";
  length_ft: number; height_ft: number; gate_in_length: boolean;
  faces: { inside: RunFace; outside: RunFace };
}
export interface RunMaterial { stain_id: string; label: string; finish: string; sqft: number; sqft_per_gallon: number | null; gallons: number | null; faces: string[] }
export interface JobRunsSummary {
  total_sqft: number; measured: boolean; materials: RunMaterial[];
  pending: { sqft: number; faces: string[] }; missing: string[]; ready: boolean; gallons_total: number | null;
}
export interface JobRunsPayload {
  job_confirmed: boolean; runs: JobRun[]; summary: JobRunsSummary | null;
  verified_at: string; verified_by: string; finish_confirmed_at: string; finish_confirmed_by: string;
  ready_to_load: boolean;
}
export type CoverageJob = { lead_id: string; name: string; sqft: number; gallons: number; sqft_per_gallon: number; color?: string };
export interface BleachStats {
  all_jobs: number; all_avg: number | null; age_jobs: number; age_avg: number | null; min_jobs: number;
  suggest: { gallons: number; rate: number; jobs: number; basis: "age" | "all" } | null;
}
export interface BleachFileRow { fence_age: string; jobs: CoverageJob[]; sqft: number; gallons: number; sqft_per_gallon: number | null }
export interface StainCoverageFile {
  rows: { stain_id: string; stain: string; color_name: string; brand: string; finish_type: string; wood_type: string;
    fence_age: string; previously_stained: string; jobs: CoverageJob[]; gallons: number; sqft: number; sqft_per_gallon: number | null }[];
  missing_stain: CoverageJob[];
  bleach?: BleachFileRow[]; bleach_min_jobs?: number;
}

/** Pressure washing is the third kind of crew day (Alan, 2026-10-19). */
export type PmShopLine = {
  key: string; label: string; need_by: string; have: boolean; have_by: string; note?: string;
  blocked?: boolean; gallons?: number; on_shelf?: number; buy_gallons?: number; color?: string; qty?: number; item?: string;
};
export type PmShopJob = {
  lead_id: string; name: string; address: string; first_day: string;
  days: { date: string; task: string; people: string[] }[]; lines: PmShopLine[];
};
export type PmShopping = { start: string; end: string; today: string; jobs: PmShopJob[]; week_list: { kind: string; label: string }[] };
export type CrewDayTask = "" | "cleaning" | "staining" | "pressure_washing" | "repairs";
export type CrewEntry = { username: string; date: string; task: CrewDayTask; helper?: boolean };
/** How one person is paid on one job: a flat amount, or hourly at a rate. */
// Pay belongs to a line (one person, one day, one task). "included" = a day
// that's part of a flat on another line of the same job, so it counts nothing.
export type CrewPay = { pay_type: "" | "flat" | "hourly" | "included"; pay: number };
export type ScoreJob = {
  lead_id: string; customer: string; finished: string; price: number; price_source: string; crew: number;
  materials: number; materials_source: string; supplies: number; fees: number; profit: number; guessed_crew: string[];
};
export type ScoreDay = {
  day: string; since: string; until: string;
  cac: number | null; ad_spend: number | null; ad_spend_source: string; new_customers: number;
  close_rate: number | null; estimates_sent: number;
  profit_per_job: number | null; profit_per_job_after_ads: number | null; jobs_finished: number;
  revenue_finished: number; booked_value: number; stain_per_gallon: number; stain_per_gallon_set: boolean;
  bank: { ads: number | null; stain_materials: number | null; crew: number | null };
  jobs: ScoreJob[]; gaps: string[];
  money?: {
    stripe: { ok: boolean; error?: string; ready?: number; on_the_way?: number; payouts_enabled?: boolean;
      last_payout?: { amount: number; status: string; sent: string; arrives: string } | null; stripe_needs?: string[] };
    bank: { name: string; mask: string; balance: number | null; updated: string }[];
    problems: string[];
  };
};
export type ScoreHistoryRow = {
  day: string; cac: number | null; close_rate: number | null; profit_per_job: number | null; saved_at: string;
  ad_spend: number | null; new_customers: number | null; estimates_sent: number | null; jobs_finished: number | null;
  profit_per_job_after_ads: number | null; booked_value: number | null;
};
export type Scoreboard = { today: ScoreDay; saved_at: string; history: ScoreHistoryRow[]; stuck_dollars?: number; stuck_days?: number };
export type WeekCheckinKey = "lost" | "customer_said" | "improve";
/** One employee's Friday answers for one week (Alan, 2026-10-28). */
export type WeekCheckin = {
  id: string; username: string; person: string; week_ending: string;
  lost: string; customer_said: string; improve: string;
  truck: Record<string, "ok" | "needs">; lang: string; created_at: string; updated_at: string;
};
/** One change to a crew line's pay (Alan, 2026-10-28: "keep a history"). */
export type CrewPayHistoryRow = {
  id: string; lead_id: string; username: string; person: string; work_date: string; task: string;
  action: "added" | "set" | "removed" | "note"; before: CrewPay; after: CrewPay & { pay_type: CrewPay["pay_type"] | "note" };
  changed_by: string; changed_at: string; source: string; note: string;
};

export type CourseVideo = { label: string; url: string };
export type CourseQuizQ = { q: string; options: string[]; answer?: number };
export type CourseProgress = { watched: boolean; checked: number[]; quiz_score: number | null; passed: boolean; done: boolean };
export type CourseModuleRow = {
  id: string; position: number; section: string; title: string; summary: string;
  status: "draft" | "published" | "archived"; updated_at: string; videos: CourseVideo[];
  record_note?: string; progress: CourseProgress; search_text: string;
};
export type CourseModule = Omit<CourseModuleRow, "search_text"> & {
  steps: string; mistakes: string; checklist: string[]; quiz: CourseQuizQ[]; transcript?: string;
};
export type CourseModuleEdit = {
  section: string; title: string; summary: string; record_note: string; videos: CourseVideo[];
  steps: string; mistakes: string; checklist: string[]; quiz: CourseQuizQ[]; transcript: string;
  status: "draft" | "published" | "archived";
};
export type CourseDraft = { summary: string; steps: string; mistakes: string; checklist: string[]; quiz: CourseQuizQ[] };

export type ContentLead = { id: string; name: string; address: string; job_date: string };
export type ContentPatch = { lead_id?: string; note?: string; shot_on?: string; status?: string; customer_name?: string; address?: string; package?: string; color?: string; sold_for?: number | null; clear_sold_for?: boolean; reset_from_job?: boolean };
export type ContentItem = {
  id: string; kind: "photo" | "video"; filename: string; mime: string; size: number; url: string;
  width: number | null; height: number | null; duration_seconds: number | null;
  lead_id: string; note: string; shot_on: string; status: "raw" | "edited" | "posted";
  customer_name: string; address: string; package: string; color: string; sold_for: number | null;
  created_at: string; created_by: string; lead: ContentLead | null;
};
export type MoneyRow = { date: string; type: string; direction: "in" | "out" | "move"; amount: number; account: string; pay_type: string; payee: string; category: string; memo: string };
export type MoneyCollected = { total: number; stripe: number; quickbooks: number; deposits: number; payments: number };
export type MoneyOverview = {
  today: string;
  month: { start: string; end: string; booked: number; jobs: number; pace: number; goal: number; last_month: number; close_rate: number | null; collected: MoneyCollected };
  ytd: { start: string; end: string; booked: number; jobs: number; avg_job: number; collected: MoneyCollected };
  owed: { total: number; quickbooks: number; quickbooks_count: number; stripe: number; stripe_count: number };
  months: { month: string; label: string; booked: number; jobs: number; collected: number }[];
  qb_synced_at: string;
};
export type MoneyAudit = {
  start: string; end: string; rows: MoneyRow[];
  accounts: { name: string; type: string; subtype: string; balance: number }[];
  summary: { spent: number; came_in: number; refunds: number; transfers: number; uncategorized: number; count: number;
    by_category: { name: string; amount: number }[]; by_payee: { name: string; amount: number }[]; by_account: { name: string; amount: number }[] };
};
export type BankStatus = {
  configured: boolean; env: string; categories: string[]; last_synced_at: string;
  items: { id: string; institution_name: string; created_at: string; last_synced_at: string; error: string; accounts: number }[];
};
export type BankAccountRow = { account_id: string; bank: string; name: string; mask: string; type: string; subtype: string; current_balance: number | null; available_balance: number | null; updated_at: string };
export type BankSummary = {
  start: string; end: string; spent: number; came_in: number; refunds: number; transfers: number; unsorted: number; count: number; needs_review: number;
  by_category: { name: string; amount: number; count: number }[]; accounts: BankAccountRow[];
};
export type BankTx = {
  transaction_id: string; account_id: string; account: string; date: string; name: string; merchant_name: string;
  amount: number; pending: boolean; plaid_category: string; category: string | null; category_source: string; confidence: number | null; reviewed: boolean;
};
export type MetaStatus = { connected: boolean; account_id?: string; name?: string; currency?: string; status?: number; timezone?: string; error?: string };
export type MetaLevel = "campaign" | "adset" | "ad";
export type MetaRow = { campaign_id: string; campaign: string; adset_id?: string; adset?: string; ad_id?: string; ad?: string; spend: number; impressions: number; clicks: number; leads: number; cost_per_lead: number | null };
export type MetaInsights = { level: MetaLevel; since: string; until: string; rows: MetaRow[]; total: { spend: number; leads: number; cost_per_lead: number | null } };
export type MetaCacRow = MetaRow & { our_leads: number; customers: number; revenue: number; cac: number | null; close_rate: number | null; roas: number | null };
export type MetaCac = { since: string; until: string; rows: MetaCacRow[]; total: { spend: number; leads: number; customers: number; revenue: number; cac: number | null; close_rate: number | null; roas: number | null } };
export type DocumentRow = { id: string; title: string; filename: string; mime: string; size: number; created_at: string; created_by: string; category: string; blurb: string };
export type DocCategory = { key: string; label: string; about: string };


// ── PM HQ calendar ───────────────────────────────────────────────────────
/** `pw`: a pressure-washing job's services with both photos in, of those picked. */
export interface PmProgress { percent: number; cleaning: [number, number]; staining: [number, number]; stage: string; cleaning_done?: boolean; pw?: [number, number] }
/** A customer on the PM HQ week map: a job on the days on screen, or one
 *  Alan put there by name. status: nothing done yet, cleaned, or stained. */
export interface CallToneNumbers {
  ok: boolean;
  why?: string;
  customer_share?: number;
  team_share?: number;
  avg_customer_answer?: number;
  longest_customer_answer?: number;
  short_answers_pct?: number;
  team_interrupted?: number;
  customer_interrupted?: number;
  team_words_per_min?: number;
  customer_words_per_min?: number;
  price_pauses?: { at: number; pause: number; said: string }[];
}

export interface CallToneListen {
  skip?: boolean;
  why?: string;
  customer_mood?: string;
  customer_mood_why?: string;
  buying_temperature?: number;
  moments?: { at: string; who: string; feeling: string; quote: string; why_it_matters: string }[];
  team_tone?: { warmth?: number; confidence?: number; pace?: string; listening?: number; note?: string };
  team_score?: number;
  do_better?: string[];
  follow_up?: { when_days?: number; how?: string; say?: string; why?: string };
  /** Short calls (2026-10-31): voicemail | call screener | no answer | live person. */
  outcome?: string;
  /** The first seconds once a live person answers. */
  opening?: { first_words?: string; opener_score?: number; sounded_like?: string; energy?: string; customer_reaction?: string; tip?: string };
  ending?: { how?: string; ended_early?: boolean; why?: string };
}

export interface OpenerClip {
  recording_id: string; lead_id: string; at: string; seconds: number;
  first_words: string; score: number | null; sounded_like: string; tip: string;
  ended_early: boolean; ending: string;
}
export interface OpenerPerson {
  name: string; live: number; hung_up_early: number; early_rate: number;
  avg_opener: number | null; worst: OpenerClip[];
}

export interface CallTone {
  recording_id: string;
  numbers: CallToneNumbers;
  listen: CallToneListen | null;
  listened_at: string;
  error: string;
  can_listen: boolean;
}

export interface PmMapPin {
  lead_id: string;
  name: string;
  address: string;
  lat: number | null;
  lng: number | null;
  status: "pending" | "cleaned" | "done";
  /** The customer's answer on their latest estimate ("1-6 years", "Brand new (less than 6 months)"). */
  fence_age?: string;
  /** The package on their booking ("Legacy (solid)"); "" when there's no booking. */
  package?: string;
  /** The color they picked; "" while it's still to be shown in person. */
  color?: string;
  color_status?: "picked" | "in_person" | "none";
  /** A "fix" day is a go-back; `note` says what, `done` once it's marked. */
  days: { date: string; task: string; note?: string; done?: boolean }[];
  added: boolean;
  /** Taken off this week's map by hand; the job is untouched. */
  hidden?: boolean;
  /** Held on Google Calendar (purple), deposit not paid. */
  held?: boolean;
  /** A Google Calendar job that matches no customer in the app ("gcal:<event id>"). */
  from_calendar?: boolean;
}

export interface HoursEntry {
  date: string; username: string; name: string; start: string; end: string; minutes: number; hours: number; note: string; updated_at: string;
}
export interface JobVisit {
  username: string; name: string; date: string; task: string;
  arrived_at: string; last_photo_at: string; before: number; after: number;
  left_at: string; reason: string; reason_label: string; note: string; done: Record<string, number>;
  /** Times the worker typed in, adding photos or a check-out they forgot (2026-11-02). */
  arrived_typed?: boolean; left_typed?: boolean; typed?: number;
  /** Office only: where the phone was at check-in / check-out (2026-11-28). */
  arrive_location?: CrewLocationPoint | null; leave_location?: CrewLocationPoint | null;
}
export interface CrewLocationPoint { distance_m: number | null; accuracy_m: number; at: string; label: string }
export interface JobVisitsPayload {
  need: number; today: string; task: string; family: string; before_section: string; after_section: string;
  me: JobVisit | null; visits: JobVisit[]; reasons: Record<string, string>;
  /** My earlier days this week, for checking out one I forgot. */
  earlier?: JobVisit[];
  needs_another_day: { date: string; reason: string; label: string; by: string; note: string; done: Record<string, number> } | null;
}

/** Why a worker shouldn't be on a day (Alan, 2026-11-17): "Brent: Mondays off". */
export interface PmOff { status: "never" | "ask" | "late"; why: string }
/** A paid job with no cleaning or stain day yet (Alan, 2026-11-17). */
export interface PmNeedsDay {
  lead_id: string; name: string; address: string; booked_date: string; total: number; package: string; sqft: number; color: string;
  missing: ("cleaning" | "staining")[]; cleaning_date: string; staining_date: string; too_close: boolean;
}
export interface PmDay {
  lead_id: string; name: string; address: string; date: string; username: string; person: string;
  task: CrewDayTask; order: number; helper: boolean; with: string[]; progress: PmProgress; color: string; completed_at: string; updated_at: string;
  /** Set when this worker is off (or late) that day. */
  off?: PmOff | null;
  staining_days?: { date: string; person: string }[];
  /** The last check-out was a rain-out or a changed job (2026-11-02). */
  needs_day?: { date: string; reason: string; label: string; by: string; note: string; done: Record<string, number> } | null;
  /** Washing services on the job, as labels ("House wash"). */
  pw_services?: string[];
  /** This person's pay on the job: "flat" | "hourly" | "" (not set). Office only. */
  pay_type?: string; pay?: number;
}
/** A go-back (Alan, 2026-10-27): a small job to fix at a customer's, on the
 *  list beside the calendar until it's put on a day. Not a crew day. */
export interface FixJob {
  id: string; lead_id: string; name: string; description: string; date: string; username: string;
  done_at: string; done_by: string; created_at: string; created_by: string;
  /** Got there (the first "I'm here" photo) and how many photos each side (2026-11-02). */
  arrived_at?: string; before_count?: number; after_count?: number;
}
/** A quick $250 waiting for the office's look (Alan, 2026-10-27). */
export interface BookingReviewRow {
  lead_id: string; name: string; phone: string; email: string; status: "open" | "paid";
  sent_at: string; paid_at: string; sent_by: string;
  held: { date: string; day: string; tier: string; color: string; total: number; sent_at: string; shared: boolean } | null;
  /** What the call didn't settle: "a day", "the package", "the colour". */
  missing: string[];
  no_email: boolean;
}
export interface PmTodayJob {
  lead_id: string; name: string; address: string; progress: PmProgress; color: string; completed_at: string;
  updated_at: string; photos_today: number; crew: { person: string; username: string; task: string }[];
  pw_services?: string[];
}
export interface PmPastJob {
  lead_id: string; name: string; address: string; first_day: string; last_day: string; completed_at: string;
  completed_by: string; color: string; progress: PmProgress; crew: { person: string; date: string; task: string }[];
  pw_services?: string[];
}

// --- On call (2026-10-19) ---
export interface OnCallPerson { username: string; name: string; role: string; phone: string; alert_channel: string; ghl_user_id: string; ready: boolean }
export interface OnCallMyShiftBlock { start_min: number; end_min: number; starts_at: string; ends_at: string }
export interface OnCallMyShift { date: string; shifts: OnCallMyShiftBlock[]; current: OnCallMyShiftBlock | null; next: OnCallMyShiftBlock | null }
export interface OnCallBreak {
  id: string; username: string; date: string; start_min: number; end_min: number;
  status: "open" | "taken" | "cancelled"; taken_by: string; name?: string; taken_by_name?: string;
}
export interface LegacyRow {
  lead_id: string;
  name: string;
  phone: string;
  address: string;
  quote: string;
  call_at: string;
  own_brand?: string;
  signature: number;
  legacy: number;
  offer: { outcome: string; at: string; by: string } | null;
}

export interface BucketRow {
  lead_id: string; name: string; phone: string; address: string; price: number;
  sent_at: string; viewed_at: string; views: number; last_talk: string;
  last_text: string; last_text_at: string; why: string;
  /** A Done suggestion read off their last text: said_no, hired_someone… */
  hint: string;
  done: { reason: string; label?: string; by?: string; at?: string } | null;
  review?: string;
}

export interface OnCallTodoRow {
  lead_id: string; name: string; phone: string; address: string; created_at: string;
  came_in: string; refill: boolean;
  /** Need an estimate only: why there's none yet, the one thing to do, the
   *  first call try since the fill (stops the timer), who typed it in by hand. */
  why?: string; do?: string; called_at?: string; attempts?: number; added_by?: string;
  stage: string; next: string; tone: string; key: string; ghl_contact_id?: string; ghl_location_id?: string;
}
export interface OnCallShift { id: string; username: string; date: string; start_min: number; end_min: number }
/** What the Listen button says: the name, then the address (2026-11-11). */
export interface SayText {
  lead_id: string; name: string; address: string; text: string;
  /** "Say it like" overrides typed by staff; "" when not set. */
  say_name: string; say_address: string;
  /** True when the ElevenLabs voice is set up. */
  tts: boolean;
}
export interface OnCallLead {
  lead_id: string; name: string; phone: string; address: string; clock_started: string; waiting_for_morning: boolean;
  on_call: string; fence_height: string; fence_age: string; timeline: string; sides: string | string[]; late_alerted: boolean;
  ghl_contact_id?: string; ghl_location_id?: string;
}
export interface OnCallLogRow {
  lead_id: string; name: string; phone: string; on_call: string; came_in: string; first_call: string;
  minutes: number | null; called_by: string; flag: "on_time" | "late" | "missed" | "waiting";
  /** When they really filled the form; came_in is when the clock started (8 AM for overnight). */
  filled_at?: string; waited_before_start?: number; minutes_total?: number | null; minutes_so_far?: number | null;
  /** Our automatic text after the fill, as proof it went out. */
  text_sent_at?: string;
}
/** Calls where the caller's name reached the customer; double dials = 1. */
export interface OnCallCallCounts {
  week_start: string; today_start: string;
  people: { name: string; today: number; week: number; waiting_today: number; waiting_week: number }[];
}
export interface VaCallback {
  lead_id: string; name: string; phone: string; ghl_contact_id: string; ghl_location_id: string;
  when: string; why: string; overdue: boolean;
}
export interface VaCallbackPerson { username: string; name: string; callbacks: VaCallback[] }
/** One call-back due today on the Hit List: a customer who asked for a call at this time (or we promised one). */
export interface CallbackToday extends VaCallback {
  to: string; to_name: string; source: "stella" | "va";
}
export interface OnCallScore { username: string; name: string; leads: number; called: number; within_5_pct: number; avg_minutes: number | null; missed: number; won: number; close_pct: number }

export interface BookedMonth {
  month: string; booked: number; jobs: number; pace: number; goal: number; goal_set: boolean;
  last_month: number; last_month_jobs: number; estimates_sent: number;
  close_rate: number | null; close_rate_goal: number;
  customers: { key: string; name: string; lead_id: string; first_paid: string; value: number }[];
  /** On the calendar this month: closed customers whose job day is this month. */
  scheduled?: number; scheduled_jobs?: number;
}

/** Follow-Up Engine (2026-10-24): who has a card on both GHL boards. */
export type OverlapCard = {
  opp_id: string; contact_id: string; name: string; phone: string;
  stage: string; status: string; texting: boolean; updated: string;
};
export type BoardOverlap = {
  generated_at: string;
  boards: Record<"at" | "sterling", { total: number; texting: number; by_stage: { stage: string; count: number; texting: boolean }[] }>;
  both: { name: string; phone: string; same_contact: boolean; at: OverlapCard; sterling: OverlapCard; risk: "both_texting" | "one_texting" | "quiet" }[];
  counts: { both: number; both_texting: number; one_texting: number; two_contacts_one_phone: number };
};

/** Fence Photos → By customer (2026-10-25): every customer the crew photographed. */
export type PhotoCustomer = {
  lead_id: string; name: string; address: string; count: number; last: string; cover: string | null;
  kinds: { label: string; count: number }[];
};
export type PhotoCustomerDetail = {
  lead_id: string; name: string; address: string;
  photos: { id: string; url: string; section: string; label: string; side: string; note: string; taken_at: string; damage: boolean }[];
};

export type CrewLineRow = { id: string; name: string; role: string; phone: string; can_text: boolean; unread: number; last_at: string; last: string };
export type CrewLineItem =
  | { kind: "text"; id: string; direction: string; body: string; media: string[]; status: string; at: string }
  | { kind: "call"; id: string; direction: string; seconds: number; transcript: string; status: string; at: string };

export interface GhlUsage {
  day: string;
  our_requests_today: number;
  refused_today: number;
  accounts: { account: string; limit: number; left: number; used: number; share_left: number | null; at: string; low: boolean }[];
  top_endpoints: { endpoint: string; requests: number }[];
  since: string;
  last_at: string;
}

// ── Money → Job margins (2026-11-19) ─────────────────────────────────────
export type MarginTag = "confirmed" | "worked out" | "unconfirmed" | "missing";
export interface MarginValue { value: number | null; tag: MarginTag; note: string }
export interface MarginJob {
  lead_id: string; customer: string; status: "finished" | "in progress"; date: string; finished: string;
  service: string; package: string; cleaning_days: string[]; staining_days: string[]; crew: string[];
  coats: number; sqft: MarginValue; previously_stained: string; wood_type: string; fence_age: string; stain_product: string;
  /** solid | semi-solid | semi-transparent | clear | "" (2026-11-22) */
  opacity: string; solid_upsell: boolean;
  revenue: MarginValue; collected: number; outstanding: number | null;
  labor: MarginValue; hours: number;
  labor_lines: { who: string; date: string; task: string; kind: string; hours: number | null; rate: number | null; cost: number; tag: MarginTag; note: string }[];
  stain: MarginValue; stain_gallons: number;
  stain_lines: { product: string; gallons: number; unit: number; cost: number; tag: MarginTag; note: string }[];
  bleach: MarginValue & { gallons: number }; other: number; fees: MarginValue;
  direct_cost: number; contribution: number | null; contribution_pct: number | null;
  overhead: number | null; ads: number | null; after_overhead: number | null; after_overhead_pct: number | null;
  sqft_per_hour: number | null; labor_per_sqft: number | null; profit_per_sqft: number | null; gal_per_1000: number | null;
  sure: MarginTag; questions: { field: string; q: string }[]; in_totals: boolean;
}
export interface JobMargins {
  since: string; until: string; jobs: MarginJob[];
  overhead: { monthly_overhead: number; monthly_ads: number; jobs_last_30_days: number; overhead_per_job: number | null;
    ads_per_job: number | null; breakdown: Record<string, number>; bank_linked: boolean };
  totals: Record<string, number | null>;
  stain_per_gallon: number; stain_per_gallon_set: boolean; bleach_per_gallon: number;
}

// Shared signed-in request for feature modules (fleetApi.ts, 2026-11-29).
export { request as apiRequest };

// ── Sales workspace (sprint 2026-12-01, docs/audits/sprint-contracts.md) ──
// Closers (Alan + Amy, equal), the follow-up queue (Gioconda "Lily"), the
// A/B sequence editor, the sales switches and the 5-stage sales board. The
// backends land in parallel: every screen treats a 404/405 as "not live yet"
// (see isNotLive). Field names the contract doesn't spell out are read
// defensively by the normalisers below.

/** True when the endpoint isn't on the server yet (404 / 405). */
export function isNotLive(e: unknown): boolean {
  const m = e instanceof Error ? e.message : String(e ?? "");
  return /^(404|405)\b/.test(m);
}

/** True when the server refused because someone else got there first. */
export function isConflict(e: unknown): boolean {
  const m = e instanceof Error ? e.message : String(e ?? "");
  return /^409\b/.test(m);
}

export type CloserAvailability = "available" | "on_call" | "off";

export interface Closer {
  username: string;
  name: string;
  availability: CloserAvailability;
  availability_at: string;
  /** Open new-lead / hand-back tasks (if the server sends it). */
  open_tasks?: number;
}

/** Olga texts customers as Amy; the closers' screens say Amy too. */
export function closerName(username: string, name?: string): string {
  const u = (username || "").toLowerCase();
  if (u === "olga") return "Amy";
  if (u === "alanbonner") return "Alan";
  return name || username || "Someone";
}

function normAvailability(v: unknown): CloserAvailability {
  const s = String(v || "").toLowerCase().replace(/[\s-]+/g, "_");
  if (s === "available") return "available";
  if (s === "on_call" || s === "on_a_call" || s === "busy") return "on_call";
  return "off";
}

function normCloser(r: Record<string, unknown>): Closer {
  const username = String(r.username ?? r.user ?? "");
  return {
    username,
    name: String(r.name ?? r.display_name ?? username),
    availability: normAvailability(r.availability),
    availability_at: String(r.availability_at ?? ""),
    open_tasks: typeof r.open_tasks === "number" ? r.open_tasks : undefined,
  };
}

export interface ClaimResult { ok: boolean; claimed_by: string; claimed_by_name?: string }

/** A lead on the On call queue, with the claim lock when the server sends it. */
export type ClaimableLead = OnCallLead & { claimed_by?: string; claimed_by_name?: string };

export type SalesTaskOutcome = "no_answer" | "talked_not_now" | "ready_to_close" | "deferred" | "stop" | "done";

export type ReadyToCloseReason = "wants_to_book" | "price_or_discount" | "choosing_package" | "financing" | "color_or_hoa_decided";

export const READY_TO_CLOSE_REASONS: { key: ReadyToCloseReason; label: string }[] = [
  { key: "wants_to_book", label: "Wants to book" },
  { key: "price_or_discount", label: "Price or discount question" },
  { key: "choosing_package", label: "Choosing a package" },
  { key: "financing", label: "Financing" },
  { key: "color_or_hoa_decided", label: "Color or HOA decided" },
];

export interface SalesTask {
  id: string;
  lead_id: string;
  kind: string;                 // new_lead | closer_handback | promised_callback | followup_touch | agreed_reconnect | estimate_correction
  due_at: string;
  all_day: boolean;
  note: string;
  status: string;
  assigned_to: string;
  run_id: string;
  step_index: number | null;
  contact_name: string;
  address: string;
  phone: string;
  family: string;               // "A" | "B" | ""
  sequence_name: string;
  day_offset: number | null;
  script: string;
  last_interaction: string;
  last_interaction_at: string;
  overdue: boolean;
}

/** One row of GET /api/sales-action-queue (Phase 2D, read-only). */
export interface SalesActionRow {
  lead_id: string;
  type: string;
  type_label: string;
  reason: string;
  at: string;
  age_text: string;
  age_minutes: number;
  contact_name: string;
  owner: string;
  assignee: string;
  suggested_action: "" | "call" | "text" | "email";
  blocked: boolean;
  blocked_reason: string;
  contact_status: string;
  priority: number;
}

function str(v: unknown): string { return v == null ? "" : String(v); }
function numOrNull(v: unknown): number | null {
  if (v == null || v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

function normSalesTask(r: Record<string, unknown>): SalesTask {
  const lead = (r.lead && typeof r.lead === "object" ? r.lead : {}) as Record<string, unknown>;
  const step = (r.step && typeof r.step === "object" ? r.step : {}) as Record<string, unknown>;
  const last = r.last_interaction;
  const lastObj = (last && typeof last === "object" ? last : {}) as Record<string, unknown>;
  const due = str(r.due_at);
  return {
    id: str(r.id),
    lead_id: str(r.lead_id ?? lead.id),
    kind: str(r.kind || "followup_touch"),
    due_at: due,
    all_day: !!r.all_day,
    note: str(r.note),
    status: str(r.status || "pending"),
    assigned_to: str(r.assigned_to),
    run_id: str(r.run_id),
    step_index: numOrNull(r.step_index),
    contact_name: str(r.contact_name ?? r.name ?? lead.contact_name ?? lead.name),
    address: str(r.address ?? lead.address),
    phone: str(r.phone ?? r.contact_phone ?? lead.contact_phone ?? lead.phone),
    family: str(r.family ?? r.sequence_family ?? step.family).toUpperCase(),
    sequence_name: str(r.sequence_name ?? r.sequence ?? step.sequence_name),
    day_offset: numOrNull(r.day_offset ?? step.day_offset),
    script: str(r.script ?? r.script_note ?? step.text ?? step.message_template),
    last_interaction: typeof last === "string" ? last : str(lastObj.summary ?? lastObj.text ?? lastObj.body),
    last_interaction_at: str(r.last_interaction_at ?? lastObj.at ?? lastObj.created_at),
    overdue: typeof r.overdue === "boolean" ? r.overdue : (!!due && new Date(due).getTime() < Date.now()),
  };
}

export type SequenceFamily = "A" | "B";

export interface SalesSequenceStep {
  id: string;
  sequence_id: string;
  sequence_name: string;
  position: number;
  day_offset: number | null;
  kind: string;                 // sms | email | call_task | mail
  text: string;
  enabled: boolean;
  approved_at: string;
  approved_by: string;
}

function normStep(r: Record<string, unknown>, seqName = ""): SalesSequenceStep {
  return {
    id: str(r.id),
    sequence_id: str(r.sequence_id),
    sequence_name: str(r.sequence_name || seqName),
    position: Number(r.position ?? 0) || 0,
    day_offset: numOrNull(r.day_offset),
    kind: str(r.kind || r.channel || "sms"),
    text: str(r.text ?? r.script ?? r.message_template),
    enabled: r.enabled === undefined ? true : !!r.enabled,
    approved_at: str(r.approved_at),
    approved_by: str(r.approved_by),
  };
}

export interface ShadowRow {
  date: string;                 // YYYY-MM-DD (Houston)
  at: string;
  lead_id: string;
  name: string;
  family: string;
  step: string;
  kind: string;
  text: string;
  /** Why it would NOT have gone out (eligibility reason code), "" = would send. */
  blocked: string;
}
export interface ShadowDay { date: string; rows: ShadowRow[]; would_send: number; blocked: number }

function normShadowRow(r: Record<string, unknown>, date = ""): ShadowRow {
  const at = str(r.at ?? r.would_send_at ?? r.created_at ?? r.due_at);
  const d = str(r.date || date) || (at ? new Date(at).toLocaleDateString("en-CA", { timeZone: "America/Chicago" }) : "");
  const reason = str(r.blocked_reason ?? r.reason ?? r.eligibility);
  const blocked = r.would_send === false || r.blocked === true ? (reason && reason !== "ok" ? reason : "blocked") : (reason && reason !== "ok" ? reason : "");
  return {
    date: d, at,
    lead_id: str(r.lead_id),
    name: str(r.name ?? r.contact_name),
    family: str(r.family).toUpperCase(),
    step: str(r.step ?? r.step_label ?? (r.step_index != null ? `step ${Number(r.step_index) + 1}` : "")),
    kind: str(r.kind ?? r.channel),
    text: str(r.text ?? r.body),
    blocked,
  };
}

export const SALES_FLAG_KEYS = [
  "closer_routing_on", "dashboard_owns_new_leads", "followup_shadow",
  "historical_recovery_on", "meta_capi_on", "followup_master_on",
] as const;
export type SalesFlagKey = typeof SALES_FLAG_KEYS[number];

function normFlags(r: unknown): Record<string, boolean> {
  const o = (r && typeof r === "object" ? r : {}) as Record<string, unknown>;
  const src = (o.flags && typeof o.flags === "object" ? o.flags : o) as Record<string, unknown>;
  const out: Record<string, boolean> = {};
  for (const [k, v] of Object.entries(src)) {
    if (typeof v === "boolean") out[k] = v;
    else if (typeof v === "string") out[k] = ["1", "true", "on", "yes"].includes(v.toLowerCase());
    else if (typeof v === "number") out[k] = v !== 0;
  }
  return out;
}

// Six stages since Phase 2B (2026-12-02), matching GHL "Sterling Sales".
// Stored keys stay estimate_sent / closed (= Estimate Presented / Closed Lost).
export type SalesStage = "new_lead" | "info_needed" | "estimate_sent" | "won" | "closed" | "campaign_completed";
export const SALES_STAGES: { key: SalesStage; label: string }[] = [
  { key: "new_lead", label: "New lead" },
  { key: "info_needed", label: "Info needed" },
  { key: "estimate_sent", label: "Estimate presented" },
  { key: "won", label: "Closed Won" },
  { key: "closed", label: "Closed lost" },
  { key: "campaign_completed", label: "Campaign completed" },
];

export interface SalesBoardCard {
  lead_id: string;
  name: string;
  address: string;
  amount: number | null;
  stage_at: string;
  owner: string;
  note: string;
  /** Closed lost: why, in words; auto = the system moved them on its own (can be put back). */
  lost_words?: string;
  auto_lost?: boolean;
  /** Closed lost pills: every saved reason, primary first (empty = none saved, none shown). */
  lost_badges?: string[];
}
// Sales board > Follow-up track: the customers enrolled in Sequence B, on
// the follow-up (1..27) their enrollment says. Read-only.
export interface FollowupTrackCard {
  id: string; name: string; address: string; day: number; estimate_sent_at: string; signature_value: number;
  on_since: string; call_today: boolean; call_overdue: boolean; called: boolean; last_call_at: string;
  next: number; next_due: string;
  /** When THIS follow-up goes (ISO) and the same in words: the card's countdown. */
  due_at?: string; due_label?: string;
  /** The timed call (#2): waiting = the hour before the call window, open = the 2 hours to call, text_due = nobody called, text_only = the customer said not to call. */
  call_state?: "" | "waiting" | "open" | "text_due" | "called" | "text_only";
  call_opens_at?: string; call_opens_label?: string; text_at?: string; text_at_label?: string;
  /** Open-hours seconds left on the current timer when the page was built (the clock stops while we are closed). */
  open_seconds_left?: number;
}
export interface FollowupTrackColumn {
  number: number; day: string; purpose: string; kind: string; who: string; hot: boolean;
  count: number; calls_today: number; cards: FollowupTrackCard[];
  /** What happens on this follow-up, for the VAs (1-12 for now; null after). */
  guide?: FollowupGuide | null;
  /** A text or email step that also gets a call (#6, #9, #11). */
  call_too?: boolean;
  /** What the must-make call is for (#2, #6, #9, #11, #12); "" otherwise. */
  call_purpose?: string;
}
export interface FollowupGuide {
  what: string; when: string; how: string[];
  /** `case` = which customer this wording is for ("" when it is the only
   *  one); `channel` = sms | mms | email | call_script | voicemail | backup_sms. */
  messages: { case: string; channel: string; kind: string; subject: string; text: string;
    /** The real picture, video or link that goes with the words. */
    media: BlueprintMedia[] }[];
}
/** The exact text one customer gets on a follow-up (and its picture). */
export interface FollowupTrackPreview {
  lead_id: string; n: number; as_of: string;
  messages: { channel: string; version: string; text: string; photos: string[]; blocked: string }[];
}
export interface FollowupTrack {
  columns: FollowupTrackColumn[]; total: number; calls_today: { lilly: number; alan: number };
  hot: { from: number; to: number; count: number }; note: string; generated_at: string;
  /** True while we are inside the approved contact hours (timers only run then). */
  open_now?: boolean;
}
export interface SalesBoardColumn { key: SalesStage; label: string; count: number; money: number; leads: SalesBoardCard[] }

function normBoard(r: unknown): SalesBoardColumn[] {
  const o = (r && typeof r === "object" ? r : {}) as Record<string, unknown>;
  const raw = o.columns;
  const list: Record<string, unknown>[] = Array.isArray(raw)
    ? raw as Record<string, unknown>[]
    : raw && typeof raw === "object"
      ? Object.entries(raw as Record<string, unknown>).map(([k, v]) => ({ key: k, ...(v as Record<string, unknown>) }))
      : [];
  return SALES_STAGES.map(({ key, label }) => {
    const c = list.find((x) => str(x.key ?? x.stage) === key) || {};
    const leadsRaw = (Array.isArray(c.leads) ? c.leads : Array.isArray(c.cards) ? c.cards : []) as Record<string, unknown>[];
    const leads = leadsRaw.map((l) => ({
      lead_id: str(l.lead_id ?? l.id),
      name: str(l.name ?? l.contact_name),
      address: str(l.address),
      amount: numOrNull(l.amount ?? l.signature_value ?? l.money ?? l.value ?? l.estimate_total),
      stage_at: str(l.stage_at ?? l.sales_stage_at),
      owner: str(l.owner ?? l.deal_owner ?? l.claimed_by),
      note: str(l.note ?? l.reason),
      lost_words: str(l.lost_words),
      auto_lost: l.auto_lost === true,
      lost_badges: Array.isArray(l.lost_badges) ? (l.lost_badges as unknown[]).map(str).filter(Boolean) : [],
    }));
    return {
      key, label: str(c.label) || label,
      count: Number(c.count ?? leads.length) || 0,
      money: Number(c.money ?? c.signature_total ?? c.total ?? leads.reduce((s, l) => s + (l.amount || 0), 0)) || 0,
      leads,
    };
  });
}

// Sequence B owner blueprint (handoff 2026-12-05), read-only preview.
export type BlueprintTouch = {
  variant: string; when: string; channel: string; subject: string; text: string;
  blocked: string; dropped: string[]; segments: number; encoding: string; approved: boolean;
};
export type BlueprintSlot = {
  number: number; day: string; purpose: string; kind: string; status: "approved" | "pending" | "placeholder";
  notes: string; example_due: string; reminder_min: number | null; grace_min: number | null; call_day?: boolean; assignee?: string;
  variants: { key: string; channel: string; when: string; subject: string; body: string; asset: string; approved: boolean }[];
  previews?: Record<string, { offer: BlueprintTouch[]; no_offer: BlueprintTouch[] }>;
  versions?: BlueprintVersion[]; waiting?: string[];
};
export type BlueprintMedia = { type: "image" | "video" | "link" | "missing"; url?: string; poster?: string; page?: string; label?: string; source?: string; note?: string };
export type BlueprintVersion = {
  key: string; channel: string; when: string; subject: string; text: string; approved: boolean; uses_offer: boolean; group?: string;
  filled: string[]; offer_bits: string[]; media: BlueprintMedia[]; segments: number; unrendered: string;
};
export type BlueprintOverviewRow = { number: number; day: string; purpose: string; channel: string; kind: string; status: BlueprintSlot["status"] };
export type BlueprintEngineStatus = { saved: boolean; steps: number; matches: boolean; enabled: number; approved: number; versions: string[]; note: string };
export type SequenceBBlueprint = {
  version: string; fingerprint?: string; engine?: BlueprintEngineStatus; overview?: BlueprintOverviewRow[]; hours: string; example_anchor: string; example_walkthrough_end: string;
  samples?: Record<string, string>; example_customer?: string; preview_offer: string; live_offer: string;
  pre_sequence: { key: string; channel: string; when: string; body: string; approved: boolean }[];
  slots: BlueprintSlot[]; blockers: string[]; problems: string[];
  assets: Record<string, { file: string; for: string; needs: string }>;
};

/** The piggy bank (follow-up 3): a finished job that could be shown to a customer with a fence the same age. */
export interface PiggyJob {
  lead_id: string; name: string; city: string; fence_age: string;
  /** "" = the customer never said how old the fence is. */
  bracket: string; color: string; package: string; finished_on: string;
  after: string[]; before: string[];
  example: { id: string; approved: boolean; photos: string[]; city: string } | null;
}
export interface PiggyBank {
  jobs: PiggyJob[];
  brackets: { key: string; label: string; approved: number; jobs: number }[];
  age_unknown: number;
}

export type AutoLostInfo = {
  reason: string; words: string; quote: string; at: string; from_stage: string; can_put_back: boolean;
  /** Every saved reason as pill words, primary first. */
  badges?: string[];
  /** When and where the customer said it (may be empty), who moved the card, and how. */
  said_at?: string; channel?: string; moved_by?: string; kind?: "automatic" | "reviewed" | "manual";
};

export const salesApi = {
  sequenceBBlueprint: () => request<SequenceBBlueprint>("/api/followups/sequence-b-blueprint"),
  piggyBank: () => request<PiggyBank>("/api/project-examples/candidates"),
  piggySave: (lead_id: string, photos: string[]) =>
    request<{ id: string }>("/api/project-examples/from-job", { method: "POST", body: JSON.stringify({ lead_id, photos }) }),
  piggyJobColor: (lead_id: string, color: string) =>
    request<{ color: string }>("/api/project-examples/job-color", { method: "POST", body: JSON.stringify({ lead_id, color }) }),
  piggyJobAge: (lead_id: string, fence_age: string) =>
    request<{ fence_age: string; estimates: number; examples: number }>("/api/project-examples/job-age", { method: "POST", body: JSON.stringify({ lead_id, fence_age }) }),
  piggyApprove: (id: string, approved: boolean) =>
    request<{ id: string }>(`/api/project-examples/${id}/approve`, { method: "POST", body: JSON.stringify({ approved }) }),
  piggyThumb: async (photoId: string) => {
    const token = getToken();
    const res = await fetch(`${BASE}/api/project-examples/photo/${photoId}/thumb`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) return null;
    return URL.createObjectURL(await res.blob());
  },
  // BE1: closers + claims
  closers: async (): Promise<Closer[]> => {
    const r = await request<unknown>("/api/closers");
    const list = Array.isArray(r) ? r : ((r as { closers?: unknown[] })?.closers ?? []);
    return (list as Record<string, unknown>[]).map(normCloser);
  },
  setMyAvailability: (availability: CloserAvailability) =>
    request<Record<string, unknown>>("/api/closers/me/availability", { method: "POST", body: JSON.stringify({ availability }) }),
  claimLead: async (leadId: string): Promise<ClaimResult> => {
    const r = await request<Record<string, unknown>>(`/api/leads/${encodeURIComponent(leadId)}/claim`, { method: "POST" });
    return { ok: r?.ok !== false, claimed_by: str(r?.claimed_by), claimed_by_name: r?.claimed_by_name ? str(r.claimed_by_name) : undefined };
  },
  // BE1: tasks
  myTasks: async (): Promise<{ tasks: SalesTask[]; overdue: number }> => {
    const r = await request<unknown>("/api/sales-tasks/mine");
    const list = Array.isArray(r) ? r : ((r as { tasks?: unknown[] })?.tasks ?? []);
    const tasks = (list as Record<string, unknown>[]).map(normSalesTask)
      .sort((a, b) => (a.due_at || "9999").localeCompare(b.due_at || "9999"));
    const od = (r as { overdue?: unknown })?.overdue;
    return { tasks, overdue: typeof od === "number" ? od : tasks.filter((t) => t.overdue).length };
  },
  taskOutcome: (taskId: string, body: { outcome: SalesTaskOutcome; note?: string; defer_until?: string; reason?: ReadyToCloseReason }) =>
    request<Record<string, unknown>>(`/api/sales-tasks/${encodeURIComponent(taskId)}/outcome`, {
      method: "POST", body: JSON.stringify({ note: "", ...body }),
    }),
  actionQueue: async (): Promise<SalesActionRow[]> => {
    const r = await request<{ rows?: SalesActionRow[] }>("/api/sales-action-queue");
    return Array.isArray(r?.rows) ? r.rows : [];
  },
  readyToClose: (leadId: string, reason: ReadyToCloseReason) =>
    request<Record<string, unknown>>(`/api/leads/${encodeURIComponent(leadId)}/ready-to-close`, { method: "POST", body: JSON.stringify({ reason }) }),
  // BE2: sequences, shadow report, switches
  sequenceSteps: async (family: SequenceFamily): Promise<SalesSequenceStep[]> => {
    const r = await request<Record<string, unknown>>(`/api/followups/sequences?family=${family}`);
    if (Array.isArray(r?.steps)) return (r.steps as Record<string, unknown>[]).map((s) => normStep(s)).sort((a, b) => (a.day_offset ?? 0) - (b.day_offset ?? 0) || a.position - b.position);
    const seqs = (Array.isArray(r?.sequences) ? r.sequences : []) as Record<string, unknown>[];
    const nested = seqs.filter((s) => Array.isArray(s.steps));
    // The old list (no family filter, no steps) means the new endpoint isn't live.
    if (!nested.length) throw new Error("404: sequence steps not live yet");
    return nested.flatMap((s) => (s.steps as Record<string, unknown>[]).map((x) => normStep(x, str(s.name))))
      .sort((a, b) => (a.day_offset ?? 0) - (b.day_offset ?? 0) || a.position - b.position);
  },
  approveStep: (stepId: string) =>
    request<Record<string, unknown>>(`/api/followups/steps/${encodeURIComponent(stepId)}/approve`, { method: "POST" }),
  disableStep: (stepId: string) =>
    request<Record<string, unknown>>(`/api/followups/steps/${encodeURIComponent(stepId)}/disable`, { method: "POST" }),
  shadowReport: async (days = 30): Promise<ShadowDay[]> => {
    const r = await request<Record<string, unknown>>(`/api/followups/shadow-report?days=${days}`);
    let rows: ShadowRow[] = [];
    const byDay = r?.by_day ?? (Array.isArray(r?.days) ? r.days : null);
    if (Array.isArray(byDay)) {
      for (const d of byDay as Record<string, unknown>[]) {
        const items = (Array.isArray(d.rows) ? d.rows : Array.isArray(d.items) ? d.items : []) as Record<string, unknown>[];
        rows.push(...items.map((x) => normShadowRow(x, str(d.date))));
      }
    } else {
      const flat = (Array.isArray(r?.rows) ? r.rows : Array.isArray(r?.events) ? r.events : Array.isArray(r) ? r : []) as Record<string, unknown>[];
      rows = flat.map((x) => normShadowRow(x));
    }
    const m = new Map<string, ShadowRow[]>();
    for (const x of rows) { const k = x.date || "Unknown day"; if (!m.has(k)) m.set(k, []); m.get(k)!.push(x); }
    return [...m.entries()].sort((a, b) => b[0].localeCompare(a[0]))
      .map(([date, rs]) => ({ date, rows: rs, would_send: rs.filter((x) => !x.blocked).length, blocked: rs.filter((x) => !!x.blocked).length }));
  },
  salesFlags: async (): Promise<Record<string, boolean>> => normFlags(await request<unknown>("/api/sales-flags")),
  setSalesFlag: async (key: SalesFlagKey, on: boolean): Promise<Record<string, boolean>> =>
    normFlags(await request<unknown>("/api/sales-flags", { method: "POST", body: JSON.stringify({ key, on }) })),
  // BE3: sales board
  /** `full` = the stages to send every card for; the others stop at the newest 50. */
  salesBoard: async (full: SalesStage[] = []): Promise<SalesBoardColumn[]> =>
    normBoard(await request<unknown>(`/api/sales-board${full.length ? `?full=${full.join(",")}` : ""}`)),
  followupTrack: () => request<FollowupTrack>("/api/sales-board/followup-track"),
  followupTrackPreview: (leadId: string, n: number) =>
    request<FollowupTrackPreview>(`/api/sales-board/followup-track/${encodeURIComponent(leadId)}/preview?n=${n}`),
  autoLost: (leadId: string) =>
    request<{ auto_lost: AutoLostInfo | null }>(`/api/leads/${encodeURIComponent(leadId)}/auto-lost`),
  putBack: (leadId: string) =>
    request<{ id: string; sales_stage: string }>(`/api/leads/${encodeURIComponent(leadId)}/put-back`, { method: "POST" }),
  setSalesStage: (leadId: string, to: SalesStage, reason = "") =>
    request<Record<string, unknown>>(`/api/leads/${encodeURIComponent(leadId)}/sales-stage`, { method: "POST", body: JSON.stringify({ to, reason }) }),
};

// ── Property Care (A&T extras from the cleaner's photos, 2026-12-12) ──────
export interface PcService { key: string; label: string; hint: string }
export interface PcCrewState {
  on: boolean;
  /** The office always sees the boxes; the crew only once they're switched on. */
  visible: boolean;
  services: PcService[];
  picked: string[];
  no_extra: boolean;
  cant_reason: string;
  status: "draft" | "submitted" | "closed";
  submitted_at: string;
  photo_counts: Record<string, number>;
}
export interface PcMetric { key: string; label: string; kind: "sqft" | "lf" | "count" | "choice" | "text"; options?: number[] }
export interface PcRate { label: string; pref: string; reg: string }
export interface PcGuide {
  version: number;
  regular_is_real: boolean;
  visit_min_cents: number;
  services: Record<string, { rates: Record<string, PcRate>; min_pref_cents: number; min_reg_cents: number }>;
}
export interface PcLine {
  service: string; label: string;
  priced: boolean; problems: string[]; ready: boolean;
  pref_cents: number | null; reg_cents: number | null; final_cents: number | null;
  metrics: Record<string, string | number>; source: string;
  cost_cents: number | null; cost_note: string;
  override_cents: number | null; override_reason: string;
  excluded: boolean; exclude_reason: string;
  margin_pct: number | null; max_cost_cents: number | null; min_safe_cents: number | null;
  show_regular: boolean; savings_cents: number; needs_bundle: boolean; at_minimum?: boolean; note?: string;
}
export type PcLane = "needs_pricing" | "ready_to_send" | "needs_review" | "in_progress" | "no_opportunities" | "closed";
export interface PcItem {
  id: string; lead_id: string; name: string; address: string; lane: PcLane; status: string;
  services: { key: string; label: string }[]; photo_counts: Record<string, number>;
  total_cents: number | null; submitted_at: string; submitted_by: string;
  cant_reason: string; no_extra: boolean; alert_status: string; revision: number; updated_at: string;
}
export interface PcDetail extends PcItem {
  phone: string;
  lines: PcLine[];
  photos: Record<string, CompanyCamPhoto[]>;
  message: string;
  metrics: Record<string, PcMetric[]>;
  guide: PcGuide;
  close_reason: string;
  log: { at: string; by: string; what: string }[];
  can_send: boolean;
}
export interface PcLinePatch {
  metrics?: Record<string, string | number>; source?: string;
  cost_cents?: number; cost_note?: string; clear_cost?: boolean;
  override_cents?: number; override_reason?: string; clear_override?: boolean;
  excluded?: boolean; exclude_reason?: string;
}
export const propertyCareApi = {
  crewState: (leadId: string) => request<PcCrewState>(`/api/company-cam/${leadId}/inspection`),
  crewSave: (leadId: string, body: { services?: string[]; no_extra?: boolean; cant_reason?: string }) =>
    request<PcCrewState>(`/api/company-cam/${leadId}/inspection`, { method: "PUT", body: JSON.stringify(body) }),
  crewSubmit: (leadId: string) =>
    request<PcCrewState>(`/api/company-cam/${leadId}/inspection/submit`, { method: "POST" }),
  board: () => request<{ lanes: { key: PcLane; label: string }[]; items: PcItem[]; crew_on: boolean }>("/api/property-care"),
  detail: (id: string) => request<PcDetail>(`/api/property-care/${id}`),
  patch: (id: string, body: { lines?: Record<string, PcLinePatch>; message?: string; close_reason?: string; reopen?: boolean }) =>
    request<PcDetail>(`/api/property-care/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  guide: () => request<{ guide: PcGuide; services: PcService[]; metrics: Record<string, PcMetric[]>; history: { at: string; by: string; version: number }[] }>("/api/property-care/price-guide"),
  saveGuide: (guide: Partial<PcGuide>) =>
    request<{ guide: PcGuide; history: { at: string; by: string; version: number }[] }>("/api/property-care/price-guide", { method: "PUT", body: JSON.stringify(guide) }),
  calc: (service: string, metrics: Record<string, string | number>, cost_cents?: number) =>
    request<PcLine>("/api/property-care/calc", { method: "POST", body: JSON.stringify({ service, metrics, cost_cents }) }),
  crewSwitch: (on: boolean) =>
    request<{ crew_on: boolean }>("/api/property-care/crew-switch", { method: "PUT", body: JSON.stringify({ on }) }),
};

// ── HOA / Commercial (brief V2, 2026-12-19) ─────────────────────────────
// Research, automatic contact screening, batches and pipeline for
// association-owned fences. Separate from leads and every residential
// sequence. Batches / switches are admin-only on the server; nothing here
// sends an email.
export type HoaEvidence = { url: string; note: string; source?: string; date?: string; source_type?: string; source_kind?: string };
export interface HoaAssociation {
  id: string; association_group_id: string; legal_name: string; display_name: string; neighborhood: string;
  county: string; city: string; physical_address: string; geography_status: string; priority: string;
  dedupe_status: string; possible_duplicate_count: number; mgmt_org_id: string; org_name?: string;
  qualification_tier: string; tier: string; wood_fence_fit: string; fence_material: string; fence_ownership: string;
  fence_condition: string; linear_ft: number | null; linear_ft_source: string; stain_requirements: string;
  assessment_status: string; current_vendor: string; bid_cycle: string; conflict_flag: string; status: string;
  marker: string; hold_reason: string; existing_client: number; assigned_va: string; next_action: string;
  next_review_at: string; updated_at: string; evidence: HoaEvidence[]; checklist: Record<string, boolean>;
  commercial_fit: string; contact_eligibility: string;
}
export interface HoaContact {
  id: string; email: string; name: string; first_name: string; last_name: string; role: string; phone: string;
  org_id: string; org_name?: string; mailbox_kind: string; channel_type: string; source_type: string; source_url: string;
  source_date: string; verification_status: string; verified_by: string; verified_at: string; deliverability: string;
  consent: string; send_approved: number; approved_by: string; approved_at: string; generic_override_reason: string;
  suppressed: number; suppressed_reason: string; residential_overlap: string; hold_reason: string;
  last_outreach_at: string; reply_count: number; notes: string; evidence: HoaEvidence[]; links?: number;
  syntax_valid: number; domain_check: string; source_use: string; channel_purpose: string; eligibility: string;
  eligibility_checked_at: string; suggested_campaign: string; best_association_id: string;
  corroborated_url: string; corroborated_at: string; reason_codes: string[]; reasons: string[];
}
export interface HoaOrg {
  id: string; name: string; market: string; priority: string; website: string; vendor_onboarding_url: string;
  lock_contact_id: string; lock_since: string; independent_managers_ok: number; existing_client: number;
  assigned_contact_id: string; notes: string; source_urls: string[]; communities: number; contacts: number;
}
export interface HoaTask {
  id: string; kind: string; title: string; status: string; due_at: string; assigned_to: string; note: string;
  association_id: string; contact_id: string; association: string; contact: string; created_at: string;
}
export interface HoaOpportunity {
  id: string; association_id: string; association?: string; decision_maker_contact_id: string; stage: string;
  quoted_value_cents: number | null; expected_value_cents: number | null; proposal_scope: string; job_scope: string;
  board_decision_date: string; next_action: string; owner: string; notes: string; won_at: string; lost_reason: string;
  links: string[]; created_at: string; updated_at: string;
}
export interface HoaCaps { phase: string; label: string; first: number; total: number; provider_limit: number }
export interface HoaSwitches {
  campaign_on: boolean; sender_on: boolean; dry_run: boolean; pilot_cap: number; batch_max: number; transport: string;
  transport_ready: boolean; identity: Record<string, string>; identity_missing: string[];
  proposed_sender: { from_name: string; from_email: string; status: string }; caps: HoaCaps;
  ramp: Record<string, { label: string; first: number; total: number }>; min_gap_seconds: number; pause_reason: string;
  case_study_approved: boolean; case_study_text: string; discovery_sources: unknown[]; approved_links: string[];
}
export interface HoaMetrics {
  registry_rows: number; provisional_associations: number; management_orgs: number; communities_with_a_contact: number;
  professional_contacts: number; unique_emails: number; unique_valid_emails: number; channel_eligible: number;
  held: number; excluded: number; held_by_reason: Record<string, number>; excluded_by_reason: Record<string, number>;
  batch_approved: number; sent: number; first_touches_sent: number; delivered: number; bounced: number; opted_out: number;
  complaints: number; replies: number; positive_replies: number; commercial_qualifications: number; walkthroughs: number;
  proposals: number; wins: number; revenue_cents: number; communities_by_stage: Record<string, number>;
}
export interface HoaPlanning {
  average_contract: number; wins_needed: number; goal: number; assumed_close_rate: number; proposals_needed: number;
  eligible_unique_contacts: number; first_touches_per_day: number; business_days_for_first_touches: number;
  plus_follow_up_business_days: number; note: string;
}
export interface HoaSummary {
  source_records: number; source_historical_only: number; associations: number; provisional_groups: number;
  by_priority: Record<string, number>; by_tier: Record<string, number>; by_status: Record<string, number>;
  by_marker: Record<string, number>; orgs: number; contacts: number; contacts_with_email: number;
  contacts_by_kind: Record<string, number>; contacts_verified: number; contacts_approved: number; suppressed: number;
  contacts_by_eligibility: Record<string, number>;
  enrollments: Record<string, number>; steps: Record<string, number>; open_tasks: number; opportunities_open: number;
  won_count: number; won_value_cents: number; switches: HoaSwitches; global_blocks: string[];
  metrics: HoaMetrics; planning: HoaPlanning;
  imports: { kind: string; dry_run: boolean; at: string; counts: Record<string, unknown> }[];
}
export interface HoaPreview {
  to: string; campaign: string; version: string; would_send: boolean; contact_blocks: string[]; global_blocks: string[];
  association_id: string; caps: HoaCaps;
  steps: { day: number; scheduled_for: string; subject: string; body: string; unresolved: string[] }[];
}
export interface HoaBatchMember {
  id: string; contact_id: string; association_id: string; campaign_key: string; review_status: string;
  reviewed_by: string; reviewed_at: string; review_note: string; custom_subject_1: string; custom_body_1: string;
  contact: HoaContact | null; community: string; community_tier: string; company: string; blocks: string[];
}
export interface HoaBatch {
  id: string; kind: string; status: string; size_limit: number; created_by: string; approved_by: string;
  approved_at: string; enrolled_at: string; notes: string; created_at: string;
  counts: { members: number; ok: number; rejected: number; pending: number }; members?: HoaBatchMember[];
}
export interface HoaAssociationDetail {
  association: HoaAssociation;
  org: { id: string; name: string; market: string; priority: string; lock_contact_id: string; existing_client: number } | null;
  sources: { id: string; association_name: string; county_reported: string; city_reported: string; zip_reported: string;
    certificate_url: string; priority: string; geography_status: string; source_kind: string; source_date: string;
    in_latest_export: number; historical_only: number; review_flag: string; possible_duplicate_group_size: number;
    matched_counties: string[] }[];
  contacts: (HoaContact & { link: { relationship: string; source_ref: string; source_url: string; observed_name: string; observed_role: string } })[];
  community_holds: string[];
  tasks: { id: string; kind: string; title: string; status: string; due_at: string; assigned_to: string; note: string }[];
  opportunities: HoaOpportunity[];
  drafts: { id: string; contact_id: string; subject: string; body: string; notes: string; status: string; evidence: string[] }[];
  stages: string[]; system_stages: string[]; markers: string[];
}
export interface HoaEvidenceIn {
  source_url: string; source_kind: string; retrieved_at: string; inquiry_evidence: string; email_seen_on_source: boolean;
  email?: string; name?: string; role?: string; phone?: string; association_id?: string; org_id?: string; match_note?: string;
}
const qs = (p: Record<string, string | number | undefined>) =>
  Object.entries(p).filter(([, v]) => v !== undefined && v !== "").map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`).join("&");
const post = <T,>(url: string, body?: unknown) =>
  request<T>(url, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });
export const hoaApi = {
  summary: () => request<HoaSummary>("/api/hoa/summary"),
  associations: (p: Record<string, string | number | undefined>) =>
    request<{ total: number; rows: HoaAssociation[] }>(`/api/hoa/associations?${qs(p)}`),
  association: (id: string) => request<HoaAssociationDetail>(`/api/hoa/associations/${id}`),
  patchAssociation: (id: string, body: Partial<HoaAssociation> & { add_evidence?: { url: string; note: string } }) =>
    request<HoaAssociation>(`/api/hoa/associations/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  qualify: (id: string, body: { outcome: string; controls_wood?: string; scope?: string; timing?: string; decision_maker?: string; assessment_useful?: string; note?: string }) =>
    post<HoaAssociation>(`/api/hoa/associations/${id}/qualify`, body),
  orgs: () => request<HoaOrg[]>("/api/hoa/orgs"),
  org: (id: string) => request<{ org: HoaOrg; communities: HoaAssociation[]; contacts: HoaContact[] }>(`/api/hoa/orgs/${id}`),
  patchOrg: (id: string, body: { independent_managers_ok?: boolean; existing_client?: boolean; vendor_onboarding_url?: string; notes?: string }) =>
    request<{ ok: boolean }>(`/api/hoa/orgs/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  contacts: (p: Record<string, string | undefined>) => request<HoaContact[]>(`/api/hoa/contacts?${qs(p)}`),
  patchContact: (id: string, body: { verification_status?: string; role?: string; first_name?: string; notes?: string; generic_override_reason?: string; overlap_reviewed?: boolean }) =>
    request<HoaContact>(`/api/hoa/contacts/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  corroborate: (id: string, body: { source_url: string; source_kind: string; retrieved_at: string; note?: string }) =>
    post<HoaContact>(`/api/hoa/contacts/${id}/corroborate`, body),
  addEvidence: (body: HoaEvidenceIn) => post<HoaContact>("/api/hoa/evidence", body),
  discovery: (p: Record<string, string | number | undefined> = {}) => request<{
    total: number; rows: HoaAssociation[]; allowed_source_kinds: string[]; adapters: string[];
    approved_sources: unknown[]; automated: boolean; why_off: string }>(`/api/hoa/discovery?${qs(p)}`),
  screen: () => post<{ contacts: Record<string, number>; held_or_excluded_by_reason: Record<string, number>; communities: Record<string, number> }>("/api/hoa/screen"),
  revoke: (id: string) => post<{ ok: boolean }>(`/api/hoa/contacts/${id}/revoke`),
  preview: (body: { contact_id: string; campaign_key: string; association_id?: string; custom_subject_1?: string; custom_body_1?: string }) =>
    post<HoaPreview>("/api/hoa/preview", body),
  batches: () => request<HoaBatch[]>("/api/hoa/batches"),
  batch: (id: string) => request<HoaBatch>(`/api/hoa/batches/${id}`),
  buildBatch: (body: { kind: string; size?: number }) => post<HoaBatch>("/api/hoa/batches", body),
  reviewMember: (id: string, body: { ok: boolean; note?: string; custom_subject_1?: string; custom_body_1?: string }) =>
    post<{ ok: boolean }>(`/api/hoa/batches/members/${id}/review`, body),
  approveBatch: (id: string, confirm: string) => post<HoaBatch>(`/api/hoa/batches/${id}/approve`, { confirm }),
  enrollBatch: (id: string) => post<{ enrolled: string[]; blocked: { contact_id: string; reasons: string[] }[] }>(`/api/hoa/batches/${id}/enroll`),
  cancelBatch: (id: string) => post<{ ok: boolean }>(`/api/hoa/batches/${id}/cancel`),
  metrics: () => request<{ metrics: HoaMetrics; planning: HoaPlanning; caps: HoaCaps }>("/api/hoa/metrics"),
  audit: () => request<{ id: string; at: string; actor: string; action: string; target: string; detail: Record<string, unknown> }[]>("/api/hoa/audit"),
  tasks: (status = "open") => request<HoaTask[]>(`/api/hoa/tasks?status=${status}`),
  patchTask: (id: string, body: { status?: string; assigned_to?: string; note?: string }) =>
    request<{ ok: boolean }>(`/api/hoa/tasks/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  opportunities: () => request<HoaOpportunity[]>("/api/hoa/opportunities"),
  createOpportunity: (body: { association_id: string; stage?: string; next_action?: string; notes?: string; decision_maker_contact_id?: string }) =>
    post<HoaOpportunity>("/api/hoa/opportunities", body),
  patchOpportunity: (id: string, body: Partial<HoaOpportunity>) =>
    request<HoaOpportunity>(`/api/hoa/opportunities/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  activity: () => request<{
    caps: HoaCaps; today: { first: number; total: number; last_at: string };
    enrollments: { id: string; contact_id: string; contact: string; campaign_key: string; campaign_version: string; status: string; stop_reason: string; enrolled_at: string; approved_by: string; batch_id: string }[];
    events: { id: string; contact_id: string; campaign_key: string; step: number; status: string; scheduled_for: string; sent_at: string; subject: string; reason: string }[];
    inbound: { id: string; email_norm: string; kind: string; sentiment: string; detail: string; received_at: string }[];
  }>("/api/hoa/activity"),
  logInbound: (body: { email: string; kind: string; detail?: string; sentiment?: string }) =>
    post<{ stopped_enrollments: number; suppressed: boolean }>("/api/hoa/inbound", body),
  pause: () => post<{ paused: number }>("/api/hoa/pause"),
  switches: (body: { campaign_on?: boolean; sender_on?: boolean; dry_run?: boolean; ramp_phase?: string;
    provider_daily_limit?: number; min_gap_seconds?: number; batch_max?: number; case_study_approved?: boolean;
    identity?: Record<string, string>; confirm?: string }) =>
    request<HoaSwitches>("/api/hoa/switches", { method: "PUT", body: JSON.stringify(body) }),
  imports: () => request<{ id: string; kind: string; dry_run: number; source: string; source_date: string; started_at: string; finished_at: string; notes: string; run_by: string; counts: Record<string, unknown> }[]>("/api/hoa/imports"),
  sideResearch: () => request<{ id: string; kind: string; name: string; note: string; historical_amount_cents: number | null; status: string; source_urls: string[] }[]>("/api/hoa/side-research"),
  drafts: () => request<{ id: string; contact_id: string; association_id: string; subject: string; body: string; notes: string; status: string; evidence: string[] }[]>("/api/hoa/drafts"),
  suppressions: () => request<{ email_norm: string; reason: string; source: string; created_at: string }[]>("/api/hoa/suppressions"),
};
