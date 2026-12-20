import { useState, useCallback, useEffect, lazy, Suspense } from "react";
import { BrowserRouter, Routes, Route, useLocation, Navigate, useSearchParams } from "react-router-dom";
import { Toaster } from "sonner";
import { api, isAuthenticated, getCurrentUser, hasPerm, canSeeRevenue, setToken, getDivision } from "@/lib/api";
import { rememberTeamDevice } from "@/lib/teamDevice";
import Sidebar, { MobileHeader } from "@/components/Sidebar";
import ThemeSwitch from "@/components/ThemeSwitch";
import { applyTheme, savedTheme } from "@/lib/theme";
import HoustonClock from "@/components/HoustonClock";
import LangSwitch from "@/components/LangSwitch";
import { isBrickAllowedPath } from "@/lib/brickNav";
import ImpersonationBanner from "@/components/ImpersonationBanner";
import UpdateBanner from "@/components/UpdateBanner";
import StaffQuestion from "@/components/StaffQuestion";
const Login = lazy(() => import("@/pages/Login"));
const Dashboard = lazy(() => import("@/pages/Dashboard"));
const Leads = lazy(() => import("@/pages/Leads"));
// Opportunities (2026-10-28): both Sterling boards in one hub; /leads and /leads-b open it on that board.
const Opportunities = lazy(() => import("@/pages/Opportunities"));
const HoaCommercial = lazy(() => import("@/pages/HoaCommercial"));
const LeadsBrick = lazy(() => import("@/pages/LeadsBrick"));
const LeadsPaintingUpsell = lazy(() => import("@/pages/LeadsPaintingUpsell"));
const LeadDetail = lazy(() => import("@/pages/LeadDetail"));
const SentLog = lazy(() => import("@/pages/SentLog"));
const Analytics = lazy(() => import("@/pages/Analytics"));
const Settings = lazy(() => import("@/pages/Settings"));
const EditPdf = lazy(() => import("@/pages/EditPdf"));
const Pricing = lazy(() => import("@/pages/Pricing"));
const PropertyCareQuote = lazy(() => import("@/pages/PropertyCareQuote"));
const CrewToday = lazy(() => import("@/pages/CrewToday"));
const CrewSchedule = lazy(() => import("@/pages/CrewSchedule"));
const PmHq = lazy(() => import("@/pages/PmHq"));
const Fleet = lazy(() => import("@/pages/Fleet"));
const OnCall = lazy(() => import("@/pages/OnCall"));
// Sales workspace (sprint 2026-12-01): the follow-up queue. The 5-stage sales
// board is the Opportunities hub's third tab (/sales-board opens it there).
const CrewStats = lazy(() => import("@/pages/CrewStats"));
const QuickApprove = lazy(() => import("@/pages/QuickApprove"));
const AiFenceEstimation = lazy(() => import("@/pages/AiFenceEstimation"));
const CallScript = lazy(() => import("@/pages/CallScript"));
const Training = lazy(() => import("@/pages/Training"));
const TrainingCourse = lazy(() => import("@/pages/TrainingCourse"));
const ExteriorCapture = lazy(() => import("@/pages/ExteriorCapture"));
const VideoEstimate = lazy(() => import("@/pages/VideoEstimate"));
const VideoEstimates = lazy(() => import("@/pages/VideoEstimates"));
const CrewEmployee = lazy(() => import("@/pages/CrewEmployee"));
const CalendarPage = lazy(() => import("@/pages/Calendar"));
const MySchedule = lazy(() => import("@/pages/MySchedule"));
const MyHoursPage = lazy(() => import("@/pages/MyHoursPage"));
const Estimator = lazy(() => import("@/pages/Estimator"));
const EstimatorDay = lazy(() => import("@/pages/EstimatorDay"));
import CallListPanel from "@/components/CallListPanel";

