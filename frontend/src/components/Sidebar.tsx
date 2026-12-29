import { NavLink } from "react-router-dom";
import HoustonClock from "@/components/HoustonClock";
import LangSwitch from "@/components/LangSwitch";
import ThemeSwitch from "@/components/ThemeSwitch";
import InstallApp from "@/components/InstallApp";
import { Truck, BookOpen, LayoutDashboard, Users, BarChart3, Settings2, Menu, X, TrendingUp, LogOut, DollarSign, HardHat, Calendar, Gauge, FileText, Lightbulb, Sun, ListChecks, PaintBucket, Camera, Images, Contact, Megaphone, PhoneCall, FlaskConical, Landmark, KanbanSquare, Clock, ListOrdered, Building2 } from "lucide-react";
// Icons removed from this import when their nav items were hidden 2026-06-07:
//   UsersRound (A&T Leads), ClipboardCheck (Sent Log), Brain (AI Fence Est.),
//   Sparkles (Agents). When restoring any of those nav rows, re-add the
//   matching icon here.
import { useEffect, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { api, type KPIs, type BookedMonth, getCurrentUser, clearToken, hasPerm, canSeeRevenue, getDivision, setDivision, type Division } from "@/lib/api";
import { formatCurrency } from "@/lib/utils";
import { tr } from "@/lib/i18n";

// Per-division branding for the sidebar/header. Only the `fragned` account can
// switch to brick for now (see DivisionSwitcher); everyone else stays on fence.
function divisionBrand(d: Division): { name: string; subtitle: string } {
  return d === "brick"
    ? { name: "Sterling Brick Staining", subtitle: "Brick Restoration" }
    : { name: "Sterling Fence Staining", subtitle: "Fence Restoration" };
}

// Fence Staining ⟷ Brick Staining toggle, shown directly under the header.
// Visible only to fragned for now. Switching writes the cookie and reloads so
// every page refetches its data scoped to the new division.
function DivisionSwitcher() {
  const u = getCurrentUser();
  if (u?.sub !== "fragned") return null;
  const current = getDivision();
  const pick = (d: Division) => {
    if (d === current) return;
    setDivision(d);
    // Land on a page that exists in the target division (Dashboard is fence-only
    // for now, so brick lands on its Leads board).
    window.location.assign(d === "brick" ? "/leads-brick" : "/");
  };
  const opt = (d: Division, label: string) => (
    <button
      onClick={() => pick(d)}
      className={`flex-1 text-[11px] font-semibold py-1.5 rounded-md transition-colors ${
        current === d
          ? "bg-primary text-primary-foreground shadow"
          : "text-sidebar-foreground/60 hover:bg-sidebar-accent"
      }`}
    >
      {label}
    </button>
  );
  return (
    <div className="px-3 pt-3 shrink-0">
      <p className="text-[9px] uppercase tracking-widest text-sidebar-foreground/40 font-semibold px-1 mb-1">Division</p>
      <div className="flex gap-1 bg-sidebar-accent/50 p-1 rounded-lg">
        {opt("fence", "Fence Staining")}
        {opt("brick", "Brick Staining")}
      </div>
    </div>
  );
}

// `allowedRoles` (if set) restricts visibility to listed roles. Items without
// it are visible to admin + va but hidden from workers — workers only see
// items that explicitly include "worker" in allowedRoles.
//
// NAV DECLUTTER — 2026-06-07
// Four items hidden from the sidebar per client direction (post-first-principles
// audit). Routes are still mounted in App.tsx and pages are intact, so old
// bookmarks keep working; we just don't surface them in nav while the team
// focuses on the active sales/scheduling flow. To restore any of them, uncomment
// the matching line below.
// Hidden:
//   - A&T Leads ("/old-leads")     — legacy v1 lead view
//   - Sent Log ("/sent-log")       — older lead-state view
//   - Agents ("/agents")           — experimental AI agents page
//   - AI Fence Est. ("/ai-fence")  — internal dev tool
// `perm` (if set) is the permission key that gates this item — visible only
// when the user has it. `restrictTo` is the legacy fragned-only escape hatch.
// `divisions` (if set) restricts the item to those divisions (fence | brick).
// Items without it show in every division.
const NAV_ITEMS: { to: string; icon: typeof LayoutDashboard; label: string; restrictTo?: string; restrictToAny?: string[]; perm?: string; divisions?: Division[]; show?: () => boolean }[] = [
  // divisions:["fence"] = not division-scoped yet, so hidden in brick mode to
  // avoid showing fence data. Reveal each as it gets scoped for brick.
  { to: "/", icon: LayoutDashboard, label: "Dashboard", perm: "dashboard", divisions: ["fence"] },
  { to: "/daily-tasks", icon: ListChecks, label: "The Hit List", perm: "dashboard" },  // division-scoped → both
  // Who's on call for new leads, the 5-minute clock, scorecard (2026-10-19).
  { to: "/on-call", icon: PhoneCall, label: "On call" },  // no perm = admin + VAs only
  // Mirror of the whole GHL contact list — above the boards on purpose, since
  // the boards are a subset of it (they only show people with an opportunity
  // card; 469 of 1,972 contacts had none on 2026-09-29).
  { to: "/contacts", icon: Contact, label: "Contacts", perm: "leads", divisions: ["fence"] },
  // Project Manager sits right under Contacts (Alan, 2026-10-25).
  { to: "/pm-hq", icon: HardHat, label: "Project Manager", perm: "assign_crew" },
  // The same page to look at only: the jobs, no pay, no changes (Alec, 2026-10-20).
  { to: "/pm-hq", icon: HardHat, label: "Project Manager", perm: "pm_hq" },
  // Right under Project Manager, above Opportunities (Alan, 2026-10-29).
  { to: "/invoice-queue", icon: FileText, label: "Invoice Queue", perm: "invoice_queue", divisions: ["fence"] },
  // Opportunities (2026-10-28): Sterling Leads A and B in one tab, both boards at once or one at a time.
  // Renamed Sales board (2026-12-08): the GHL A/B boards are hidden; Sales board + Closed jobs map.
  { to: "/opportunities", icon: KanbanSquare, label: "Sales board", perm: "leads", divisions: ["fence"] },
  // HOA / commercial research + pipeline (2026-12-19). Admin by default; give
  // the HOA research VA the "HOA / Commercial" permission.
  { to: "/hoa", icon: Building2, label: "HOA / Commercial", perm: "hoa_commercial", divisions: ["fence"] },
  { to: "/leads-brick", icon: Users, label: "Brick Leads", perm: "leads", divisions: ["brick"] },
  { to: "/fence-photos", icon: Images, label: "Fence Photos", perm: "fence_photos", divisions: ["fence"] },
  // { to: "/video-estimates", icon: Video, label: "Video Estimates", perm: "leads", divisions: ["fence"] }, // hidden 2026-09-28 (page/route kept)
  // { to: "/leads/painting-upsell", icon: Paintbrush, label: "Painting Upsell", perm: "painting_upsell" }, // hidden 2026-07-14 (page/route kept)
  // { to: "/old-leads", icon: UsersRound, label: "A&T Leads" },   // hidden 2026-06-07
  // { to: "/sent-log", icon: ClipboardCheck, label: "Sent Log" }, // hidden 2026-06-07
  { to: "/analytics", icon: BarChart3, label: "Analytics", perm: "analytics", divisions: ["fence"] },
  { to: "/calls", icon: BookOpen, label: "Call script", perm: "calls", divisions: ["fence"] },  // opens on the script; Call Coach is the second view (2026-10-27)
  // { to: "/training", icon: Brain, label: "Training", perm: "training", divisions: ["fence"] }, // folded into Call script, third view (2026-10-27)
  // Alan's opens on his Ideas playbook (2026-10-30: "put ideas before documents"); Files is its second tab.
  { to: "/documents", icon: Lightbulb, label: "Ideas/Tasks", restrictToAny: ["alanbonner"] },
  // The crew line (2026-10-30): text and call the crew, recorded. Alan only.
  { to: "/crew-line", icon: PhoneCall, label: "Crew line", restrictToAny: ["alanbonner"] },
  // Fleet (2026-11-29): Bouncie truck trackers, docs/fleet-bouncie.md.
  { to: "/fleet", icon: Truck, label: "Fleet", restrictToAny: ["alanbonner", "fragned"] },
  { to: "/documents", icon: FileText, label: "Documents", restrictToAny: ["fragned"] },
  // Marketing (2026-10-28): Meta ads (owners) + the Social media library (social_media permission) in one tab.
  { to: "/marketing", icon: Megaphone, label: "Marketing", show: () => canSeeRevenue() || hasPerm("social_media") },
  // Money (2026-10-27): Revenue, Where the money went, Accounting and Payroll in one hub; each person sees their sections.
  { to: "/money", icon: Landmark, label: "Money", show: () => canSeeRevenue() || hasPerm("accounting") || hasPerm("payroll") },
  { to: "/company-cam", icon: Camera, label: "Company Cam", perm: "company_cam", divisions: ["fence"] },
  { to: "/stain-inventory", icon: PaintBucket, label: "Stain Inventory", perm: "stain_inventory", divisions: ["fence"] },
  // Division-aware (scoped) — visible in both fence and brick:
  // Job Calendar (2026-10-28): folded into Project Manager for anyone who has it; crew without PM HQ keep the tab.
  { to: "/calendar", icon: Calendar, label: "Job Calendar", show: () => hasPerm("calendar") && !hasPerm("assign_crew") && !hasPerm("pm_hq") },
  // { to: "/crew-schedule", icon: HardHat, label: "Crew Schedule", perm: "calendar" }, // archived 2026-07-18 — replaced by Project Manager (PM HQ). Route/page kept.
  { to: "/crew-stats", icon: BarChart3, label: "Crew Stats", restrictToAny: ["fragned", "alanbonner"], divisions: ["fence"] },
  // Archived (Alan, 2026-10-22): "it doesn't do us any good right now". The
  // page and its data stay at /job-map; put this line back to bring it back.
  // { to: "/job-map", icon: Map, label: "Job Map", restrictToAny: ["fragned", "alanbonner"], divisions: ["fence"] },
  { to: "/my-schedule", icon: Sun, label: "My Schedule", perm: "my_schedule" },
  // Their hours, one tap from the menu (Alan, 2026-11-02).
  { to: "/my-hours", icon: Clock, label: "My Hours", perm: "my_schedule" },
  // { to: "/estimator", icon: MapPin, label: "Estimator", perm: "estimator", divisions: ["fence"] }, // archived 2026-10-27 (Alan: not using an estimator right now). Route/page kept.
  // { to: "/agents", icon: Sparkles, label: "Agents", allowedRoles: ["admin"] }, // hidden 2026-06-07
  { to: "/pricing", icon: DollarSign, label: "Pricing", perm: "pricing", divisions: ["fence"] },
  // The project notes for the interactive proposal (2026-10-09): a page that
  // renders src/content/proposal-v2.md, so the plan can be read from anywhere.
  // Design Lab (2026-10-23): the customer screens mockup, the ideas folder, the change log and the proposal notes, in one tab.
  // The Follow-Up Engine (2026-10-24, every GHL follow-up mapped + the engine that will take them over) folded in as its Follow-ups section on 2026-10-27; /follow-ups redirects there.
  { to: "/design-lab", icon: FlaskConical, label: "Design Lab", restrictToAny: ["fragned", "alanbonner", "olga"], divisions: ["fence"] },
  // A&B sequence (Alan, 2026-12-09): Sterling Sequence A and B on a page of their own, out of Design Lab.
  { to: "/ab-sequence", icon: ListOrdered, label: "A&B sequence", restrictToAny: ["fragned", "alanbonner", "olga"], divisions: ["fence"] },
  // Every follow-up touch of the year drawn out as the customer meets it
  // (2026-10-12): the playbook in docs/follow-up-playbook.md as pictures.
  // { to: "/ai-fence", icon: Brain, label: "AI Fence Est.", restrictTo: "fragned" }, // hidden 2026-06-07
  { to: "/internal", icon: Gauge, label: "Internal", restrictTo: "fragned" },
  { to: "/settings", icon: Settings2, label: "Settings", perm: "settings" },
];

// Paths reachable in brick mode (nav + direct URL) live in @/lib/brickNav.

export function MobileHeader({ onToggle }: { onToggle: () => void }) {
  return (
    <div className="md:hidden flex items-center justify-between gap-2 px-3 py-3 border-b border-sidebar-border bg-sidebar sticky top-0 z-40 overflow-hidden">
      <img src="/sterling-logo-dark.png" alt={divisionBrand(getDivision()).name} className="h-7 w-auto min-w-0 shrink" draggable={false} />
      {/* Houston time, to the minute, on every screen (Alan, 2026-10-09). On
          a desktop the same clock floats in the top-right corner — see App.
          Hidden on narrow phones (2026-11-20): with the dark-mode button the
          bar ran off the screen and pushed the menu button out of reach, so
          Jose couldn't open My Hours for a week. */}
      <HoustonClock className="ml-auto shrink-0 max-[419px]:hidden" />
      <LangSwitch compact className="ml-auto min-[420px]:ml-0 shrink-0" />
      <ThemeSwitch className="shrink-0" />
      <button onClick={onToggle} aria-label="Menu" className="shrink-0 p-2 rounded-md text-sidebar-foreground hover:bg-sidebar-accent transition-colors">
        <Menu className="h-5 w-5" />
      </button>
    </div>
  );
}

/** Closed this month (Alan, 2026-10-22: "one metric that drives growth";
 *  2026-11-05: "closed this month" and "scheduled this month"): the full
 *  value of jobs whose customer said yes this month (first payment or first
 *  invoice), and under it the jobs on the calendar this month,
 *  Stripe and QuickBooks, against the month's goal, with the pace and the
 *  close rate behind it. Falls back to the old card if the server hasn't
 *  got it yet. */
function SidebarRevenueWidget() {
  const [b, setB] = useState<BookedMonth | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => { api.getBooked().then(setB).catch(() => setFailed(true)); }, []);
  if (failed) return <SidebarOldRevenueWidget />;
  if (!b) return null;
  const money = (n: number) => `$${Math.round(n).toLocaleString()}`;
  const pct = b.goal > 0 ? Math.min(Math.round((b.booked / b.goal) * 100), 100) : 0;
  const pacePct = b.goal > 0 ? Math.min(Math.round((b.pace / b.goal) * 100), 100) : 0;
  const onPace = b.pace >= b.goal;
  const editGoal = async () => {
    if (getCurrentUser()?.role !== "admin") return;
    const v = window.prompt("Monthly closed goal in dollars", String(Math.round(b.goal)));
    const n = Number(String(v || "").replace(/[^0-9.]/g, ""));
    if (!n) return;
    try { setB(await api.setBookedGoal(n)); } catch { /* keep the old goal */ }
  };
  return (
    <div className="px-4 py-3 border-t border-sidebar-border">
      <div className="flex items-center gap-1.5 mb-2">
        <TrendingUp className="h-3 w-3 text-sidebar-foreground/50" />
        <p className="text-[10px] uppercase tracking-widest text-sidebar-foreground/40 font-semibold">Closed this month</p>
      </div>
      <p className="text-lg font-bold text-sidebar-foreground tabular-nums">{money(b.booked)} <span className="text-sm font-semibold text-sidebar-foreground/60">· {b.jobs} job{b.jobs === 1 ? "" : "s"}</span></p>
      <p className={`text-[11px] mt-0.5 ${onPace ? "text-emerald-400" : "text-sidebar-foreground/60"}`}>
        On pace for {money(b.pace)}
      </p>
      <div className="mt-2">
        <button type="button" onClick={() => void editGoal()} className="flex w-full items-center justify-between text-[11px] mb-1" title="Tap to change the goal">
          <span className="text-sidebar-foreground/50">Goal{b.goal_set ? "" : " (last month +25%)"}</span>
          <span className="text-sidebar-foreground/70 font-medium tabular-nums">{money(b.goal)}</span>
        </button>
        <div className="relative h-1.5 bg-sidebar-accent rounded-full overflow-hidden">
          <div className="absolute inset-y-0 left-0 bg-sidebar-foreground/20 rounded-full" style={{ width: `${pacePct}%` }} />
          <div className="absolute inset-y-0 left-0 bg-gradient-to-r from-[#B8862F] to-[#E3BE63] rounded-full transition-all duration-700" style={{ width: `${pct}%` }} />
        </div>
      </div>
      {b.scheduled !== undefined ? (
        <div className="mt-3 border-t border-sidebar-border pt-2">
          <p className="text-[10px] uppercase tracking-widest text-sidebar-foreground/40 font-semibold">Scheduled this month</p>
          <p className="text-sm font-bold text-sidebar-foreground tabular-nums">{money(b.scheduled)} <span className="text-xs font-semibold text-sidebar-foreground/60">· {b.scheduled_jobs} job{b.scheduled_jobs === 1 ? "" : "s"}</span></p>
        </div>
      ) : null}
      {b.close_rate !== null ? (
        <p className="text-[11px] mt-2 text-sidebar-foreground/60">
          Close rate <span className={b.close_rate >= b.close_rate_goal ? "text-emerald-400 font-semibold" : "text-sidebar-foreground font-semibold"}>{b.close_rate}%</span> · goal {b.close_rate_goal}%
        </p>
      ) : null}
    </div>
  );
}

