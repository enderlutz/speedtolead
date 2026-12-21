import { useEffect, useState, useCallback, useRef, useMemo } from "react";
import { Link } from "react-router-dom";
import { api, getCurrentUser, hasPerm, type ScheduledJob, type WeatherDay, type WorkerShift } from "@/lib/api";
// TEMPORARY FAKE DATA (employeefragne test account only) — see src/lib/fakeSchedule.ts
import { isFakeScheduleUser, isFakeJobId, buildFakeJobs } from "@/lib/fakeSchedule";
import { Card, CardContent } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { toast } from "sonner";
import { Phone, MapPin, Clock, CheckCircle2, ClipboardList, RefreshCw, Camera, Navigation, CloudRain, Sun, CloudSun, Cloud, CloudSnow, ChevronLeft, ChevronRight, Image as ImageIcon, Trash2, Loader2, BellRing, Timer, Check, ChevronDown, Lock, CalendarClock } from "lucide-react";
import { addDays, dayList, spanLabel, startOfWeek } from "@/components/schedule/dates";
import { DayStamp } from "@/components/schedule/bits";
import { LINE, MUTED, PAPER, RING, TODAY_WASH } from "@/components/schedule/look";
import type { MyJobTask, JobPhotoMeta, WeekCheckinKey } from "@/lib/api";
import TodaysMap from "@/components/TodaysMap";
import { cn, errMessage } from "@/lib/utils";
import { tr, isSpanish } from "@/lib/i18n";
import { CrewRules } from "@/components/JobCheckInOut";
import { StorageDayCard } from "@/components/StorageDayCard";
import FixCheckInOut from "@/components/FixCheckInOut";

// Worker "My Schedule" — the single screen workers see on their phone.
// Three tabs:
//   • Today    — full interactive view: map, route, weather, slide-to-
//                start/complete, SOP checklist link.
//   • Upcoming — all future jobs grouped by date. Read-only preview;
//                tapping opens the SOP page (which is read-only until the
//                job's actual day, enforced server-side).
//   • Past     — last 30 days, grouped by date, for reference.
//
// Admins can hit this page directly to dogfood the worker UX.

// Today, the next 3 days, the week (Mon–Sun) and Past (Alan, 2026-10-21:
// "my goal is to schedule out a whole week for him").
// Today, Tomorrow, Week, Past (Alan, 2026-11-02: tomorrow in place of 3 days).
type Tab = "today" | "tomorrow" | "week" | "past";

function ctISO(offsetDays = 0): string {
  // Date arithmetic in Central Time so "today"/"tomorrow" boundaries match
  // how job_date is stored (YYYY-MM-DD, America/Chicago).
  const now = new Date();
  const ct = new Date(now.toLocaleString("en-US", { timeZone: "America/Chicago" }));
  ct.setDate(ct.getDate() + offsetDays);
  const fmt = new Intl.DateTimeFormat("en-CA", {
    year: "numeric", month: "2-digit", day: "2-digit",
  });
  return fmt.format(ct);
}

function formatArrivalTime(arrival: string | undefined): string {
  if (!arrival) return "—";
  const [hh, mm] = arrival.split(":").map((p) => parseInt(p, 10));
  if (Number.isNaN(hh)) return arrival;
  const period = hh >= 12 ? "PM" : "AM";
  const h12 = ((hh + 11) % 12) + 1;
  return `${h12}:${String(mm || 0).padStart(2, "0")} ${period}`;
}

// Human date-group header: "Today", "Tomorrow", else "Friday, May 29".
function formatDateHeader(dateISO: string): string {
  const today = ctISO(0);
  const tomorrow = ctISO(1);
  const yesterday = ctISO(-1);
  if (dateISO === today) return "Today";
  if (dateISO === tomorrow) return "Tomorrow";
  if (dateISO === yesterday) return "Yesterday";
  const d = new Date(dateISO + "T00:00:00");
  return d.toLocaleDateString(isSpanish() ? "es-US" : "en-US", { weekday: "long", month: "long", day: "numeric" });
}

function statusBadge(status: string) {
  const map: Record<string, { label: string; cls: string }> = {
    scheduled:   { label: tr("Not started"), cls: "bg-slate-200 text-slate-800" },
    in_progress: { label: tr("In progress"),  cls: "bg-blue-500 text-white" },
    completed:   { label: tr("Complete"),     cls: "bg-green-600 text-white" },
    cancelled:   { label: tr("Cancelled"),    cls: "bg-red-200 text-red-900" },
  };
  const cfg = map[status] || map.scheduled;
  return <Badge className={`${cfg.cls} text-xs`}>{cfg.label}</Badge>;
}

function weatherIcon(summary: string | undefined) {
  const s = (summary || "").toLowerCase();
  if (s.includes("rain") || s.includes("drizzle") || s.includes("shower") || s.includes("thunder"))
    return <CloudRain className="h-3.5 w-3.5" />;
  if (s.includes("snow")) return <CloudSnow className="h-3.5 w-3.5" />;
  if (s.includes("partly")) return <CloudSun className="h-3.5 w-3.5" />;
  if (s.includes("overcast") || s.includes("cloud") || s.includes("fog"))
    return <Cloud className="h-3.5 w-3.5" />;
  return <Sun className="h-3.5 w-3.5" />;
}

function WeatherBadge({ w }: { w: WeatherDay | null | undefined }) {
  if (!w) return null;
  const pct = typeof w.precip_chance_pct === "number" ? w.precip_chance_pct : null;
  const hi = typeof w.high_f === "number" ? Math.round(w.high_f) : null;
  const lo = typeof w.low_f === "number" ? Math.round(w.low_f) : null;
  const riskCls =
    pct === null
      ? "bg-slate-100 text-slate-700"
      : pct >= 60
      ? "bg-red-100 text-red-800"
      : pct >= 30
      ? "bg-amber-100 text-amber-900"
      : "bg-emerald-100 text-emerald-800";
  return (
    <div className={`inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-[11px] ${riskCls}`}>
      {weatherIcon(w.summary)}
      <span className="font-medium">{w.summary || "—"}</span>
      {hi !== null && lo !== null && <span className="opacity-80">· {hi}°/{lo}°</span>}
      {pct !== null && <span className="opacity-80">· {pct}% rain</span>}
    </div>
  );
}

// Multi-stop Google Maps directions URL across all of today's jobs in
// arrival order. No origin → Maps uses the worker's current location.
function buildTodaysRouteUrl(jobs: ScheduledJob[]): string | null {
  const ordered = [...jobs]
    .filter((j) => j.address && j.status !== "cancelled")
    .sort((a, b) => (a.arrival_time || "").localeCompare(b.arrival_time || ""));
  if (ordered.length === 0) return null;
  const destination = encodeURIComponent(ordered[ordered.length - 1].address);
  const waypoints = ordered.slice(0, -1).map((j) => encodeURIComponent(j.address)).join("|");
  const base = `https://www.google.com/maps/dir/?api=1&destination=${destination}&travelmode=driving`;
  return waypoints ? `${base}&waypoints=${waypoints}` : base;
}

// Slide-to-confirm gesture. Prevents accidental "I arrived" taps from a
// worker's phone in their pocket.
function SlideToConfirm({
  label, onConfirm, disabled, variant = "blue",
}: {
  label: string;
  onConfirm: () => void;
  disabled?: boolean;
  variant?: "blue" | "green";
}) {
  const trackRef = useRef<HTMLDivElement | null>(null);
  const [offset, setOffset] = useState(0);
  const [dragging, setDragging] = useState(false);
  const [confirmed, setConfirmed] = useState(false);

  const colorClass = variant === "green" ? "bg-green-600" : "bg-blue-600";

  const reset = useCallback(() => { setOffset(0); setDragging(false); }, []);

  // The start offset used to be stashed on the DOM node as `_startX`, but
  // nothing ever read it back — handleMove recomputes from the track rect.
  const handleStart = () => {
    if (disabled || confirmed) return;
    setDragging(true);
  };
  const handleMove = (clientX: number) => {
    if (!dragging || disabled || confirmed) return;
    const rect = trackRef.current?.getBoundingClientRect();
    if (!rect) return;
    const max = rect.width - 56;
    const dx = clientX - rect.left - 28;
    setOffset(Math.max(0, Math.min(dx, max)));
  };
  const handleEnd = () => {
    if (!dragging) return;
    const rect = trackRef.current?.getBoundingClientRect();
    if (rect && offset >= (rect.width - 56) * 0.8) {
      setConfirmed(true);
      setOffset(rect.width - 56);
      onConfirm();
    } else {
      reset();
    }
  };

  return (
    <div
      ref={trackRef}
      className={`relative h-14 w-full rounded-full bg-slate-200 overflow-hidden select-none ${disabled ? "opacity-50" : ""}`}
      onMouseDown={() => handleStart()}
      onMouseMove={(e) => handleMove(e.clientX)}
      onMouseUp={handleEnd}
      onMouseLeave={handleEnd}
      onTouchStart={() => handleStart()}
      onTouchMove={(e) => handleMove(e.touches[0].clientX)}
      onTouchEnd={handleEnd}
    >
      <div className="absolute inset-0 flex items-center justify-center text-slate-600 font-medium text-sm pointer-events-none">
        {confirmed ? tr("Confirmed!") : label}
      </div>
      <div
        className={`absolute top-1 left-1 h-12 w-12 rounded-full ${colorClass} text-white flex items-center justify-center shadow-md transition-transform`}
        style={{ transform: `translateX(${offset}px)`, transition: dragging ? "none" : "transform 0.2s" }}
      >
        <CheckCircle2 className="h-6 w-6" />
      </div>
    </div>
  );
}