const CALL_LIST_ON = false;
import WrappedAutoPop from "@/components/WrappedAutoPop";
import TrainingBorder from "@/components/training/TrainingBorder";
import CallBar from "@/components/training/CallBar";
import CallSession from "@/components/training/CallSession";
import TrainingSummaryModal from "@/components/training/TrainingSummaryModal";
import { TrainingModeProvider } from "@/lib/training_mode_context";
import { startPhotoQueue } from "@/lib/photoQueue";
import { startInspectionOutbox } from "@/lib/inspectionOutbox";
const JobSops = lazy(() => import("@/pages/JobSops"));
const InvoiceQueue = lazy(() => import("@/pages/InvoiceQueue"));
// Money (2026-10-27): revenue, where the money went, accounting and payroll
// in one hub; the old addresses open it on their section.
const Money = lazy(() => import("@/pages/Money"));
const Documents = lazy(() => import("@/pages/Documents"));
const CrewLine = lazy(() => import("@/pages/CrewLine"));
// Marketing (2026-10-28): Meta ads + the Social media library in one hub; /social opens it on Social media.
const Marketing = lazy(() => import("@/pages/Marketing"));
const DailyTasks = lazy(() => import("@/pages/DailyTasks"));
const Contacts = lazy(() => import("@/pages/Contacts"));
const StainInventory = lazy(() => import("@/pages/StainInventory"));
const CompanyCamPage = lazy(() => import("@/pages/CompanyCamPage"));
const FencePhotos = lazy(() => import("@/pages/FencePhotos"));
const Agents = lazy(() => import("@/pages/Agents"));
const Internal = lazy(() => import("@/pages/Internal"));
const DesignLab = lazy(() => import("@/pages/DesignLab"));
const AbSequence = lazy(() => import("@/pages/AbSequence"));
// The Follow-Up Engine is Design Lab's Follow-ups section now (Alan, 2026-10-27);
// an old link keeps the view it pointed at.
function FollowUpsRedirect() {
  const [p] = useSearchParams();
  const v = p.get("tab");
  return <Navigate to={`/design-lab?tab=followups${v ? `&view=${encodeURIComponent(v)}` : ""}`} replace />;
}
const ProposalMockup = lazy(() => import("@/pages/ProposalMockup"));
const QuoteMockup = lazy(() => import("@/pages/QuoteMockup"));
const ProposalPreview = lazy(() => import("@/pages/ProposalPreview"));
const TermsPage = lazy(() => import("@/pages/TermsPage"));
const ProposalLive = lazy(() => import("@/pages/ProposalLive"));
const PayLink = lazy(() => import("@/pages/PayLink"));
const PayGo = lazy(() => import("@/pages/PayGo"));
const AfterPayPage = lazy(() => import("@/pages/AfterPayPage"));
const BookingPage = lazy(() => import("@/pages/BookingPage"));
const ColorsLink = lazy(() => import("@/pages/ColorsLink"));
const ReferralPage = lazy(() => import("@/pages/ReferralPage"));
const ReceiptPage = lazy(() => import("@/pages/ReceiptPage"));
const MapTab = lazy(() => import("@/map/MapTab"));
const FenceScopeEditorPage = lazy(() => import("@/pages/FenceScopeEditor"));
const Eula = lazy(() => import("@/pages/Eula"));
const PrivacyPolicy = lazy(() => import("@/pages/PrivacyPolicy"));

/** Shown for the moment a page's code is on its way. */
function PageLoading() {
  return (
    <div className="flex h-dvh items-center justify-center bg-background text-sm text-muted-foreground">
      Loading…
    </div>
  );
}

function RequireAuth({ children }: { children: React.ReactNode }) {
  const location = useLocation();
  if (!isAuthenticated()) {
    return <Navigate to={`/login?redirect=${encodeURIComponent(location.pathname + location.search)}`} replace />;
  }
  return <>{children}</>;
}

// Workers see only /my-schedule — any other URL bounces back. /calendar
// still works for them as a read-only fallback but /my-schedule is primary.
function StaffOnly({ children }: { children: React.ReactNode }) {
  const u = getCurrentUser();
  if (u?.role === "worker") return <Navigate to="/my-schedule" replace />;
  // The content editor only has the library and the photo gallery.
  if (u?.role === "social") return <Navigate to="/social" replace />;
  return <>{children}</>;
}