/** The old card: closed estimates and estimates sent. Shown only until the
 *  server has the booked numbers. */
function SidebarOldRevenueWidget() {
  const [kpis, setKpis] = useState<KPIs | null>(null);

  useEffect(() => {
    api.getKPIs().then(setKpis).catch(() => {});
  }, []);

  const revenue = kpis?.revenue_pipeline ?? 0;
  const sent = kpis?.estimates_sent ?? 0;
  const goal = kpis?.goal_target ?? 10;
  const current = kpis?.goal_current ?? 0;
  const pct = goal > 0 ? Math.min(Math.round((current / goal) * 100), 100) : 0;

  return (
    <div className="px-4 py-3 border-t border-sidebar-border">
      <div className="flex items-center gap-1.5 mb-2">
        <TrendingUp className="h-3 w-3 text-sidebar-foreground/50" />
        <p className="text-[10px] uppercase tracking-widest text-sidebar-foreground/40 font-semibold">Revenue</p>
      </div>
      <p className="text-lg font-bold text-sidebar-foreground">{formatCurrency(revenue)}</p>
      <p className="text-[10px] text-sidebar-foreground/50 mt-0.5">{sent} estimates sent this month</p>
      {/* Goal progress bar */}
      <div className="mt-2.5">
        <div className="flex justify-between text-[10px] mb-1">
          <span className="text-sidebar-foreground/50">2x Goal</span>
          <span className="text-sidebar-foreground/70 font-medium">{current}/{goal}</span>
        </div>
        <div className="h-1.5 rounded-full bg-sidebar-accent overflow-hidden">
          <div
            className="h-full rounded-full bg-gradient-to-r from-bronze to-gold-light transition-all duration-500"
            style={{ width: `${pct}%` }}
          />
        </div>
      </div>
    </div>
  );
}