// Full interactive card — only used on the Today tab.
// Materials editor — workers report actual stain + bleach gallons used.
// Renders only on in_progress/completed jobs; pre-fills from the job's
// current values so the worker can correct rather than re-enter. Save
// button stays disabled while no change is pending so we don't write a
// no-op row.
function MaterialsEditor({
  job, onSaved,
}: {
  job: ScheduledJob;
  onSaved: (updated: ScheduledJob) => void;
}) {
  // Stain USED (crew actual) lives in stain_gallons_used; gallons_estimate is
  // the admin's assigned amount, shown read-only for reference.
  const initialStain = job.stain_gallons_used ? String(job.stain_gallons_used) : "";
  const initialBleach = job.bleach_gallons ? String(job.bleach_gallons) : "";
  const stainAssigned = job.gallons_estimate || 0;
  const [stain, setStain] = useState(initialStain);
  const [bleach, setBleach] = useState(initialBleach);
  const [saving, setSaving] = useState(false);

  const changed = stain !== initialStain || bleach !== initialBleach;

  const save = async () => {
    setSaving(true);
    try {
      const body: { stain_gallons?: number; bleach_gallons?: number } = {};
      // Only send fields the worker actually touched, so blanks left
      // alone don't accidentally overwrite admin-entered values.
      if (stain !== initialStain) body.stain_gallons = parseFloat(stain) || 0;
      if (bleach !== initialBleach) body.bleach_gallons = parseFloat(bleach) || 0;
      const updated = await api.updateJobMaterials(job.id, body);
      onSaved(updated);
      toast.success(tr("Materials saved"));
    } catch (e) {
      toast.error(errMessage(e, tr("Failed to save materials")));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="text-sm bg-amber-50 border border-amber-200 rounded px-3 py-2 space-y-2">
      <span className="text-xs font-semibold text-amber-900 uppercase tracking-wide block">
        {tr("Materials used")}
      </span>
      <div className="grid grid-cols-2 gap-2">
        <label className="text-xs">
          <span className="block text-amber-900 mb-0.5">
            {tr("Stain used (gal)")}
            {stainAssigned > 0 && (
              <span className="text-amber-700 font-normal"> · assigned {stainAssigned}</span>
            )}
          </span>
          <input
            type="number"
            step="0.1"
            min="0"
            value={stain}
            onChange={(e) => setStain(e.target.value)}
            placeholder="0"
            className="w-full rounded border border-amber-300 px-2 py-1 text-sm bg-white"
          />
        </label>
        <label className="text-xs">
          <span className="block text-amber-900 mb-0.5">{tr("Bleach used (gal)")}</span>
          <input
            type="number"
            step="0.1"
            min="0"
            value={bleach}
            onChange={(e) => setBleach(e.target.value)}
            placeholder="0"
            className="w-full rounded border border-amber-300 px-2 py-1 text-sm bg-white"
          />
        </label>
      </div>
      <Button
        type="button"
        size="sm"
        variant="outline"
        disabled={!changed || saving}
        onClick={save}
        className="w-full"
      >
        {saving ? tr("Saving…") : changed ? tr("Save materials") : tr("Saved")}
      </Button>
    </div>
  );
}

// Format an ISO timestamp as a short local time, e.g. "3:45 PM".
function fmtStamp(iso: string): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });
}

// Demo services shown on the temporary fake-schedule jobs (employeefragne) so
// the layout is dogfoodable. Uploads are disabled for these.
const DEMO_TASKS: MyJobTask[] = [
  { id: "demo-stain", task_type: "stain", task_label: tr("Fence staining"), emoji: "🎨", status: "pending", before_count: 0, after_count: 0, done: false, started_at: "", ended_at: "" },
  { id: "demo-clean", task_type: "clean", task_label: tr("Fence cleaning"), emoji: "🧽", status: "pending", before_count: 0, after_count: 0, done: false, started_at: "", ended_at: "" },
];