function FragnedOnly({ children }: { children: React.ReactNode }) {
  const u = getCurrentUser();
  if (u?.sub !== "fragned") return <Navigate to="/" replace />;
  return <>{children}</>;
}

// Revenue / QuickBooks-invoice pages — restricted preview, allowlisted accounts
// only. Backend enforces the same list; this bounces everyone else away.
function RevenueOnly({ children }: { children: React.ReactNode }) {
  if (!canSeeRevenue()) return <Navigate to="/" replace />;
  return <>{children}</>;
}

// Marketing: the owners (ads) and anyone with the social_media permission (the library).
function MarketingOnly({ children }: { children: React.ReactNode }) {
  if (!(canSeeRevenue() || hasPerm("social_media"))) return <Navigate to={landingFor()} replace />;
  return <>{children}</>;
}

// Money: anyone with revenue, accounting or payroll gets in and sees their sections.
function MoneyOnly({ children }: { children: React.ReactNode }) {
  if (!(canSeeRevenue() || hasPerm("accounting") || hasPerm("payroll"))) return <Navigate to={landingFor()} replace />;
  return <>{children}</>;
}

// First page the user is allowed to land on — used when they hit a view they
// don't have permission for.
function landingFor(): string {
  if (hasPerm("dashboard")) return "/";
  if (hasPerm("estimator")) return "/estimator";
  if (hasPerm("my_schedule")) return "/my-schedule";
  if (hasPerm("calendar")) return "/calendar";
  if (hasPerm("company_cam")) return "/company-cam";
  // Crew accounts that only look after stain stock / colour photos. Without
  // these two the chain falls through to /settings, which is itself gated on
  // the `settings` perm — so RequireView would bounce them straight back here
  // and the app would redirect forever.
  if (hasPerm("stain_inventory")) return "/stain-inventory";
  if (hasPerm("social_media")) return "/social";
  if (hasPerm("fence_photos")) return "/fence-photos";
  return "/settings";
}

// Gate a route on a view permission. Bounces to the user's landing page when
// they lack it (covers both nav-hidden and direct-URL access).
// On call (2026-10-19): the office team only — admin and VAs.
function RequireOffice({ children }: { children: React.ReactNode }) {
  const role = getCurrentUser()?.role;
  if (role !== "admin" && role !== "va") return <Navigate to={landingFor()} replace />;
  return <>{children}</>;
}

function RequireView({ view, children }: { view: string; children: React.ReactNode }) {
  if (!hasPerm(view)) return <Navigate to={landingFor()} replace />;
  return <>{children}</>;
}

// Lead Detail access: staff with the leads view, OR the estimator (who reaches
// a specific lead from their day page to run the estimate — full experience,
// including pricing, which is appropriate for the in-person quote). The
// estimator still has no "leads" perm, so the Leads kanban/list stays hidden.
function RequireLeadDetail({ children }: { children: React.ReactNode }) {
  const u = getCurrentUser();
  if (hasPerm("leads") || u?.role === "estimator") return <>{children}</>;
  return <Navigate to={landingFor()} replace />;
}