function SidebarFooter() {
  const navigate = useNavigate();
  const user = getCurrentUser();
  const initials = (user?.name || "AT").slice(0, 2).toUpperCase();

  const handleLogout = () => {
    clearToken();
    navigate("/login");
  };

  return (
    <div className="px-4 py-4 border-t border-sidebar-border shrink-0">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2 min-w-0">
          <div className="h-7 w-7 rounded-full bg-sidebar-accent flex items-center justify-center text-[10px] font-bold text-sidebar-foreground shrink-0">
            {initials}
          </div>
          <div className="min-w-0">
            <p className="text-[11px] font-medium text-sidebar-foreground/80 truncate">{user?.name || "User"}</p>
            <p className="text-[10px] text-sidebar-foreground/40 capitalize">{user?.role === "worker" ? tr("Worker") : user?.role === "social" ? "Social media" : user?.role || "va"}</p>
          </div>
        </div>
        <button
          onClick={handleLogout}
          className="p-1.5 rounded-md text-sidebar-foreground/40 hover:text-sidebar-foreground hover:bg-sidebar-accent transition-colors"
          title="Sign out"
        >
          <LogOut className="h-3.5 w-3.5" />
        </button>
      </div>
    </div>
  );
}

export default function Sidebar({ open, onClose }: { open: boolean; onClose: () => void }) {
  const location = useLocation();

  useEffect(() => { onClose(); }, [location.pathname, onClose]);

  return (
    <>
      {open && <div className="fixed inset-0 bg-black/50 z-40 md:hidden backdrop-blur-sm" onClick={onClose} />}

      <aside
        className={`
          fixed top-0 left-0 z-50 h-dvh w-60 bg-sidebar border-r border-sidebar-border flex flex-col
          transition-transform duration-200 ease-in-out overflow-y-auto
          md:static md:translate-x-0 md:z-auto md:shrink-0
          ${open ? "translate-x-0" : "-translate-x-full"}
        `}
      >
        {/* Logo — the wordmark reversed out (ivory and gold on the charcoal,
            transparent background: public/sterling-logo-dark.png) so it
            reads as printed on the sidebar, not stuck on it. Alan,
            2026-10-08: "make the top left look more seamless". */}
        <div className="relative px-4 pt-5 pb-4 shrink-0 overflow-hidden">
          <div className="pointer-events-none absolute -left-10 -top-16 h-40 w-56 rounded-full bg-gold/10 blur-3xl" />
          <div className="relative flex items-start justify-between gap-2">
            <img src="/sterling-logo-dark.png" alt={divisionBrand(getDivision()).name} className="h-11 w-auto drop-shadow-[0_2px_8px_rgba(0,0,0,0.5)]" draggable={false} />
            <button onClick={onClose} className="md:hidden p-1.5 rounded-md text-sidebar-foreground/60 hover:bg-sidebar-accent transition-colors">
              <X className="h-4 w-4" />
            </button>
          </div>
          <p className="relative mt-2.5 text-[9px] font-semibold uppercase tracking-[0.24em] text-gold/70">
            {divisionBrand(getDivision()).subtitle} · Houston
          </p>
          <div className="pointer-events-none absolute inset-x-4 bottom-0 h-px bg-gradient-to-r from-gold/50 via-gold/15 to-transparent" />
        </div>

        {/* Division switcher — fragned only, directly under the header. */}
        <DivisionSwitcher />

        {/* Navigation */}
        <nav className="flex-1 px-3 py-4 space-y-1">
          <p className="text-[10px] uppercase tracking-widest text-gold/60 font-semibold px-3 mb-2">Menu</p>
          {NAV_ITEMS.filter(item => {
            const u = getCurrentUser();
            // Division scope — hide items not meant for the active division.
            if (item.divisions && !item.divisions.includes(getDivision())) return false;
            if (item.show) return item.show();
            if (item.restrictToAny) return !!u && item.restrictToAny.includes((u.sub || "").toLowerCase());
            if (item.restrictTo) return u?.sub === item.restrictTo;
            // The office runs jobs from Project Manager (its All jobs tab is the
            // Company Cam list); the Company Cam tab is the crew's (2026-10-27).
            if (item.to === "/company-cam" && (hasPerm("assign_crew") || hasPerm("pm_hq"))) return false;
            // Alan owns the business; he has no crew schedule (2026-10-27).
            if ((item.to === "/my-schedule" || item.to === "/my-hours") && (u?.sub || "").toLowerCase() === "alanbonner") return false;
            if (item.perm === "pm_hq") return hasPerm("pm_hq") && !hasPerm("assign_crew");
            if (item.perm) return hasPerm(item.perm);
            if (item.to === "/on-call") return u?.role === "admin" || u?.role === "va";
            // Items without a perm default to admin + va, hidden from workers.
            return u?.role !== "worker";
          }).map(({ to, icon: Icon, label }) => (
            <NavLink
              key={to}
              to={to}
              end={to === "/"}
              className={({ isActive }) =>
                `flex items-center gap-2.5 px-3 py-2.5 rounded-lg text-[13px] transition-all duration-150 ${
                  isActive
                    ? "bg-gradient-to-r from-gold to-bronze text-ink font-semibold shadow-md shadow-gold/25"
                    // Hover lights the tab up gold so you can see which one
                    // you're on before you click (Alan, 2026-12-01).
                    : "text-sidebar-foreground/60 hover:bg-gradient-to-r hover:from-gold-light hover:to-gold hover:text-ink hover:shadow-lg hover:shadow-gold/40 hover:ring-1 hover:ring-gold-light hover:translate-x-1"
                }`
              }
            >
              <Icon className="h-4 w-4" />
              {tr(label)}
            </NavLink>
          ))}
        </nav>

        {/* Revenue widget — financial data; admin + Office VA only (anyone
            with price visibility), never crew/workers. */}
        {hasPerm("see_prices") && <SidebarRevenueWidget />}

        {/* Put the dashboard on the phone's home screen (hidden once installed). */}
        <InstallApp />

        {/* Footer */}
        <SidebarFooter />
      </aside>
    </>
  );
}