// Before/After photo bucket for ONE service on a job. Uploading photos is how
// the crew signals progress — a service is "done" once it has at least one
// before AND one after photo (the timestamps bound when work started/ended).
function ServicePhotoSection({
  task, photos, blobs, disabled, uploading, onUpload, onDelete,
}: {
  task: MyJobTask;
  photos: JobPhotoMeta[];
  blobs: Record<string, string>;
  disabled?: boolean;
  uploading: string | null;   // `${taskId}:${phase}` currently uploading
  onUpload: (taskId: string, phase: "before" | "after", files: FileList | null) => void;
  onDelete: (photoId: string) => void;
}) {
  const renderBucket = (phase: "before" | "after", label: string) => {
    const items = photos
      .filter((p) => p.job_task_id === task.id && p.phase === phase)
      .sort((a, b) => (a.uploaded_at || "").localeCompare(b.uploaded_at || ""));
    const busy = uploading === `${task.id}:${phase}`;
    return (
      <div className="space-y-1.5">
        <div className="flex items-center justify-between">
          <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
            {label}{items.length > 0 && <span className="ml-1 font-normal text-muted-foreground/70">({items.length})</span>}
          </span>
          {/* The camera and the gallery as two buttons (Alan, 2026-10-17):
              one picker for both opened only the gallery on a Samsung. */}
          {!disabled && (busy ? (
            <span className="inline-flex items-center gap-1 text-xs text-muted-foreground"><Loader2 className="h-3 w-3 animate-spin" /> {tr("Uploading…")}</span>
          ) : (
            <span className="flex items-center gap-1.5">
              <label className="inline-flex min-h-[36px] cursor-pointer items-center gap-1 rounded-lg bg-primary px-2.5 text-xs font-bold text-primary-foreground">
                <Camera className="h-3.5 w-3.5" /> {tr("Take photo")}
                <input type="file" accept="image/*" capture="environment" className="hidden"
                  onChange={(e) => { onUpload(task.id, phase, e.target.files); e.currentTarget.value = ""; }} />
              </label>
              <label className="inline-flex min-h-[36px] cursor-pointer items-center gap-1 rounded-lg border px-2.5 text-xs font-semibold">
                <ImageIcon className="h-3.5 w-3.5" /> {tr("From gallery")}
                <input type="file" accept="image/*" multiple className="hidden"
                  onChange={(e) => { onUpload(task.id, phase, e.target.files); e.currentTarget.value = ""; }} />
              </label>
            </span>
          ))}
        </div>
        {items.length === 0 ? (
          <p className="text-[11px] text-muted-foreground italic">{isSpanish() ? `Todavía no hay fotos de ${label.toLowerCase()}.` : `No ${label.toLowerCase()} photos yet.`}</p>
        ) : (
          <div className="grid grid-cols-4 gap-1.5">
            {items.map((p) => (
              <div key={p.id} className="relative group aspect-square rounded overflow-hidden border bg-muted">
                {blobs[p.id]
                  ? <img src={blobs[p.id]} alt={label} className="h-full w-full object-cover" />
                  : <div className="h-full w-full grid place-items-center text-muted-foreground"><ImageIcon className="h-4 w-4" /></div>}
                {!disabled && (
                  <button onClick={() => onDelete(p.id)} title={tr("Remove")}
                    className="absolute top-0.5 right-0.5 bg-black/60 text-white rounded p-0.5 opacity-0 group-hover:opacity-100 transition">
                    <Trash2 className="h-3 w-3" />
                  </button>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    );
  };

  return (
    <div className="rounded-lg border p-2.5 space-y-2 bg-background">
      <div className="flex items-center gap-2 flex-wrap">
        <span className="text-sm font-semibold">{task.emoji} {task.task_label}</span>
        {task.done
          ? <Badge className="bg-green-600 text-white text-[10px] h-5 gap-0.5"><Check className="h-3 w-3" /> {tr("Done")}</Badge>
          : <Badge className="bg-slate-200 text-slate-700 text-[10px] h-5">{tr("Needs before + after")}</Badge>}
      </div>
      {renderBucket("before", tr("Before"))}
      {renderBucket("after", tr("After"))}
      {(task.started_at || task.ended_at) && (
        <div className="text-[10px] text-muted-foreground flex flex-wrap gap-x-3">
          {task.started_at && <span>Started {fmtStamp(task.started_at)}</span>}
          {task.ended_at && <span>Ended {fmtStamp(task.ended_at)}</span>}
        </div>
      )}
    </div>
  );
}

// Effective (crew-facing) schedule = the PM's internal override when set, else
// the customer-invite values. The Google invite always keeps job_date/arrival_time.
function effArrival(job: ScheduledJob): string { return job.internal_arrival_time || job.arrival_time; }
function hasInternal(job: ScheduledJob): boolean {
  return !!(job.internal_arrival_time || job.internal_job_date || (job.internal_duration_hours || 0) > 0);
}
function shortDate(ymd: string): string {
  if (!ymd) return "";
  const d = new Date(ymd + "T00:00:00");
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleDateString(isSpanish() ? "es-US" : "en-US", { weekday: "short", month: "short", day: "numeric" });
}

// PM/admin-only controls on a job card: an INTERNAL schedule override (date /
// time / duration the crew works to, without touching the customer's Google
// invite) + private notes shared only between the Admin and the PM. Renders
// nothing for anyone without assign_crew (workers, estimators).
function PmJobControls({ job, onSaved }: { job: ScheduledJob; onSaved: (j: ScheduledJob) => void }) {
  const [open, setOpen] = useState(false);
  const [date, setDate] = useState(job.internal_job_date || "");
  const [time, setTime] = useState(job.internal_arrival_time || "");
  const [dur, setDur] = useState(job.internal_duration_hours ? String(job.internal_duration_hours) : "");
  const [notes, setNotes] = useState(job.pm_private_notes || "");
  const [saving, setSaving] = useState(false);

  if (!hasPerm("assign_crew") || isFakeJobId(job.id)) return null;

  const save = async () => {
    setSaving(true);
    try {
      const updated = await api.updateJobPmInternal(job.id, {
        internal_job_date: date.trim(),
        internal_arrival_time: time.trim(),
        internal_duration_hours: parseFloat(dur) || 0,
        pm_private_notes: notes,
      });
      onSaved(updated);
      toast.success(tr("Internal schedule saved"));
      setOpen(false);
    } catch (e) {
      toast.error(errMessage(e, tr("Couldn't save")));
    } finally { setSaving(false); }
  };
  const revert = async () => {
    setDate(""); setTime(""); setDur("");
    setSaving(true);
    try {
      const updated = await api.updateJobPmInternal(job.id, {
        internal_job_date: "", internal_arrival_time: "", internal_duration_hours: 0,
      });
      onSaved(updated);
      toast.success(tr("Reverted to the invite time"));
    } catch (e) { toast.error(errMessage(e, tr("Couldn't revert"))); }
    finally { setSaving(false); }
  };

  const inputCls = "mt-0.5 w-full text-sm rounded border bg-background px-1.5 py-1 focus:outline-none focus:ring-2 focus:ring-primary/40";
  return (
    <div className="rounded-lg border border-dashed border-amber-300 bg-amber-50/50 p-2">
      <button onClick={() => setOpen((o) => !o)} className="w-full flex items-center justify-between gap-2 text-xs font-semibold text-amber-800">
        <span className="flex items-center gap-1.5"><Lock className="h-3.5 w-3.5" /> PM controls · internal time &amp; private notes</span>
        <ChevronDown className={`h-4 w-4 transition-transform ${open ? "rotate-180" : ""}`} />
      </button>
      {open && (
        <div className="mt-2 space-y-2.5">
          <p className="text-[10px] text-muted-foreground flex items-start gap-1">
            <CalendarClock className="h-3 w-3 mt-0.5 shrink-0" />
            Internal only — the customer's calendar invite ({shortDate(job.job_date)} {formatArrivalTime(job.arrival_time)}) is not changed.
          </p>
          <div className="grid grid-cols-3 gap-2">
            <label className="text-[11px] text-muted-foreground">Date
              <input type="date" value={date} onChange={(e) => setDate(e.target.value)} className={inputCls} />
            </label>
            <label className="text-[11px] text-muted-foreground">Time
              <input type="time" value={time} onChange={(e) => setTime(e.target.value)} className={inputCls} />
            </label>
            <label className="text-[11px] text-muted-foreground">Hours
              <input type="number" step="0.5" min="0" inputMode="decimal" value={dur}
                placeholder={job.estimated_duration_hours ? String(job.estimated_duration_hours) : "0"}
                onChange={(e) => setDur(e.target.value)} className={inputCls} />
            </label>
          </div>
          <label className="text-[11px] text-muted-foreground block">Private notes (Admin ↔ PM — workers never see these)
            <textarea value={notes} onChange={(e) => setNotes(e.target.value)} rows={3} placeholder={tr("Internal notes for this job…")}
              className="mt-0.5 w-full text-sm rounded border bg-background px-2 py-1.5 focus:outline-none focus:ring-2 focus:ring-primary/40" />
          </label>
          <div className="flex items-center gap-2">
            <Button size="sm" onClick={save} disabled={saving}>{saving ? tr("Saving…") : tr("Save")}</Button>
            {hasInternal(job) && <Button size="sm" variant="ghost" onClick={revert} disabled={saving}>{tr("Revert time to invite")}</Button>}
          </div>
        </div>
      )}
    </div>
  );
}

function TodayJobCard({
  job, onMaterialsSaved,
}: {
  job: ScheduledJob;
  onMaterialsSaved: (updated: ScheduledJob) => void;
}) {
  const isFake = isFakeJobId(job.id);
  const [tasks, setTasks] = useState<MyJobTask[] | null>(null);
  const [photos, setPhotos] = useState<JobPhotoMeta[]>([]);
  const [blobs, setBlobs] = useState<Record<string, string>>({});
  const blobsRef = useRef(blobs);
  useEffect(() => { blobsRef.current = blobs; }, [blobs]);
  const [uploading, setUploading] = useState<string | null>(null);
  const [notifying, setNotifying] = useState(false);

  const loadTasks = useCallback(async () => {
    if (isFake) { setTasks(DEMO_TASKS); return; }
    try { const r = await api.getMyJobTasks(job.id); setTasks(r.tasks); }
    catch { setTasks([]); }
  }, [job.id, isFake]);

  const loadPhotos = useCallback(async () => {
    if (isFake) return;
    try {
      const r = await api.listJobPhotos(job.id);
      const svc = r.photos.filter((p) => p.job_task_id && (p.phase === "before" || p.phase === "after"));
      setPhotos(svc);
      await Promise.all(svc.map(async (p) => {
        const url = await api.fetchJobPhotoBlobUrl(job.id, p.id);
        if (url) setBlobs((prev) => ({ ...prev, [p.id]: url }));
      }));
    } catch { /* empty is fine */ }
  }, [job.id, isFake]);

  useEffect(() => { loadTasks(); loadPhotos(); }, [loadTasks, loadPhotos]);
  // Revoke blob URLs on unmount.
  useEffect(() => () => { Object.values(blobsRef.current).forEach((u) => URL.revokeObjectURL(u)); }, []);

  const handleUpload = async (taskId: string, phase: "before" | "after", files: FileList | null) => {
    const list = Array.from(files || []);
    if (!list.length) return;
    setUploading(`${taskId}:${phase}`);
    try {
      for (const f of list) {
        const meta = await api.uploadJobPhoto(job.id, "", f, { jobTaskId: taskId, phase });
        setPhotos((prev) => [...prev, meta]);
        const url = await api.fetchJobPhotoBlobUrl(job.id, meta.id);
        if (url) setBlobs((prev) => ({ ...prev, [meta.id]: url }));
      }
      await loadTasks(); // refresh done + timestamps
      toast.success(list.length > 1 ? (isSpanish() ? `${list.length} fotos subidas` : `${list.length} photos uploaded`) : tr("Photo uploaded"));
    } catch (e) {
      toast.error(errMessage(e, tr("Upload failed")));
    } finally {
      setUploading(null);
    }
  };

  const handleDelete = async (photoId: string) => {
    if (!confirm(tr("Remove this photo?"))) return;
    try {
      await api.deleteJobPhoto(job.id, photoId);
      setPhotos((prev) => prev.filter((p) => p.id !== photoId));
      setBlobs((prev) => { const u = prev[photoId]; if (u) URL.revokeObjectURL(u); const n = { ...prev }; delete n[photoId]; return n; });
      await loadTasks();
    } catch (e) {
      toast.error(errMessage(e, tr("Delete failed")));
    }
  };

  const handleNotify = async () => {
    if (isFake) { toast.success(tr("30-min heads-up sent (demo)")); return; }
    setNotifying(true);
    try {
      const r = await api.notifyAlmostDone(job.id);
      toast.success(r.recipients > 0 ? tr("30-minute heads-up sent") : tr("Sent — no SMS recipients configured yet"));
    } catch (e) {
      toast.error(errMessage(e, tr("Couldn't send notification")));
    } finally {
      setNotifying(false);
    }
  };

  return (
    <Card className="overflow-hidden">
      <CardContent className="p-4 space-y-3">
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0">
            <div className="font-semibold text-base truncate">{job.customer_name || tr("(no name)")}</div>
            <div className="flex items-center gap-1.5 text-sm text-muted-foreground mt-0.5 flex-wrap">
              <Clock className="h-3.5 w-3.5 shrink-0" />
              {formatArrivalTime(effArrival(job))}
              {job.internal_job_date && job.internal_job_date !== job.job_date && (
                <span className="font-medium text-foreground">· {shortDate(job.internal_job_date)}</span>
              )}
              {hasInternal(job) && (
                <span className="text-[10px] bg-amber-100 text-amber-800 rounded px-1 py-0.5 font-medium" title={tr("Internal PM schedule — customer invite unchanged")}>{tr("Internal")}</span>
              )}
            </div>
          </div>
          {statusBadge(job.status)}
        </div>

        {/* Your tasks — the services THIS worker is assigned to on this job. */}
        {tasks && tasks.length > 0 && (
          <div className="rounded-lg bg-primary/5 border border-primary/20 p-2">
            <div className="text-[10px] uppercase tracking-wide text-primary font-bold mb-1">{tr("Your tasks")}</div>
            <div className="flex flex-wrap gap-1.5">
              {tasks.map((t) => (
                <span key={t.id} className={`inline-flex items-center gap-1 rounded-full text-xs px-2 py-0.5 ${t.done ? "bg-green-600 text-white" : "bg-primary/10 text-primary"}`}>
                  {t.emoji} {t.task_label}{t.done && <Check className="h-3 w-3" />}
                </span>
              ))}
            </div>
          </div>
        )}

        {job.weather_today && <WeatherBadge w={job.weather_today} />}

        {job.customer_phone && (
          <a
            href={`tel:${job.customer_phone.replace(/[^\d+]/g, "")}`}
            className="flex items-center gap-2 rounded-md border border-emerald-500/50 bg-emerald-500/10 px-3 py-2 text-sm hover:bg-emerald-500/20"
          >
            <Phone className="h-4 w-4 text-emerald-600 shrink-0" />
            <span className="font-medium">{job.customer_phone}</span>
            <span className="ml-auto text-xs text-emerald-700 shrink-0">{tr("Call customer")}</span>
          </a>
        )}

        {job.address && (
          <a
            href={`https://maps.google.com/?q=${encodeURIComponent(job.address)}`}
            target="_blank"
            rel="noreferrer"
            className="flex items-start gap-2 text-sm text-blue-600 underline-offset-2 hover:underline"
          >
            <MapPin className="h-4 w-4 mt-0.5 shrink-0" />
            <span className="break-words">{job.address}</span>
          </a>
        )}

        {job.fence_sides_label && (
          <div className="text-sm bg-emerald-50 border border-emerald-200 rounded px-3 py-2">
            <span className="text-xs font-semibold text-emerald-900 uppercase tracking-wide block mb-0.5">{tr("Sides to stain")}</span>
            <span className="text-emerald-900">{job.fence_sides_label}</span>
          </div>
        )}

        {/* Job specs — package + color + materials. Workers need all four to
            prep the truck in the morning. Renders only if at least one value
            is set, to keep the card tight on empty jobs. */}
        {(job.package_tier || job.color_choice || job.gallons_estimate > 0 || (job.bleach_gallons || 0) > 0) && (
          <div className="text-sm bg-slate-50 border border-slate-200 rounded px-3 py-2 space-y-1">
            {job.package_tier && (
              <div>
                <span className="text-xs font-semibold text-slate-700 uppercase tracking-wide">{tr("Package:")} </span>
                <span className="capitalize">{job.package_tier}</span>
              </div>
            )}
            {job.color_choice && (
              <div>
                <span className="text-xs font-semibold text-slate-700 uppercase tracking-wide">{tr("Color:")} </span>
                {job.color_choice}
              </div>
            )}
            {(job.gallons_estimate > 0 || (job.bleach_gallons || 0) > 0) && (
              <div className="flex gap-4 text-xs pt-0.5">
                {job.gallons_estimate > 0 && (
                  <span><span className="font-semibold text-slate-700">{tr("Stain:")}</span> {job.gallons_estimate} gal</span>
                )}
                {(job.bleach_gallons || 0) > 0 && (
                  <span><span className="font-semibold text-slate-700">{tr("Bleach:")}</span> {job.bleach_gallons} gal</span>
                )}
              </div>
            )}
          </div>
        )}

        {/* Worker notes — admin-typed instructions for the crew. Sanitized
            server-side so any stray price/proposal language is stripped. */}
        {job.worker_notes && (
          <div className="text-sm bg-blue-50 border border-blue-200 rounded px-3 py-2">
            <span className="text-xs font-semibold text-blue-900 uppercase tracking-wide block mb-0.5">{tr("Notes from the office")}</span>
            <span className="text-blue-900 whitespace-pre-wrap">{job.worker_notes}</span>
          </div>
        )}

        {job.job_description && (
          <div className="text-sm bg-slate-50 rounded px-3 py-2 whitespace-pre-wrap">
            {job.job_description}
          </div>
        )}

        {/* Materials editor — workers see and edit stain + bleach gallons. */}
        {job.status !== "cancelled" && (
          <MaterialsEditor job={job} onSaved={onMaterialsSaved} />
        )}

        {/* Before/After photos per service — this is how the job gets marked
            done: each service needs at least one before and one after photo. */}
        {tasks && tasks.length > 0 && (
          <div className="space-y-2">
            <div className="text-[10px] uppercase tracking-wide text-muted-foreground font-bold">
              {tr("Before & After Photos")}
            </div>
            {tasks.map((t) => (
              <ServicePhotoSection
                key={t.id} task={t} photos={photos} blobs={blobs}
                disabled={isFake} uploading={uploading}
                onUpload={handleUpload} onDelete={handleDelete}
              />
            ))}
          </div>
        )}
        {tasks && tasks.length === 0 && !isFake && (
          <p className="text-[11px] text-muted-foreground italic">
            {tr("No services assigned to you on this job yet — your project manager assigns these.")}
          </p>
        )}

        {/* 30-minute heads-up → texts Alan + Edward. */}
        <Button
          variant="outline"
          className="w-full border-amber-300 text-amber-800 hover:bg-amber-50"
          onClick={handleNotify}
          disabled={notifying}
        >
          {notifying ? <Loader2 className="h-4 w-4 mr-2 animate-spin" /> : <BellRing className="h-4 w-4 mr-2" />}
          30-minute notification
        </Button>

        {/* SOP checklist (steps + Customer Question checklist) + all-photos view. */}
        {!isFake && (
          <div className="flex gap-2">
            <Link to={`/sops/job/${job.id}`} className="flex-1">
              <Button variant="outline" className="w-full">
                <ClipboardList className="h-4 w-4 mr-2" /> {tr("SOP Checklist")}
              </Button>
            </Link>
            <Link to={`/sops/job/${job.id}#photos`}>
              <Button variant="outline" size="icon" aria-label={tr("Photos")}>
                <Camera className="h-4 w-4" />
              </Button>
            </Link>
          </div>
        )}

        {/* PM/admin: internal schedule override + private notes (hidden for workers) */}
        <PmJobControls job={job} onSaved={onMaterialsSaved} />

        {job.status === "completed" && job.completed_at && (
          <div className="text-xs text-green-700 text-center pt-1 font-medium">
            ✓ Completed{" "}
            {new Date(job.completed_at).toLocaleTimeString("en-US", {
              hour: "numeric", minute: "2-digit", hour12: true,
            })}
          </div>
        )}
      </CardContent>
    </Card>
  );
}

// Compact read-only card for Upcoming/Past tabs. Whole card links to the
// SOP page (which renders read-only until the job's actual day).
function ListJobCard({ job, onSaved }: { job: ScheduledJob; onSaved: (j: ScheduledJob) => void }) {
  return (
    <div className="space-y-1.5">
    <Link to={`/sops/job/${job.id}`} className="block">
      <Card className="overflow-hidden hover:bg-muted/30 transition-colors">
        <CardContent className="p-3">
          <div className="flex items-center gap-3">
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2 flex-wrap">
                <span className="font-semibold text-sm truncate">{job.customer_name || tr("(no name)")}</span>
                {statusBadge(job.status)}
                {hasInternal(job) && (
                  <span className="text-[10px] bg-amber-100 text-amber-800 rounded px-1 py-0.5 font-medium" title={tr("Internal PM schedule — customer invite unchanged")}>{tr("Internal")}</span>
                )}
              </div>
              <div className="flex items-center gap-1 text-xs text-muted-foreground mt-0.5">
                <Clock className="h-3 w-3 shrink-0" />
                {formatArrivalTime(effArrival(job))}
                {job.internal_job_date && job.internal_job_date !== job.job_date && (
                  <span className="ml-1 font-medium text-foreground">· {shortDate(job.internal_job_date)}</span>
                )}
                {job.address && (
                  <>
                    <span className="mx-1">·</span>
                    <span className="truncate">{job.address}</span>
                  </>
                )}
              </div>
              {job.fence_sides_label && (
                <div className="text-[11px] text-emerald-800 mt-1 truncate">
                  <span className="font-semibold">{tr("Sides:")}</span> {job.fence_sides_label}
                </div>
              )}
              {(job.package_tier || job.color_choice) && (
                <div className="text-[11px] text-slate-700 mt-0.5 truncate">
                  {job.package_tier && (
                    <>
                      <span className="font-semibold">{tr("Pkg:")}</span>{" "}
                      <span className="capitalize">{job.package_tier}</span>
                    </>
                  )}
                  {job.package_tier && job.color_choice && <span className="mx-1">·</span>}
                  {job.color_choice && (
                    <>
                      <span className="font-semibold">{tr("Color:")}</span> {job.color_choice}
                    </>
                  )}
                </div>
              )}
              {job.weather_today && <div className="mt-1.5"><WeatherBadge w={job.weather_today} /></div>}
            </div>
            <ChevronRight className="h-4 w-4 text-muted-foreground shrink-0" />
          </div>
        </CardContent>
      </Card>
    </Link>
    {/* PM/admin: internal schedule override + private notes (hidden for workers) */}
    <PmJobControls job={job} onSaved={onSaved} />
    </div>
  );
}

// Group jobs by job_date, ascending (upcoming) or descending (past).
function groupByDate(jobs: ScheduledJob[], descending = false): { date: string; jobs: ScheduledJob[] }[] {
  const map = new Map<string, ScheduledJob[]>();
  for (const j of jobs) {
    const k = j.job_date || "";
    if (!map.has(k)) map.set(k, []);
    map.get(k)!.push(j);
  }
  const dates = [...map.keys()].sort((a, b) => (descending ? b.localeCompare(a) : a.localeCompare(b)));
  return dates.map((date) => ({
    date,
    jobs: map.get(date)!.sort((a, b) => (a.arrival_time || "").localeCompare(b.arrival_time || "")),
  }));
}

// Live "how long since check-in" string, e.g. "2h 14m" / "6m 03s".
function fmtElapsed(ms: number): string {
  if (ms < 0) ms = 0;
  const totalSec = Math.floor(ms / 1000);
  const h = Math.floor(totalSec / 3600);
  const m = Math.floor((totalSec % 3600) / 60);
  const s = totalSec % 60;
  if (h > 0) return `${h}h ${String(m).padStart(2, "0")}m`;
  if (m > 0) return `${m}m ${String(s).padStart(2, "0")}s`;
  return `${s}s`;
}

// General daily check-in / check-out for the day — a shift clock separate from
// per-job photos. Reuses the same slide control as the check-in gesture, and
// shows a live day timer while the worker is on the clock.
const SHOW_DAY_CLOCK = false;

function DailyCheckInCard() {
  const [shift, setShift] = useState<WorkerShift | null | undefined>(undefined); // undefined = loading
  // Off for someone paid per job, not by the hour (Alan, 2026-10-16).
  const [clockIn, setClockIn] = useState(true);
  const [busy, setBusy] = useState(false);
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    api.getWorkerShiftToday()
      .then((r) => { setShift(r.shift); setClockIn(r.clock_in !== false); })
      .catch(() => setShift(null));
  }, []);

  // Tick the live timer every second only while on the clock.
  const onClockNow = !!shift && shift.is_open;
  useEffect(() => {
    if (!onClockNow) return;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [onClockNow]);

  const checkIn = async () => {
    setBusy(true);
    try {
      const r = await api.workerCheckIn();
      setShift(r.shift);
      toast.success(tr("Checked in — have a great day!"));
    } catch (e) {
      toast.error(errMessage(e, tr("Couldn't check in")));
    } finally { setBusy(false); }
  };
  const checkOut = async () => {
    setBusy(true);
    try {
      const r = await api.workerCheckOut();
      setShift(r.shift);
      toast.success(tr("Checked out — nice work today!"));
    } catch (e) {
      toast.error(errMessage(e, tr("Couldn't check out")));
    } finally { setBusy(false); }
  };

  if (shift === undefined) return null; // stay quiet until we know the state
  if (!clockIn) return null; // paid per job: no clock-in

  const fmt = (iso: string) => new Date(iso).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });
  const onClock = !!shift && shift.is_open;
  const done = !!shift && !shift.is_open;

  return (
    <div className="rounded-xl border p-3 mb-4 bg-card shadow-sm">
      <div className="flex items-center justify-between mb-2">
        <span className="text-sm font-semibold flex items-center gap-1.5">
          <Clock className="h-4 w-4 text-muted-foreground" /> {tr("Your day")}
        </span>
        {onClock && <Badge className="bg-green-600 text-white text-[10px] h-5">{tr("On the clock")}</Badge>}
        {done && <Badge className="bg-slate-500 text-white text-[10px] h-5">{tr("Day complete")}</Badge>}
      </div>

      {!shift && (
        <>
          <p className="text-xs text-muted-foreground mb-2">{tr("Check in to start your day.")}</p>
          <SlideToConfirm label={tr("Slide to check in for the day")} variant="green" onConfirm={checkIn} disabled={busy} />
        </>
      )}
      {onClock && (
        <>
          {/* Live day timer — how long they've been on the clock today. */}
          <div className="flex items-center justify-center gap-2 rounded-lg bg-green-50 border border-green-200 py-2 mb-2">
            <Timer className="h-5 w-5 text-green-700" />
            <span className="text-2xl font-bold tabular-nums text-green-800">
              {fmtElapsed(now - new Date(shift!.clock_in).getTime())}
            </span>
          </div>
          <p className="text-xs text-muted-foreground mb-2 text-center">
            On the clock since <span className="font-medium text-foreground">{fmt(shift!.clock_in)}</span>
          </p>
          <SlideToConfirm label={tr("Slide to check out for the day")} variant="blue" onConfirm={checkOut} disabled={busy} />
        </>
      )}
      {done && (
        <p className="text-xs text-muted-foreground">
          Checked in <span className="font-medium text-foreground">{fmt(shift!.clock_in)}</span> ·
          checked out <span className="font-medium text-foreground">{fmt(shift!.clock_out!)}</span>. 👏
        </p>
      )}
    </div>
  );
}

type CamJob = { lead_id: string; name: string; address: string; date: string; task?: string; order?: number; pay_type?: "" | "flat" | "hourly" | "included"; pay?: number;
  /** A job to fix (2026-11-02): what to do there, and whether it's "any day, stop by". */
  fix_id?: string; fix_note?: string; any_day?: boolean;
  /** Two-part flat pay (2026-12-13): pay is for going, the extra once the work is done. */
  pay_extra?: number; pay_extra_label?: string; pay_extra_earned?: boolean;
  /** A stop that isn't a customer (2026-12-13: Inventory). */
  task_id?: string; task_note?: string; task_done?: boolean };

const money = (n: number) => `$${n % 1 ? n.toFixed(2) : n}`;
/** What a flat row can pay: the part for going plus any extra. */
const flatOf = (j: CamJob) => j.pay_type === "flat" ? (j.pay || 0) + (j.pay_extra || 0) : 0;

/** "$100" for a flat day, "$16/hr" hourly, "in the flat" for a day that's
 *  part of a flat on another day of the same job, "" when the office hasn't set it. */
function payLabel(j: CamJob): string {
  if (j.pay_type === "included") return tr("in the flat");
  if (!j.pay_type || !j.pay) return "";
  const n = `$${j.pay % 1 ? j.pay.toFixed(2) : j.pay}`;
  return j.pay_type === "hourly" ? `${n}/${tr("hr")}` : n;
}

const TASK_BG: Record<string, string> = { other: "bg-bronze", staining: "bg-cedar", cleaning: "bg-ink", pressure_washing: "bg-walnut", repairs: "bg-stone-600", fix: "bg-red-700", "": "bg-walnut/70" };
const dayWords = (iso: string) => {
  if (!iso) return tr("Day not set yet");
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(y, m - 1, d).toLocaleDateString(isSpanish() ? "es-US" : "en-US", { weekday: "short", month: "short", day: "numeric" });
};
/** "1st", "2nd" within a day, only when there's more than one job that day. */
function nthOf(j: CamJob, sameDay: CamJob[]): string {
  if (sameDay.length < 2) return "";
  const i = sameDay.indexOf(j) + 1;
  return isSpanish() ? `${i}º` : `${i}${i === 1 ? "st" : i === 2 ? "nd" : i === 3 ? "rd" : "th"}`;
}
const taskWord = (t: string | undefined) => t === "staining" ? tr("Staining") : t === "cleaning" ? tr("Fence cleaning") : t === "pressure_washing" ? tr("Pressure washing") : t === "repairs" ? tr("Fence repairs") : t === "fix" ? tr("Fix") : t === "other" ? tr("Task") : tr("Job");
/** One customer, one row (Alan, 2026-10-21): the same day's rows for a job
 *  fold into the first, every task on the badge. */
function foldByJob(rows: CamJob[]): (CamJob & { tasks: string[] })[] {
  const out: (CamJob & { tasks: string[] })[] = [];
  for (const r of rows) {
    const m = r.fix_id || r.task_id ? undefined : out.find((o) => !o.fix_id && !o.task_id && o.lead_id === r.lead_id && o.date === r.date);
    if (m) { if (r.task && !m.tasks.includes(r.task)) m.tasks.push(r.task); } else out.push({ ...r, tasks: r.task ? [r.task] : [] });
  }
  return out;
}
/** One Company Cam job for this person: the task in the Sterling colour,
 *  the customer, the address, their own pay. Tap to open the job. */
/** A job to fix, on the crew's own day (2026-11-02): red, what to do there,
 *  and Done when it's done. */
function FixRow({ j }: { j: CamJob }) {
  return (
    <div className={cn("rounded-xl p-2.5 shadow-sm ring-2 ring-red-600/60", PAPER)}>
      <span className="flex flex-wrap items-center gap-1.5">
        <span className="rounded-md bg-red-700 px-2 py-0.5 text-[12px] font-bold uppercase tracking-wide text-white">✕ {tr("Fix")}</span>
        {j.any_day ? <span className={cn("text-[14px] font-semibold text-red-800")}>{tr("Any day, stop by")}</span> : null}
      </span>
      {j.lead_id ? (
        <Link to={`/company-cam/${j.lead_id}?from=schedule`} className="mt-0.5 block text-[16px] font-semibold capitalize leading-snug underline-offset-2 hover:underline">{(j.name || tr("Customer")).toLowerCase()}</Link>
      ) : <span className="mt-0.5 block text-[16px] font-semibold capitalize leading-snug">{(j.name || "").toLowerCase()}</span>}
      {j.address ? <span className={cn("flex items-center gap-1 truncate text-[14px]", MUTED)}><MapPin className="h-3.5 w-3.5 shrink-0" />{j.address}</span> : null}
      {j.fix_note ? <p className="mt-1 text-[16px] font-bold leading-snug">🔧 {j.fix_note}</p> : null}
      {/* I'm here photo(s) -> photo(s) of the fix -> Done, I'm leaving (2026-11-02). */}
      <FixCheckInOut fixId={j.fix_id!} />
    </div>
  );
}

/** A stop that isn't a customer (Alan, 2026-12-13: "Inventory" as stop 1 on
 *  Chris's day): the task, what to do, the pay, and Done. */
function TaskRow({ j, nth }: { j: CamJob; nth: string }) {
  const [done, setDone] = useState(!!j.task_done);
  const [busy, setBusy] = useState(false);
  const toggle = async () => {
    setBusy(true);
    try { const r = await api.crewTaskDone(j.task_id!); setDone(!!r.done_at); }
    catch (e) { toast.error(errMessage(e, tr("Couldn't save"))); }
    finally { setBusy(false); }
  };
  return (
    <div className={cn("rounded-xl p-2.5 shadow-sm", PAPER, RING)}>
      <span className="flex items-start gap-2">
        <span className="min-w-0 flex-1">
          <span className="flex flex-wrap items-center gap-1.5">
            {nth ? <span className="text-[14px] font-extrabold text-bronze">{nth}</span> : null}
            <span className={cn("rounded-md px-2 py-0.5 text-[12px] font-bold uppercase tracking-wide text-white", TASK_BG.other)}>{tr("Task")}</span>
          </span>
          <span className="mt-0.5 block text-[16px] font-semibold leading-snug">{j.name}</span>
          {j.task_note ? <span className="block text-[14px] leading-snug">{j.task_note}</span> : null}
        </span>
        {j.pay_type === "flat" && j.pay ? <span className="shrink-0 rounded-lg bg-gold/20 px-2 py-1 text-sm font-bold tabular-nums text-ink ring-1 ring-gold/40">{money(j.pay)}</span> : null}
      </span>
      <Button type="button" variant={done ? "outline" : "default"} disabled={busy} onClick={() => void toggle()}
              className="mt-2 min-h-11 w-full text-sm font-semibold">
        {done ? <><CheckCircle2 className="mr-1.5 h-4 w-4 text-emerald-600" />{tr("Done")}</> : tr("Mark done")}
      </Button>
    </div>
  );
}

function CamJobRow({ j, nth, showDay }: { j: CamJob & { tasks?: string[] }; nth: string; showDay: boolean }) {
  if (j.fix_id) return <FixRow j={j} />;
  if (j.task_id) return <TaskRow j={j} nth={nth} />;
  const tasks = j.tasks?.length ? j.tasks : [j.task || ""];
  // The task is a small pill over the name, so the name gets the whole line
  // on a phone (it used to read "Mich…" next to a wide badge).
  return (
    <Link to={`/company-cam/${j.lead_id}?from=schedule`}
          className={cn("flex min-h-[60px] items-center gap-2 rounded-xl p-2.5 shadow-sm active:bg-[#E4DCCB]/60", PAPER, RING)}>
      <span className="min-w-0 flex-1">
        <span className="flex flex-wrap items-center gap-1.5">
          {nth ? <span className="text-[14px] font-extrabold text-bronze">{nth}</span> : null}
          {tasks.map((t) => (
            <span key={t} className={cn("rounded-md px-2 py-0.5 text-[12px] font-bold uppercase tracking-wide text-white", TASK_BG[t] ?? TASK_BG[""])}>{taskWord(t)}</span>
          ))}
          {showDay ? <span className={cn("text-[14px] font-medium", MUTED)}>{dayWords(j.date)}</span> : null}
        </span>
        <span className="mt-0.5 line-clamp-2 text-[16px] font-semibold capitalize leading-snug">{(j.name || tr("Customer")).toLowerCase()}</span>
        {j.address ? <span className={cn("flex items-center gap-1 truncate text-[14px]", MUTED)}><MapPin className="h-3.5 w-3.5 shrink-0" />{j.address}</span> : null}
      </span>
      {j.pay_extra ? (
        // Two lines (Alan, 2026-12-13): "Going $25" and "If you clean +$30".
        <span className="shrink-0 space-y-1 text-right">
          <span className="block rounded-lg bg-gold/20 px-2 py-1 text-sm font-bold tabular-nums text-ink ring-1 ring-gold/40">{tr("Going")} {payLabel(j)}</span>
          <span className={cn("block rounded-lg px-2 py-1 text-sm font-bold tabular-nums ring-1",
            j.pay_extra_earned ? "bg-emerald-50 text-emerald-800 ring-emerald-200" : "bg-white text-ink ring-gold/40")}>
            {j.pay_extra_earned ? "✓ " : ""}{tr(j.pay_extra_label || "If you finish")} +{money(j.pay_extra)}
          </span>
        </span>
      ) : payLabel(j) ? <span className="shrink-0 rounded-lg bg-gold/20 px-2 py-1 text-sm font-bold tabular-nums text-ink ring-1 ring-gold/40">{payLabel(j)}</span> : null}
      <ChevronRight className={cn("h-5 w-5 shrink-0", MUTED)} />
    </Link>
  );
}

/** The Company Cam jobs the office put this person on, for Today and Past
 *  (Alan, 2026-10-16: "Cleaning · Yogi" on the day, tap to open it). */
function CamJobs({ jobs, tab, today }: { jobs: CamJob[]; tab: "today" | "past"; today: string }) {
  const shown = foldByJob(jobs.filter((j) => (tab === "today" ? j.date === today : !!j.date && j.date < today))
    // Same day: the order the office set in PM HQ (Alan, 2026-10-18).
    .sort((a, b) => (a.date || "9").localeCompare(b.date || "9") || (a.order || 999) - (b.order || 999)));
  if (!shown.length) return null;
  // What the flat jobs on this tab add up to (Alan, 2026-10-17: they should
  // see the week's jobs and exactly what each one pays).
  const flatTotal = shown.reduce((t, j) => t + flatOf(j), 0);
  return (
    <div className="mb-4 space-y-2">
      {flatTotal > 0 ? (
        <p className="flex items-center justify-between rounded-xl bg-gold/15 px-3 py-2 text-sm font-semibold text-ink ring-1 ring-gold/40">
          <span>{tab === "today" ? tr("Today's flat pay") : tr("Flat pay, past jobs")}</span>
          <span className="text-base tabular-nums">${flatTotal % 1 ? flatTotal.toFixed(2) : flatTotal}</span>
        </p>
      ) : null}
      {tab === "today" ? (
        // Alan, 2026-10-19: customers kept calling "what time are you coming?".
        // First thing in the morning, text every customer on today's list a
        // time window, so nobody has to ask.
        <div className="flex items-start gap-2 rounded-xl bg-amber-50 px-3 py-2.5 text-sm text-amber-950 ring-1 ring-amber-200">
          <Phone className="mt-0.5 h-4 w-4 shrink-0" />
          <span>
            <b className="block">{tr("First thing this morning: text each customer below when you'll get there.")}</b>
            {/* The wording follows the job: clean or stain (Alan, 2026-10-19). */}
            {shown.some((j) => j.tasks.some((t) => t !== "staining" && t !== "pressure_washing" && t !== "repairs")) ? (
              <span className="mt-1 block italic">{tr("\"Hi, this is [your name] with Sterling Fence Staining. I'm planning to be at your house between [time] and [time] to clean your fence.\"")}</span>
            ) : null}
            {shown.some((j) => j.tasks.includes("staining")) ? (
              <span className="mt-1 block italic">{tr("\"Hi, this is [your name] with Sterling Fence Staining. I'm planning to be at your house between [time] and [time] to stain your fence.\"")}</span>
            ) : null}
            {shown.some((j) => j.tasks.includes("repairs")) ? (
              <span className="mt-1 block italic">{tr("\"Hi, this is [your name] with Sterling Fence Staining. I'm planning to be at your house between [time] and [time] to fix your fence.\"")}</span>
            ) : null}
            {shown.some((j) => j.tasks.includes("pressure_washing")) ? (
              <span className="mt-1 block italic">{tr("\"Hi, this is [your name] with Sterling Fence Staining. I'm planning to be at your house between [time] and [time] for your pressure washing.\"")}</span>
            ) : null}
          </span>
        </div>
      ) : null}
      {shown.map((j) => <CamJobRow key={j.task_id || `${j.lead_id}-${j.date}`} j={j} nth={nthOf(j, shown.filter((x) => x.date && x.date === j.date))} showDay={tab !== "today"} />)}
    </div>
  );
}

/**
 * The next 3 days or the week, one block per day (Alan, 2026-10-21: "today,
 * then 3 days, then the week"): the day stamp on the left, today in gold,
 * and this person's jobs for the day on the right, in the morning order.
 * Empty days still show, so a free day reads as free. A job with no day
 * picked yet sits at the bottom.
 */
function CrewDays({ dates, camJobs, jobs, today, onSaved }: {
  dates: string[]; camJobs: CamJob[]; jobs: ScheduledJob[]; today: string; onSaved: (j: ScheduledJob) => void;
}) {
  const inRange = foldByJob(camJobs.filter((j) => j.date && j.date >= dates[0] && j.date <= dates[dates.length - 1]));
  // Pay is per job, so a clean-and-wash day counts it once.
  const flatTotal = inRange.reduce((t, j) => t + flatOf(j), 0);
  const unset = foldByJob(camJobs.filter((j) => !j.date));
  const last = dates.length - 1;
  return (
    <div className="space-y-3">
      {flatTotal > 0 ? (
        <p className="flex items-center justify-between rounded-xl bg-gold/15 px-3 py-2 text-sm font-semibold text-ink ring-1 ring-gold/40">
          <span>{tr("Flat pay for these days")}</span>
          <span className="text-base tabular-nums">${flatTotal % 1 ? flatTotal.toFixed(2) : flatTotal}</span>
        </p>
      ) : null}
      <div className={cn("rounded-2xl", PAPER, RING)}>
        {dates.map((d, i) => {
          const mine = inRange.filter((j) => j.date === d).sort((a, b) => (a.order || 999) - (b.order || 999));
          const legacy = jobs.filter((j) => j.job_date === d);
          return (
            <div key={d} className={cn("grid grid-cols-[56px_1fr] gap-2 px-2 py-2", i > 0 && cn("border-t", LINE),
                                         i === 0 && "rounded-t-2xl", i === last && "rounded-b-2xl", d === today && TODAY_WASH)}>
              <DayStamp day={d} today={today} />
              <div className="min-w-0 space-y-2 py-1">
                {mine.map((j) => <CamJobRow key={j.task_id || j.fix_id || j.lead_id} j={j} nth={nthOf(j, mine)} showDay={false} />)}
                {legacy.map((job) => <ListJobCard key={job.id} job={job} onSaved={onSaved} />)}
                {!mine.length && !legacy.length ? <p className={cn("flex min-h-11 items-center px-1 text-[15px]", MUTED)}>{tr("Nothing on.")}</p> : null}
              </div>
            </div>
          );
        })}
      </div>
      {unset.length ? (
        <div className="space-y-2">
          <p className={cn("px-1 text-sm font-bold uppercase tracking-wide", MUTED)}>{tr("Day not set yet")}</p>
          {unset.map((j) => <CamJobRow key={j.task_id || j.fix_id || j.lead_id} j={j} nth="" showDay={false} />)}
        </div>
      ) : null}
    </div>
  );
}

function WeekCheckinCard() {
  const [info, setInfo] = useState<Awaited<ReturnType<typeof api.getWeekCheckin>> | null>(null);
  const [answers, setAnswers] = useState<Record<WeekCheckinKey, string>>({ lost: "", customer_said: "", improve: "" });
  const [truck, setTruck] = useState<Record<string, "ok" | "needs">>({});
  const [busy, setBusy] = useState(false);
  const [sentAt, setSentAt] = useState("");
  const [open, setOpen] = useState(true);
  useEffect(() => {
    api.getWeekCheckin().then((r) => {
      setInfo(r);
      if (r.mine) {
        setAnswers({ lost: r.mine.lost, customer_said: r.mine.customer_said, improve: r.mine.improve });
        setTruck(r.mine.truck || {});
        setSentAt(r.mine.updated_at);
        setOpen(false);
      }
    }).catch(() => setInfo(null));
  }, []);
  if (!info || !info.due) return null;
  const anything = Object.values(answers).some((v) => v.trim()) || Object.keys(truck).length > 0;
  const send = async () => {
    if (!anything) { toast.error(tr("Answer at least one first")); return; }
    setBusy(true);
    try {
      const r = await api.sendWeekCheckin({ ...answers, truck: info.truck ? truck : undefined });
      setSentAt(r.mine.updated_at);
      setOpen(false);
      toast.success(tr("Sent to Alan. You can change it until Sunday night."));
    } catch (e) {
      toast.error(errMessage(e, tr("Couldn't send it. Try again.")));
    } finally {
      setBusy(false);
    }
  };
  const needs = Object.values(truck).filter((s) => s === "needs").length;
  return (
    <div className="mb-4 overflow-hidden rounded-2xl bg-ink text-white ring-1 ring-gold/40">
      <button type="button" onClick={() => setOpen((v) => !v)} aria-expanded={open}
              className="flex w-full items-center gap-3 px-4 py-3 text-left">
        <ClipboardList className="h-5 w-5 shrink-0 text-gold" />
        <div className="min-w-0 flex-1">
          <p className="font-heading text-[18px] font-bold leading-tight">{tr("How did the week go?")}</p>
          <p className="text-[14px] text-white/75">
            {sentAt ? <><Check className="mr-1 inline h-4 w-4 text-emerald-300" />{tr("Sent to Alan. You can change it until Sunday night.")}</>
              : tr("Three quick ones for Alan. Only he reads this. Tap the mic on your keyboard and just talk.")}
          </p>
        </div>
        <ChevronDown className={cn("h-5 w-5 shrink-0 text-white/70 transition", open ? "rotate-180" : "")} />
      </button>
      {open ? (
        <div className="space-y-3 bg-background px-3 pb-3 pt-3 text-foreground">
          {info.questions.map((q, i) => (
            <label key={q.key} className="block">
              <span className="text-[15px] font-semibold"><span className="mr-1.5 inline-flex h-6 w-6 items-center justify-center rounded-full bg-ink text-[13px] font-bold text-gold">{i + 1}</span>{tr(q.text)}</span>
              <textarea value={answers[q.key]} onChange={(e) => setAnswers((a) => ({ ...a, [q.key]: e.target.value }))}
                        rows={2} placeholder={tr("Nothing, all good")}
                        className="mt-1 block w-full rounded-xl border border-border bg-background px-3 py-2.5 text-[16px] leading-snug outline-none focus:ring-2 focus:ring-gold" />
            </label>
          ))}
          {info.truck ? (
            <div className="rounded-xl bg-muted/60 p-2.5">
              <p className="text-[15px] font-semibold">{tr("The truck")}</p>
              <p className="text-[14px] text-muted-foreground">{tr("Tap each one: OK, or needs attention.")}</p>
              <div className="mt-2 space-y-1.5">
                {info.truck_items.map((item) => (
                  <div key={item} className="flex items-center gap-2">
                    <span className="w-24 shrink-0 text-[15px] font-semibold capitalize">{tr(item)}</span>
                    {(["ok", "needs"] as const).map((s) => (
                      <button key={s} type="button" aria-pressed={truck[item] === s}
                              onClick={() => setTruck((t) => (t[item] === s ? Object.fromEntries(Object.entries(t).filter(([k]) => k !== item)) : { ...t, [item]: s }))}
                              className={cn("min-h-11 flex-1 rounded-lg text-[14px] font-semibold ring-1",
                                truck[item] === s ? (s === "ok" ? "bg-emerald-600 text-white ring-emerald-600" : "bg-red-600 text-white ring-red-600") : "bg-background ring-border")}>
                        {s === "ok" ? tr("OK") : tr("Needs attention")}
                      </button>
                    ))}
                  </div>
                ))}
              </div>
              {needs > 0 ? <p className="mt-2 text-[14px] font-semibold text-red-700">{needs} {tr("Needs attention").toLowerCase()}</p> : null}
            </div>
          ) : null}
          <Button onClick={() => void send()} disabled={busy || !anything} className="h-12 w-full bg-ink text-[16px] font-bold text-gold-light hover:bg-ink/90">
            {busy ? tr("Sending…") : tr("Send to Alan")}
          </Button>
        </div>
      ) : null}
    </div>
  );
}

export default function MySchedule() {
  // getCurrentUser() re-decodes the JWT and hands back a new object each call,
  // so memoise it — otherwise every callback depending on `user` would get a
  // fresh identity each render and refetch in a loop.
  const user = useMemo(() => getCurrentUser(), []);
  const [tab, setTab] = useState<Tab>("today");
  const [jobs, setJobs] = useState<ScheduledJob[]>([]);
  // The day the 3-day and week views stand on; ‹ › step by a view.
  const [anchor, setAnchor] = useState(() => ctISO(0));
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);

  const today = useMemo(() => ctISO(0), []);
  // Company Cam jobs the office put this person on, with their day and task.
  const [camJobs, setCamJobs] = useState<CamJob[]>([]);
  const [camReady, setCamReady] = useState(() => !hasPerm("company_cam"));
  useEffect(() => {
    if (!hasPerm("company_cam")) return;
    api.getCompanyCamJobs()
      .then((r) => setCamJobs(user?.role === "worker" ? r : r.filter((j) => j.task)))
      .catch(() => setCamJobs([]))
      .finally(() => setCamReady(true));
  }, [user]);
  // Flat pay is per job, so a day that's all flat jobs needs no shift clock
  // (Alan, 2026-10-19). Any hourly or unset job today keeps "Your day".
  const todaysCam = camJobs.filter((j) => j.date === today);
  const allFlatToday = todaysCam.length > 0 && todaysCam.every((j) => j.pay_type === "flat");

  const range = useMemo(() => {
    if (tab === "tomorrow") return { start: addDays(today, 1), end: addDays(today, 1) };
    if (tab === "week") { const mon = startOfWeek(anchor); return { start: mon, end: addDays(mon, 6) }; }
    return null;
  }, [tab, anchor, today]);

  const load = useCallback(async (which: Tab) => {
    setLoading(true);
    // TEMPORARY: the employeefragne test account sees sample jobs (frontend
    // only, never hits the API/DB). Remove with the fakeSchedule import.
    if (isFakeScheduleUser(user)) {
      setJobs(buildFakeJobs(which === "past" ? "past" : which === "today" ? "today" : "upcoming", ctISO));
      setLoading(false);
      setRefreshing(false);
      return;
    }
    try {
      const employee_id = user?.employee_id || undefined;
      const adminPreview = user?.role === "admin" && employee_id ? { employee_id } : {};
      let params: { start?: string; end?: string; employee_id?: string };
      if (which === "today") {
        params = { start: today, end: today, ...adminPreview };
      } else if (which === "tomorrow" || which === "week") {
        params = { start: range?.start || today, end: range?.end || today, ...adminPreview };
      } else {
        params = { start: ctISO(-30), end: ctISO(-1), ...adminPreview };  // last 30 days
      }
      const res = await api.listScheduledJobs(params);
      setJobs(res.jobs || []);
    } catch (e) {
      console.error(e);
      toast.error(tr("Failed to load schedule"));
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [today, user, range]);

  useEffect(() => { load(tab); }, [tab, load]);

  // Job start/complete slides were removed — a job now completes automatically
  // once every service has its before + after photos (tracked server-side).

  // Crew submitted materials-used from the inline editor — swap the job
  // in place so the values render back in the "Job specs" block without
  // a refetch.
  const handleMaterialsSaved = (updated: ScheduledJob) => {
    setJobs((prev) => prev.map((j) => (j.id === updated.id ? updated : j)));
  };

  // Today tab keeps the in_progress-first ordering so the active job floats up.
  const todaySorted = useMemo(() => {
    const order = (j: ScheduledJob) =>
      j.status === "in_progress" ? 0 : j.status === "scheduled" ? 1 : j.status === "completed" ? 2 : 3;
    return [...jobs].sort((a, b) => {
      const oa = order(a), ob = order(b);
      if (oa !== ob) return oa - ob;
      return (a.arrival_time || "").localeCompare(b.arrival_time || "");
    });
  }, [jobs]);

  const grouped = useMemo(
    () => groupByDate(jobs, tab === "past"),
    [jobs, tab]
  );

  const routeUrl = buildTodaysRouteUrl(todaySorted);
  const stopCount = todaySorted.filter((j) => j.address).length;

  const tabBtn = (key: Tab, label: string) => (
    <button
      onClick={() => { setTab(key); if (key !== "past") setAnchor(today); }}
      className={`min-h-11 flex-1 rounded-md text-[15px] font-semibold transition-colors ${
        tab === key ? "bg-ink text-gold-light" : "text-muted-foreground hover:bg-muted"
      }`}
    >
      {label}
    </button>
  );
  const step = (n: -1 | 1) => setAnchor((a) => addDays(a, n * (tab === "week" ? 7 : 3)));
  // Day-rate workers (2026-12-20) tap in and out at the storage unit and
  // don't type hours, so their screen has no "Log my hours".
  const [dayRate, setDayRate] = useState(false);

  return (
    <div className="p-4 max-w-md mx-auto pb-24">
      <div className="flex items-baseline justify-between mb-4">
        <div>
          <h1 className="text-2xl font-bold">{tr("My Schedule")}</h1>
          <p className="text-sm text-muted-foreground">
            {new Date(today + "T00:00:00").toLocaleDateString(isSpanish() ? "es-US" : "en-US", {
              weekday: "long", month: "long", day: "numeric",
            })}
          </p>
        </div>
        <Button variant="ghost" size="sm" onClick={() => { setRefreshing(true); load(tab); }} disabled={refreshing}>
          <RefreshCw className={`h-4 w-4 ${refreshing ? "animate-spin" : ""}`} />
        </Button>
      </div>

      {/* Hours are one tap away on the schedule itself (2026-11-20): when the
          phone's top bar hid the menu, the crew had no way to reach My Hours. */}
      {user?.role === "worker" ? <StorageDayCard onState={setDayRate} /> : null}
      {user?.role !== "admin" && !dayRate ? (
        <Link to="/my-hours"
              className="mb-4 flex min-h-14 w-full items-center justify-center gap-2 rounded-2xl bg-primary text-lg font-black text-primary-foreground shadow-sm active:scale-[0.99]">
          <Clock className="h-5 w-5" /> {tr("Log my hours")}
        </Link>
      ) : null}

      {/* General daily check-in / check-out for the day */}
      {/* The "Your day" slide-to-check-in card is off (Alan, 2026-11-02): the
          crew log their hours at the end of the day in My Hours instead. */}
      {SHOW_DAY_CLOCK && camReady && !allFlatToday ? <DailyCheckInCard /> : null}

      {/* Friday: "How did the week go?" (Alan, 2026-10-28). Three questions
          in his words, read only by the office; whoever drives the company
          truck taps through it too. */}
      {user?.role !== "admin" ? <WeekCheckinCard /> : null}
      {user?.role === "worker" ? <div className="mb-4"><CrewRules compact /></div> : null}

      {/* Tabs */}
      <div className="flex gap-1 bg-muted/50 p-1 rounded-lg mb-4">
        {tabBtn("today", tr("Today"))}
        {tabBtn("tomorrow", tr("Tomorrow"))}
        {tabBtn("week", tr("Week"))}
        {tabBtn("past", tr("Past"))}
      </div>

      {/* ‹ Today › over the week view, the Sterling black bar. */}
      {range && tab === "week" ? (
        <div className="mb-3 flex items-center gap-1 rounded-2xl bg-ink px-2 py-2 text-white">
          <button type="button" onClick={() => setAnchor(today)} className="min-h-11 rounded-full border border-white/40 px-3 text-[15px] font-bold">{tr("Today")}</button>
          <button type="button" onClick={() => step(-1)} aria-label={tr("Earlier")} className="flex h-11 w-11 items-center justify-center rounded-full hover:bg-white/10"><ChevronLeft className="h-6 w-6" /></button>
          <button type="button" onClick={() => step(1)} aria-label={tr("Later")} className="flex h-11 w-11 items-center justify-center rounded-full hover:bg-white/10"><ChevronRight className="h-6 w-6" /></button>
          <span className="ml-1 min-w-0 truncate font-heading text-[18px] font-bold text-gold">{spanLabel(range.start, range.end, false)}</span>
        </div>
      ) : null}

      {loading ? (
        <div className="text-center text-muted-foreground py-12">{tr("Loading…")}</div>
      ) : tab === "today" ? (
        <>
          {todaySorted.length > 0 && (
            <div className="mb-4 space-y-3">
              <TodaysMap jobs={todaySorted} />
              {routeUrl && (
                <a href={routeUrl} target="_blank" rel="noreferrer" className="block">
                  <Button className="w-full" variant="default">
                    <Navigation className="h-4 w-4 mr-2" />
                    Today's Route ({stopCount} stop{stopCount === 1 ? "" : "s"})
                  </Button>
                </a>
              )}
            </div>
          )}
          <CamJobs jobs={camJobs} tab="today" today={today} />
          {todaySorted.length === 0 && camJobs.some((j) => j.date === today) ? null : todaySorted.length === 0 ? (
            <Card>
              <CardContent className="py-12 text-center text-muted-foreground">
                {tr("No jobs scheduled today. Enjoy the day off!")}
              </CardContent>
            </Card>
          ) : (
            <div className="space-y-4">
              {todaySorted.map((job) => (
                <TodayJobCard key={job.id} job={job} onMaterialsSaved={handleMaterialsSaved} />
              ))}
            </div>
          )}
        </>
      ) : range ? (
        <CrewDays dates={dayList(range.start, tab === "week" ? 7 : 1)} camJobs={camJobs} jobs={jobs} today={today} onSaved={handleMaterialsSaved} />
      ) : (
        <>
          <CamJobs jobs={camJobs} tab="past" today={today} />
          {grouped.length === 0 && camJobs.some((j) => !!j.date && j.date < today) ? null : grouped.length === 0 ? (
            <Card>
              <CardContent className="py-12 text-center text-muted-foreground">
                {tr("No jobs in the last 30 days.")}
              </CardContent>
            </Card>
          ) : (
            <div className="space-y-5">
              {grouped.map((group) => (
                <div key={group.date}>
                  <h2 className="text-sm font-semibold text-muted-foreground mb-2 px-1">
                    {formatDateHeader(group.date)}
                  </h2>
                  <div className="space-y-2">
                    {group.jobs.map((job) => (
                      <ListJobCard key={job.id} job={job} onSaved={handleMaterialsSaved} />
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}