function AppLayout() {
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const closeSidebar = useCallback(() => setSidebarOpen(false), []);
  const location = useLocation();
  // Bumped after a session refresh so nav/guards re-read the new token's perms.
  const [, setSessionRev] = useState(0);
  const currentUser = getCurrentUser();

  // On load, re-issue the token with freshly-resolved permissions so an admin's
  // permission/role change applies without the user logging out and back in.
  useEffect(() => {
    if (!isAuthenticated()) return;
    let alive = true;
    api.refreshSession()
      .then((r) => { if (alive && r?.token) { setToken(r.token); setSessionRev((n) => n + 1); } })
      .catch(() => {});
    return () => { alive = false; };
  }, []);
  // Call List panel — shared callback queue. Admin + VA only. Workers
  // see it as a dead pill so we hide it entirely for them.
  const showCallList = !!currentUser && currentUser.role !== "worker" && currentUser.role !== "estimator";

  // Public pages without sidebar or auth
  const isPublic =
    location.pathname === "/login" ||
    location.pathname.startsWith("/proposal/") ||
    location.pathname.startsWith("/p/") ||
    location.pathname.startsWith("/approve/") ||
    location.pathname.startsWith("/capture/") ||
    location.pathname.startsWith("/v/") ||
    location.pathname.startsWith("/crew-app/") ||
    location.pathname.startsWith("/preview/") ||
    location.pathname.startsWith("/pay/") ||
    location.pathname.startsWith("/after/") ||
    location.pathname.startsWith("/b/") ||
    location.pathname === "/colors" || location.pathname.startsWith("/colors/") ||
    location.pathname.startsWith("/r/") ||
    location.pathname.startsWith("/receipt/") ||
    location.pathname.startsWith("/legal/");

  // Our own opens of a customer page never count as the customer's.
  useEffect(() => { if (!isPublic && isAuthenticated()) rememberTeamDevice(); }, [isPublic]);

  // Dark mode is for staff screens only; customer pages always stay light.
  useEffect(() => { applyTheme(isPublic ? "light" : savedTheme()); }, [isPublic]);

  // Brick division: keep the user on brick-safe pages so no fence data is ever
  // shown (covers direct-URL access, not just nav). Fence mode is unaffected.
  if (!isPublic && getDivision() === "brick" && !isBrickAllowedPath(location.pathname)) {
    return <Navigate to="/leads-brick" replace />;
  }

  if (isPublic) {
    // Each page's code loads only when it's opened, so a customer's phone
    // gets the estimate or booking page alone, not the whole dashboard
    // (Alan, 2026-10-20: Russ Schamun's estimate stayed a white screen).
    return (
      <Suspense fallback={<PageLoading />}>
      <Routes>
        <Route path="/login" element={<Login />} />
        <Route path="/proposal/:token" element={<ProposalLive />} />
        <Route path="/p/:token" element={<ProposalLive />} />
        <Route path="/crew-app/:token" element={<CrewToday />} />
        <Route path="/approve/:token" element={<QuickApprove />} />
        <Route path="/capture/:token" element={<ExteriorCapture />} />
        <Route path="/v/:token" element={<VideoEstimate />} />
        <Route path="/preview/proposal/:token" element={<ProposalPreview />} />
        <Route path="/pay/:token/go" element={<PayGo />} />
        <Route path="/pay/:token" element={<PayLink />} />
        <Route path="/after/:token" element={<AfterPayPage />} />
        <Route path="/b/:token" element={<BookingPage />} />
        {/* The colours board we text contractors (Alan, 2026-11-07). No login. */}
        <Route path="/colors" element={<ColorsLink />} />
        <Route path="/colors/legacy" element={<ColorsLink line="legacy" />} />
        <Route path="/colors/signature" element={<ColorsLink line="signature" />} />
        <Route path="/r/:code" element={<ReferralPage />} />
        <Route path="/receipt/:token" element={<ReceiptPage />} />
        <Route path="/legal/eula" element={<Eula />} />
        <Route path="/legal/privacy" element={<PrivacyPolicy />} />
        <Route path="/legal/terms" element={<TermsPage />} />
      </Routes>
      </Suspense>
    );
  }

  return (
    <RequireAuth>
      <UpdateBanner />
      <StaffQuestion />
      <div className="flex h-dvh bg-background overflow-hidden">
        <Sidebar open={sidebarOpen} onClose={closeSidebar} />
        <div className="flex-1 flex flex-col min-w-0 overflow-hidden">
          <ImpersonationBanner />
          <MobileHeader onToggle={() => setSidebarOpen(true)} />
          {/* Houston time in the top-right corner of every screen on a
              desktop (Alan, 2026-10-09). The phone header carries its own. */}
          <div className="fixed right-3 top-1 z-40 hidden items-center gap-2 md:flex">
            <LangSwitch />
            <ThemeSwitch />
            <HoustonClock />
          </div>
          <main className="flex-1 overflow-y-auto">
            <Suspense fallback={<PageLoading />}>
            <Routes>
              <Route path="/" element={<RequireView view="dashboard"><Dashboard /></RequireView>} />
              <Route path="/daily-tasks" element={<RequireView view="dashboard"><DailyTasks /></RequireView>} />
              <Route path="/contacts" element={<RequireView view="leads"><Contacts /></RequireView>} />
              <Route path="/company-cam" element={<RequireView view="company_cam"><CompanyCamPage /></RequireView>} />
              <Route path="/company-cam/:leadId" element={<RequireView view="company_cam"><CompanyCamPage /></RequireView>} />
              <Route path="/opportunities" element={<RequireView view="leads"><Opportunities /></RequireView>} />
              <Route path="/hoa" element={<RequireView view="hoa_commercial"><HoaCommercial /></RequireView>} />
              <Route path="/leads" element={<RequireView view="leads"><Opportunities forced="a" /></RequireView>} />
              <Route path="/leads-b" element={<RequireView view="leads"><Opportunities forced="b" /></RequireView>} />
              <Route path="/leads-brick" element={<RequireView view="leads"><LeadsBrick /></RequireView>} />
              <Route path="/leads/painting-upsell" element={<RequireView view="painting_upsell"><LeadsPaintingUpsell /></RequireView>} />
              <Route path="/old-leads" element={<StaffOnly><Leads /></StaffOnly>} />
              <Route path="/leads/:id" element={<RequireLeadDetail><LeadDetail /></RequireLeadDetail>} />
              <Route path="/leads/:id/edit-pdf" element={<RequireView view="leads"><EditPdf /></RequireView>} />
              <Route path="/leads/:id/scope" element={<RequireLeadDetail><FenceScopeEditorPage /></RequireLeadDetail>} />
              <Route path="/sent-log" element={<StaffOnly><SentLog /></StaffOnly>} />
              <Route path="/video-estimates" element={<StaffOnly><VideoEstimates /></StaffOnly>} />
              <Route path="/analytics" element={<RequireView view="analytics"><Analytics /></RequireView>} />
              <Route path="/calls" element={<RequireView view="calls"><CallScript /></RequireView>} />
              <Route path="/training" element={<Navigate to="/calls?view=training" replace />} />
              <Route path="/documents" element={<RevenueOnly><Documents /></RevenueOnly>} />
              <Route path="/crew-line" element={<RevenueOnly><CrewLine /></RevenueOnly>} />
              {/* Fleet: Bouncie truck trackers (2026-11-29). The API is admin-only too. */}
              <Route path="/fleet" element={<RevenueOnly><Fleet /></RevenueOnly>} />
              <Route path="/marketing" element={<MarketingOnly><Marketing /></MarketingOnly>} />
              <Route path="/money" element={<MoneyOnly><Money /></MoneyOnly>} />
              {/* Plaid's bank login comes back to /money-audit, so it stays a real page. */}
              <Route path="/money-audit" element={<RevenueOnly><Money forced="audit" /></RevenueOnly>} />
              <Route path="/social" element={<RequireView view="social_media"><Marketing forced="social" /></RequireView>} />
              <Route path="/meta-ads" element={<Navigate to="/marketing" replace />} />
              {/* The old call simulator, archived 2026-10-16 (Alan: start from scratch). */}
              <Route path="/training/archive" element={<RequireView view="training"><Training /></RequireView>} />
              <Route path="/training/:moduleId" element={<RequireView view="training"><TrainingCourse /></RequireView>} />
              <Route path="/crew" element={<RequireView view="payroll"><Money forced="payroll" /></RequireView>} />
              <Route path="/crew/:id" element={<RequireView view="payroll"><CrewEmployee /></RequireView>} />
              <Route path="/stain-inventory" element={<RequireView view="stain_inventory"><StainInventory /></RequireView>} />
          <Route path="/fence-photos" element={<RequireView view="fence_photos"><FencePhotos /></RequireView>} />
              <Route path="/accounting" element={<RequireView view="accounting"><Money forced="accounting" /></RequireView>} />
              <Route path="/calendar" element={<RequireView view="calendar"><CalendarPage /></RequireView>} />
              <Route path="/my-schedule" element={<RequireView view="my_schedule"><MySchedule /></RequireView>} />
              <Route path="/my-hours" element={<RequireView view="my_schedule"><MyHoursPage /></RequireView>} />
              <Route path="/estimator" element={<RequireView view="estimator"><Estimator /></RequireView>} />
              <Route path="/estimator/day/:date" element={<RequireView view="estimator"><EstimatorDay /></RequireView>} />
              <Route path="/crew-schedule" element={<StaffOnly><CrewSchedule /></StaffOnly>} />
              <Route path="/pm-hq" element={<RequireView view={hasPerm("assign_crew") ? "assign_crew" : "pm_hq"}><PmHq /></RequireView>} />
              <Route path="/on-call" element={<RequireOffice><OnCall /></RequireOffice>} />
              {/* My follow-ups was folded into the Sales board (Alan 2026-12-10); old links land there. */}
              <Route path="/follow-up-queue" element={<Navigate to="/sales-board" replace />} />
              <Route path="/sales-board" element={<RequireView view="leads"><Opportunities forced="sales" /></RequireView>} />
              <Route path="/crew-stats" element={<StaffOnly><CrewStats /></StaffOnly>} />
              <Route path="/job-map" element={<StaffOnly><MapTab /></StaffOnly>} />
              {/* Legacy bookmark redirect — old worker links pointed at /my-day */}
              <Route path="/my-day" element={<Navigate to="/my-schedule" replace />} />
              <Route path="/sops/job/:jobId" element={<JobSops />} />
              <Route path="/invoice-queue" element={<RequireView view="invoice_queue"><InvoiceQueue /></RequireView>} />
              <Route path="/revenue" element={<RevenueOnly><Money forced="revenue" /></RevenueOnly>} />
              <Route path="/pricing" element={<RequireView view="pricing"><Pricing /></RequireView>} />
              <Route path="/property-care/:id" element={<RequireView view="leads"><PropertyCareQuote /></RequireView>} />
              <Route path="/design-lab" element={<StaffOnly><DesignLab /></StaffOnly>} />
              <Route path="/ab-sequence" element={<StaffOnly><AbSequence /></StaffOnly>} />
              <Route path="/follow-ups" element={<FollowUpsRedirect />} />
              <Route path="/new-proposal" element={<Navigate to="/design-lab?tab=notes" replace />} />
              <Route path="/new-proposal/mockup" element={<StaffOnly><div className="keep-light"><ProposalMockup /></div></StaffOnly>} />
              <Route path="/quote-mockup" element={<StaffOnly><QuoteMockup /></StaffOnly>} />
              <Route path="/cardone" element={<Navigate to="/design-lab?tab=followups&view=plan" replace />} />
              <Route path="/ai-fence" element={<StaffOnly><AiFenceEstimation /></StaffOnly>} />
              <Route path="/settings" element={<RequireView view="settings"><Settings /></RequireView>} />
              <Route path="/agents" element={<RequireView view="agents"><Agents /></RequireView>} />
              <Route path="/internal" element={<FragnedOnly><Internal /></FragnedOnly>} />
            </Routes>
            </Suspense>
          </main>
        </div>
        {/* Archived 2026-10-13: the floating Call List button sat on top of
            everything on a phone (Alan). Flip CALL_LIST_ON to bring it back. */}
        {CALL_LIST_ON && showCallList && <CallListPanel />}
        {/* Saturday / last-of-month CEO digest. Mounted at AppLayout so
            it fires on any page, not just Dashboard. Admin-only inside. */}
        <WrappedAutoPop />

        {/* Training Mode — global red border + persistent call bar +
            fullscreen expand view + post-call summary modal. All driven
            by TrainingModeProvider state, so the rep can navigate any
            page while a practice call is running. */}
        <TrainingBorder />
        <CallBar />
        <CallSession />
        <TrainingSummaryModal />
      </div>
    </RequireAuth>
  );
}

export default function App() {
  // Crew photos still waiting on the phone go up as soon as the app opens.
  useEffect(() => { startPhotoQueue(); startInspectionOutbox(); }, []);
  return (
    <BrowserRouter>
      <TrainingModeProvider>
        <AppLayout />
        <Toaster position="top-right" richColors />
      </TrainingModeProvider>
    </BrowserRouter>
  );
}
