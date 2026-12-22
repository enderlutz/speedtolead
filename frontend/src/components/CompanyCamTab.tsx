// CompanyCamTab — the job-site record for one customer.
//
// Everything a cleaner or stainer needs standing at the fence, and everything
// management needs back before they drive away: the scope, before/after photos
// of every side, the stain quantity, the colour, and what the crew heard while
// they were there.
//
// Built for a phone held in one hand in somebody's back garden, so: big tap
// targets, every field saves on blur rather than behind a Save button, and
// nothing blocks a crew from recording what they have.
//
// The look is doing a job, not decoration. A crew member opens this filthy,
// in sunlight, one-handed, and needs to answer "what do I still owe?" in a
// second. So the top of the page is a progress ring and four tappable steps,
// and each stage of the job carries its own colour the whole way down —
// scope is violet, before-cleaning amber, after-cleaning cyan, after-staining
// green. Done is always green, missing is always amber, damage is always red.
import SatelliteMeasureCard from "@/components/SatelliteMeasureCard";
import JobRunsCard, { JobRunsSummaryView } from "@/components/JobRunsCard";
import { LogReceiptForm } from "@/components/MaterialsPanels";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  Camera, Loader2, Trash2, AlertTriangle, CheckCircle2, Palette,
  Droplets, Hammer, Search, Send, Copy, Users, ShoppingCart, MessageSquare, RotateCcw, ClipboardCheck,
  Ruler, Sparkles, Paintbrush, MapPin, Phone, Check, Ban, ImagePlus,
  Package, Hash, Hourglass, Images, Plus, X, Eye, Receipt, Waves,
  Pencil, History, ChevronDown, ChevronUp, Warehouse, Building2,
} from "lucide-react";
import { toast } from "sonner";
import {
  api, canSeeRevenue, getCurrentUser, STAIN_FINISH_TYPES, type CompanyCamPayload, type CrewEntry, type CrewPay, type CoverageStats, type BleachStats, type StainOption, type CompanyCamPhoto,
  type CompanyCamJob, type JobRunsPayload, type ColorPlanRow, type CompanyCamSection, type CrewDayTask, type PwFinishHow, type CrewPayHistoryRow,
} from "@/lib/api";
import { shrinkPhoto } from "@/lib/shrinkPhoto";
import { getToken } from "@/lib/api";
import { API_BASE } from "@/lib/apiBase";
import { photoTakenAt, stampText } from "@/lib/photoTime";
import PhotoViewer from "@/components/PhotoViewer";
import PropertyInspectionPanel from "@/components/PropertyInspectionPanel";
import { CrewRules, ForgotButton, LeaveBar, WhoWasHere, useJobVisits } from "@/components/JobCheckInOut";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { cn, errMessage, formatCurrency } from "@/lib/utils";
import { ACCENT, type Accent } from "@/lib/accents";
import { Panel, Field, StatTile, ProgressPill, Pill } from "@/components/Panel";
import { SidesPicker } from "@/components/SidesPicker";
import { Chips, Counter, FencePart, type FencePartKey } from "@/components/proposal/Repairs";
import { PARTS, PICKETS, POSTS, useRepairPrices } from "@/lib/repairs";
import { sidesLabel } from "@/lib/fenceSides";
import { tr, isSpanish } from "@/lib/i18n";
import { enqueue, onQueue, pending as queuedPhotos, type PendingPhoto } from "@/lib/photoQueue";

const PACKAGES = ["essential", "signature", "legacy"] as const;

/** Icon + accent per photo section. Keyed on the backend's section keys; an
 *  unknown key still renders, just in grey with a camera. */
const SECTION_LOOK: Record<string, { icon: React.ElementType; accent: Accent }> = {
  // One Sterling look (Alan, 2026-10-20): ink for the office's scope, gold
  // for a "before", cedar for the stain, green only for "after"/done.
  fence_scope:  { icon: Ruler,      accent: ACCENT.ink },
  clean_before: { icon: Camera,     accent: ACCENT.gold },
  clean_after:  { icon: Sparkles,   accent: ACCENT.forest },
  stain_before: { icon: Eye,        accent: ACCENT.cedar },
  stain_after:  { icon: Paintbrush, accent: ACCENT.forest },
};

// A washing service's before is amber like any before, its after green
// (pw_<service>_before / pw_<service>_after, Alan 2026-10-19).
/** Where the phone is, or nothing after 12 seconds. Never throws. */
function phoneSpot(): Promise<{ lat?: number; lng?: number; accuracy?: number }> {
  return new Promise((resolve) => {
    if (typeof navigator === "undefined" || !navigator.geolocation) return resolve({});
    const timer = window.setTimeout(() => resolve({}), 12000);
    navigator.geolocation.getCurrentPosition(
      (pos) => { window.clearTimeout(timer); resolve({ lat: pos.coords.latitude, lng: pos.coords.longitude, accuracy: pos.coords.accuracy || 0 }); },
      () => { window.clearTimeout(timer); resolve({}); },
      { enableHighAccuracy: true, timeout: 11000, maximumAge: 60000 },
    );
  });
}

const sectionLook = (key: string) =>
  SECTION_LOOK[key]
  || (key === "storage_start" || key === "storage_end" ? { icon: Warehouse, accent: ACCENT.ink } : null)
  || (key.startsWith("pw_") && key.endsWith("_before") ? { icon: Camera, accent: ACCENT.gold }
    : key.startsWith("pw_") && key.endsWith("_after") ? { icon: Sparkles, accent: ACCENT.forest }
    : { icon: Camera, accent: ACCENT.ink });

/** The crew's kinds of day: cleaning, staining, and pressure washing (Alan, 2026-10-19). */
const TASKS: Exclude<CrewDayTask, "">[] = ["repairs", "cleaning", "staining", "pressure_washing"];
const taskLabel = (t: string) =>
  t === "cleaning" ? tr("Fence cleaning") : t === "staining" ? tr("Staining") : t === "pressure_washing" ? tr("Pressure washing") : t === "repairs" ? tr("Repairs") : "";
const TASK_ON: Record<string, string> = {
  cleaning: "bg-ink text-white ring-ink",
  staining: "bg-cedar text-white ring-cedar",
  pressure_washing: "bg-walnut text-white ring-walnut",
  repairs: "bg-stone-600 text-white ring-stone-600",
};

/** "House wash · Before", in the crew's language. */
function pwSectionLabel(sec: CompanyCamSection, options: { key: string; label: string }[]) {
  const service = options.find((o) => o.key === sec.service)?.label;
  if (!service || !sec.phase) return sec.label;
  return `${tr(service)} · ${sec.phase === "before" ? tr("Before") : tr("After")}`;
}

/** How much of the job is on file. Reads at arm's length in sunlight, which a
 *  row of numbers does not. */
function Donut({ pct }: { pct: number }) {
  const r = 26;
  const circ = 2 * Math.PI * r;
  return (
    <div className="relative h-16 w-16 shrink-0">
      <svg viewBox="0 0 64 64" className="h-16 w-16 -rotate-90">
        <circle cx="32" cy="32" r={r} fill="none" strokeWidth="6" className="stroke-white/15" />
        <circle
          cx="32" cy="32" r={r} fill="none" strokeWidth="6" strokeLinecap="round"
          strokeDasharray={circ}
          strokeDashoffset={circ * (1 - Math.max(0, Math.min(100, pct)) / 100)}
          className={cn("transition-all duration-700",
                        pct >= 100 ? "stroke-emerald-400" : "stroke-gold")}
        />
      </svg>
      <span className="absolute inset-0 flex items-center justify-center text-sm font-bold tabular-nums">
        {pct}%
      </span>
    </div>
  );
}

/** The step number on the crew's job screen (Alan, 2026-10-20: "do this,
 *  in order"): green tick when done, gold when it's the one to do now, grey
 *  when it's later. */
function StepBadge({ n, state }: { n: number; state: "done" | "now" | "later" }) {
  return (
    <span className={cn("flex h-10 w-10 shrink-0 items-center justify-center rounded-full text-lg font-black tabular-nums shadow-sm",
      state === "done" ? "bg-emerald-600 text-white" : state === "now" ? "bg-gold text-ink" : "bg-muted text-muted-foreground")}>
      {state === "done" ? <Check className="h-5 w-5" /> : n}
    </span>
  );
}

/** One line of the briefing: a picture, a short label, the fact in bold. */
function BriefRow({ icon, label, value }: { icon: string; label: string; value: string }) {
  return (
    <div className="flex items-start gap-3 py-2.5">
      <span className="w-8 shrink-0 text-center text-xl leading-7" aria-hidden>{icon}</span>
      <span className="w-20 shrink-0 pt-0.5 text-sm text-muted-foreground">{label}</span>
      <span className="min-w-0 flex-1 whitespace-pre-wrap text-base font-bold leading-snug">{value}</span>
    </div>
  );
}

/** Saves on blur, not on every keystroke — a crew on a phone shouldn't fire a
 *  request per character, and shouldn't have to find a Save button either. */
function BlurText({
  value, onSave, placeholder, rows,
}: { value: string; onSave: (v: string) => void; placeholder?: string; rows?: number }) {
  const [local, setLocal] = useState(value);
  const [state, setState] = useState<"" | "typing" | "saved">("");
  // Saves a second after typing stops, and on leaving the box: a crew that
  // types a note and pockets the phone keeps it (Alan, 2026-10-15).
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const latest = useRef({ local, value, onSave });
  useEffect(() => { latest.current = { local, value, onSave }; });
  // The saved text coming back from the server, unless they're mid-typing:
  // a reply to an earlier save mustn't wipe the letters typed since.
  const [seen, setSeen] = useState(value);
  if (value !== seen && state !== "typing") { setSeen(value); setLocal(value); }
  const commit = useCallback(() => {
    if (timer.current) { clearTimeout(timer.current); timer.current = null; }
    const { local: l, value: v, onSave: save } = latest.current;
    if (l !== v) { save(l); setState("saved"); }
  }, []);
  useEffect(() => () => { if (timer.current) { clearTimeout(timer.current); commit(); } }, [commit]);
  const change = (v: string) => {
    setLocal(v);
    setState("typing");
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(commit, 1000);
  };
  const note = state ? (
    <p className={cn("mt-0.5 text-sm font-semibold", state === "saved" ? "text-emerald-700" : "text-muted-foreground")}>
      {state === "saved" ? tr("✓ Saved") : tr("Saving…")}
    </p>
  ) : null;
  if (rows) {
    return (
      <>
        <textarea
          value={local}
          rows={rows}
          placeholder={placeholder}
          onChange={(e) => change(e.target.value)}
          onBlur={commit}
          className="w-full resize-y rounded-lg border border-input bg-background px-3 py-2 text-base shadow-sm outline-none transition focus:border-ring focus:ring-3 focus:ring-ring/30 sm:text-sm"
        />
        {note}
      </>
    );
  }
  return (
    <>
      <Input value={local} placeholder={placeholder}
             onChange={(e) => change(e.target.value)} onBlur={commit} />
      {note}
    </>
  );
}

// The camera door: marked before the camera opens, cleared when the photo
// comes back. Still marked when the page loads again = the phone closed the
// app with the camera open and the photo is lost.
const CAM_KEY = "cc_camera_open";
function markCameraOpen(leadId: string, section: string) {
  try { sessionStorage.setItem(CAM_KEY, JSON.stringify({ leadId, section, at: Date.now() })); } catch { /* private mode */ }
}
function clearCameraOpen() {
  try { sessionStorage.removeItem(CAM_KEY); } catch { /* private mode */ }
}
function cameraLost(leadId: string): boolean {
  try {
    const raw = sessionStorage.getItem(CAM_KEY);
    if (!raw) return false;
    sessionStorage.removeItem(CAM_KEY);
    const m = JSON.parse(raw) as { leadId: string; at: number };
    return m.leadId === leadId && Date.now() - m.at < 15 * 60_000;
  } catch { return false; }
}

/** Take a photo / From the gallery. The camera is the big one: snap each
 *  side as you finish it (Alan, 2026-10-17). */
function PhotoDoors({ busy, big, camera, gallery }: { busy: boolean; big?: boolean; camera: () => void; gallery?: () => void }) {
  if (busy) {
    return (
      <div className={cn("flex w-full items-center justify-center gap-2 rounded-xl border bg-muted/30 text-sm font-semibold text-muted-foreground", big ? "h-24" : "h-12")}>
        <Loader2 className="h-5 w-5 animate-spin" /> {tr("Uploading…")}
      </div>
    );
  }
  return (
    <div className={cn("grid gap-2", gallery ? "grid-cols-[3fr_2fr]" : "grid-cols-1")}>
      <button type="button" onClick={camera}
              className={cn("flex items-center justify-center gap-2 rounded-xl bg-primary px-3 font-bold text-primary-foreground shadow-sm transition active:scale-[0.98]",
                big ? "h-24 flex-col text-base" : "h-12 text-base")}>
        <Camera className={big ? "h-7 w-7" : "h-5 w-5"} /> {tr("Take photo")}
      </button>
      {gallery ? (
        <button type="button" onClick={gallery}
                className={cn("flex items-center justify-center gap-2 rounded-xl border-2 border-input bg-background px-3 font-semibold transition active:scale-[0.98]",
                  big ? "h-24 flex-col text-sm" : "h-12 text-sm")}>
          <ImagePlus className={big ? "h-6 w-6" : "h-5 w-5"} /> {tr("From gallery")}
        </button>
      ) : null}
    </div>
  );
}

/** The note on a photo. It saves as they type (a second after they stop) and
 *  again when they leave the box, so a note isn't lost when the phone locks
 *  or they switch apps before tapping away: what happened on Yogi, where
 *  every note was typed and none arrived (Alan, 2026-10-17). Says who wrote
 *  it, for the office. */
function NoteBox({ photo, save }: { photo: CompanyCamPhoto; save: (note: string) => void | Promise<boolean | void> }) {
  const [value, setValue] = useState(photo.note || "");
  const [state, setState] = useState<"idle" | "saving" | "saved" | "error">("idle");
  const saved = useRef(photo.note || "");
  const pending = useRef<ReturnType<typeof setTimeout> | null>(null);
  const latest = useRef(value);
  useEffect(() => { latest.current = value; }, [value]);

  const flush = useCallback(async () => {
    if (pending.current) { clearTimeout(pending.current); pending.current = null; }
    const v = latest.current;
    if (v === saved.current) return;
    setState("saving");
    const ok = await save(v);
    if (ok === false) { setState("error"); return; }
    saved.current = v;
    setState("saved");
  }, [save]);

  // Leaving the app or locking the phone saves too.
  useEffect(() => {
    const away = () => { if (document.visibilityState === "hidden") void flush(); };
    document.addEventListener("visibilitychange", away);
    window.addEventListener("pagehide", away);
    return () => {
      document.removeEventListener("visibilitychange", away);
      window.removeEventListener("pagehide", away);
      void flush();
    };
  }, [flush]);

  const showBy = photo.note_by && value.trim() && value === (photo.note || "");
  return (
    <div>
      <Input
        value={value}
        placeholder={tr("Note (optional)")}
        onChange={(e) => {
          latest.current = e.target.value;
          setValue(e.target.value);
          setState("idle");
          if (pending.current) clearTimeout(pending.current);
          pending.current = setTimeout(() => void flush(), 1000);
        }}
        onBlur={() => void flush()}
        enterKeyHint="done"
        onKeyDown={(e) => { if (e.key === "Enter") (e.target as HTMLInputElement).blur(); }}
        className="h-10 text-base sm:h-8 sm:text-sm"
      />
      {state === "saving" ? <p className="mt-0.5 text-sm text-muted-foreground">{tr("Saving…")}</p>
        : state === "error" ? <p className="mt-0.5 text-sm font-semibold text-red-600">{tr("Not saved. Check your signal and try again.")}</p>
        : state === "saved" ? <p className="mt-0.5 flex items-center gap-1 text-sm font-semibold text-emerald-700"><Check className="h-3 w-3" /> {tr("Note saved")}</p>
        : showBy ? <p className="mt-0.5 truncate text-sm text-muted-foreground">{tr("Note by")} {photo.note_by}</p>
        : null}
    </div>
  );
}

function PhotoCard({
  leadId, photo, onPatch, onDelete, onOpen, bare = false,
}: {
  leadId: string;
  photo: CompanyCamPhoto;
  /** Tap the picture: the full-screen viewer for its section. */
  onOpen?: () => void;
  /** Just the picture, full width, nothing to fill in (the crew's scope). */
  bare?: boolean;
  onPatch: (p: { side?: string; note?: string; is_damage?: boolean }) => void | Promise<boolean | void>;
  onDelete: () => void;
}) {
  // A Storage photo is a public CDN url and renders directly. Anything else
  // comes through our own authenticated endpoint, and an <img src> sends no
  // Authorization header — so pointing <img> at it 401s and renders broken.
  // That is why the imported fence-scope drawing showed its caption and no
  // picture. Fetch it with the token and hand <img> a blob url instead.
  const [blobUrl, setBlobUrl] = useState("");
  // Derived, not stored: a Storage photo needs no fetch at all, so putting it
  // through state would mean setting state inside an effect for no reason.
  const src = photo.from_storage ? photo.url : blobUrl;
  useEffect(() => {
    if (photo.from_storage) return;
    let url = "";
    let dead = false;
    void api.fetchCompanyCamPhotoUrl(leadId, photo.id).then((u) => {
      if (dead || !u) return;
      url = u;
      setBlobUrl(u);
    });
    return () => { dead = true; if (url) URL.revokeObjectURL(url); };
  }, [leadId, photo.id, photo.from_storage]);

  if (bare) {
    // Tap to open it full size, to zoom in on a side.
    return src ? (
      <button type="button" onClick={onOpen} className="block w-full overflow-hidden rounded-xl border bg-muted">
        <img src={src} alt={tr("The fence scope")} className="max-h-[75vh] w-full object-contain" />
      </button>
    ) : (
      <div className="flex h-56 items-center justify-center rounded-xl bg-muted"><Loader2 className="h-6 w-6 animate-spin text-muted-foreground" /></div>
    );
  }
  // No note an hour after it went up (Alan, 2026-11-02: "the cleaner is not
  // really noting much"): drop the note box and show more of the photo, with
  // just who took it on it.
  const quiet = !(photo.note || "").trim() && !!photo.uploaded_at
    && Date.now() - new Date(photo.uploaded_at).getTime() > 60 * 60_000;
  const by = photo.uploaded_by && !photo.uploaded_by.startsWith("auto:") ? photo.uploaded_by : "";
  return (
    <div className={cn(
      "overflow-hidden rounded-xl border bg-card shadow-sm transition hover:shadow-md",
      photo.is_damage && "border-red-300 ring-1 ring-red-200",
    )}>
      <div className="relative">
        {src ? (
          <button type="button" onClick={onOpen} className="block w-full" aria-label={tr("Open photo")}>
            <img src={src} alt={photo.side || `Photo ${photo.seq}`}
                 className={cn("w-full bg-muted object-cover", quiet ? "h-56 sm:h-60" : "h-36 sm:h-40")} loading="lazy" />
          </button>
        ) : (
          <div className="flex h-36 w-full items-center justify-center bg-gradient-to-br from-muted to-muted/50 sm:h-40">
            <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
          </div>
        )}
        <div className="pointer-events-none absolute inset-x-0 top-0 h-12 bg-gradient-to-b from-black/45 to-transparent" />
        <span className="absolute left-1.5 top-1.5 inline-flex items-center gap-0.5 rounded-md bg-black/55 px-1.5 py-0.5 text-sm font-bold text-white backdrop-blur-sm">
          <Hash className="h-2.5 w-2.5" />{photo.seq}
        </span>
        {quiet && by ? (
          <span className="absolute left-10 top-1.5 max-w-[60%] truncate rounded-md bg-black/55 px-1.5 py-0.5 text-sm font-semibold text-white backdrop-blur-sm">
            📷 {by}
          </span>
        ) : null}
        {photo.is_damage ? (
          <span className="absolute right-1.5 top-1.5 inline-flex items-center gap-1 rounded-md bg-red-600 px-1.5 py-0.5 text-sm font-bold text-white shadow-sm">
            <AlertTriangle className="h-2.5 w-2.5" /> {tr("DAMAGE")}
          </span>
        ) : null}
        {photo.side ? (
          <span className="absolute bottom-8 left-1.5 max-w-[90%] truncate rounded-md bg-black/55 px-1.5 py-0.5 text-sm font-medium text-white backdrop-blur-sm">
            {photo.side}
          </span>
        ) : null}
        <PhotoStamp photo={photo} />
      </div>
      <div className={cn(quiet ? "px-2 py-1" : "space-y-1.5 p-2")}>
        {/* "Which side?" archived 2026-10-16 (Alan): not needed for now. A
            side already typed still shows on the photo. The note stays. */}
        {quiet ? null : <NoteBox photo={photo} save={(note) => onPatch({ note })} />}
        {!quiet && by ? (
          <p className="truncate text-sm text-muted-foreground">{tr("Photo by")} {by}</p>
        ) : null}
        <div className="flex items-center justify-between gap-1">
          <button
            type="button"
            onClick={() => onPatch({ is_damage: !photo.is_damage })}
            className={cn(
              "inline-flex items-center gap-1 rounded-md px-1.5 py-1 text-sm font-semibold transition",
              photo.is_damage
                ? "bg-red-50 text-red-700 hover:bg-red-100"
                : "text-muted-foreground hover:bg-muted hover:text-foreground",
            )}
          >
            <AlertTriangle className="h-3 w-3" />
            {photo.is_damage ? tr("Marked damage") : tr("Mark damage")}
          </button>
          <button type="button" onClick={onDelete}
                  className="rounded-md p-1.5 text-muted-foreground transition hover:bg-red-50 hover:text-red-600"
                  title={tr("Delete photo")}>
            <Trash2 className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>
    </div>
  );
}

/** Green when settled, amber while they're still deciding, grey when nobody
 *  has asked. The same three colours the rest of the page uses. */
const STATUS_TONE: Record<string, { bar: string; on: string; text: string }> = {
  confirmed:  { bar: "bg-emerald-500", on: "bg-emerald-600 text-white hover:bg-emerald-600", text: "text-emerald-700" },
  choosing:   { bar: "bg-amber-500",   on: "bg-amber-500 text-white hover:bg-amber-500",     text: "text-amber-700" },
  not_chosen: { bar: "bg-slate-300",   on: "bg-slate-600 text-white hover:bg-slate-600",     text: "text-slate-600" },
};

/** The one free-text box in a colour row. Uncontrolled like the rest of this
 *  screen: saves on blur or Enter, and remounts (via `key`) when the saved
 *  value changes underneath it. */
function CommitInput({
  value, onCommit, placeholder, className,
}: {
  value: string;
  onCommit: (next: string) => void;
  placeholder: string;
  className?: string;
}) {
  return (
    <Input
      key={value}
      defaultValue={value}
      placeholder={placeholder}
      className={className}
      onBlur={(e) => { const v = e.target.value.trim(); if (v !== value) onCommit(v); }}
      onKeyDown={(e) => { if (e.key === "Enter") (e.target as HTMLInputElement).blur(); }}
    />
  );
}

/** "Other / HOA colour". Adds on Enter or blur, then clears itself. */
function AddColorBox({ onAdd }: { onAdd: (color: string) => void }) {
  const commit = (el: HTMLInputElement) => {
    const v = el.value.trim();
    if (v) { onAdd(v); el.value = ""; }
  };
  return (
    <Input
      placeholder={tr("Other / HOA colour — type it, then Enter")}
      className="h-9 text-sm"
      onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); commit(e.currentTarget); } }}
      onBlur={(e) => commit(e.currentTarget)}
    />
  );
}

const EMPTY_ROW: ColorPlanRow = { area: "", sides: [], status: "not_chosen", colors: [], leaning: "" };

/** One colour: the sides it covers, where the customer is on it, and the
 *  colours in play. */
function ColorRow({
  row, statuses, colorOptions, estimateSides, elsewhere, isDraft, onChange, onRemove,
}: {
  row: ColorPlanRow;
  statuses: { key: string; label: string; hint: string; wants_colors: number }[];
  colorOptions: string[];
  estimateSides: string[];
  elsewhere: string[];
  isDraft?: boolean;
  onChange: (patch: Partial<ColorPlanRow>) => void;
  onRemove: () => void;
}) {
  const st = statuses.find((x) => x.key === row.status);
  const tone = STATUS_TONE[row.status] || STATUS_TONE.not_chosen;
  const label = row.sides.length ? sidesLabel(row.sides) : row.area;
  const single = row.status === "confirmed";
  const same = (a: string, b: string) => a.toLowerCase() === b.toLowerCase();
  const has = (c: string) => row.colors.some((x) => same(x, c));
  const toggleColor = (c: string) => {
    if (single) onChange({ colors: has(c) ? [] : [c] });
    else onChange({ colors: has(c) ? row.colors.filter((x) => !same(x, c)) : [...row.colors, c] });
  };
  const custom = row.colors.filter((c) => !colorOptions.some((o) => same(o, c)));
  const chipCls = (on: boolean) => cn(
    "inline-flex h-8 items-center gap-1 rounded-lg border px-2.5 text-sm font-semibold transition active:scale-95",
    on
      ? "border-transparent bg-gradient-to-br from-fuchsia-500 to-purple-600 text-white shadow-sm"
      : "border-input bg-background text-muted-foreground hover:border-foreground/30 hover:text-foreground",
  );

  return (
    <div className="relative overflow-hidden rounded-xl border bg-card pl-3">
      <div className={`absolute inset-y-0 left-0 w-1.5 ${tone.bar}`} />
      <div className="space-y-2.5 p-2.5">
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0">
            <p className={cn("text-sm font-semibold leading-tight", !label && "text-muted-foreground")}>
              {label || tr("Which sides get this colour?")}
            </p>
            <p className="text-sm text-muted-foreground">
              {row.sides.length
                ? `${row.sides.length} of 8 sides`
                : isDraft
                  ? tr("Tap the sides below — it saves as soon as you pick one.")
                  : tr("Written before the sides map. Tap the sides to place it.")}
            </p>
          </div>
          <button type="button" onClick={onRemove}
                  className="rounded-md p-1.5 text-muted-foreground transition hover:bg-red-50 hover:text-red-600"
                  title={tr("Remove")}>
            <Trash2 className="h-3.5 w-3.5" />
          </button>
        </div>

        <SidesPicker
          compact
          value={row.sides}
          highlight={estimateSides}
          elsewhere={elsewhere}
          onChange={(sides) => onChange({ sides })}
        />

        <div className="flex flex-wrap gap-1.5">
          {statuses.map((o) => {
            const on = row.status === o.key;
            const t = STATUS_TONE[o.key] || STATUS_TONE.not_chosen;
            return (
              <Button key={o.key} size="sm"
                      variant={on ? "default" : "outline"}
                      className={cn("h-8 text-sm font-semibold", on && t.on)}
                      onClick={() => onChange({ status: o.key as ColorPlanRow["status"] })}>
                {on ? <Check className="mr-1 h-3 w-3" /> : null}{tr(o.label)}
              </Button>
            );
          })}
        </div>
        {st ? <p className="text-sm leading-snug text-muted-foreground">{tr(st.hint)}</p> : null}

        {row.status !== "not_chosen" ? (
          <div className="space-y-1.5">
            <div className="flex flex-wrap gap-1.5">
              {colorOptions.map((c) => (
                <button key={c} type="button" aria-pressed={has(c)} onClick={() => toggleColor(c)} className={chipCls(has(c))}>
                  {has(c) ? <Check className="h-3 w-3" /> : null}{c}
                </button>
              ))}
              {custom.map((c) => (
                <button key={`custom-${c}`} type="button" aria-pressed onClick={() => toggleColor(c)}
                        className={chipCls(true)} title={tr("Tap to remove")}>
                  <Check className="h-3 w-3" />{c}<X className="h-3 w-3 opacity-80" />
                </button>
              ))}
            </div>
            <AddColorBox onAdd={(c) => onChange({ colors: single ? [c] : (has(c) ? row.colors : [...row.colors, c]) })} />
            <p className="text-sm text-muted-foreground">
              {single ? tr("One colour — tapping another swaps it.") : tr("Tap every colour still in play.")}
            </p>
          </div>
        ) : (
          <CommitInput
            value={row.leaning}
            onCommit={(v) => onChange({ leaning: v })}
            placeholder={tr("Leaning a direction? e.g. browns, nothing reddish")}
            className="h-9 text-sm"
          />
        )}
      </div>
    </div>
  );
}

/**
 * Where the customer is on colour, per part of the fence.
 *
 * One colour field could not say "insides settled, outsides still between
 * three", which is the normal case: photos don't do the colours justice, so
 * the cleaner holds samples up at the fence. Each row is therefore a set of
 * sides — the same eight the estimator uses — with a status and the colours
 * in play. The statuses generate the cleaner's to-do list on arrival.
 *
 * A side belongs to one row. Tapping it in another row moves it.
 */
function ColorPlan({
  plan, statuses, colorOptions, estimateSides, onChange, scopePhoto = false,
}: {
  plan: ColorPlanRow[];
  statuses: { key: string; label: string; hint: string; wants_colors: number }[];
  colorOptions: string[];
  estimateSides: string[];
  /** A scope photo is on file: it shows the sides, so tapping them is optional. */
  scopePhoto?: boolean;
  onChange: (next: ColorPlanRow[]) => void;
}) {
  // "Add a part of the fence" opens a row here first. It goes to the server
  // the moment it has a side or a colour. Before that the server has nothing
  // to keep — and saving it anyway is exactly how the old version lost every
  // new row before anybody could touch it.
  const [drafts, setDrafts] = useState<ColorPlanRow[]>([]);

  const strip = (rows: ColorPlanRow[], taken: Set<string>) =>
    rows.map((r) => ({ ...r, sides: r.sides.filter((s) => !taken.has(s)) }));

  const claimedExcept = (skip: { saved?: number; draft?: number }) => {
    const out: string[] = [];
    plan.forEach((r, i) => { if (i !== skip.saved) out.push(...r.sides); });
    drafts.forEach((r, i) => { if (i !== skip.draft) out.push(...r.sides); });
    return out;
  };

  const setSaved = (i: number, patch: Partial<ColorPlanRow>) => {
    let next = plan.map((r, idx) => (idx === i ? { ...r, ...patch } : r));
    if (patch.sides) {
      const mine = new Set(patch.sides);
      next = next.map((r, idx) => (idx === i ? r : { ...r, sides: r.sides.filter((s) => !mine.has(s)) }));
      setDrafts((d) => strip(d, mine));
    }
    onChange(next);
  };

  const setDraft = (i: number, patch: Partial<ColorPlanRow>) => {
    const row = { ...drafts[i], ...patch };
    if (row.sides.length || row.colors.length) {
      const mine = new Set(row.sides);
      setDrafts((d) => strip(d.filter((_, idx) => idx !== i), mine));
      onChange([...strip(plan, mine), row]);
    } else {
      setDrafts((d) => d.map((r, idx) => (idx === i ? row : r)));
    }
  };

  const covered = new Set([...plan, ...drafts].flatMap((r) => r.sides));
  const uncovered = estimateSides.filter((s) => !covered.has(s));

  return (
    <div className="space-y-2">
      {plan.map((row, i) => (
        <ColorRow
          key={`saved-${i}`}
          row={row}
          statuses={statuses}
          colorOptions={colorOptions}
          estimateSides={estimateSides}
          elsewhere={claimedExcept({ saved: i })}
          onChange={(p) => setSaved(i, p)}
          onRemove={() => onChange(plan.filter((_, idx) => idx !== i))}
        />
      ))}
      {drafts.map((row, i) => (
        <ColorRow
          key={`draft-${i}`}
          row={row}
          statuses={statuses}
          colorOptions={colorOptions}
          estimateSides={estimateSides}
          elsewhere={claimedExcept({ draft: i })}
          isDraft
          onChange={(p) => setDraft(i, p)}
          onRemove={() => setDrafts((d) => d.filter((_, idx) => idx !== i))}
        />
      ))}
      {scopePhoto ? (
        <p className="flex items-start gap-1.5 rounded-xl border border-violet-200 bg-violet-50/60 px-2.5 py-2 text-sm text-violet-900">
          <Check className="mt-0.5 h-3 w-3 shrink-0" />
          <span><b>{tr("The scope photo shows which sides we're staining.")}</b> {tr("Just pick the colour. Tapping sides is optional.")}</span>
        </p>
      ) : null}
      {uncovered.length > 0 && !scopePhoto ? (
        <div className="flex flex-wrap items-center gap-1 rounded-xl border border-amber-200 bg-amber-50/60 px-2.5 py-2 text-sm text-amber-900">
          <AlertTriangle className="mr-0.5 h-3 w-3 shrink-0" />
          <span className="font-semibold">{tr("On the estimate, no colour yet:")}</span>
          {uncovered.map((s) => <Pill key={s} accent={ACCENT.amber}>{s}</Pill>)}
        </div>
      ) : null}
      <Button variant="outline" size="sm" className="h-10 w-full border-dashed"
              onClick={() => setDrafts((d) => [...d, { ...EMPTY_ROW }])}>
        <Plus className="mr-1 h-3.5 w-3.5" /> {tr("Add a part of the fence")}
      </Button>
    </div>
  );
}

/** A tick list. Exists because the crew is moving to a flat rate per job, so
 *  what "done properly" means has to be written down, not assumed. */
function Checklist({
  items, ticked, onChange,
}: {
  items: { key: string; label: string; hint?: string }[];
  ticked: string[];
  onChange: (next: string[]) => void;
}) {
  // All ticked folds to one green line (Alan, 2026-11-12: "make it take up
  // less space once the cleaner checks that off"). Tap it to look again.
  const [open, setOpen] = useState(false);
  const allDone = items.length > 0 && items.every((it) => ticked.includes(it.key));
  if (allDone && !open) {
    return (
      <button type="button" onClick={() => setOpen(true)}
              className="flex min-h-11 w-full items-center gap-2.5 rounded-xl border border-emerald-300 bg-gradient-to-r from-emerald-50 to-teal-50 px-3 py-2 text-left shadow-sm">
        <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-emerald-600 shadow-sm">
          <Check className="h-3.5 w-3.5 text-white" />
        </span>
        <span className="flex-1 text-sm font-semibold text-emerald-900">
          {isSpanish() ? `Todo hecho (${items.length} de ${items.length})` : `All done (${items.length} of ${items.length})`}
        </span>
        <ChevronDown className="h-4 w-4 text-emerald-800" />
      </button>
    );
  }
  return (
    <div className="space-y-1.5">
      {allDone ? (
        <button type="button" onClick={() => setOpen(false)}
                className="flex min-h-10 w-full items-center justify-end gap-1 text-sm font-semibold text-emerald-800">
          {isSpanish() ? "Ocultar" : "Hide"} <ChevronUp className="h-4 w-4" />
        </button>
      ) : null}
      {items.map((it) => {
        const on = ticked.includes(it.key);
        return (
          <button
            key={it.key}
            type="button"
            onClick={() => onChange(on ? ticked.filter((k) => k !== it.key) : [...ticked, it.key])}
            className={cn(
              "flex w-full items-start gap-2.5 rounded-xl border px-3 py-2.5 text-left transition",
              on
                ? "border-emerald-300 bg-gradient-to-r from-emerald-50 to-teal-50 shadow-sm"
                : "bg-card hover:border-input hover:bg-muted/60",
            )}
          >
            {on ? (
              <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-emerald-600 shadow-sm">
                <Check className="h-3 w-3 text-white" />
              </span>
            ) : (
              <span className="mt-0.5 h-5 w-5 shrink-0 rounded-full border-2 border-input" />
            )}
            <span className="min-w-0">
              <span className={cn("text-sm font-medium", on && "text-emerald-900")}>{tr(it.label)}</span>
              {it.hint ? (
                <span className="mt-0.5 block text-sm leading-snug text-muted-foreground">{tr(it.hint)}</span>
              ) : null}
            </span>
          </button>
        );
      })}
    </div>
  );
}

/** Prices out of every piece of text, nested too: "$1,800", "$ 250.00 + tax",
 *  a whole "Price: 1075.36" line, and proposal links. Numbers that aren't
 *  text (the worker's own pay, repair counts) stay. Mirrors the server's
 *  crew filter (services/role_sanitizer.py). */
function crewSafe<T>(v: T): T {
  if (typeof v === "string") {
    if (!/\$|price|http/i.test(v)) return v;
    return v
      .replace(/^[ \t]*Price[ \t]*:.*$/gim, "")
      .replace(/\$\s?\d+(?:,\d{3})*(?:\.\d+)?k?(?:\s*\+\s*tax\s*-?\s*)?/gi, "")
      .replace(/https?:\/\/\S*proposal\S*|https?:\/\/\S+\/p\/\S*/gi, "")
      .replace(/[ \t]{2,}/g, " ") as unknown as T;
  }
  if (Array.isArray(v)) return v.map((x) => crewSafe(x)) as unknown as T;
  if (v && typeof v === "object") return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, crewSafe(x)])) as T;
  return v;
}

export default function CompanyCamTab({ leadId, profileLink = false }: { leadId: string; profileLink?: boolean }) {
  const [data, setData] = useState<CompanyCamPayload | null>(null);
  // The office's job measurement pop-up (Alan, 2026-10-18).
  const [measuring, setMeasuring] = useState(false);
  const [loggingReceipt, setLoggingReceipt] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [uploading, setUploading] = useState<string>("");
  const [viewer, setViewer] = useState<{ key: string; i: number; title: string } | null>(null);
  // The section the "Pick from our photos" sheet is adding to, if open.
  const [picking, setPicking] = useState<string | null>(null);
  // The crew's "Also" rows start folded so the steps are what they see
  // (Alan, 2026-10-20); the office sees everything open.
  const [open, setOpen] = useState<Set<string>>(() => new Set());
  // Management view or employee view (Alan, 2026-10-15): office staff can
  // flip to exactly what the crew sees. The crew only ever gets employee view.
  const canManage = canSeeRevenue();
  const [view, setViewState] = useState<"manager" | "employee">(() => {
    // PM HQ opens a job straight in the manager view (Alan, 2026-10-18).
    if (new URLSearchParams(window.location.search).get("view") === "manager") return "manager";
    try { return localStorage.getItem("cc_view") === "employee" ? "employee" : "manager"; } catch { return "manager"; }
  });
  const setView = (v: "manager" | "employee") => { setViewState(v); try { localStorage.setItem("cc_view", v); } catch { /* private mode */ } };
  const manager = canManage && view === "manager";
  // The preset text, editable right before it goes. The crew adjusts the
  // wording for the customer in front of them, so what they approved is what
  // gets sent.
  const [almostDoneText, setAlmostDoneText] = useState("");
  const inputs = useRef<Record<string, HTMLInputElement | null>>({});

  const load = useCallback(async () => {
    setLoading(true); setError("");
    try {
      const d = await api.getCompanyCam(leadId);
      setData(d);
      setAlmostDoneText((t) => t || d.almost_done_default);
    }
    catch (e) { setError(errMessage(e, tr("Couldn't load Company Cam"))); }
    finally { setLoading(false); }
  }, [leadId]);

  useEffect(() => { void load(); }, [load]);

  // The phone closed the app while the camera was open (iPhones do this when
  // they run low on memory), so the photo never reached us. Say so when the
  // app comes back, instead of letting them think it saved (2026-11-17).
  useEffect(() => {
    const lost = cameraLost(leadId);
    if (lost) toast.error(isSpanish()
      ? "El teléfono cerró la app con la cámara abierta y esa foto no se guardó. Tómala otra vez."
      : "Your phone closed the app while the camera was open, so that photo didn't save. Take it again.", { duration: 20000 });
    // The app survived the camera (or they cancelled it): nothing was lost.
    const back = () => { if (document.visibilityState === "visible") setTimeout(clearCameraOpen, 3000); };
    document.addEventListener("visibilitychange", back);
    window.addEventListener("focus", back);
    return () => { document.removeEventListener("visibilitychange", back); window.removeEventListener("focus", back); };
  }, [leadId]);

  // Photos waiting on the phone to send (Alan and Chris, 2026-10-22): shown
  // at once as "sending"; when one gets through, the job reloads quietly.
  const [queued, setQueued] = useState<PendingPhoto[]>([]);
  // Each worker's own check-in and check-out (2026-11-02).
  const { data: visits, reload: reloadVisits } = useJobVisits(leadId, true);
  const pickedTask = "";   // the task now comes from the crew list (no I'm-here picker, 2026-11-03)
  useEffect(() => {
    let live = true;
    const refresh = () => { void queuedPhotos(leadId).then((q) => { if (live) setQueued(q); }); };
    refresh();
    const off = onQueue((ev) => {
      refresh();
      if (ev.kind === "sent" && ev.leadId === leadId) {
        reloadVisits();
        void api.getCompanyCam(leadId).then((d) => { if (live) setData(d); }).catch(() => {});
      }
    });
    return () => { live = false; off(); };
  }, [leadId]);

  // Fix the customer's address or number from the job (Alan, 2026-10-21):
  // the lead's contact route, which also updates GoHighLevel.
  const saveContact = async (body: Record<string, string>) => {
    try { await api.updateContact(leadId, body); toast.success(tr("Saved")); await load(); }
    catch (e) { toast.error(errMessage(e, tr("Couldn't save"))); throw e; }
  };
  const patch = async (
    p: Partial<CompanyCamJob> & { pw_items?: { key?: string; label: string; note?: string }[]; upsells?: string[]; recalc_gallons?: boolean; pickets_marked?: boolean; extras_confirmed?: boolean; neighbor_send?: boolean; crew_pay?: { username: string; date?: string; task?: CrewDayTask } & CrewPay },
  ) => {
    if (!data) return;
    // Optimistic, because a crew on bad signal should see their typing stick.
    setData((d) => (d ? { ...d, job: { ...d.job, ...p } as CompanyCamJob } : d));
    try {
      const r = await api.updateCompanyCam(leadId, p);
      setData((d) => (d ? { ...d, job: r.job, blockers: r.blockers, crew_pay: r.crew_pay ?? d.crew_pay,
                            pw_mode: r.pw_mode ?? d.pw_mode, pw_sections: r.pw_sections ?? d.pw_sections } : d));
    } catch (e) {
      toast.error(errMessage(e, tr("Couldn't save")));
      void load();
    }
  };

  // The office changing the sides from here (Alan, 2026-10-15: "why doesn't
  // it let me add the outside left"). Saved on the lead with the estimate's.
  const saveSides = async (next: string[]) => {
    setData((d) => (d ? { ...d, estimate_sides: next } : d));
    try {
      const r = await api.updateCompanyCam(leadId, { fence_sides: next });
      setData((d) => (d ? { ...d, job: r.job, blockers: r.blockers, estimate_sides: r.estimate_sides ?? next } : d));
    } catch (e) {
      toast.error(errMessage(e, tr("Couldn't save the sides")));
      void load();
    }
  };

  /** `typedAt`: photos they forgot, added from their gallery with the time
   *  they typed (Alan, 2026-11-02); every photo in the batch gets it. */
  const upload = async (section: string, files: FileList | File[] | null, typedAt?: string) => {
    if (!files?.length) return;
    setUploading(section);
    // Saved on the phone first, then sent in the background until it gets
    // through, so a weak signal never means a lost photo or a spinning wheel
    // (Alan and Chris, 2026-10-22).
    clearCameraOpen();
    let saved = 0, memoryOnly = 0;
    try {
      for (const f of Array.from(files)) {
        const takenAt = typedAt || await photoTakenAt(f); // before shrinking drops the EXIF
        const small = await shrinkPhoto(f);
        if (!await enqueue({ leadId, section, takenAt, timeTyped: !!typedAt, file: small, name: f.name || undefined })) memoryOnly += 1;
        saved += 1;
      }
      // The phone wouldn't keep it (Eric Davies, 2026-11-16): say so, loudly,
      // so nobody closes the app before it has gone up.
      if (memoryOnly) toast.warning(isSpanish()
        ? "El teléfono no guardó la foto. NO cierres la app hasta que diga enviada."
        : "Your phone didn't save the photo. DON'T close the app until it says sent.", { duration: 15000 });
      else if (saved) toast.success(isSpanish() ? `${saved} foto${saved === 1 ? "" : "s"} guardada${saved === 1 ? "" : "s"}. Se envían solas.` : `${saved} photo${saved === 1 ? "" : "s"} saved. ${saved === 1 ? "It sends" : "They send"} by itself.`);
      // HOA card (2026-12-22): a storage-unit photo also starts or ends the
      // day, with where the phone is. Never holds up the photo.
      if (saved && !typedAt && (section === "storage_start" || section === "storage_end")) {
        void (async () => {
          const p = await phoneSpot();
          try {
            if (section === "storage_start") await api.startCrewDay(p);
            else await api.endCrewDay(p);
            toast.success(section === "storage_start" ? tr("Day started") : tr("Day ended. Thank you!"));
          } catch (e) {
            toast.error(errMessage(e, tr("The photo saved, but the day time didn't. Tell the office.")));
          }
        })();
      }
    } catch (e) {
      toast.error(errMessage(e, tr("Couldn't save the photo")));
    } finally { setUploading(""); }
  };

  if (loading) {
    return (
      <div className="flex items-center gap-2 py-10 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" /> {tr("Loading Company Cam…")}
      </div>
    );
  }
  if (error || !data) {
    return (
      <Card className="border-red-300 py-0">
        <div className="flex items-start gap-3 bg-gradient-to-r from-red-500/10 to-rose-500/5 p-4">
          <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-red-600" />
          <div>
            <p className="text-sm font-semibold text-red-900">{tr("Couldn't load Company Cam")}</p>
            <p className="text-sm text-red-800">{error || tr("No data came back.")}</p>
          </div>
        </div>
      </Card>
    );
  }

  // The Employee view is exactly what the crew sees (Alan, 2026-11-23): the
  // office's copy has prices in the notes, so take them out here the same
  // way the server does for a crew login.
  const {
    job, sections, photos, upsell_options, blockers, customer,
    color_statuses, color_options, estimate_sides, cleaner_checklist, stainer_checklist,
    almost_done_default, cleaner_actions,
  } = manager ? data : { ...data, job: crewSafe(data.job), almost_done_default: crewSafe(data.almost_done_default), cleaner_actions: crewSafe(data.cleaner_actions) };
  const totalPhotos = Object.values(photos).reduce((n, arr) => n + arr.length, 0);
  const chosenStain = (data.stain_options || []).find((o) => o.id === job.final_stain_id)?.label || (job.final_stain_id ? job.final_color : "");
  const damage = Object.values(photos).flat().filter((p) => p.is_damage).length;
  // The first photo the crew took each day = when they got there (Alan,
  // 2026-10-20). Not the office's scope drawing or the auto-imported ones.
  const arrivals = (() => {
    const first = new Map<string, CompanyCamPhoto>();
    for (const p of Object.values(photos).flat()) {
      if (p.section === "fence_scope" || p.uploaded_by.startsWith("auto:")) continue;
      if (p.section === "storage_start" || p.section === "storage_end") continue;
      const at = p.taken_at || p.uploaded_at;
      if (!at) continue;
      const day = new Date(at).toDateString();
      const had = first.get(day);
      if (!had || at < (had.taken_at || had.uploaded_at)) first.set(day, p);
    }
    return [...first.values()].sort((a, b) => ((b.taken_at || b.uploaded_at) < (a.taken_at || a.uploaded_at) ? -1 : 1)).slice(0, 3);
  })();

  // Who's looking, and their day on this job: the top of the briefing.
  const meSub = (getCurrentUser()?.sub || "").toLowerCase();
  const todayCT = new Date().toLocaleDateString("en-CA", { timeZone: "America/Chicago" });
  const crewName = (u: string) => (data.crew_options || []).find((c) => c.username.toLowerCase() === u.toLowerCase())?.name || u;
  const myDays = (job.crew || []).filter((c) => c.username.toLowerCase() === meSub);
  const myDay = myDays.find((c) => c.date === todayCT) || myDays[0];
  const withMe = [...new Set((job.crew || [])
    .filter((c) => c.username.toLowerCase() !== meSub && (!myDay || !c.date || c.date === myDay.date))
    .map((c) => crewName(c.username)))];
  const fold = (k: string, keepOpen = false) => ({
    collapsed: !manager && !keepOpen && !open.has(k),
    onToggle: () => setOpen((prev) => { const n = new Set(prev); if (n.has(k)) n.delete(k); else n.add(k); return n; }),
  });
  const finishJob = async () => {
    if (blockers.length && !confirm(isSpanish() ? `Todavía falta:\n\n• ${blockers.map(tr).join("\n• ")}\n\n¿Marcar el trabajo como terminado de todos modos?` : `Still missing:\n\n• ${blockers.join("\n• ")}\n\nMark the job done anyway?`)) return;
    try {
      const r = await api.markCompanyCamDone(leadId);
      setData((d) => (d ? { ...d, job: r.job, blockers: r.blockers } : d));
      toast.success(tr("Job done. Alan's been told. Nice work!"));
    } catch (e) { toast.error(errMessage(e, tr("Couldn't save"))); }
  };

  // Progress across the four stages. The scope stage counts as done when the
  // job is written out instead, because that is the agreed substitute for a
  // drawing — every other stage needs an actual photo.
  // A pressure-washing job (Alan, 2026-10-19): the steps are a before and an
  // after for each service the office picked, nothing about a fence.
  // A job with fence work AND washing (Alan, 2026-10-22, Amir: Brent cleans
  // the fence and washes the house, Jose stains) keeps the fence steps and
  // gets the washing before/afters too. The washing-only layout is only for
  // a job with no fence days at all.
  const hasFenceDays = (job.crew || []).some((c) => c.task === "cleaning" || c.task === "staining");
  const pwMode = !!data.pw_mode && !hasFenceDays;
  // Per-run measurements replace the single total on the crew card.
  const hasRuns = !!data.runs?.job_confirmed && !!data.runs.runs.length;
  const reloadAfterRuns = (r: JobRunsPayload, j: CompanyCamJob) =>
    setData((d) => (d ? { ...d, runs: r, job: j } : d));
  const pwOptions = data.pw_service_options || [];
  const pwSecs = (data.pw_sections || []).map((sec) => ({ ...sec, label: pwSectionLabel(sec, pwOptions) }));
  const mixedPw = !pwMode && pwSecs.length > 0;
  // Repairs go in on the staining day (Alan, 2026-11-03): a job with repairs
  // calls its staining steps "Before staining / repairs" and "After staining /
  // repairs"; a job without keeps the plain names.
  const withRepairs = hasRepairs(job) || Object.values(job.extras?.counts || {}).some((x) => x > 0)
    || (job.crew || []).some((c) => (c.task || "").split(",").includes("repairs"));
  const REPAIR_LABELS: Record<string, string> = { stain_before: "Before staining / repairs", stain_after: "After staining / repairs" };
  // HOA / commercial job (2026-12-22): the short card's four photo steps.
  const hoaMode = !!data.hoa_card;
  const hoaSecs = data.hoa_sections || [];
  const steps = (hoaMode ? hoaSecs : pwMode ? pwSecs : mixedPw ? [...sections, ...pwSecs] : sections).map((sec) => {
    // A photo waiting to send counts: the crew moves on, it goes up by itself.
    const n = (photos[sec.key] || []).length + queued.filter((q) => q.section === sec.key).length;
    const written = sec.key === "fence_scope" && !!job.scope_explanation.trim();
    const label = !hoaMode && withRepairs && REPAIR_LABELS[sec.key] ? REPAIR_LABELS[sec.key] : sec.label;
    return { ...sec, label, ...sectionLook(sec.key), n, done: n > 0 || written, written };
  });
  const donePct = steps.length
    ? Math.round((steps.filter((s) => s.done).length / steps.length) * 100)
    : 0;

  const jump = (key: string) =>
    document.getElementById(`cc-${key}`)?.scrollIntoView({ behavior: "smooth", block: "start" });

  const renderStep = (key: string) => {
    const sec = steps.find((x) => x.key === key);
    if (!sec) return null;

        const list = photos[sec.key] || [];
        const busy = uploading === sec.key;
        const idx = steps.findIndex((x) => x.key === key);
        const firstOpen = steps.findIndex((x) => !x.done);
        const state: "done" | "now" | "later" = sec.done ? "done" : idx === firstOpen ? "now" : "later";
        return (
          <Panel
            key={sec.key}
            id={`cc-${sec.key}`}
            icon={sec.icon}
            accent={sec.accent}
            badge={<StepBadge n={idx + 1} state={state} />}
            className={state === "now" ? "ring-2 ring-gold shadow-md" : undefined}
            title={tr(sec.label)}
            sub={state === "now" ? <span className="font-bold text-bronze">{tr("NOW")} · {tr(sec.who)}</span> : tr(sec.who)}
            right={
              <span className={cn(
                "inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-sm font-bold tabular-nums",
                list.length ? "bg-emerald-100 text-emerald-700" : "bg-muted text-muted-foreground",
              )}>
                {list.length ? <Check className="h-2.5 w-2.5" /> : null}
                {list.length} {isSpanish() ? (list.length === 1 ? "foto" : "fotos") : (list.length === 1 ? "photo" : "photos")}
              </span>
            }
          >
            {manager || sec.key !== "fence_scope" ? <p className="text-sm leading-relaxed text-muted-foreground">{tr(sec.hint)}</p> : null}
            {/* The office's note on this service (Alan, 2026-10-21: "all the pavers in the back"). */}
            {sec.note ? <p className="rounded-xl bg-gold/15 px-3 py-2.5 text-base font-semibold ring-1 ring-gold/40">📝 {sec.note}</p> : null}

            {sec.key === "fence_scope" && !manager && job.scope_explanation.trim() ? (
              <p className="whitespace-pre-wrap rounded-xl bg-gold/10 px-3 py-2.5 text-base">{job.scope_explanation}</p>
            ) : null}
            {sec.key === "fence_scope" && manager && !list.length ? (
              <div className="rounded-xl border border-gold/40 bg-gold/10 p-3">
                <Field label={tr("No scope drawing — write out the job instead")}
                       hint={tr("So the cleaner and stainer know exactly what is and isn't included.")}>
                  <BlurText rows={3} value={job.scope_explanation}
                            placeholder={tr("e.g. All inside-facing sides plus the outside front. Skip the shared fence with next door.")}
                            onSave={(v) => void patch({ scope_explanation: v })} />
                </Field>
              </div>
            ) : null}

            {/* Two doors (Alan, 2026-10-17): the camera, so the crew snaps
                each side as they finish it, and the gallery for photos
                already taken. One picker for both opened straight to the
                gallery on Jose's Samsung, with no camera in it. */}
            <input
              ref={(el) => { inputs.current[`${sec.key}:cam`] = el; }}
              type="file" accept="image/*" capture="environment" hidden
              onChange={(e) => { void upload(sec.key, e.target.files); e.target.value = ""; }}
            />
            <input
              ref={(el) => { inputs.current[sec.key] = el; }}
              type="file" accept="image/*" multiple hidden
              onChange={(e) => { void upload(sec.key, e.target.files); e.target.value = ""; }}
            />

            {/* Taken, waiting on signal: they send by themselves. */}
            {(() => {
              const q = queued.filter((x) => x.section === sec.key);
              if (!q.length) return null;
              return (
                <div className="space-y-1.5 rounded-xl border border-gold/50 bg-gold/10 p-2.5">
                  <p className="flex items-center gap-1.5 text-sm font-bold">
                    <Loader2 className="h-4 w-4 animate-spin" />
                    {isSpanish() ? `${q.length} foto${q.length === 1 ? "" : "s"} guardada${q.length === 1 ? "" : "s"}, enviándose` : `${q.length} photo${q.length === 1 ? "" : "s"} saved, sending`}
                  </p>
                  <div className="grid grid-cols-3 gap-1.5 sm:grid-cols-4">
                    {q.map((p) => <img key={p.id} src={p.url} alt="" className="aspect-square w-full rounded-lg object-cover opacity-80" />)}
                  </div>
                  {(() => {
                    // The server turned one down (not on the job, too big): show why,
                    // so it's fixed instead of spinning forever.
                    const why = q.find((x) => x.tries > 0 && x.lastError && !/fetch|network|load failed|abort/i.test(x.lastError));
                    return why ? <p className="text-sm font-semibold text-red-700">{tr("Not sending:")} {why.lastError.replace(/^\{"detail":"|"\}$/g, "")} — {tr("call the office")}</p> : null;
                  })()}
                  <p className="text-sm text-muted-foreground">{tr("Keep working. They go up by themselves when there's signal, even if you close the app.")}</p>
                </div>
              );
            })()}

            {/* The sides, the same map as the estimate, next to the scope photo
                so nobody can stain the wrong side (Alan, 2026-10-15). */}
            {sec.key === "fence_scope" ? (
              <div className="rounded-xl border border-gold/40 bg-gold/10 p-2.5">
                <p className="mb-1.5 text-sm font-bold">{tr("The sides we're staining")}</p>
                {manager ? (
                  <SidesPicker value={estimate_sides} onChange={(next) => void saveSides(next)} />
                ) : estimate_sides.length ? (
                  <SidesPicker value={estimate_sides} readOnly />
                ) : (
                  <p className="text-sm text-muted-foreground">{tr("No sides on the estimate yet.")}</p>
                )}
                <p className="mt-1.5 text-sm text-muted-foreground">
                  {manager
                    ? tr("Tap a side to add or remove it. Saved for this customer (the Estimate tab shows the same sides). Front faces the street.")
                    : tr("Coloured = we stain it. Crossed out = don't touch it. Front faces the street.")}
                </p>
              </div>
            ) : null}

            {sec.key === "fence_scope" ? (
              <div className="rounded-xl border border-gold/40 bg-gold/10 p-2.5">
                <p className="text-sm font-bold">{tr("Has this fence been stained before?")}</p>
                <p className="text-sm text-muted-foreground">
                  {tr("The customer said:")} <b className="text-foreground">{tr(data.customer_previously_stained || "nothing")}</b>
                  {job.previously_stained ? tr(" · ✓ confirmed") : manager ? tr(" · tap to confirm") : ""}
                </p>
                {manager ? (
                  <div className="mt-1.5 flex gap-1.5">
                    {([["no", tr("Not stained before")], ["yes", tr("Stained before")]] as const).map(([v, label]) => (
                      <Button key={v} size="lg" variant={job.previously_stained === v ? "default" : "outline"}
                              onClick={() => void patch({ previously_stained: job.previously_stained === v ? "" : v })}
                              className="h-auto min-h-11 flex-1 whitespace-normal py-2 text-sm font-semibold leading-tight">
                        {job.previously_stained === v ? <Check className="mr-1 h-4 w-4" /> : null}{label}
                      </Button>
                    ))}
                  </div>
                ) : job.previously_stained ? (
                  <ReadValue>{job.previously_stained === "yes" ? tr("Stained before") : tr("Not stained before")}</ReadValue>
                ) : null}
              </div>
            ) : null}

            {/* Alan picks the scope photo; the crew only sees it (2026-10-15). */}
            {sec.key === "fence_scope" && manager ? (
              <Button variant="outline" size="lg" onClick={() => setPicking(sec.key)}
                      className="h-11 w-full border-gold text-bronze hover:bg-gold/10 sm:w-auto">
                <Images className="mr-1.5 h-4 w-4" /> {tr("Pick from our photos")}
              </Button>
            ) : null}

            {/* The crew's scope: just the picture, big, nothing to fill in. */}
            {sec.key === "fence_scope" && !manager ? (
              list.length ? (
                <div className="space-y-2">
                  {list.map((p, n) => <PhotoCard key={p.id} leadId={leadId} photo={p} bare onPatch={() => {}} onDelete={() => {}}
                                                 onOpen={() => setViewer({ key: sec.key, i: n, title: sec.label })} />)}
                </div>
              ) : !job.scope_explanation.trim() ? (
                <p className="rounded-xl bg-muted/50 px-3 py-3 text-sm text-muted-foreground">{tr("The office hasn't added the scope yet. Call the office before you start.")}</p>
              ) : null
            ) : list.length ? (
              <>
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-4">
                  {list.map((p, n) => (
                    <PhotoCard key={p.id} leadId={leadId} photo={p}
                      onOpen={() => setViewer({ key: sec.key, i: n, title: sec.label })}
                      onPatch={async (pp) => {
                        try {
                          await api.updateCompanyCamPhoto(leadId, p.id, pp);
                          void load();
                          return true;
                        } catch (e) { toast.error(errMessage(e, tr("Couldn't save"))); return false; }
                      }}
                      onDelete={async () => {
                        if (!confirm(tr("Delete this photo?"))) return;
                        try {
                          await api.deleteCompanyCamPhoto(leadId, p.id);
                          await load();
                        } catch (e) { toast.error(errMessage(e, tr("Couldn't delete"))); }
                      }} />
                  ))}
                </div>
                <PhotoDoors busy={busy} camera={() => { markCameraOpen(leadId, sec.key); inputs.current[`${sec.key}:cam`]?.click(); }}
                            gallery={manager ? () => inputs.current[sec.key]?.click() : undefined} />
                {/* Forgot to take them (Alan, 2026-11-02: Chris couldn't add
                    today's after photos): from the phone's photos, time typed. */}
                {manager ? null : <ForgotButton onFiles={(f, at) => void upload(sec.key, f, at)} />}
              </>
            ) : (
              // Big, because on a phone this is the one thing the crew is
              // here to do.
              <div className="space-y-1">
                <PhotoDoors big busy={busy} camera={() => { markCameraOpen(leadId, sec.key); inputs.current[`${sec.key}:cam`]?.click(); }}
                            gallery={manager ? () => inputs.current[sec.key]?.click() : undefined} />
                <p className="text-center text-sm text-muted-foreground">{tr(sec.who)}</p>
                {manager ? null : <ForgotButton onFiles={(f, at) => void upload(sec.key, f, at)} />}
              </div>
            )}

            {/* The cleaner checks the wood on arrival (Alan, 2026-10-15): pine
                and cedar take stain differently, so it goes in the coverage file. */}
            {sec.key === "clean_before" ? (
              <div className="rounded-xl border border-gold/40 bg-gold/10 p-2.5">
                <p className="text-sm font-bold">{tr("Cleaner: what's the fence made of?")}</p>
                <div className="mt-1.5 flex gap-1.5">
                  {([["pine", tr("Pine")], ["cedar", tr("Cedar")], ["other", tr("Something else")]] as const).map(([v, label]) => (
                    <Button key={v} size="lg" variant={job.wood_type === v ? "default" : "outline"}
                            onClick={() => void patch({ wood_type: job.wood_type === v ? "" : v })}
                            className="h-auto min-h-11 flex-1 whitespace-normal py-2 text-sm font-semibold leading-tight">
                      {job.wood_type === v ? <Check className="mr-1 h-4 w-4" /> : null}{label}
                    </Button>
                  ))}
                </div>
                {!job.wood_type ? <p className="mt-1 text-sm text-muted-foreground">Not sure? Cedar is reddish and smells like cedar. Pine is pale yellow-white.</p> : null}
              </div>
            ) : null}

            {sec.key === "clean_after" ? (
              <>
                <StatTile icon={Sparkles} label={tr("Bleach gallons used")} accent={ACCENT.ink}>
                  <Input key={job.bleach_gallons_used} type="number" inputMode="decimal" step="0.5" placeholder={tr("Gallons")}
                         defaultValue={job.bleach_gallons_used || ""}
                         className="h-11 text-base font-semibold tabular-nums"
                         onBlur={(e) => {
                           const v = parseFloat(e.target.value || "0");
                           if (v !== job.bleach_gallons_used) void patch({ bleach_gallons_used: v });
                         }} />
                </StatTile>
                <div className="flex items-center justify-between gap-2 pt-1">
                  <span className="text-sm font-semibold uppercase tracking-wide text-muted-foreground">
                    {tr("Before you leave — cleaner's checklist")}
                  </span>
                  <ProgressPill done={job.cleaner_checklist.length} total={cleaner_checklist.length} />
                </div>
                <Checklist items={cleaner_checklist} ticked={job.cleaner_checklist}
                           onChange={(next) => void patch({ cleaner_checklist: next })} />
                <Field label={tr("Cleaning notes")}
                       hint={tr("Anything the customer said, or anything management needs to decide on. Fill this in before you leave.")}>
                  <BlurText rows={3} value={job.cleaning_notes}
                            placeholder={tr("What the customer mentioned, anything unexpected…")}
                            onSave={(v) => void patch({ cleaning_notes: v })} />
                </Field>
              </>
            ) : null}

            {sec.key === "stain_after" ? (
              <>
                <StainUsedBox job={job} hasMain={!!(job.final_stain_id || job.final_color || job.color)} onSave={(v) => void patch({ stain_gallons_used: v })} />
                <OtherStainsBox lines={job.extra_stains || []} hasMain={!!(job.final_stain_id || job.final_color || job.color)}
                                stains={(data.stain_options || []).filter((o) => o.active || (job.extra_stains || []).some((x) => x.stain_id === o.id)).map((o) => ({ id: o.id, label: o.label }))}
                                onSave={(lines) => void patch({ extra_stains: lines })} />
                <div className="flex items-center justify-between gap-2 pt-1">
                  <span className="text-sm font-semibold uppercase tracking-wide text-muted-foreground">
                    {tr("Before you leave — stainer's checklist")}
                  </span>
                  <ProgressPill done={job.stainer_checklist.length} total={stainer_checklist.length} />
                </div>
                <Checklist items={stainer_checklist} ticked={job.stainer_checklist}
                           onChange={(next) => void patch({ stainer_checklist: next })} />
                <Field label={tr("Staining notes")}
                       hint={tr("Anything worth knowing before we invoice or follow up.")}>
                  <BlurText rows={3} value={job.staining_notes}
                            placeholder={tr("How it went, anything left to do…")}
                            onSave={(v) => void patch({ staining_notes: v })} />
                </Field>
              </>
            ) : null}
          </Panel>
        );
  };

  // Shared by the fence and the washing screens (Alan, 2026-10-19: keep
  // "almost finished", "did they mention anything" and the neighbour
  // question on a washing job).
  const almostPanel = (
    <>
      {/* Almost finished — catch the customer while the crew is still there.
          Either they're home and the crew walks it with them, or the crew
          texts them from their own phone: the crew can't see GHL, so nothing
          sends from here (Alan, 2026-10-15). */}
      <Panel icon={MessageSquare} accent={ACCENT.gold} {...fold("almost")}
             title={tr("20–30 minutes from finishing")}
             sub={tr("Show the customer before you pack up")}>
        {job.almost_done_sent_at ? (
          <div className="flex flex-wrap items-center gap-2 rounded-xl border border-emerald-300 bg-gradient-to-r from-emerald-50 to-teal-50 p-3">
            <span className="inline-flex items-center gap-1.5 text-sm font-semibold text-emerald-900">
              <CheckCircle2 className="h-4 w-4" />
              {job.almost_done_how === "walked" ? tr("Walked it with the customer") : job.almost_done_how === "texted" ? tr("Texted the customer") : tr("Sent")}
            </span>
            <span className="text-sm text-emerald-800">
              {new Date(job.almost_done_sent_at).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })}
              {job.almost_done_sent_by ? ` by ${job.almost_done_sent_by}` : ""}
            </span>
            <Button variant="outline" size="sm" className="ml-auto h-8"
                    onClick={async () => {
                      if (!confirm(tr("Undo this? Only if it was tapped by mistake or there's a second visit."))) return;
                      try {
                        const r = await api.resetCompanyCamAlmostDone(leadId);
                        setData((d) => (d ? { ...d, job: r.job } : d));
                      } catch (e) { toast.error(errMessage(e, tr("Couldn't reset"))); }
                    }}>
              <RotateCcw className="mr-1 h-3.5 w-3.5" /> {tr("Undo")}
            </Button>
          </div>
        ) : (
          <AlmostDone text={almostDoneText} defaultText={almost_done_default} onText={setAlmostDoneText}
                      phone={customer.phone} blocked={customer.do_not_contact}
                      onMark={async (how) => {
                        try {
                          const r = await api.markCompanyCamAlmostDone(leadId, how);
                          setData((d) => (d ? { ...d, job: r.job } : d));
                          toast.success(how === "walked" ? tr("Marked: walked it with them") : tr("Marked: texted them"));
                        } catch (e) { toast.error(errMessage(e, tr("Couldn't save"))); }
                      }} />
        )}
        {customer.do_not_contact ? (
          <p className="flex items-center gap-1.5 rounded-lg bg-red-50 px-3 py-2 text-sm font-medium text-red-800">
            <Ban className="h-3.5 w-3.5 shrink-0" />
            {tr("This customer has opted out — nothing will send.")}
          </p>
        ) : null}
      </Panel>
    </>
  );
  const heardPanel = (
    <>
      {/* What the crew heard. */}
      <Panel icon={ShoppingCart} accent={ACCENT.bronze} {...fold("heard")}
             title={tr("Did the customer mention anything else?")}
             sub={tr("Tick anything they brought up")}>
        <div className="flex flex-wrap gap-1.5">
          {upsell_options.map((o) => {
            const on = job.upsells.includes(o.key);
            return (
              <Button key={o.key} size="sm"
                      variant={on ? "default" : "outline"}
                      className={cn("min-h-11 text-sm font-semibold",
                                    on && "bg-bronze hover:bg-walnut")}
                      onClick={() => void patch({
                        upsells: on ? job.upsells.filter((u) => u !== o.key)
                                    : [...job.upsells, o.key],
                      })}>
                {on ? <Check className="mr-1 h-3 w-3" /> : null}{tr(o.label)}
              </Button>
            );
          })}
        </div>
        <Field label={tr("Notes on what they wanted")}>
          <BlurText rows={2} value={job.upsell_notes}
                    placeholder={tr("What they actually said…")}
                    onSave={(v) => void patch({ upsell_notes: v })} />
        </Field>
      </Panel>
    </>
  );
  const neighborPanel = (
    <>
      {/* Neighbours and friends — the cheapest lead there is. Made so simple
          it can't go wrong (Alan, 2026-10-16): one question, three answers. */}
      <Panel icon={Users} accent={ACCENT.bronze} {...fold("neighbor")}
             title={tr("Any neighbour or friend interested?")}
             sub={tr("Ask the customer before you leave")}>
        <p className="text-sm font-semibold">{tr("Does anyone else want a quote? A neighbour, a friend, family?")}</p>
        <div className="grid gap-2">
          {([
            ["none", tr("No one")],
            ["details", tr("Yes, and I got their name and number")],
            ["no_details", tr("Yes, but I didn't get their info")],
          ] as const).map(([v, label]) => (
            <Button key={v} size="lg" variant={(job.neighbor_status || "") === v ? "default" : "outline"}
                    className={cn("h-auto min-h-12 w-full justify-start whitespace-normal py-2.5 text-left text-base font-semibold",
                      (job.neighbor_status || "") === v && v !== "none" && "bg-bronze hover:bg-walnut")}
                    onClick={() => void patch({ neighbor_status: job.neighbor_status === v ? "" : v })}>
              {(job.neighbor_status || "") === v ? <CheckCircle2 className="mr-2 h-5 w-5 shrink-0" /> : <span className="mr-2 h-5 w-5 shrink-0 rounded-full border-2 border-current opacity-40" />}
              {label}
            </Button>
          ))}
        </div>
        {job.neighbor_status === "no_details" ? (
          <p className="flex items-start gap-1.5 rounded-xl bg-emerald-50 px-3 py-2.5 text-sm font-semibold text-emerald-800 ring-1 ring-emerald-200">
            <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" /> {tr("Alan's been told. He'll call the customer to find out who. Nothing else to do.")}
          </p>
        ) : null}
        {job.neighbor_status === "details" ? (
          <div className="space-y-3 rounded-xl border border-gold/40 bg-gold/10 p-3">
            <div className="grid gap-2.5 sm:grid-cols-2">
              <Field label={tr("Their name")}>
                <BlurText value={job.neighbor_first_name} placeholder={tr("First name")}
                          onSave={(v) => void patch({ neighbor_first_name: v })} />
              </Field>
              <Field label={tr("Last name (if they gave it)")}>
                <BlurText value={job.neighbor_last_name} placeholder={tr("Last name")}
                          onSave={(v) => void patch({ neighbor_last_name: v })} />
              </Field>
              <Field label={tr("Phone number")}>
                <BlurText value={job.neighbor_phone} placeholder="(713) 555-0101"
                          onSave={(v) => void patch({ neighbor_phone: v })} />
              </Field>
              <Field label={tr("What do they want done?")}>
                <BlurText value={job.neighbor_project}
                          placeholder={tr("e.g. their back fence")}
                          onSave={(v) => void patch({ neighbor_project: v })} />
              </Field>
            </div>
            <Field label={tr("Anything else (optional)")} hint={tr("Which house, best time to call.")}>
              <BlurText rows={2} value={job.neighbor_notes}
                        placeholder={tr("e.g. House to the left. Call after 5.")}
                        onSave={(v) => void patch({ neighbor_notes: v })} />
            </Field>
            {job.neighbor_sent_at ? (
              <p className="flex items-start gap-1.5 text-sm font-semibold text-emerald-800">
                <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" /> {tr("Sent to Alan. He'll take it from here.")}
              </p>
            ) : (
              <Button size="lg" className="h-12 w-full text-base font-semibold"
                      onClick={() => {
                        // A note still being typed saves on blur; give it a beat.
                        (document.activeElement as HTMLElement | null)?.blur?.();
                        setTimeout(() => void patch({ neighbor_send: true }), 350);
                      }}>
                <Send className="mr-1.5 h-4 w-4" /> {tr("Send to Alan")}
              </Button>
            )}
          </div>
        ) : null}
      </Panel>
    </>
  );

  return (
    <div className={cn("space-y-3.5", !manager && !pwMode && "pb-32")}>
      {canManage ? (
        <div className="flex items-center gap-2">
          <div className="inline-flex rounded-xl bg-muted p-1" role="tablist" aria-label={tr("View")}>
            {(["manager", "employee"] as const).map((v) => (
              <button key={v} type="button" role="tab" aria-selected={view === v} onClick={() => setView(v)}
                      className={cn("h-9 whitespace-nowrap rounded-lg px-3 text-sm font-semibold transition",
                        view === v ? "bg-background text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground")}>
                {v === "manager" ? tr("Management") : tr("Employee")}
              </button>
            ))}
          </div>
          {view === "employee" ? <span className="text-sm text-muted-foreground">{tr("Exactly what the crew sees.")}</span> : null}
        </div>
      ) : null}

      {/* The measurement first (Alan, 2026-11-12: "I still don't see it").
          Nothing about gallons or the stain order is trusted until it's
          confirmed, so it sits at the top of the manager view. */}
      {manager && !pwMode ? (
        job.measure_confirmed_at ? (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl bg-emerald-50 px-4 py-3 ring-1 ring-emerald-200">
            <p className="text-[15px] font-semibold text-emerald-900">
              ✓ Measurement confirmed: {Math.round(job.measure_feet || 0)} ft × {job.measure_height || 0} ft = {Math.round(job.sqft || 0).toLocaleString()} sq ft
              <span className="block text-sm font-normal">by {job.measure_confirmed_by || "the office"}, {new Date(job.measure_confirmed_at).toLocaleDateString("en-US", { month: "short", day: "numeric" })}</span>
            </p>
            <button type="button" onClick={() => setMeasuring(true)} className="min-h-11 rounded-lg px-3 text-sm font-semibold text-emerald-900 ring-1 ring-emerald-300 hover:bg-emerald-100">
              {tr("Re-confirm real measurement")}
            </button>
          </div>
        ) : (
          <div className="rounded-2xl bg-amber-50 p-4 ring-2 ring-amber-300">
            <p className="text-base font-bold text-amber-950">Measurement not confirmed</p>
            <p className="text-[15px] text-amber-900">Trace the fence, pick the height, save. Until then David won't figure gallons, the stain order or pay from the footage.</p>
            <button type="button" onClick={() => setMeasuring(true)}
                    className="mt-3 inline-flex min-h-12 w-full items-center justify-center gap-2 rounded-xl bg-primary px-4 text-base font-semibold text-primary-foreground hover:bg-primary/90 sm:w-auto">
              <Ruler className="h-5 w-5" />{tr("Confirm real measurement")}
            </button>
          </div>
        )
      ) : null}

      {/* Per-run, per-face measurements (Alan, 2026-11-23): confirmed jobs
          only, after booking. Optional: a job on the single total above
          keeps working without it. */}
      {manager && !pwMode && data.runs?.job_confirmed ? (
        <JobRunsCard leadId={leadId} payload={data.runs} stains={data.stain_options || []} manager
                     startHeight={job.measure_height || data.measure_options?.height_ft || 6}
                     onSaved={reloadAfterRuns} />
      ) : null}

      {/* Who's on this job (Alan, 2026-10-16): the crew sees only the jobs
          they're on, nothing else, even by searching. */}
      {manager ? (
        <div className="rounded-2xl border border-border bg-card p-3">
          <p className="text-sm font-bold">{tr("Who's on this job?")}</p>
          <p className="text-sm text-muted-foreground">{tr("Tap a name to put them on the job. Each day they work is its own line: the day, what they're doing, whether they're helping, and their pay for that day. Cleaning Monday for a flat price and helping stain Thursday by the hour is two lines. It shows on their My Schedule; crew only see the jobs they're on.")}</p>
          <div className="mt-2 space-y-2">
            {(data.crew_options || []).map((c) => {
              const crew = job.crew || [];
              const lines = crew.filter((x) => x.username.toLowerCase() === c.username.toLowerCase());
              const on = lines.length > 0;
              const addLine = () => void patch({ crew: [...crew, { username: c.username, date: "", task: "" }] });
              const removeAll = () => void patch({ crew: crew.filter((x) => x.username.toLowerCase() !== c.username.toLowerCase()) });
              const setLine = (line: CrewEntry, patchE: Partial<CrewEntry> | null) => void patch({
                crew: patchE === null ? crew.filter((x) => x !== line) : crew.map((x) => (x === line ? { ...x, ...patchE } : x)),
              });
              const first = (c.name || c.username).split(" ")[0];
              return (
                <div key={c.username} className={cn("rounded-xl p-2", on ? "bg-emerald-50 ring-1 ring-emerald-200" : "")}>
                  <button type="button" onClick={() => (on ? removeAll() : addLine())}
                          className={cn("inline-flex min-h-11 items-center gap-1.5 rounded-full px-3.5 text-sm font-semibold ring-1",
                            on ? "bg-emerald-600 text-white ring-emerald-600" : "bg-background ring-border hover:bg-muted")}>
                    {on ? <Check className="h-4 w-4" /> : <Plus className="h-4 w-4" />}{c.name}
                    {lines.length > 1 ? <span className="rounded-full bg-white/25 px-1.5 text-xs">{lines.length} {tr("days")}</span> : null}
                  </button>
                  {lines.map((line, i) => (
                    <div key={i} className="mt-2 rounded-lg bg-background/70 p-2 ring-1 ring-emerald-200/70">
                      <div className="flex flex-wrap items-center gap-1.5">
                        {lines.length > 1 ? <span className="text-xs font-bold uppercase tracking-wide text-emerald-800">{tr("Day")} {i + 1}</span> : null}
                        <label className="flex min-h-11 items-center gap-1.5 rounded-lg bg-background px-2.5 text-sm ring-1 ring-border">
                          <span className="font-semibold">{tr("Day")}</span>
                          <input type="date" value={line.date} onChange={(e) => setLine(line, { date: e.target.value })}
                                 className="h-9 bg-transparent text-base tabular-nums outline-none sm:text-sm" />
                        </label>
                        {TASKS.map((t) => (
                          <button key={t} type="button" onClick={() => setLine(line, { task: line.task === t ? "" : t })}
                                  className={cn("min-h-11 rounded-lg px-3.5 text-sm font-semibold ring-1",
                                    line.task === t ? TASK_ON[t] : "bg-background ring-border")}>
                            {taskLabel(t)}
                          </button>
                        ))}
                        {/* Helper: rides with the lead tech that day and follows their order
                            (Alan, 2026-10-25: Alfredo helping Jose on Shelley's). */}
                        <button type="button" onClick={() => setLine(line, { helper: !line.helper })} aria-pressed={!!line.helper}
                                className={cn("min-h-11 rounded-lg px-3.5 text-sm font-semibold ring-1",
                                  line.helper ? "bg-amber-100 text-amber-900 ring-amber-300" : "bg-background ring-border")}>
                          {line.helper ? <><Check className="mr-1 inline h-4 w-4" />{tr("Helper")}</> : tr("Helper?")}
                        </button>
                        {lines.length > 1 ? (
                          <button type="button" onClick={() => setLine(line, null)}
                                  className="min-h-11 rounded-lg px-3 text-sm font-semibold text-red-700 ring-1 ring-border hover:bg-red-50">
                            {tr("Remove this day")}
                          </button>
                        ) : null}
                      </div>
                      {!line.date ? <p className="mt-1 text-sm font-semibold text-amber-700">{tr("Pick their day, or it won't show under Today on their schedule.")}</p> : null}
                      {/* Pay is for this line only: this person, this day, this task. */}
                      <div className="mt-1.5">
                        <CrewPayPicker key={`${line.date}|${line.task}`} username={c.username}
                                       value={data.crew_pay?.[`${c.username}|${line.date}|${line.task}`]}
                                       onSave={(v) => void patch({ crew_pay: { username: c.username, date: line.date, task: line.task, ...v } })} />
                      </div>
                    </div>
                  ))}
                  {on ? (
                    <button type="button" onClick={addLine}
                            className="mt-2 inline-flex min-h-11 items-center gap-1.5 rounded-lg bg-background px-3.5 text-sm font-semibold ring-1 ring-border hover:bg-muted">
                      <Plus className="h-4 w-4" />{tr("Another day for")} {first}
                    </button>
                  ) : null}
                </div>
              );
            })}
            {!(data.crew_options || []).length ? <p className="text-sm text-muted-foreground">{tr("No crew accounts yet. Make one in Settings → Permissions.")}</p> : null}
          </div>
          <PayHistory leadId={leadId} version={JSON.stringify(data.crew_pay || {}) + JSON.stringify(job.crew || [])} />
        </div>
      ) : null}

      {/* Who, where, and how much of the job is on file. */}
      <div className="relative overflow-hidden rounded-2xl bg-ink p-4 text-white ring-1 ring-gold/30 sm:p-5">
        <div className="pointer-events-none absolute -right-16 -top-24 h-56 w-56 rounded-full bg-gold/25 blur-3xl" />
        <div className="pointer-events-none absolute -bottom-24 -left-12 h-56 w-56 rounded-full bg-cedar/20 blur-3xl" />

        <div className="relative flex items-start justify-between gap-4">
          <div className="min-w-0">
            <img src="/sterling-logo-dark.png" alt="Sterling Fence Staining" className="mb-1.5 h-6 w-auto opacity-95" draggable={false} />
            <h2 className="font-heading text-2xl font-bold leading-tight sm:text-3xl">
              {/* On the Company Cam page the office taps the name for the full
                  customer page (estimate and all); its back arrow returns here
                  (Alan, 2026-10-19). Never for the crew: that page shows prices. */}
              {profileLink && manager ? (
                <Link to={`/leads/${leadId}`} className="underline decoration-white/40 underline-offset-4 hover:decoration-white">
                  {customer.name || tr("This job")}
                </Link>
              ) : (customer.name || tr("This job"))}
            </h2>
            <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-white/70">
              {customer.do_not_contact ? (
                <span className="inline-flex items-center gap-1 rounded-full bg-red-500/25 px-2 py-0.5 font-semibold text-red-100">
                  <Ban className="h-3 w-3" /> {tr("Do not contact")}
                </span>
              ) : null}
              {arrivals.map((p) => (
                <span key={p.id} className="inline-flex items-center gap-1 rounded-full bg-white/10 px-2 py-0.5 font-semibold text-white"
                      title={tr("The first photo taken that day")}>
                  🕒 {tr("Arrived")} {stampText(p.taken_at || p.uploaded_at)}{p.uploaded_by ? ` · ${p.uploaded_by}` : ""}
                </span>
              ))}
            </div>
          </div>
          <Donut pct={donePct} />
        </div>
        <div className="relative">
          {/* Tap the address for Google Maps, the number to call; Copy for
              either (Alan, 2026-10-16). Big enough for a thumb. */}
          <div className="mt-2 space-y-1.5">
            {customer.address || manager ? (
              <ContactRow icon={MapPin} text={(customer.address || "").replace(/,?\s*(United States|USA)\s*$/i, "")} label={tr("address")}
                        href={`https://www.google.com/maps/dir/?api=1&destination=${encodeURIComponent(customer.address || "")}`} external
                        editValue={manager ? customer.address || "" : undefined}
                        onSave={(v) => saveContact({ address: v })} />
            ) : null}
            {customer.phone || manager ? (
              <ContactRow icon={Phone} text={prettyPhone(customer.phone || "")} copyText={customer.phone} label={tr("number")}
                        href={`tel:${(customer.phone || "").replace(/[^\d+]/g, "")}`}
                        editValue={manager ? customer.phone || "" : undefined}
                        onSave={(v) => saveContact({ contact_phone: v })} />
            ) : null}
          </div>
        </div>

        {manager ? (<>
        {/* Tap a stage to jump to it. */}
        <div className="relative mt-4 grid grid-cols-2 gap-2 sm:grid-cols-5">
          {steps.map((s) => (
            <button
              key={s.key}
              type="button"
              onClick={() => jump(s.key)}
              className={cn(
                "flex items-center gap-2 rounded-xl px-2.5 py-2 text-left ring-1 transition",
                s.done
                  ? "bg-gold/20 ring-gold/40 hover:bg-gold/30"
                  : "bg-white/5 ring-white/10 hover:bg-white/10",
              )}
            >
              <span className={cn(
                "flex h-7 w-7 shrink-0 items-center justify-center rounded-lg",
                s.done ? "bg-gold text-ink" : "bg-white/10 text-white/70",
              )}>
                {s.done ? <Check className="h-4 w-4" /> : <s.icon className="h-3.5 w-3.5" />}
              </span>
              <span className="min-w-0">
                <span className="block truncate text-sm font-semibold leading-tight">
                  {tr(s.label)}
                </span>
                <span className="block text-sm text-white/50">
                  {s.n ? (isSpanish() ? `${s.n} foto${s.n === 1 ? "" : "s"}` : `${s.n} photo${s.n === 1 ? "" : "s"}`)
                       : s.written ? tr("written out") : tr("nothing yet")}
                </span>
              </span>
            </button>
          ))}
        </div>

        </>) : null}

        <p className="relative mt-3 text-sm text-white/55">
          {isSpanish() ? `${totalPhotos} foto${totalPhotos === 1 ? "" : "s"} guardada${totalPhotos === 1 ? "" : "s"}` : `${totalPhotos} photo${totalPhotos === 1 ? "" : "s"} on file`}
          {damage ? (isSpanish() ? ` · ${damage} marcada${damage === 1 ? "" : "s"} como daño` : ` · ${damage} flagged as damage`) : ""}
        </p>
      </div>

      {!manager && !pwMode && !hoaMode && visits ? (
        <>
          {visits.me && visits.me.before >= visits.need ? null : <CrewRules compact />}
          {/* No "I'm here" card (Alan, 2026-11-03): they just take 5 photos of
              whatever they're starting in that step (before cleaning, before
              staining); the first one is when they got there. */}
          {/* "From the cleaner" is off (Alan, 2026-11-02: not needed on the stainer's screen). */}
        </>
      ) : null}
      {manager ? <WhoWasHere v={visits} /> : null}
      {/* The briefing (Alan, 2026-10-20): everything the crew needs before
          they start, at the top, nothing to dig for. Pulled from the job
          plus what the office types: what to pick up and where, what to
          protect, the gate code. */}
      {!pwMode ? (
        <section className="rounded-2xl border-2 border-gold bg-gradient-to-br from-[#FBF3DF] to-[#F4E6C3] p-4">
          <p className="text-sm font-bold uppercase tracking-[0.12em] text-bronze">{tr("Before you start")}</p>
          <div className="mt-1 divide-y divide-black/10">
            {myDay?.task ? <BriefRow icon="📅" label={tr("Today")} value={taskLabel(myDay.task)} /> : null}
            {(job.briefing || "").trim() ? <BriefRow icon="🛒" label={tr("Pick up")} value={job.briefing || ""} /> : null}
            {/* Everything confirmed lands here on its own (Alan, 2026-11-12):
                the color the office set, the confirmed measurement, the
                gallons as buckets, and the repairs with the spare pickets. */}
            {/* HOA / commercial: no color, sides, stain or bleach rows. */}
            {hoaMode ? null : (<>
            <BriefRow icon="🎨" label={tr("Color")} value={(chosenStain || (job.final_color || job.color || "").trim())
              ? `${chosenStain || (job.final_color || job.color)}${job.color_shown_at || job.color_confirmed ? " ✓" : ""}` : tr("Not picked yet")} />
            <BriefRow icon="🧱" label={tr("Sides")} value={sidesLabel(estimate_sides) || tr("See the scope")} />
            {hasRuns ? null : <BriefRow icon="📏" label={tr("Measured")} value={job.measure_confirmed_at
              ? `${Math.round(job.measure_feet || 0)} ft × ${job.measure_height || 0} ft = ${Math.round(job.sqft || 0).toLocaleString()} ${isSpanish() ? "pies²" : "sq ft"} ✓`
              : tr("Not confirmed yet, ask the office")} />}
            {/* "1 bucket" could mean a 1-gallon can (Alan, 2026-11-12): say
                five-gallon buckets, and what the job needs. */}
            {hasRuns ? null : (() => {
              const g = job.gallons_needed || 0;
              const n = Math.ceil(g / 4.53);
              const es = isSpanish();
              const v = !g ? tr("Not set")
                : es ? `Lleva ${n} ${n === 1 ? "cubeta" : "cubetas"} de 5 galones (necesita unos ${g} gal)`
                  : `Bring ${n} five-gallon ${n === 1 ? "bucket" : "buckets"} (job needs about ${g} gal)`;
              const unconfirmed = g && !job.measure_confirmed_at ? (es ? " · medida sin confirmar" : " · measurement not confirmed") : "";
              return <BriefRow icon="🪣" label={tr("Stain to bring")} value={`${v}${unconfirmed}`} />;
            })()}
            {hasRuns && data.runs ? (
              <div className="py-2">
                <p className="text-sm font-bold">📏 {tr("Measured")} · 🪣 {tr("Stain to bring")}</p>
                <JobRunsSummaryView p={data.runs} />
              </div>
            ) : null}
            {(() => {
              const fin = finalCount(job);
              const planned = fin || job.repairs || NO_REPAIRS;
              const ex: Repairs = !fin && job.extras_confirmed_at ? (job.extras || NO_REPAIRS) : NO_REPAIRS;
              const sum: Repairs = { ...planned, counts: Object.fromEntries(["pickets", "rotboard", "cap", "rail", "posts"].map((k) => [k, (planned.counts[k] || 0) + (ex.counts[k] || 0)])) };
              const words = repairWords(sum);
              const n = sum.counts.pickets || 0;
              // Spare pickets (Alan, 2026-11-12): need + 15%, at least 2 more.
              const bring = n ? Math.max(Math.ceil(n * 1.15), n + 2) : 0;
              return <BriefRow icon="🔨" label={tr("Repairs")} value={words.length
                ? `${words.join(", ")}${bring ? (isSpanish() ? ` · lleva ${bring} tablas` : ` · bring ${bring} pickets`) : ""}`
                : tr("None")} />;
            })()}
            {!job.no_cleaning ? (
              <BriefRow icon="🧴" label={tr("Bleach to bring")}
                        value={(() => {
                          const b = job.bleach_gallons_to_bring || data.bleach?.suggest?.gallons || 0;
                          if (!b) return tr("Not set");
                          return isSpanish() ? `${b} ${b === 1 ? "galón" : "galones"} de cloro` : `${b} ${b === 1 ? "gallon" : "gallons"} of bleach`;
                        })()} />
            ) : null}
            </>)}
            {withMe.length ? <BriefRow icon="👥" label={tr("With")} value={withMe.join(", ")} /> : null}
          </div>
          {manager ? (
            <div className="mt-3">
              <Field label={tr("Briefing for the crew")}
                     hint={tr("What to pick up and where, what to protect, the gate code. Shows at the top of their screen, in Spanish for Jose.")}>
                <BlurText rows={3} value={job.briefing || ""}
                          placeholder={tr("e.g. Sherwin-Williams on West Rd first: 8 gal SW3508SS. Cover the pool pavers. Gate code 5225.")}
                          onSave={(v) => void patch({ briefing: v })} />
              </Field>
            </div>
          ) : null}
        </section>
      ) : null}

      {/* House job or HOA / commercial (Alan, 2026-12-22). The office flips it. */}
      {manager ? (
        <label className={cn("flex min-h-12 cursor-pointer items-start gap-3 rounded-2xl border p-3",
          hoaMode ? "border-gold bg-gold/10" : "border-border bg-card")}>
          <input type="checkbox" className="mt-1 h-5 w-5 accent-amber-600" checked={hoaMode}
                 onChange={async (e) => {
                   const on = e.target.checked;
                   try {
                     await api.setHoaCard(leadId, on);
                     await load();
                     toast.success(on ? tr("HOA / commercial card on") : tr("Back to the house job card"));
                   } catch (err) { toast.error(errMessage(err, tr("Couldn't change the job type"))); }
                 }} />
          <span>
            <span className="flex items-center gap-1.5 text-sm font-bold"><Building2 className="h-4 w-4" /> {tr("HOA / commercial job")}</span>
            <span className="block text-sm text-muted-foreground">{tr("The short card: a photo at the storage unit, at the job, leaving the job and back at the storage unit, plus the repair counter. Checking out never closes the job; the office does.")}</span>
          </span>
        </label>
      ) : null}

      {/* The cleaner checks the run measurements on site (Alan, 2026-11-23). */}
      {!manager && !pwMode && !hoaMode && hasRuns && data.runs ? (
        <JobRunsCard leadId={leadId} payload={data.runs} stains={data.stain_options || []} manager={false}
                     startHeight={job.measure_height || 6} onSaved={reloadAfterRuns} />
      ) : null}

      {/* A&T extras the cleaner photographs (Property Care, 2026-12-12).
          Right above "Still needed", before the cleaner's part (Alan,
          2026-12-13): open until the after-cleaning photos are in, then it
          folds up (a tap opens it again). */}
      {!pwMode && !hoaMode && !job.no_cleaning ? (
        <PropertyInspectionPanel leadId={leadId} photos={photos} manager={manager}
          cleaningDone={(photos["clean_after"] || []).length > 0}
          queuedFor={(section) => queued.filter((x) => x.section === section)}
          upload={(section, files) => upload(section, files)} reload={load} />
      ) : null}

      {/* What still has to happen. A checklist, never a lock — a crew in
          somebody's garden must always be able to save what they have. */}
      {blockers.length > 0 ? (
        <Card className="border-gold py-0">
          <div className="flex items-start gap-3 bg-gradient-to-r from-gold/20 to-gold/5 p-3.5">
            <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br from-gold-light to-bronze shadow-sm">
              <AlertTriangle className="h-4 w-4 text-white" />
            </div>
            <div className="min-w-0">
              <p className="text-sm font-semibold text-walnut">
                {tr("Still needed")} ({blockers.length})
              </p>
              <ul className="mt-1 space-y-1">
                {blockers.map((b) => (
                  <li key={b} className="flex items-start gap-1.5 text-sm text-walnut">
                    <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-bronze" />
                    {tr(b)}
                  </li>
                ))}
              </ul>
            </div>
          </div>
        </Card>
      ) : (
        <Card className="border-emerald-300 py-0">
          <div className="flex items-center gap-3 bg-gradient-to-r from-emerald-500/15 to-teal-500/5 p-3.5">
            <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br from-emerald-500 to-teal-600 shadow-sm">
              <CheckCircle2 className="h-4 w-4 text-white" />
            </div>
            <div>
              <p className="text-sm font-semibold text-emerald-900">{tr("Fully documented")}</p>
              <p className="text-sm text-emerald-800">
                {isSpanish() ? `${totalPhotos} foto${totalPhotos === 1 ? "" : "s"}` : `${totalPhotos} photo${totalPhotos === 1 ? "" : "s"}`}
                {damage ? (isSpanish() ? `, ${damage} marcada${damage === 1 ? "" : "s"} como daño` : `, ${damage} flagged as damage`) : ""}. {tr("Nothing outstanding.")}
              </p>
            </div>
          </div>
        </Card>
      )}

      {/* Pressure washing (Alan, 2026-10-19). The office can tick services on
          any job (that's what turns a job with no fence days into a washing
          job); the crew sees only the ones picked. */}
      {!hoaMode && (manager || pwMode || mixedPw) ? (
        <PwServicesPanel options={pwOptions} picked={job.pw_services || []} notes={job.pw_notes || {}} manager={manager} pwMode={pwMode}
                         onItems={(items) => void patch({
                           // The ticked keys the way the live server reads them, so a tick
                           // always sticks; the notes and typed services ride along for
                           // the newer server (Alan, 2026-10-22: "it doesn't let me tick").
                           pw_services: items.map((i) => i.key || "").filter(Boolean),
                           pw_items: items,
                         })}
                         briefing={job.briefing || ""} onBriefing={(next) => void patch({ briefing: next })} />
      ) : null}

      {/* Fence job with washing on it: the washing before/afters, here. */}
      {mixedPw && !hoaMode ? (
        <section className="overflow-hidden rounded-2xl bg-gold/5 ring-2 ring-gold/50">
          <div className="flex items-center gap-3 bg-gradient-to-r from-stone-700 to-ink px-4 py-3 text-white">
            <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-white/20"><Waves className="h-5 w-5" /></span>
            <span>
              <span className="block font-heading text-lg font-bold leading-tight">{tr("Pressure washing")}</span>
              <span className="block text-sm text-white/85">{tr("A before and an after photo of each service")}</span>
            </span>
          </div>
          <div className="space-y-3.5 p-2 sm:p-3">{pwSecs.map((sec) => renderStep(sec.key))}</div>
        </section>
      ) : null}

      {hoaMode ? (
        <>
          {/* HOA / commercial job (Alan, 2026-12-22): storage photo, job
              photo, the repair counter, leaving photo, storage photo. No
              cleaning, staining, color or stain steps. */}
          {!manager ? <p className="px-1 pt-1 text-sm font-bold uppercase tracking-[0.12em] text-muted-foreground">{tr("Do this, in order")}</p> : null}
          {renderStep("storage_start")}
          {renderStep("stain_before")}
          <PicketTracker leadId={job.lead_id} manager={manager} />
          {renderStep("stain_after")}
          {renderStep("storage_end")}
          <p className="px-1 text-sm text-muted-foreground">
            {tr("Your hours fill in from your first and last photo of the day: storage unit to storage unit. Then tap Log my hours on My Schedule.")}
          </p>
          {neighborPanel}
        </>
      ) : pwMode ? (
        <>
          {/* No scope, stain, gallons, sides or checklists on a washing job:
              a before and an after for each service, then "I'm finished". */}
          {pwSecs.length ? (
            <section className="overflow-hidden rounded-2xl bg-gold/5 ring-2 ring-gold/50">
              <div className="flex items-center gap-3 bg-gradient-to-r from-stone-700 to-ink px-4 py-3 text-white">
                <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-white/20"><Waves className="h-5 w-5" /></span>
                <span>
                  <span className="block font-heading text-lg font-bold leading-tight">{tr("Pressure washing")}</span>
                  <span className="block text-sm text-white/85">{tr("A before and an after photo of each service")}</span>
                </span>
              </div>
              <div className="space-y-3.5 p-2 sm:p-3">{pwSecs.map((sec) => renderStep(sec.key))}</div>
            </section>
          ) : null}
          {almostPanel}
          {heardPanel}
          {/* Bleach on a washing job is logged, not taken off the stain
              shelf (Alan, 2026-10-19). */}
          <Panel icon={ClipboardCheck} accent={ACCENT.ink} {...fold("used")}
                 title={tr("End of job — what we actually used")}
                 sub={tr("Fill this in before you leave")}>
            <StatTile icon={Sparkles} label={tr("Gallons of bleach used")} accent={ACCENT.ink}
                      hint={job.pw_bleach_gallons ? tr("✓ Recorded") : tr("Logged for this job only, not the stain shelf")}>
              <Input key={job.pw_bleach_gallons} type="number" inputMode="decimal" step="0.5" placeholder={tr("Gallons")}
                     defaultValue={job.pw_bleach_gallons || ""}
                     className="h-10 text-base font-semibold tabular-nums"
                     onBlur={(e) => {
                       const v = parseFloat(e.target.value || "0");
                       if (v !== (job.pw_bleach_gallons || 0)) void patch({ pw_bleach_gallons: v });
                     }} />
            </StatTile>
          </Panel>
          {neighborPanel}
          <PwFinish job={job} blockers={blockers} choices={data.pw_finish_choices}
                    onFinish={async (how) => {
                      const r = await api.markCompanyCamDone(leadId, how);
                      setData((d) => (d ? { ...d, job: r.job, blockers: r.blockers } : d));
                      toast.success(tr("Finished. Alan's been told. Nice work!"));
                    }}
                    onUndo={async () => {
                      const r = await api.resetCompanyCamDone(leadId);
                      setData((d) => (d ? { ...d, job: r.job } : d));
                    }} />
        </>
      ) : (<>
      {/* The office's part first, then the cleaner's and the stainer's, each
          boxed together so each person sees their part as one (Alan, 2026-10-16). */}
      {!manager ? <p className="px-1 pt-1 text-sm font-bold uppercase tracking-[0.12em] text-muted-foreground">{tr("Do this, in order")}</p> : null}
      {renderStep("fence_scope")}
      {/* Brand-new or already clean fence (Alan, 2026-10-18): the office flips
          it; the crew then see no cleaning step and go straight to staining. */}
      {manager ? (
        <label className={cn("flex min-h-12 cursor-pointer items-start gap-3 rounded-2xl border p-3",
          job.no_cleaning ? "border-emerald-300 bg-emerald-50" : "border-border bg-card")}>
          <input type="checkbox" className="mt-1 h-5 w-5 accent-emerald-600" checked={!!job.no_cleaning}
                 onChange={(e) => void patch({ no_cleaning: e.target.checked })} />
          <span>
            <span className="block text-sm font-bold">{tr("This fence doesn't need cleaning")}</span>
            <span className="block text-sm text-muted-foreground">{tr("Brand new, or already clean. The crew skip the cleaning step and go straight to staining.")}</span>
          </span>
        </label>
      ) : null}
      {job.no_cleaning ? (
        <p className="flex items-start gap-2 rounded-2xl bg-emerald-50 px-3 py-3 text-sm font-semibold text-emerald-900 ring-1 ring-emerald-200">
          <CheckCircle2 className="mt-0.5 h-5 w-5 shrink-0" />
          {tr("No cleaning on this job. The fence is already clean: go straight to staining.")}
        </p>
      ) : (
        <RoleGroup who="cleaner">
          {renderStep("clean_before")}
          {renderStep("clean_after")}
        </RoleGroup>
      )}
      <RoleGroup who="stainer">
        {/* "What the cleaner cleaned" is off (Alan, 2026-11-02): the cleaner's
            photos are already right above. */}
        {renderStep("stain_before")}
        {renderStep("stain_after")}

      {almostPanel}

      {heardPanel}

      {/* What actually happened. The gap from the estimates is the number
          worth having — for pricing, and for the stain inventory. */}
      <Panel icon={ClipboardCheck} accent={ACCENT.ink} {...fold("used")}
             title={tr("End of job — what we actually used")}
             sub={tr("The crew fills this in before they leave")}>
        <div className="grid gap-2.5 sm:grid-cols-3">
          <StatTile icon={Droplets} label={tr("Gallons of stain used")} accent={ACCENT.cedar}
                    hint={job.stain_gallons_used ? tr("✓ Recorded") : isSpanish() ? `Se trajeron unos ${job.gallons_needed || "?"}` : `Brought about ${job.gallons_needed || "?"}`}>
            <Input type="number" inputMode="decimal" step="0.5" placeholder={tr("Gallons")}
                   defaultValue={job.stain_gallons_used || ""}
                   className="h-10 text-base font-semibold tabular-nums"
                   onBlur={(e) => {
                     const v = parseFloat(e.target.value || "0");
                     if (v !== job.stain_gallons_used) void patch({ stain_gallons_used: v });
                   }} />
          </StatTile>
          <StatTile icon={ShoppingCart} label={tr("Stain gallons bought today")} accent={ACCENT.gold}
                    hint={tr("Only what was picked up on the way, not what came off the shelf")}>
            <Input type="number" inputMode="decimal" step="0.5"
                   defaultValue={job.stain_gallons_bought || ""}
                   className="h-10 text-base font-semibold tabular-nums"
                   onBlur={(e) => {
                     const v = parseFloat(e.target.value || "0");
                     if (v !== job.stain_gallons_bought) void patch({ stain_gallons_bought: v });
                   }} />
          </StatTile>
          <StatTile icon={Sparkles} label={tr("Bleach gallons used")} accent={ACCENT.ink} hint={tr("The cleaner fills this in under After cleaning")}>
            <ReadValue>{job.bleach_gallons_used ? `${job.bleach_gallons_used} ${isSpanish() ? "galones" : "gallons"}` : tr("Not yet")}</ReadValue>
          </StatTile>
        </div>
        <Coverage sqft={job.sqft} gallons={job.stain_gallons_used} age={data.fence_age} stats={data.coverage}
                  stain={(data.stain_options || []).find((o) => o.id === job.final_stain_id)?.label} wood={job.wood_type} />
        {/* Bought something on the company card for this job? The receipt
            goes in here and the gallons go onto the shelf (Alan, 2026-10-19). */}
        {loggingReceipt ? (
          <div className="mt-3">
            <LogReceiptForm leadId={leadId}
                            stains={(data.stain_options || []).filter((o) => o.active).map((o) => ({ id: o.id, label: o.label }))}
                            onCancel={() => setLoggingReceipt(false)} onSaved={() => setLoggingReceipt(false)} />
          </div>
        ) : (
          <Button type="button" variant="outline" className="mt-3 h-11 w-full text-base" onClick={() => setLoggingReceipt(true)}>
            <Receipt className="mr-2 h-4 w-4" /> {tr("Bought stain, bleach or supplies? Log the receipt")}
          </Button>
        )}
      </Panel>

      </RoleGroup>

      {!manager ? <p className="px-1 pt-1 text-sm font-bold uppercase tracking-[0.12em] text-muted-foreground">{tr("Also")}</p> : null}
      {/* The job card (Alan, 2026-10-15): the real footage, the gallons the
          crew actually used, the package and the fence's age. Together they
          teach us what a gallon covers on each kind of fence. No price: the
          crew works from this screen. */}
      <Panel icon={Droplets} accent={ACCENT.walnut} {...fold("job")} title={tr("The job")}
             sub={tr("What we're doing and what to bring")}>
        <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-3">
          <StatTile icon={Ruler} label={tr("Square footage")} accent={ACCENT.walnut}
                    hint={!manager ? undefined : job.sqft_edited ? tr("✓ Set for this job") : tr("From the latest sent estimate. Pick one below or type it.")}>
            {manager ? (<>
            <Input key={job.sqft} type="number" inputMode="decimal" defaultValue={job.sqft || ""}
                   className="h-10 text-base font-semibold tabular-nums"
                   onBlur={(e) => {
                     const v = parseFloat(e.target.value || "0");
                     if (v !== job.sqft) void patch({ sqft: v });
                   }} />
            <FootageChoices sqft={job.sqft} estimates={data.estimate_options || []} measure={data.measure_options}
                            onPick={(v) => void patch({ sqft: v })} />
            {/* Double-check it (Alan, 2026-10-18): straight to the customer's
                Measure & capture (Google Earth, Street View for the height);
                the back arrow there comes right back here, and a new
                measurement shows up above as a choice. */}
            {/* The real measurement before the job (Alan, 2026-11-12): trace,
                pick the height, save. It never touches the estimate, and the
                job (and David) knows it's confirmed. */}
            {job.measure_confirmed_at ? (
              <p className="mt-2 rounded-lg bg-emerald-50 px-3 py-2 text-sm font-semibold text-emerald-800 ring-1 ring-emerald-200">
                ✓ Confirmed: {Math.round(job.measure_feet || 0)} ft × {job.measure_height || 0} ft
                <span className="block text-[13px] font-normal">by {job.measure_confirmed_by || "the office"}, {new Date(job.measure_confirmed_at).toLocaleDateString("en-US", { month: "short", day: "numeric" })}</span>
              </p>
            ) : (
              <p className="mt-2 rounded-lg bg-amber-50 px-3 py-2 text-sm font-semibold text-amber-900 ring-1 ring-amber-200">
                Not confirmed yet. Confirm the real measurement before the job.
              </p>
            )}
            <button type="button" onClick={() => setMeasuring(true)}
                    className="mt-2 inline-flex min-h-11 items-center gap-1.5 rounded-lg bg-primary px-3 text-sm font-semibold text-primary-foreground hover:bg-primary/90">
              <Ruler className="h-4 w-4" />{job.measure_confirmed_at ? tr("Re-confirm real measurement") : tr("Confirm real measurement")}
            </button>
            {measuring ? (
              <JobMeasureDialog leadId={leadId} estimateSides={data.estimate_sides || []} onClose={() => { setMeasuring(false); void load(); }} onDone={() => { setMeasuring(false); void load(); }} />
            ) : null}
            </>) : <ReadValue>{job.sqft ? `${Math.round(job.sqft).toLocaleString()} ${isSpanish() ? "pies²" : "sq ft"}` : tr("Not set yet")}</ReadValue>}
          </StatTile>

          <StatTile icon={Droplets} label={tr("Gallons of stain to bring")} accent={ACCENT.cedar}
                    hint={!manager ? undefined : job.gallons_edited
                      ? tr("Typed in by hand, not following the footage")
                      : `Square footage ÷ ${job.sqft_per_gallon}, rounded up${job.sqft_per_gallon === 175 ? " (solid stain goes further)" : ""}`}>
            {manager ? <div className="flex gap-1.5">
              <Input key={job.gallons_needed} type="number" inputMode="decimal" step="0.5" defaultValue={job.gallons_needed || ""}
                     className="h-10 text-base font-semibold tabular-nums"
                     onBlur={(e) => {
                       const v = parseFloat(e.target.value || "0");
                       if (v !== job.gallons_needed) void patch({ gallons_needed: v });
                     }} />
              {job.gallons_edited ? (
                <Button variant="outline" size="icon" className="h-10 w-10 shrink-0"
                        title={tr("Go back to following the square footage")}
                        onClick={() => void patch({ recalc_gallons: true })}>
                  <RotateCcw className="h-4 w-4" />
                </Button>
              ) : null}
            </div> : <ReadValue>{job.gallons_needed ? `${job.gallons_needed} ${isSpanish() ? "galones" : "gallons"}` : tr("Not set yet")}</ReadValue>}
          </StatTile>

          {job.no_cleaning ? null : (
          <StatTile icon={Sparkles} label={tr("Gallons of bleach to bring")} accent={ACCENT.ink}
                    hint={manager ? tr("For the cleaner. Your call for this job.") : tr("For the cleaner")}>
            {manager ? (
              <Input key={job.bleach_gallons_to_bring} type="number" inputMode="decimal" step="0.5" placeholder={tr("Gallons")}
                     defaultValue={job.bleach_gallons_to_bring || ""}
                     className="h-10 text-base font-semibold tabular-nums"
                     onBlur={(e) => {
                       const v = parseFloat(e.target.value || "0");
                       if (v !== (job.bleach_gallons_to_bring || 0)) void patch({ bleach_gallons_to_bring: v });
                     }} />
            ) : (
              <ReadValue>{job.bleach_gallons_to_bring ? `${job.bleach_gallons_to_bring} ${isSpanish() ? "galones" : "gallons"}`
                : data.bleach?.suggest ? `${data.bleach.suggest.gallons} ${isSpanish() ? "galones" : "gallons"}` : tr("Not set yet")}</ReadValue>
            )}
            <BleachLine stats={data.bleach} age={data.fence_age} set={job.bleach_gallons_to_bring || 0} manager={manager}
                        onUse={(g) => void patch({ bleach_gallons_to_bring: g })} />
          </StatTile>
          )}

          <StatTile icon={Package} label={tr("Package")} accent={ACCENT.bronze}
                    hint={!manager ? undefined : job.package ? tr("From what they paid the deposit on, or picked here") : tr("Tap the one they bought")}>
            {!manager ? <ReadValue>{job.package ? job.package[0].toUpperCase() + job.package.slice(1) : tr("Not set yet")}</ReadValue> : <div className="flex gap-1">
              {PACKAGES.map((p) => (
                <Button key={p} size="sm"
                        variant={job.package === p ? "default" : "outline"}
                        onClick={() => void patch({ package: job.package === p ? "" : p })}
                        className="h-10 flex-1 text-sm font-semibold capitalize">
                  {p}
                </Button>
              ))}
            </div>}
          </StatTile>

          <StatTile icon={Hourglass} label={tr("Age of the fence")} accent={ACCENT.gold}
                    hint={tr("From the estimate")}>
            <p className="flex h-10 items-center text-base font-semibold">{ageLabel(data.fence_age)}</p>
          </StatTile>

          <StatTile icon={Palette} label={tr("Stain they went with")} accent={ACCENT.cedar}
                    hint={tr("From Stain Inventory. Type to search.")}>
            {/* The crew can change it too: customers switch colours on site
                (Alan, 2026-10-19, Chris: Redwood → Cedar Naturaltone). */}
            <StainPicker options={data.stain_options || []} value={job.final_stain_id}
                         onPick={(id) => void patch({ final_stain_id: id })} onAdded={() => void load()} />
          </StatTile>
        </div>
        <WhatToBring job={job} stain={chosenStain} noCleaning={!!job.no_cleaning} />
      </Panel>

      {/* Repairs (Alan, 2026-10-15): the office counts them; the crew sees them
          only when there are some, without prices. */}
      <RepairsPanel job={job} manager={manager} fold={fold("repairs")} onPatch={(p) => void patch(p)} />

      {/* Repair counter (Alan, 2026-12-21, the HOA job): pickets, caps, rot
          boards and posts, marked / replaced. The office turns it on per job,
          the crew keeps the counts. */}
      <PicketTracker leadId={job.lead_id} manager={manager} />

      {/* Colour, per area. Drives what the cleaner has to settle on site. */}
      <Panel icon={Palette} accent={ACCENT.cedar} {...fold("color", !chosenStain)}
             title={tr("Stain colour")}
             sub={tr("What they chose, and where it goes")}>
        {/* One stain, picked once, always with brand and opacity: a colour
            name alone exists in other brands and opacities (Alan, 2026-10-15).
            Same field as "Stain they went with" in The job. */}
        <Field label={tr("What stain did they choose?")}
               hint={manager ? tr("Colour, brand and opacity, from Stain Inventory. Still deciding? Leave it and use the rows below.") : undefined}>
          <StainPicker options={data.stain_options || []} value={job.final_stain_id}
                       onPick={(id) => void patch({ final_stain_id: id })} onAdded={() => void load()} />
        </Field>

        {chosenStain ? (
          <div className="space-y-2 rounded-xl border border-cedar/30 bg-cedar/10 p-2.5">
            {(
              <p className="text-sm font-bold">{isSpanish() ? `¿${chosenStain} va en todos los lados del alcance de la cerca?` : `Does ${chosenStain} go on every side in the fence scope?`}</p>
            )}
            {(
              <div className="flex gap-1.5">
                {([["yes", tr("Yes, every side")], ["no", tr("No, some are different")]] as const).map(([v, label]) => (
                  <Button key={v} size="lg" variant={job.color_all_sides === v ? "default" : "outline"}
                          onClick={() => void patch({ color_all_sides: job.color_all_sides === v ? "" : v })}
                          className="h-auto min-h-11 flex-1 whitespace-normal py-2 text-sm font-semibold leading-tight">
                    {job.color_all_sides === v ? <Check className="mr-1 h-4 w-4" /> : null}{label}
                  </Button>
                ))}
              </div>
            )}
            {job.color_all_sides === "yes" ? (
              <p className="flex items-start gap-1.5 text-sm font-semibold text-emerald-800"><CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" /> {isSpanish() ? `${chosenStain} en todos los lados del alcance de la cerca. No hay nada más que decidir.` : `${chosenStain} on every side in the fence scope. Nothing else to settle.`}</p>
            ) : job.color_all_sides === "no" ? (
              <p className="text-sm text-muted-foreground">{tr("Add a row for each part that gets a different stain, and tap its sides.")}</p>
            ) : null}
          </div>
        ) : null}

        {!chosenStain || job.color_all_sides === "no" ? (
          <>
            {!chosenStain ? (
              <p className="text-sm leading-relaxed text-muted-foreground">
                {tr("Not settled yet? A row per part of the fence: where the customer is, and the stains they're between.")}
              </p>
            ) : null}
            <ColorPlan
              plan={job.color_plan}
              statuses={color_statuses}
              colorOptions={color_options}
              estimateSides={estimate_sides}
              scopePhoto={(photos.fence_scope || []).length > 0}
              onChange={(next) => void patch({ color_plan: next })}
            />
          </>
        ) : null}

        {cleaner_actions.length > 0 && !job.no_cleaning ? (
          <div className="overflow-hidden rounded-xl border border-gold/50 bg-gradient-to-br from-gold/10 to-gold/5">
            <p className="flex items-center gap-2 border-b border-gold/30 bg-gold/15 px-3 py-2 text-sm font-bold uppercase tracking-wide text-walnut">
              <Palette className="h-3.5 w-3.5" /> {tr("Cleaner, when you arrive")}
            </p>
            <ul className="space-y-1.5 p-3">
              {cleaner_actions.map((a) => (
                <li key={a} className="flex items-start gap-2 text-sm text-walnut">
                  <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-bronze" />
                  {a}
                </li>
              ))}
            </ul>
          </div>
        ) : null}

        {/* Shown once is enough (Alan, 2026-10-16): when the office already
            settled it with the customer, the crew is told not to show it again. */}
        {job.color_shown_at ? (
          <p className="flex items-start gap-1.5 rounded-xl bg-emerald-50 px-3 py-2.5 text-sm font-semibold text-emerald-800 ring-1 ring-emerald-200">
            <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" />
            {isSpanish() ? `Confirmado con el cliente por ${job.color_shown_by || "la oficina"}. No hace falta mostrárselo otra vez.` : `Confirmed with the customer by ${job.color_shown_by || "the office"}. No need to show it to them again.`}
          </p>
        ) : (
          <Button size="lg" variant="outline" className="h-auto min-h-11 w-full whitespace-normal py-2 sm:w-auto"
                  title={manager ? tr("You already settled the colour with them: the crew won't need to show it") : tr("Mark that you showed the customer the colour")}
                  onClick={async () => {
                    try {
                      const r = await api.markCompanyCamColorShown(leadId);
                      setData((d) => (d ? { ...d, job: r.job } : d));
                      toast.success(manager ? tr("Marked: the colour's confirmed, the crew won't show it") : tr("Logged: colour shown to the customer"));
                    } catch (e) { toast.error(errMessage(e, tr("Couldn't save"))); }
                  }}>
            <Palette className="mr-1.5 h-4 w-4" />
            {manager ? tr("Already confirmed with the customer (no need to show it)") : tr("I showed them the colour")}
          </Button>
        )}
      </Panel>

      {neighborPanel}
      {manager ? (<>
      {/* The last tap of the day (Alan, 2026-10-16): ticks "Job done" on
          the customer's journey and tells Alan the invoice can go. */}
      <Panel icon={CheckCircle2} accent={ACCENT.emerald}
             title={tr("Job done")}
             sub={tr("Tap this when you're finished and packing up")}>
        {job.completed_at ? (
          <div className="flex flex-wrap items-center gap-2 rounded-xl border border-emerald-300 bg-gradient-to-r from-emerald-50 to-teal-50 p-3">
            <span className="inline-flex items-center gap-1.5 text-base font-semibold text-emerald-900">
              <CheckCircle2 className="h-5 w-5" /> {tr("Job done")}
            </span>
            <span className="text-sm text-emerald-800">
              {new Date(job.completed_at).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })}
              {job.completed_by ? ` by ${job.completed_by}` : ""}
            </span>
            <Button variant="outline" size="sm" className="ml-auto h-9"
                    onClick={async () => {
                      if (!confirm(tr("Undo Job done? Only if it was tapped by mistake."))) return;
                      try {
                        const r = await api.resetCompanyCamDone(leadId);
                        setData((d) => (d ? { ...d, job: r.job } : d));
                      } catch (e) { toast.error(errMessage(e, tr("Couldn't undo"))); }
                    }}>
              <RotateCcw className="mr-1 h-3.5 w-3.5" /> {tr("Undo")}
            </Button>
          </div>
        ) : (
          <Button size="lg"
                  className="h-auto min-h-14 w-full whitespace-normal bg-gradient-to-r from-emerald-600 to-teal-600 py-3 text-lg font-bold hover:from-emerald-600 hover:to-teal-700"
                  onClick={() => void finishJob()}>
            <CheckCircle2 className="mr-2 h-6 w-6" /> {tr("Job done")}
          </Button>
        )}
      </Panel>
      </>) : null}
      </>)}
      {/* Always in reach (Alan, 2026-10-20): the last tap of the day, with
          what's still missing counted above it. Never a lock. */}
      {!manager && !pwMode ? (
        // Hidden when it has nothing to tap (no "I'm here" button any more).
        <div className="fixed inset-x-0 bottom-0 z-30 border-t border-gold/40 bg-ivory/95 p-3 pb-[max(env(safe-area-inset-bottom),12px)] backdrop-blur [&:not(:has(button,p))]:hidden">
          <div className="mx-auto max-w-3xl">
            {visits && visits.family !== "pw" ? (
              // Check-out replaces "I'm finished" (2026-11-02): each worker
              // leaves on their own; the last one finishing closes the job.
              <LeaveBar leadId={leadId} v={visits} job={job} task={visits.task || pickedTask} upload={upload} uploading={uploading}
                        pending={(sec, day) => queued.filter((q) => q.section === sec && localDay(q.takenAt) === (day || visits.today)).length}
                        onLeft={() => { reloadVisits(); void load(); }} />
            ) : job.completed_at ? (
              <p className="flex min-h-14 items-center justify-center gap-2 rounded-2xl bg-emerald-600 px-3 text-lg font-bold text-white">
                <CheckCircle2 className="h-6 w-6" /> {tr("Job done")} · {new Date(job.completed_at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}
              </p>
            ) : (
              <>
                <Button size="lg" onClick={() => void finishJob()}
                        className={cn("h-auto min-h-14 w-full whitespace-normal py-3 text-xl font-black text-white",
                          blockers.length ? "bg-ink/60 hover:bg-ink/70" : "bg-ink hover:bg-ink/90")}>
                  <CheckCircle2 className="mr-2 h-6 w-6" /> {tr("I'm finished")}
                </Button>
                {blockers.length ? (
                  <p className="mt-1 text-center text-sm font-semibold text-walnut">
                    {isSpanish() ? `Faltan ${blockers.length} cosa${blockers.length === 1 ? "" : "s"} arriba` : `${blockers.length} thing${blockers.length === 1 ? "" : "s"} still missing above`}
                  </p>
                ) : null}
              </>
            )}
          </div>
        </div>
      ) : null}
      {picking ? (
        <LibraryPicker leadId={leadId} section={picking} onClose={() => setPicking(null)} onAdded={() => void load()} />
      ) : null}
      {viewer && (photos[viewer.key] || []).length ? (
        <PhotoViewer leadId={leadId} photos={photos[viewer.key] || []} start={viewer.i} title={tr(viewer.title)} onClose={() => setViewer(null)} />
      ) : null}
    </div>
  );
}

/** Which washing services are on the job (Alan, 2026-10-19). The office
 *  ticks them; the crew sees the list. Folded away on a fence job until
 *  someone opens it, so it doesn't crowd the fence screen. */
// The washing notes also live in the job's briefing, under this line, so they
// save and reach the crew on any server version (Alan, 2026-10-21: "it still
// does not let me save").
const PW_NOTES_MARK = "Washing notes:";
function briefingNotes(briefing: string): Record<string, string> {
  const i = briefing.indexOf(PW_NOTES_MARK);
  if (i < 0) return {};
  const out: Record<string, string> = {};
  for (const line of briefing.slice(i + PW_NOTES_MARK.length).split("\n")) {
    const m = line.match(/^\s*[•-]?\s*([^:]+):\s*(.+)$/);
    if (m) out[m[1].trim().toLowerCase()] = m[2].trim();
  }
  return out;
}
function withBriefingNotes(briefing: string, rows: { label: string; note: string }[]): string {
  const i = briefing.indexOf(PW_NOTES_MARK);
  const head = (i < 0 ? briefing : briefing.slice(0, i)).trimEnd();
  const lines = rows.filter((r) => r.note.trim()).map((r) => `• ${r.label}: ${r.note.trim()}`);
  return lines.length ? `${head}${head ? "\n\n" : ""}${PW_NOTES_MARK}\n${lines.join("\n")}` : head;
}

function PwServicesPanel({ options, picked, notes, manager, pwMode, onItems, briefing, onBriefing }: {
  options: { key: string; label: string }[]; picked: string[]; notes: Record<string, string>; manager: boolean; pwMode: boolean;
  /** The whole list at once: what's picked, with a note each; a label not on the list is a typed service. */
  onItems: (items: { key?: string; label: string; note?: string }[]) => void;
  briefing: string; onBriefing: (next: string) => void;
}) {
  const [open, setOpen] = useState(pwMode || picked.length > 0);
  const [typed, setTyped] = useState("");
  const typedBox = useRef<HTMLInputElement>(null);
  // Notes are typed here and sent when the box loses focus, so one keystroke
  // doesn't become one save.
  const [draft, setDraft] = useState<Record<string, string>>({});
  const fromBrief = briefingNotes(briefing);
  const labelOf = (k: string) => options.find((o) => o.key === k)?.label || k;
  const names = picked.map((k) => ({ key: k, label: labelOf(k), note: notes[k] || fromBrief[labelOf(k).toLowerCase()] || "" }));
  const send = (keys: string[], over: Record<string, string> = {}) => {
    const rows = keys.map((k) => ({ key: k, label: labelOf(k), note: over[k] ?? draft[k] ?? names.find((n) => n.key === k)?.note ?? "" }));
    onItems(rows);
    const next = withBriefingNotes(briefing, rows);
    if (next !== briefing) onBriefing(next);
  };
  const addTyped = () => {
    const label = typed.trim().replace(/\s+/g, " ").slice(0, 60);
    if (!label) { typedBox.current?.focus(); return; }
    const known = options.find((o) => o.label.toLowerCase() === label.toLowerCase());
    setTyped("");
    if (known) { if (!picked.includes(known.key)) send([...picked, known.key]); return; }
    onItems([...names.map((n) => ({ key: n.key, label: n.label, note: draft[n.key] ?? n.note })), { label, note: "" }]);
  };
  return (
    <Panel icon={Waves} accent={ACCENT.walnut} title={tr("Pressure washing services")}
           sub={manager ? tr("Tick what the customer bought, add anything not on the list, and leave the crew a note per service.") : tr("What we're washing")}
           collapsed={manager && !open} onToggle={manager ? () => setOpen((o) => !o) : undefined}
           right={names.length ? <Pill accent={ACCENT.walnut}>{names.length}</Pill> : null}>
      {manager ? (
        <div className="space-y-3">
          <div className="grid gap-2 sm:grid-cols-2">
            {options.map((o) => {
              const on = picked.includes(o.key);
              return (
                <label key={o.key} className={cn("flex min-h-12 cursor-pointer items-center gap-3 rounded-xl border px-3 py-2 text-base font-semibold",
                  on ? "border-walnut bg-walnut/10 text-ink" : "border-border bg-card")}>
                  <input type="checkbox" className="h-5 w-5 shrink-0 accent-[#5A3A1C]" checked={on}
                         onChange={() => send(on ? picked.filter((k) => k !== o.key) : [...picked, o.key])} />
                  {o.label}
                </label>
              );
            })}
          </div>
          <div className="flex gap-2">
            <Input ref={typedBox} value={typed} onChange={(e) => setTyped(e.target.value)} placeholder={tr("Type something else, e.g. Back patio")} aria-label={tr("Add a service")}
                   onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); addTyped(); } }} className="h-11 min-w-0 flex-1 text-base" />
            <Button type="button" onClick={addTyped} className="h-11 shrink-0 bg-ink text-gold-light hover:bg-ink/90">{tr("Add a service")}</Button>
          </div>
          {names.length ? (
            <div className="space-y-1.5">
              {names.map((n) => (
                <label key={n.key} className="grid grid-cols-[minmax(0,9rem)_1fr] items-center gap-2 text-[15px]">
                  <span className="truncate font-semibold">{n.label}</span>
                  <Input value={draft[n.key] ?? n.note} maxLength={300} placeholder={tr("Note for the crew (optional)")}
                         onChange={(e) => setDraft((d) => ({ ...d, [n.key]: e.target.value }))}
                         onBlur={() => { if ((draft[n.key] ?? n.note) !== n.note) send(picked, { [n.key]: draft[n.key] ?? "" }); }}
                         className="h-11 text-base" />
                </label>
              ))}
              {/* One clear Save for the notes (Alan, 2026-10-21: "make the button saveable"). */}
              {(() => {
                const dirty = names.some((n) => (draft[n.key] ?? n.note) !== n.note);
                return (
                  <div className="flex items-center justify-end gap-3 pt-1">
                    {dirty ? <span className="text-sm font-semibold text-bronze">{tr("Notes not saved yet")}</span> : null}
                    <Button type="button" disabled={!dirty} onClick={() => send(picked)}
                            className="h-11 bg-ink px-5 text-gold-light hover:bg-ink/90 disabled:opacity-40">
                      {dirty ? tr("Save notes") : tr("Notes saved")}
                    </Button>
                  </div>
                );
              })()}
            </div>
          ) : null}
        </div>
      ) : names.length ? (
        <ul className="space-y-1.5">
          {names.map((o) => (
            <li key={o.key} className="rounded-xl bg-walnut/10 px-3 py-2 text-base font-semibold text-ink ring-1 ring-walnut/30">
              <span className="flex min-h-7 items-center gap-2"><Check className="h-4 w-4 shrink-0" /> {tr(o.label)}</span>
              {o.note ? <span className="block pl-6 text-[15px] font-medium text-walnut">{o.note}</span> : null}
            </li>
          ))}
        </ul>
      ) : (
        <p className="rounded-xl bg-amber-50 px-3 py-3 text-sm font-semibold text-amber-900 ring-1 ring-amber-200">
          {tr("The office hasn't picked the services yet. Call the office before you start.")}
        </p>
      )}
    </Panel>
  );
}

const PW_FINISH_FALLBACK: { key: PwFinishHow; label: string }[] = [
  { key: "home_happy", label: "Customer is home: I checked with them and they're happy" },
  { key: "called_sent_photos", label: "Customer isn't home: I called them and sent photos of everything" },
];

/** The last tap on a washing job (Alan, 2026-10-19). Before it counts, the
 *  crew says how the customer signed off: home and happy, or called and sent
 *  photos of everything. A comeback isn't paid extra, so it's said out loud. */
function PwFinish({ job, blockers, choices, onFinish, onUndo }: {
  job: CompanyCamJob; blockers: string[]; choices?: { key: PwFinishHow; label: string }[];
  onFinish: (how: PwFinishHow) => Promise<void>; onUndo: () => Promise<void>;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState<PwFinishHow | "">("");
  const list = choices?.length ? choices : PW_FINISH_FALLBACK;
  const finish = async (how: PwFinishHow) => {
    if (blockers.length && !confirm(isSpanish()
      ? `Todavía falta:\n\n• ${blockers.map(tr).join("\n• ")}\n\n¿Terminar de todos modos?`
      : `Still missing:\n\n• ${blockers.join("\n• ")}\n\nFinish anyway?`)) return;
    setBusy(how);
    try { await onFinish(how); setOpen(false); }
    catch (e) { toast.error(errMessage(e, tr("Couldn't save"))); }
    finally { setBusy(""); }
  };
  const said = list.find((c) => c.key === job.pw_finished_how)?.label;
  return (
    <Panel icon={CheckCircle2} accent={ACCENT.emerald} title={tr("I'm finished")}
           sub={tr("Tap this when every service is done and photographed")}>
      {job.completed_at ? (
        <div className="space-y-2 rounded-xl border border-emerald-300 bg-gradient-to-r from-emerald-50 to-teal-50 p-3">
          <p className="flex items-center gap-1.5 text-base font-semibold text-emerald-900">
            <CheckCircle2 className="h-5 w-5 shrink-0" /> {tr("Finished")}
            <span className="text-sm font-normal text-emerald-800">
              {new Date(job.completed_at).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })}
              {job.completed_by ? ` · ${job.completed_by}` : ""}
            </span>
          </p>
          {said ? <p className="text-sm text-emerald-900">{tr(said)}</p> : null}
          <Button variant="outline" size="lg" className="h-11"
                  onClick={async () => {
                    if (!confirm(tr("Undo \"I'm finished\"? Only if it was tapped by mistake."))) return;
                    try { await onUndo(); } catch (e) { toast.error(errMessage(e, tr("Couldn't undo"))); }
                  }}>
            <RotateCcw className="mr-1.5 h-4 w-4" /> {tr("Undo")}
          </Button>
        </div>
      ) : !open ? (
        <Button size="lg" onClick={() => setOpen(true)}
                className="h-auto min-h-14 w-full whitespace-normal bg-gradient-to-r from-emerald-600 to-teal-600 py-3 text-lg font-bold hover:from-emerald-600 hover:to-teal-700">
          <CheckCircle2 className="mr-2 h-6 w-6" /> {tr("I'm finished")}
        </Button>
      ) : (
        <div className="space-y-2">
          <p className="text-base font-bold">{tr("Before you leave, how did the customer sign off?")}</p>
          {list.map((c) => (
            <Button key={c.key} size="lg" variant="outline" disabled={!!busy} onClick={() => void finish(c.key)}
                    className="h-auto min-h-14 w-full justify-start whitespace-normal border-2 border-emerald-300 py-3 text-left text-base font-semibold leading-snug hover:bg-emerald-50">
              {busy === c.key ? <Loader2 className="mr-2 h-5 w-5 shrink-0 animate-spin" /> : <CheckCircle2 className="mr-2 h-5 w-5 shrink-0 text-emerald-700" />}
              {tr(c.label)}
            </Button>
          ))}
          <p className="flex items-start gap-1.5 rounded-xl bg-amber-50 px-3 py-2.5 text-sm font-semibold text-amber-900 ring-1 ring-amber-200">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" /> {tr("If we have to come back, it isn't paid extra.")}
          </p>
          <button type="button" onClick={() => setOpen(false)} className="min-h-11 px-1 text-sm font-semibold text-muted-foreground underline">{tr("Cancel")}</button>
        </div>
      )}
    </Panel>
  );
}

/** "6-15 years" reads as "6-15 years old"; nothing said reads as such. */
function ageLabel(v?: string) {
  const t = (v || "").trim();
  if (!t) return tr("They didn't say");
  if (/new/i.test(t)) return tr("Brand new");
  if (/not sure/i.test(t)) return tr("Not sure");
  if (isSpanish()) return t.replace(/\s*old$/i, "").replace(/years?/i, "años");
  return /old$/i.test(t) ? t : `${t} old`;
}

/** What a gallon covered on this job, next to our average overall and on
 *  fences this old. Each job with gallons recorded adds to the averages. */
/** What we've learned about bleach (Alan, 2026-10-19): sq ft one gallon
 *  cleans, and once there are enough cleanings, how much to bring. */
function BleachLine({ stats, age, set, manager, onUse }: {
  stats?: BleachStats; age?: string; set: number; manager: boolean; onUse: (g: number) => void;
}) {
  if (!stats) return null;
  const s = stats.suggest;
  if (!s) {
    return (
      <p className="mt-1.5 text-sm text-muted-foreground tabular-nums">
        {isSpanish() ? `Aprendiendo: ${stats.all_jobs} de ${stats.min_jobs} limpiezas con el cloro anotado.`
          : `Learning: ${stats.all_jobs} of ${stats.min_jobs} cleanings have their bleach recorded.`}
        {stats.all_avg ? (isSpanish() ? ` Hasta ahora ${stats.all_avg} pies² por galón.` : ` So far ${stats.all_avg} sq ft a gallon.`) : ""}
      </p>
    );
  }
  const where = s.basis === "age" ? ageLabel(age).toLowerCase() : (isSpanish() ? "todas las cercas" : "all fences");
  return (
    <div className="mt-1.5 text-sm tabular-nums">
      <p className="text-muted-foreground">
        {isSpanish() ? `Nuestro promedio (${where}, ${s.jobs} limpiezas): ${s.rate} pies² por galón → ${s.gallons} galones.`
          : `Our average (${where}, ${s.jobs} cleanings): ${s.rate} sq ft a gallon → ${s.gallons} gallons.`}
      </p>
      {manager && set !== s.gallons ? (
        <button type="button" onClick={() => onUse(s.gallons)}
                className="mt-1 inline-flex min-h-9 items-center rounded-lg px-2.5 text-sm font-semibold text-primary ring-1 ring-primary/30 hover:bg-primary/10">
          Use {s.gallons} gallons
        </button>
      ) : null}
    </div>
  );
}

function Coverage({ sqft, gallons, age, stats, stain, wood }: {
  sqft: number; gallons: number; age?: string; stats?: CoverageStats; stain?: string; wood?: string;
}) {
  const rate = sqft > 0 && gallons > 0 ? Math.round(sqft / gallons) : null;
  return (
    <div className="mt-2.5 rounded-xl bg-muted/50 px-3 py-2.5 text-sm">
      {rate ? (
        <p><b className="tabular-nums">{isSpanish() ? `${Math.round(sqft).toLocaleString()} pies² ÷ ${gallons} galones = ${rate} pies² por galón` : `${Math.round(sqft).toLocaleString()} sq ft ÷ ${gallons} gallons = ${rate} sq ft a gallon`}</b> {tr("on this job.")}</p>
      ) : (
        <p className="text-muted-foreground">{tr("Put in the square footage and the gallons used, and this shows how far a gallon went.")}</p>
      )}
      {stain && stats?.match_jobs ? (
        <p className="mt-0.5 text-sm font-semibold tabular-nums">
          {stain}{wood ? `, ${tr(wood[0].toUpperCase() + wood.slice(1)).toLowerCase()}` : ""}, {ageLabel(age).toLowerCase()}: {isSpanish() ? `${stats.match_avg} pies² por galón en ${stats.match_jobs} ${stats.match_jobs === 1 ? "trabajo" : "trabajos"}` : `${stats.match_avg} sq ft a gallon over ${stats.match_jobs} ${stats.match_jobs === 1 ? "job" : "jobs"}`}
        </p>
      ) : null}
      {!stain && rate ? <p className="mt-0.5 text-sm text-amber-700">{tr("Pick the stain they went with in The job, so this counts in the coverage file.")}</p> : null}
      {stats && stats.all_jobs > 0 ? (
        <p className="mt-0.5 text-sm text-muted-foreground tabular-nums">
          {isSpanish() ? `Nuestro promedio: ${stats.all_avg} pies² por galón en ${stats.all_jobs} ${stats.all_jobs === 1 ? "trabajo" : "trabajos"}` : `Our average: ${stats.all_avg} sq ft a gallon over ${stats.all_jobs} ${stats.all_jobs === 1 ? "job" : "jobs"}`}
          {age && stats.age_jobs > 0 ? (isSpanish() ? ` · en cercas de ${ageLabel(age).toLowerCase()}: ${stats.age_avg} (${stats.age_jobs} ${stats.age_jobs === 1 ? "trabajo" : "trabajos"})` : ` · on ${ageLabel(age).toLowerCase()} fences: ${stats.age_avg} (${stats.age_jobs} ${stats.age_jobs === 1 ? "job" : "jobs"})`) : ""}
        </p>
      ) : null}
    </div>
  );
}

/** Every picture we already hold for this customer, to drop into a section
 *  instead of taking a new one (Alan, 2026-10-15: "pull them all"). */
function LibraryPicker({ leadId, section, onClose, onAdded }: {
  leadId: string; section: string; onClose: () => void; onAdded: () => void;
}) {
  const [items, setItems] = useState<{ key: string; label: string; group: string }[] | null>(null);
  const [added, setAdded] = useState<string[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  useEffect(() => {
    api.getCompanyCamLibrary(leadId).then(setItems).catch(() => setItems([]));
  }, [leadId]);
  const add = async (key: string) => {
    setBusy(key);
    try {
      await api.addCompanyCamFromLibrary(leadId, key, section);
      setAdded((a) => [...a, key]);
      onAdded();
      toast.success(tr("Added"));
    } catch (e) { toast.error(errMessage(e, tr("Couldn't add it"))); }
    finally { setBusy(null); }
  };
  const groups = [...new Set((items || []).map((i) => i.group))];
  return (
    <div className="fixed inset-0 z-50 flex items-end justify-center bg-black/60 sm:items-center" onClick={onClose}>
      <div className="max-h-[88vh] w-full max-w-2xl overflow-y-auto rounded-t-2xl bg-background p-4 shadow-2xl sm:rounded-2xl" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center justify-between gap-2">
          <p className="font-heading text-lg font-bold">{tr("Pick from our photos")}</p>
          <button type="button" onClick={onClose} className="rounded-full p-2 hover:bg-muted" aria-label={tr("Close")}><X className="h-5 w-5" /></button>
        </div>
        <p className="text-sm text-muted-foreground">{tr("Tap a picture to add it. Tap as many as you want.")}</p>
        {items === null ? (
          <p className="flex items-center gap-2 py-8 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" /> {tr("Loading…")}</p>
        ) : !items.length ? (
          <p className="py-8 text-center text-sm text-muted-foreground">No pictures on file for this customer yet. Draw the fence scope or use Measure &amp; capture first.</p>
        ) : groups.map((g) => (
          <div key={g} className="mt-3">
            <p className="text-sm font-bold uppercase tracking-wide text-muted-foreground">{g}</p>
            <div className="mt-1.5 grid grid-cols-2 gap-2 sm:grid-cols-3">
              {items.filter((i) => i.group === g).map((i) => (
                <LibraryThumb key={i.key} leadId={leadId} item={i} added={added.includes(i.key)} busy={busy === i.key} onPick={() => void add(i.key)} />
              ))}
            </div>
          </div>
        ))}
        <Button size="lg" className="mt-4 h-11 w-full" onClick={onClose}>{tr("Done")}</Button>
      </div>
    </div>
  );
}

/** The time on every photo (Alan, 2026-10-20: "so I can see when they
 *  arrived at the job"). When it went up much later than it was taken (a
 *  gallery pick, a weak signal), both times show, the upload in amber. */
/** YYYY-MM-DD on the phone's clock; a photo with no time counts as today. */
function localDay(iso: string) {
  const d = iso ? new Date(iso) : new Date();
  return (Number.isNaN(d.getTime()) ? new Date() : d).toLocaleDateString("en-CA");
}

function PhotoStamp({ photo }: { photo: CompanyCamPhoto }) {
  const taken = photo.taken_at || photo.uploaded_at;
  const text = stampText(taken);
  if (!text) return null;
  const late = photo.uploaded_at && taken
    && new Date(photo.uploaded_at).getTime() - new Date(taken).getTime() > 30 * 60_000;
  return (
    <span className="absolute inset-x-0 bottom-0 flex flex-wrap items-center justify-end gap-x-2 bg-black/65 px-2 py-1 text-sm font-bold tabular-nums text-white">
      <span>🕒 {text}</span>
      {photo.time_typed ? <span className="font-semibold text-amber-300">{tr("typed")}</span> : null}
      {late ? <span className="font-semibold text-amber-300">{tr("sent")} {stampText(photo.uploaded_at)}</span> : null}
    </span>
  );
}

function LibraryThumb({ leadId, item, added, busy, onPick }: {
  leadId: string; item: { key: string; label: string }; added: boolean; busy: boolean; onPick: () => void;
}) {
  const [src, setSrc] = useState<string | null>(null);
  useEffect(() => {
    let url: string | null = null;
    let live = true;
    api.fetchCompanyCamLibraryImage(leadId, item.key).then((u) => { url = u; if (live) setSrc(u); });
    return () => { live = false; if (url) URL.revokeObjectURL(url); };
  }, [leadId, item.key]);
  return (
    <button type="button" onClick={onPick} disabled={busy}
            className={cn("relative overflow-hidden rounded-xl text-left ring-2 transition active:scale-[0.98]", added ? "ring-emerald-500" : "ring-border hover:ring-violet-400")}>
      <span className="block aspect-[4/3] bg-muted">
        {src ? <img src={src} alt="" className="h-full w-full object-cover" /> : <span className="flex h-full items-center justify-center"><Loader2 className="h-5 w-5 animate-spin text-muted-foreground" /></span>}
      </span>
      <span className="block px-2 py-1.5 text-sm font-semibold">{tr(item.label)}</span>
      {added || busy ? (
        <span className="absolute right-1.5 top-1.5 flex h-7 w-7 items-center justify-center rounded-full bg-emerald-600 text-white shadow">
          {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Check className="h-4 w-4" />}
        </span>
      ) : null}
    </button>
  );
}

const HEIGHTS = [4, 5, 6, 6.5, 7, 8, 10];

/** Where the job's footage can come from (Alan, 2026-10-15): each estimate,
 *  sent or only saved, and the Measure & capture feet × a height he taps. */
function FootageChoices({ sqft, estimates, measure, onPick }: {
  sqft: number;
  estimates: { id: string; sent: boolean; when: string; sqft: number; linear_feet: number | null; height: string }[];
  measure?: { captures: { id: string; label: string; linear_feet: number }[]; height_ft: number };
  onPick: (sqft: number) => void;
}) {
  const [height, setHeight] = useState(measure?.height_ft || 6);
  const captures = measure?.captures || [];
  const totalFt = captures.reduce((t, c) => t + c.linear_feet, 0);
  const chip = (on: boolean) => cn("min-h-10 rounded-full px-3 py-2 text-left text-sm font-semibold tabular-nums ring-1",
    on ? "bg-blue-600 text-white ring-blue-600" : "bg-background ring-border hover:bg-muted");
  const day = (iso: string) => (iso ? new Date(iso).toLocaleDateString([], { month: "short", day: "numeric" }) : "");
  const n = estimates.length;
  // Only sent estimates get a number, oldest first: the customer saw 1, 2, 3.
  const sentNo: Record<string, number> = {};
  estimates.filter((o) => o.sent).reverse().forEach((o, i) => { sentNo[o.id] = i + 1; });
  return (
    <div className="mt-1.5 space-y-1.5">
      {n ? (
        <div className="flex flex-wrap gap-1">
          {estimates.map((o, i) => (
            <button key={o.id} type="button" onClick={() => onPick(o.sqft)} className={chip(Math.round(sqft) === o.sqft)}
                    title={o.linear_feet ? `${o.linear_feet} ft × ${o.height}` : undefined}>
              {o.sent ? `Estimate ${sentNo[o.id]} · sent ${day(o.when)}` : `Not sent · saved ${day(o.when)}`} · {o.sqft.toLocaleString()} sq ft{i === 0 ? " · newest" : ""}
            </button>
          ))}
        </div>
      ) : null}
      {captures.length ? (
        <div className="rounded-lg bg-muted/50 p-1.5">
          <p className="text-sm font-bold uppercase tracking-wide text-muted-foreground">Measure &amp; capture × fence height</p>
          <div className="mt-1 flex flex-wrap items-center gap-1">
            {HEIGHTS.map((h) => (
              <button key={h} type="button" onClick={() => setHeight(h)}
                      className={cn("h-10 min-w-12 rounded-lg px-3 text-sm font-bold ring-1", height === h ? "bg-foreground text-background ring-foreground" : "bg-background ring-border")}>
                {h} ft
              </button>
            ))}
          </div>
          <div className="mt-1 flex flex-wrap gap-1">
            {captures.map((c) => {
              const v = Math.round(c.linear_feet * height);
              return (
                <button key={c.id} type="button" onClick={() => onPick(v)} className={chip(Math.round(sqft) === v)}>
                  {tr(c.label)} · {c.linear_feet} ft × {height} ft = {v.toLocaleString()} sq ft
                </button>
              );
            })}
            {captures.length > 1 ? (
              <button type="button" onClick={() => onPick(Math.round(totalFt * height))} className={chip(Math.round(sqft) === Math.round(totalFt * height))}>
                All photos · {totalFt} ft × {height} ft = {Math.round(totalFt * height).toLocaleString()} sq ft
              </button>
            ) : null}
          </div>
        </div>
      ) : null}
    </div>
  );
}

/** A number the crew reads but doesn't change (employee view). */
function ReadValue({ children }: { children: React.ReactNode }) {
  return <p className="flex h-10 items-center text-base font-semibold tabular-nums">{children}</p>;
}

/** Search Stain Inventory and pick the stain they went with. */
function StainPicker({ options, value, onPick, onAdded }: { options: StainOption[]; value: string; onPick: (id: string) => void; onAdded?: () => void }) {
  const [q, setQ] = useState("");
  const [open, setOpen] = useState(false);
  // A stain we've never used (Alan, 2026-10-16: "Whiteout"): add it to Stain
  // Inventory right here, with its brand and opacity, then it's picked.
  const [adding, setAdding] = useState<{ name: string; brand: string; finish: string } | null>(null);
  const [saving, setSaving] = useState(false);
  const brands = [...new Set(options.map((o) => o.brand).filter(Boolean))].sort();
  const addNew = async () => {
    if (!adding) return;
    if (!adding.name.trim() || !adding.brand.trim() || !adding.finish) { toast.error(tr("Fill in the name, brand and opacity")); return; }
    setSaving(true);
    try {
      const made = await api.createStain({ brand: adding.brand.trim(), finish_type: adding.finish, color_name: adding.name.trim(), gallons: 0, note: "Added from Company Cam" });
      onPick(made.id);
      onAdded?.();
      toast.success(isSpanish() ? `${made.color_name} agregado al inventario de tintes` : `${made.color_name} added to Stain Inventory`);
      setAdding(null); setOpen(false);
    } catch (e) { toast.error(errMessage(e, tr("Couldn't add the stain"))); }
    finally { setSaving(false); }
  };
  const picked = options.find((o) => o.id === value);
  const words = q.toLowerCase().split(/\s+/).filter(Boolean);
  const hits = options.filter((o) => words.every((w) => o.label.toLowerCase().includes(w))).slice(0, 40);
  if (!open) {
    return (
      <button type="button" onClick={() => { setOpen(true); setQ(""); }}
              className={cn("flex h-10 w-full items-center justify-between gap-2 rounded-lg border px-3 text-left text-sm font-semibold",
                picked ? "border-input bg-background" : "border-dashed border-input bg-muted/30 text-muted-foreground")}>
        <span className="truncate">{picked ? picked.label : tr("Pick the stain…")}</span>
        <Search className="h-4 w-4 shrink-0 text-muted-foreground" />
      </button>
    );
  }
  return (
    <div className="space-y-1">
      <Input autoFocus value={q} onChange={(e) => setQ(e.target.value)} placeholder={tr("October Brown, Valspar, solid…")} className="h-10 text-base sm:text-sm"
             onKeyDown={(e) => { if (e.key === "Escape") setOpen(false); }} />
      <div className="max-h-56 overflow-y-auto rounded-lg border border-border bg-background">
        {hits.length ? hits.map((o) => (
          <button key={o.id} type="button" onClick={() => { onPick(o.id); setOpen(false); }}
                  className={cn("flex w-full items-center gap-2 border-b border-border px-3 py-2 text-left text-sm last:border-b-0 hover:bg-muted", o.id === value && "bg-muted font-semibold")}>
            {o.id === value ? <Check className="h-3.5 w-3.5 shrink-0" /> : null}
            <span className="truncate">{tr(o.label)}</span>
            {!o.active ? <span className="ml-auto shrink-0 text-sm text-muted-foreground">{tr("off the shelf")}</span> : null}
          </button>
        )) : <p className="px-3 py-2 text-sm text-muted-foreground">{tr("No stain matches.")}</p>}
      </div>
      {adding ? (
        <div className="space-y-2 rounded-lg border border-fuchsia-200 bg-fuchsia-50/50 p-2.5">
          <p className="text-sm font-bold">{tr("New stain for Stain Inventory")}</p>
          <Input value={adding.name} onChange={(e) => setAdding({ ...adding, name: e.target.value })} placeholder={tr("Stain name, e.g. Whiteout")} className="h-10 text-base sm:text-sm" />
          <Input value={adding.brand} onChange={(e) => setAdding({ ...adding, brand: e.target.value })} placeholder={tr("Brand, e.g. Valspar")} list="cc-brands" className="h-10 text-base sm:text-sm" />
          <datalist id="cc-brands">{brands.map((b) => <option key={b} value={b} />)}</datalist>
          <div className="flex flex-wrap gap-1">
            {STAIN_FINISH_TYPES.map((f) => (
              <button key={f.value} type="button" onClick={() => setAdding({ ...adding, finish: f.value })}
                      className={cn("min-h-10 rounded-lg px-3 text-sm font-semibold ring-1", adding.finish === f.value ? "bg-foreground text-background ring-foreground" : "bg-background ring-border")}>
                {tr(f.label)}
              </button>
            ))}
          </div>
          <div className="flex gap-2">
            <Button size="lg" className="h-11 flex-1" disabled={saving} onClick={() => void addNew()}>
              {saving ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <Plus className="mr-1.5 h-4 w-4" />} Add and pick it
            </Button>
            <Button size="lg" variant="outline" className="h-11" onClick={() => setAdding(null)}>{tr("Cancel")}</Button>
          </div>
        </div>
      ) : (
        <Button variant="outline" size="lg" className="h-11 w-full border-dashed"
                onClick={() => setAdding({ name: q.trim().replace(/\b\w/g, (c) => c.toUpperCase()), brand: "", finish: "" })}>
          <Plus className="mr-1.5 h-4 w-4" /> {q.trim() && !hits.length ? (isSpanish() ? `Agregar "${q.trim()}" como tinte nuevo` : `Add "${q.trim()}" as a new stain`) : tr("Add a stain we've never used")}
        </Button>
      )}
      <div className="flex justify-between">
        {value ? <button type="button" onClick={() => { onPick(""); setOpen(false); }} className="min-h-10 px-1 text-sm font-semibold text-muted-foreground underline">{tr("Clear")}</button> : <span />}
        <button type="button" onClick={() => setOpen(false)} className="min-h-10 px-1 text-sm font-semibold text-muted-foreground underline">{tr("Cancel")}</button>
      </div>
    </div>
  );
}

/** Customer home: walk it with them. Not home: copy the text into your own
 *  phone and send it yourself, then say so. */
function AlmostDone({ text, defaultText, onText, phone, blocked, onMark }: {
  text: string; defaultText: string; onText: (t: string) => void; phone: string; blocked: boolean;
  onMark: (how: "walked" | "texted") => void;
}) {
  const [mode, setMode] = useState<"" | "text">("");
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try { await navigator.clipboard.writeText(text); setCopied(true); toast.success(tr("Copied. Paste it into your text to the customer.")); }
    catch { toast.error(tr("Couldn't copy. Press and hold the text to copy it.")); }
  };
  const sms = phone ? `sms:${phone}${/iPhone|iPad|Mac/.test(navigator.userAgent) ? "&" : "?"}body=${encodeURIComponent(text)}` : "";
  if (!mode) {
    return (
      <div className="grid gap-2 sm:grid-cols-2">
        <Button size="lg" className="h-auto min-h-14 flex-col gap-0.5 bg-gradient-to-r from-emerald-600 to-teal-600 py-2.5 text-base font-semibold hover:from-emerald-600 hover:to-teal-700"
                onClick={() => onMark("walked")}>
          <span className="flex items-center gap-1.5"><Users className="h-4 w-4" /> {tr("The customer's home")}</span>
          <span className="text-sm font-normal opacity-90">{tr("I'll walk the fence with them in person")}</span>
        </Button>
        <Button size="lg" variant="outline" className="h-auto min-h-14 flex-col gap-0.5 py-2.5 text-base font-semibold"
                disabled={blocked} onClick={() => setMode("text")}>
          <span className="flex items-center gap-1.5"><MessageSquare className="h-4 w-4" /> {tr("They're not home")}</span>
          <span className="text-sm font-normal text-muted-foreground">{tr("I'll text them from my phone")}</span>
        </Button>
      </div>
    );
  }
  return (
    <div className="space-y-2">
      <p className="text-sm font-semibold">{isSpanish() ? `Copia esto y mándaselo al cliente por mensaje desde tu teléfono${phone ? ` (${phone})` : ""}. Puedes cambiar las palabras primero.` : `Copy this and text it to the customer from your phone${phone ? ` (${phone})` : ""}. You can change the words first.`}</p>
      <textarea value={text} onChange={(e) => onText(e.target.value)} rows={8}
                className="w-full resize-y rounded-xl border border-input bg-background px-3 py-2.5 text-base leading-relaxed shadow-sm outline-none focus:border-ring focus:ring-3 focus:ring-ring/30" />
      <div className="grid gap-2 sm:grid-cols-2">
        <Button size="lg" className="h-12 text-base font-semibold" onClick={() => void copy()}>
          {copied ? <Check className="mr-1.5 h-4 w-4" /> : null}{copied ? tr("Copied") : tr("1. Copy the text")}
        </Button>
        {sms ? (
          <a href={sms} className="inline-flex h-12 items-center justify-center rounded-md border border-input bg-background text-base font-semibold hover:bg-muted">
            <Phone className="mr-1.5 h-4 w-4" /> {tr("Or open my texts with it filled in")}
          </a>
        ) : null}
      </div>
      <Button size="lg" className="h-12 w-full bg-gradient-to-r from-cyan-600 to-sky-600 text-base font-semibold hover:from-cyan-600 hover:to-sky-700"
              onClick={() => onMark("texted")}>
        <CheckCircle2 className="mr-1.5 h-4 w-4" /> 2. I sent it
      </Button>
      <div className="flex justify-between">
        <button type="button" onClick={() => setMode("")} className="min-h-10 px-1 text-sm font-semibold text-muted-foreground underline">{tr("Back")}</button>
        {text !== defaultText ? <button type="button" onClick={() => onText(defaultText)} className="min-h-10 px-1 text-sm font-semibold text-muted-foreground underline">{tr("Reset wording")}</button> : null}
      </div>
    </div>
  );
}

type Repairs = { counts: Record<string, number>; picket_type: string; post_type: string; prices?: Record<string, number>; mode?: string };
const NO_REPAIRS: Repairs = { counts: {}, picket_type: "pine", post_type: "post6" };
const REPAIR_KEYS = ["pickets", "rotboard", "cap", "rail", "posts"] as const;

function hasRepairs(job: CompanyCamJob) {
  return Object.values(job.repairs?.counts || {}).some((n) => n > 0) || !!(job.repair_notes || "").trim();
}

/** The live price list for one repair, by its count key. Always the plain
 *  list price: no new-customer +10% on repairs (Alan, 2026-11-11). */
function listPrice(key: string, r: Repairs): number {
  return key === "pickets" ? (PICKETS.find((p) => p.key === r.picket_type) || PICKETS[0]).price
    : key === "posts" ? (POSTS.find((p) => p.key === r.post_type) || POSTS[0]).price
    : PARTS.find((p) => p.key === key)?.price ?? 0;
}
/** The price each that was agreed, or the list. */
const priceOf = (key: string, r: Repairs) => r.prices?.[key] || listPrice(key, r);

/** Each counted repair as a line with its price each (agreed or list). */
function priceLines(r: Repairs): { key: string; n: number; what: string; price: number }[] {
  const picket = PICKETS.find((p) => p.key === r.picket_type) || PICKETS[0];
  const post = POSTS.find((p) => p.key === r.post_type) || POSTS[0];
  const c = r.counts || {};
  const es = isSpanish();
  return [
    { key: "pickets", n: c.pickets || 0, what: es ? `tabla de ${tr(picket.label).toLowerCase()}` : `${picket.label.toLowerCase()} picket` },
    ...PARTS.map((p) => ({ key: p.key, n: c[p.key] || 0, what: tr(p.label).toLowerCase() })),
    { key: "posts", n: c.posts || 0, what: es ? `poste (${tr(post.label)})` : `post (${tr(post.label)})` },
  ].filter((l) => l.n > 0).map((l) => ({ ...l, price: priceOf(l.key, r) }));
}
const linesTotal = (lines: { n: number; price: number }[]) => Math.round(lines.reduce((t, l) => t + l.n * l.price, 0) * 100) / 100;
const usd = (n: number) => formatCurrency(n).replace(".00", "");

/** The crew's count replaces the office's plan once the customer says yes. */
const finalCount = (job: CompanyCamJob): Repairs | null =>
  job.extras_confirmed_at && job.extras?.mode === "final" ? job.extras : null;

/** "15 pine pickets", "2 rot boards", "1 post (7 ft fence)": the crew's
 *  words, no prices. */
function repairWords(r: Repairs): string[] {
  const c = r.counts || {};
  const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;
  const wood = (PICKETS.find((p) => p.key === r.picket_type) || PICKETS[0]).label.toLowerCase();
  const post = (POSTS.find((p) => p.key === r.post_type) || POSTS[0]).label;
  const out: string[] = [];
  const es = isSpanish();
  const woodEs = tr(wood[0].toUpperCase() + wood.slice(1)).toLowerCase();
  if (c.pickets) out.push(es ? plural(c.pickets, `tabla de ${woodEs}`, `tablas de ${woodEs}`) : plural(c.pickets, `${wood} picket`, `${wood} pickets`));
  if (c.rotboard) out.push(plural(c.rotboard, tr("rot board"), tr("rot boards")));
  if (c.cap) out.push(es ? plural(c.cap, "tapa", "tapas") : plural(c.cap, "cap", "caps"));
  if (c.rail) out.push(es ? plural(c.rail, "riel", "rieles") : plural(c.rail, "rail", "rails"));
  if (c.posts) out.push(`${es ? plural(c.posts, "poste", "postes") : plural(c.posts, "post", "posts")} (${tr(post)})`);
  return out;
}

/** What every stainer loads on every job, on top of the job's own list. */
const STAINER_ALWAYS: [string, string][] = [
  ["Tape", "Cinta"],
  ["A drill, to take the hinges off the gates", "Un taladro, para quitar las bisagras de las puertas"],
  ["Microfiber towels, to wipe stain off cars, windows, the house or anything else right away",
   "Toallas de microfibra, para limpiar el tinte de carros, ventanas, la casa o cualquier cosa enseguida"],
  ["A wire brush", "Un cepillo de alambre"],
];

/** What each person loads before driving out, split by who (Alan,
 *  2026-10-16). The cleaner: bleach, and spray paint when there are pickets
 *  to mark. The stainer: stain, every picket (planned + agreed on site), four
 *  screw nails a picket, a saw, and the office's repair note. */
function WhatToBring({ job, stain, noCleaning = false }: { job: CompanyCamJob; stain: string; noCleaning?: boolean }) {
  const fin = finalCount(job);
  const planned = fin || job.repairs || NO_REPAIRS;
  const extras: Repairs = !fin && job.extras_confirmed_at ? (job.extras || NO_REPAIRS) : NO_REPAIRS;
  const sum: Repairs = { ...planned, counts: Object.fromEntries(["pickets", "rotboard", "cap", "rail", "posts"].map((k) => [k, (planned.counts[k] || 0) + (extras.counts[k] || 0)])) };
  const pickets = sum.counts.pickets || 0;
  const cleaner = noCleaning ? [] : [
    job.bleach_gallons_to_bring ? (isSpanish() ? `${job.bleach_gallons_to_bring} galones de cloro` : `${job.bleach_gallons_to_bring} gallons of bleach`) : "",
    planned.counts.pickets ? tr("Spray paint, to mark the pickets with the customer") : "",
    // Rocks and dirt piled against the boards (Alan, 2026-10-25): pull them
    // back before washing so the bottom gets clean and the stain reaches it.
    isSpanish()
      ? "Un rastrillo de metal (o una pala plana) para jalar las piedras y la tierra del pie de la cerca. De la bodega, o cómpralo en Lowe's"
      : "A metal bow rake (or a flat shovel) to pull rocks and dirt back from the bottom of the fence. From the storage unit, or buy one at Lowe's",
  ].filter(Boolean);
  const stainer = [
    job.gallons_needed ? (isSpanish() ? `${job.gallons_needed} galones de ${stain || "tinte (color sin elegir todavía)"}` : `${job.gallons_needed} gallons of ${stain || "stain (colour not picked yet)"}`) : "",
    ...repairWords(sum).map((w, i) => (i === 0 && pickets
      ? `${w}${job.picket_ft ? (isSpanish() ? ` de ${job.picket_ft} pies` : `, ${job.picket_ft} ft long`) : (isSpanish() ? " (largo sin medir: pregunta al limpiador)" : " (length not measured yet: ask the cleaner)")}${extras.counts.pickets ? (isSpanish() ? ` (${planned.counts.pickets || 0} planeadas + ${extras.counts.pickets} agregadas en el lugar)` : ` (${planned.counts.pickets || 0} planned + ${extras.counts.pickets} added on site)`) : ""}`
      : w)),
    pickets ? (isSpanish() ? `${pickets * 4} clavos de tornillo (4 por tabla)` : `${pickets * 4} screw nails (4 a picket)`) : "",
    pickets || sum.counts.rotboard || sum.counts.cap || sum.counts.rail ? tr("A saw, to cut pickets and boards to size") : "",
    // Every staining job, the things the crew kept forgetting (Alan, 2026-11-14:
    // stain landed on a car at John Clark's with nothing to wipe it off).
    ...STAINER_ALWAYS.map(([en, es]) => (isSpanish() ? es : en)),
  ].filter(Boolean);
  if (!cleaner.length && !stainer.length) return null;
  const list = (title: string, items: string[], tone: string, Icon: typeof Sparkles, extra?: React.ReactNode) => (
    <div className={cn("rounded-xl border px-3 py-2.5", tone)}>
      <p className="flex items-center gap-1.5 text-sm font-bold uppercase tracking-wide"><Icon className="h-3.5 w-3.5" /> {title}</p>
      {items.length ? (
        <ul className="mt-1 space-y-0.5 text-sm font-semibold">
          {items.map((t) => <li key={t} className="flex items-start gap-1.5"><Check className="mt-0.5 h-3.5 w-3.5 shrink-0" />{t}</li>)}
        </ul>
      ) : <p className="mt-1 text-sm text-muted-foreground">{tr("Nothing set yet.")}</p>}
      {extra}
    </div>
  );
  return (
    <div className="mt-2.5 grid gap-2 sm:grid-cols-2">
      {noCleaning ? null : list(tr("The cleaner brings"), cleaner, "border-sky-200 bg-sky-50/60 text-sky-950", Sparkles)}
      {list(tr("The stainer brings"), stainer, "border-emerald-200 bg-emerald-50/60 text-emerald-950", Paintbrush, <>
        {pickets && job.pickets_marked_at ? <p className="mt-1 text-sm">{tr("The pickets to replace are marked with spray paint.")}</p> : null}
        {(job.repair_notes || "").trim() ? (
          <p className="mt-1.5 whitespace-pre-wrap rounded-lg bg-white/70 px-2 py-1.5 text-sm text-foreground"><b>{tr("Repair note:")}</b> {job.repair_notes}</p>
        ) : null}
      </>)}
    </div>
  );
}

/** The picket length, measured on site (Alan, 2026-10-27: the crew showed
 *  up with 6 ft pickets for an 8 ft fence). Big chips, and "Other" for the
 *  odd one. 0 = not measured yet. */
const PICKET_FT = [5, 6, 8];
function PicketLength({ value, onChange }: { value: number; onChange: (ft: number) => void }) {
  const [other, setOther] = useState("");
  const custom = value > 0 && !PICKET_FT.includes(value);
  return (
    <div>
      <p className="text-sm font-semibold">{isSpanish() ? "Largo de las tablas (mide una)" : "Picket length (measure one)"}</p>
      <div className="mt-1 flex flex-wrap gap-1">
        {PICKET_FT.map((ft) => (
          <button key={ft} type="button" onClick={() => onChange(ft)} aria-pressed={value === ft}
                  className={cn("min-h-11 rounded-lg px-3.5 py-2 text-[15px] font-semibold transition", value === ft ? "bg-[#15130F] text-[#E3BE63]" : "bg-white text-[#15130F]/75 ring-1 ring-[#15130F]/15")}>
            {ft} ft
          </button>
        ))}
        <span className="flex items-center gap-1">
          <input value={custom ? String(value) : other} onChange={(e) => { setOther(e.target.value); const n = parseFloat(e.target.value); if (n >= 3 && n <= 12) onChange(n); }}
                 inputMode="decimal" placeholder={tr("Other")} className={cn("h-11 w-20 rounded-lg px-2 text-[15px] font-semibold ring-1", custom ? "bg-[#15130F] text-[#E3BE63] ring-[#15130F]" : "bg-white ring-[#15130F]/15")} />
          <span className="text-sm text-muted-foreground">ft</span>
        </span>
      </div>
      <p className="mt-1 text-sm text-muted-foreground">{isSpanish() ? "Una cerca de 8 pies lleva tablas de 8 pies. Esto es lo que se compra." : "An 8 ft fence takes 8 ft pickets. This is what gets bought."}</p>
    </div>
  );
}

/** Pickets marked and Pickets replaced (Alan, 2026-12-21): two running
 *  counts for a job with lots of pickets (the HOA). The office turns it on
 *  for the job; every tap is saved with who and when. Hidden from the crew
 *  while it's off. Later the same day: caps, rot boards and posts are counted
 *  the same way in the same box. Counts only, never a price. */
type PicketCounts = {
  on: boolean; marked: number; replaced: number;
  caps_marked: number; caps_replaced: number;
  rot_boards_marked: number; rot_boards_replaced: number;
  posts_marked: number; posts_replaced: number;
  log: { at: string; by: string; what: string; change: number }[];
};
type CountKey = Exclude<keyof PicketCounts, "on" | "log">;

/** One block per thing the crew replaces. Pickets keep the old keys. */
const REPAIR_COUNTS: { title: string; hint?: string; marked: CountKey; replaced: CountKey; markedLabel: string; replacedLabel: string }[] = [
  { title: "Pickets", marked: "marked", replaced: "replaced", markedLabel: "Pickets marked / confirmed", replacedLabel: "Pickets replaced" },
  { title: "Caps", hint: "The board along the top", marked: "caps_marked", replaced: "caps_replaced", markedLabel: "Caps marked / confirmed", replacedLabel: "Caps replaced" },
  { title: "Rot boards", hint: "The board along the ground", marked: "rot_boards_marked", replaced: "rot_boards_replaced", markedLabel: "Rot boards marked / confirmed", replacedLabel: "Rot boards replaced" },
  { title: "Posts", hint: "The thick posts set in the ground", marked: "posts_marked", replaced: "posts_replaced", markedLabel: "Posts marked / confirmed", replacedLabel: "Posts replaced" },
];
const COUNT_LABEL: Record<string, string> = Object.fromEntries(
  REPAIR_COUNTS.flatMap((r) => [[r.marked, r.markedLabel], [r.replaced, r.replacedLabel]]),
);

async function picketCall(leadId: string, path = "", body?: object): Promise<PicketCounts> {
  const token = getToken();
  const res = await fetch(`${API_BASE}/api/company-cam/${leadId}/pickets${path}`, {
    method: body ? "POST" : "GET",
    headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) throw new Error(`${res.status}: ${await res.text().catch(() => "")}`);
  return res.json();
}

function PicketTracker({ leadId, manager }: { leadId: string; manager: boolean }) {
  const [t, setT] = useState<PicketCounts | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let live = true;
    picketCall(leadId).then((d) => { if (live) setT(d); }).catch(() => { /* stays hidden */ });
    return () => { live = false; };
  }, [leadId]);
  const run = async (path: string, body: object) => {
    setBusy(true);
    try { setT(await picketCall(leadId, path, body)); }
    catch (e) { toast.error(errMessage(e, "Couldn't save the count")); }
    finally { setBusy(false); }
  };
  if (!t) return null;
  if (!t.on) {
    return manager ? (
      <Button variant="outline" size="lg" className="h-auto min-h-11 w-full whitespace-normal border-dashed py-2" disabled={busy}
              onClick={() => void run("/on", { on: true })}>
        <Plus className="mr-1.5 h-4 w-4 shrink-0" /> {tr("Add a repair counter (pickets, caps, rot boards, posts)")}
      </Button>
    ) : null;
  }
  const n = (k: CountKey) => Number(t[k] ?? 0);   // an older server sends only the picket counts
  const row = (what: CountKey, label: string) => (
    <div className="flex items-center gap-2 rounded-xl bg-white px-3 py-2.5 ring-1 ring-black/10">
      <div className="min-w-0 flex-1">
        <p className="text-base font-bold">{tr(label)}</p>
        <p className="text-3xl font-black tabular-nums leading-tight">{n(what)}</p>
      </div>
      <Button variant="outline" className="h-12 w-12 text-xl font-bold" disabled={busy || n(what) === 0}
              aria-label={`${tr(label)} -1`} onClick={() => void run("", { what, change: -1 })}>−</Button>
      <Button className="h-12 w-14 text-lg font-bold" disabled={busy}
              aria-label={`${tr(label)} +1`} onClick={() => void run("", { what, change: 1 })}>+1</Button>
      <Button variant="secondary" className="h-12 w-14 text-lg font-bold" disabled={busy}
              aria-label={`${tr(label)} +5`} onClick={() => void run("", { what, change: 5 })}>+5</Button>
    </div>
  );
  return (
    <Panel icon={Hammer} accent={ACCENT.bronze} title={tr("Repair counter")}
           sub={tr("Tap + each time you mark or confirm one that needs replacing, and each time you replace one.")}>
      <div className="space-y-4">
        {REPAIR_COUNTS.map((r) => (
          <section key={r.title} className="space-y-2 rounded-2xl bg-muted/30 p-2.5">
            <div className="flex flex-wrap items-baseline justify-between gap-x-3 px-1">
              <h4 className="text-lg font-black">{tr(r.title)}</h4>
              <p className="text-base font-semibold tabular-nums">
                {tr("Still to replace")}: {Math.max(0, n(r.marked) - n(r.replaced))}
              </p>
            </div>
            {r.hint ? <p className="px-1 text-sm text-muted-foreground">{tr(r.hint)}</p> : null}
            {row(r.marked, r.markedLabel)}
            {row(r.replaced, r.replacedLabel)}
            {r.marked === "marked" ? (
              <div className="rounded-xl border border-amber-300 bg-amber-50 px-3 py-2.5">
                <p className="text-sm font-bold text-amber-900">{tr("New pickets")}</p>
                <p className="text-sm leading-snug">
                  {tr("If the inside of the fence has the same stain we're using, stain BOTH sides of every new picket, so it matches inside and out.")}
                </p>
              </div>
            ) : null}
          </section>
        ))}
        {manager ? (<>
          {t.log.length ? (
            <details className="rounded-xl bg-muted/40 px-3 py-2 text-sm">
              <summary className="cursor-pointer font-semibold">{tr("Who counted what")}</summary>
              {t.log.map((l, i) => (
                <p key={i} className="tabular-nums">
                  {new Date(l.at).toLocaleString("en-US", { timeZone: "America/Chicago", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })}
                  {" · "}{l.by || "?"} · {COUNT_LABEL[l.what] ?? l.what} {l.change > 0 ? `+${l.change}` : l.change}
                </p>
              ))}
            </details>
          ) : null}
          <Button variant="ghost" size="sm" className="h-11 text-muted-foreground" disabled={busy}
                  onClick={() => void run("/on", { on: false })}>{tr("Hide the repair counter from the crew")}</Button>
        </>) : null}
      </div>
    </Panel>
  );
}

/** Repairs (Alan and Chris, 2026-10-22). The office writes what was agreed
 *  with the customer on the phone, with the price each (a phone deal can be
 *  $10 a picket, not $12). That is a starting point, not a count: on site the
 *  crew counts what the fence really needs with the customer, starting from
 *  zero, the agreed price already filled in and changeable on the spot, and
 *  "Confirm with the customer" makes their count the job's repairs. Alan is
 *  texted the change to the bill, and anything priced under what was agreed. */
function RepairsPanel({ job, manager, onPatch, fold }: {
  job: CompanyCamJob; manager: boolean; fold?: { collapsed: boolean; onToggle: () => void };
  onPatch: (p: Partial<CompanyCamJob> & { pickets_marked?: boolean; extras_confirmed?: boolean }) => void;
}) {
  useRepairPrices();
  const r: Repairs = job.repairs || NO_REPAIRS;
  const planned = hasRepairs(job);
  const set = (patch: Partial<Repairs>) => onPatch({ repairs: { ...r, ...patch, counts: { ...r.counts, ...(patch.counts || {}) } } });
  const bump = (key: string, d: number) => set({ counts: { [key]: Math.max(0, (r.counts[key] || 0) + d) } });
  const setPrice = (key: string, p: number) => set({ prices: { ...(r.prices || {}), [key]: p } });
  const agreed = priceLines(r);
  const agreedTotal = linesTotal(agreed);
  const fin = finalCount(job);
  const pickets = (fin || r).counts.pickets || 0;
  const priceNote = (key: string) => (r.prices?.[key] && r.prices[key] !== listPrice(key, r)
    ? `${tr("List")} ${usd(listPrice(key, r))} · ${tr("agreed")} ${usd(r.prices[key])}` : undefined);
  return (
    <Panel icon={Hammer} accent={ACCENT.bronze} {...(fold || {})} title={tr("Repairs")}
           sub={manager ? tr("What you agreed with the customer on the phone, and the price each. The crew counts it for real on site.")
             : planned ? tr("What the office agreed on the phone. Count it with the customer.") : tr("No repairs planned. Add any the customer asks for below.")}>
      {manager ? (
        <div className="space-y-2">
          <Counter stack label={tr("Pickets")} what={tr("The upright boards")} unit={tr("picket")} price={priceOf("pickets", r)}
                   onPrice={(p) => setPrice("pickets", p)} priceNote={priceNote("pickets")}
                   art={<FencePart part="picket" />} n={r.counts.pickets || 0} onChange={(d) => bump("pickets", d)}>
            <Chips options={PICKETS} value={r.picket_type} onChange={(k) => set({ picket_type: k })} />
          </Counter>
          {PARTS.map((part) => (
            <Counter stack key={part.key} label={tr(part.label)} what={tr(part.what)} unit={part.unit} price={priceOf(part.key, r)}
                     onPrice={(p) => setPrice(part.key, p)} priceNote={priceNote(part.key)}
                     art={<FencePart part={part.key as FencePartKey} />} n={r.counts[part.key] || 0} onChange={(d) => bump(part.key, d)} />
          ))}
          <Counter stack label={tr("Post replacement")} what={tr("The thick posts set in the ground")} unit={tr("post")} price={priceOf("posts", r)}
                   onPrice={(p) => setPrice("posts", p)} priceNote={priceNote("posts")}
                   art={<FencePart part="post" />} n={r.counts.posts || 0} onChange={(d) => bump("posts", d)}>
            <Chips options={POSTS} value={r.post_type} onChange={(k) => set({ post_type: k })} />
          </Counter>
          {agreed.length ? (
            <p className="rounded-xl bg-[#15130F] px-3 py-2.5 text-base font-bold text-white tabular-nums">
              {tr("Agreed on the phone")}: {usd(agreedTotal)} <span className="text-sm font-medium text-white/70">· {tr("already in their price")}</span>
            </p>
          ) : null}
          <Field label={tr("Additional notes for the crew")} hint={tr("Only shows to the crew when you write something. e.g. a 2x4 on the back needs screwing back in.")}>
            <BlurText rows={3} value={job.repair_notes || ""} placeholder={tr("Anything else to fix, and how…")}
                      onSave={(v) => onPatch({ repair_notes: v })} />
          </Field>
        </div>
      ) : (
        <div className="space-y-2">
          {agreed.length ? (
            <div className="rounded-xl bg-amber-50 px-3 py-2.5 ring-1 ring-amber-200">
              <p className="text-sm font-bold uppercase tracking-wide text-amber-900">{tr("Agreed on the phone")}</p>
              {agreed.map((l) => (
                <p key={l.key} className="flex justify-between gap-2 text-base font-bold tabular-nums">
                  <span>{l.n} {tr(l.what)}{l.n === 1 ? "" : "s"} × {usd(l.price)}</span><span>{usd(l.n * l.price)}</span>
                </p>
              ))}
              <p className="mt-1 flex justify-between gap-2 border-t border-amber-200 pt-1 text-base font-bold tabular-nums">
                <span>{tr("Already in their price")}</span><span>{usd(agreedTotal)}</span>
              </p>
              <p className="mt-1 text-sm text-amber-900">{tr("A starting point. Count what the fence really needs with the customer below.")}</p>
            </div>
          ) : null}
          {(job.repair_notes || "").trim() ? (
            <div className="rounded-xl bg-muted/50 px-3 py-2.5">
              <p className="text-sm font-bold uppercase tracking-wide text-muted-foreground">{tr("From the office")}</p>
              <p className="whitespace-pre-wrap text-sm">{job.repair_notes}</p>
            </div>
          ) : null}
        </div>
      )}
      {pickets > 0 ? (
        <div className={cn("rounded-xl border p-2.5", job.pickets_marked_at ? "border-emerald-300 bg-emerald-50" : "border-amber-300 bg-amber-50/60")}>
          <p className="text-sm font-bold">{isSpanish() ? `Limpiador: marca las ${pickets} tablas con el cliente` : `Cleaner: mark the ${pickets} pickets with the customer`}</p>
          <p className="mt-0.5 text-sm leading-relaxed">
            {isSpanish()
              ? `Camina la cerca con el cliente. Pon una marca GRANDE y brillante de pintura en spray en cada tabla y cada poste que se cambia, que el pintor no la pueda pasar por alto. Después mide una tabla y marca su largo abajo.`
              : `Walk the fence with the customer. Put a BIG, bright spray-paint mark on every picket and every post that gets replaced, one the stainer can't miss. Then measure one picket and tap its length below.`}
          </p>
          <div className="mt-2 rounded-lg bg-white/70 p-2">
            <PicketLength value={job.picket_ft || 0} onChange={(ft) => onPatch({ picket_ft: ft })} />
          </div>
          <Button size="lg" variant={job.pickets_marked_at ? "default" : "outline"} disabled={!job.pickets_marked_at && !job.picket_ft}
                  className={cn("mt-2 h-auto min-h-11 w-full whitespace-normal py-2 text-sm font-semibold leading-tight", job.pickets_marked_at && "bg-emerald-600 hover:bg-emerald-600")}
                  onClick={() => onPatch({ pickets_marked: !job.pickets_marked_at })}>
            {job.pickets_marked_at
              ? <><CheckCircle2 className="mr-1.5 h-4 w-4" /> {tr("Agreed with the customer and marked")}{job.pickets_marked_by ? ` · ${job.pickets_marked_by}` : ""}{job.picket_ft ? ` · ${job.picket_ft} ft` : ""}</>
              : !job.picket_ft ? <>{isSpanish() ? "Primero el largo de las tablas" : "Pick the picket length first"}</>
              : <>{isSpanish() ? `Acordado con el cliente y marcadas las ${pickets}` : `Agreed with the customer and marked all ${pickets}`}</>}
          </Button>
        </div>
      ) : null}
      <SiteCount job={job} onPatch={onPatch} />
    </Panel>
  );
}

/** The count on site: from zero, with the customer, at the agreed price
 *  each (changeable), against what was agreed on the phone. */
function SiteCount({ job, onPatch }: {
  job: CompanyCamJob;
  onPatch: (p: Partial<CompanyCamJob> & { extras_confirmed?: boolean }) => void;
}) {
  useRepairPrices();
  const plan: Repairs = job.repairs || NO_REPAIRS;
  const planLines = priceLines(plan);
  const planTotal = linesTotal(planLines);
  const confirmed = !!job.extras_confirmed_at;
  const stored: Repairs = job.extras || NO_REPAIRS;
  const isFinal = stored.mode === "final";
  // A new count starts at zero, with the plan's wood, post height and prices.
  const start: Repairs = { counts: {}, picket_type: plan.picket_type, post_type: plan.post_type, prices: { ...(plan.prices || {}) }, mode: "final" };
  const e: Repairs = isFinal ? stored : start;
  const save = (next: Repairs) => onPatch({ extras: { ...next, mode: "final" } });
  const set = (patch: Partial<Repairs>) => save({ ...e, ...patch, counts: { ...e.counts, ...(patch.counts || {}) } });
  const bump = (key: string, d: number) => set({ counts: { [key]: Math.max(0, (e.counts[key] || 0) + d) } });
  const setPrice = (key: string, p: number) => set({ prices: { ...(e.prices || {}), [key]: p } });
  const lines = priceLines(e);
  const total = linesTotal(lines);
  const diff = Math.round((total - planTotal) * 100) / 100;
  const counted = isFinal && Object.values(e.counts || {}).some((n) => n > 0);
  const agreedEach = (key: string) => priceOf(key, { ...plan, picket_type: e.picket_type, post_type: e.post_type });
  const below = REPAIR_KEYS.filter((k) => (e.counts[k] || 0) > 0 && priceOf(k, e) < agreedEach(k));
  const note = (key: string) => {
    const was = agreedEach(key), now = priceOf(key, e);
    if (now < was) return `${tr("Under the agreed")} ${usd(was)}. ${tr("Alan gets told.")}`;
    return plan.prices?.[key] ? `${tr("Agreed on the phone")}: ${usd(plan.prices[key])}` : undefined;
  };
  const [open, setOpen] = useState(planLines.length > 0 || confirmed || counted);
  const [editing, setEditing] = useState(false);
  if (!open) {
    return (
      <Button variant="outline" size="lg" className="h-11 w-full border-dashed" onClick={() => setOpen(true)}>
        <Plus className="mr-1.5 h-4 w-4" /> {tr("The customer wants repairs")}
      </Button>
    );
  }
  // Confirmed the old way (extras on top of the plan): show it as it was.
  if (confirmed && !isFinal && !editing) {
    const old = priceLines(stored);
    return (
      <div className="space-y-2 rounded-xl border border-emerald-300 bg-emerald-50/60 p-2.5">
        <p className="text-sm font-bold">{tr("Extra repairs the customer agreed to")}</p>
        {old.map((l) => <p key={l.key} className="text-sm tabular-nums">{l.n} {tr(l.what)}{l.n === 1 ? "" : "s"} × {usd(l.price)}</p>)}
        <Button variant="outline" size="sm" className="h-9" onClick={() => setEditing(true)}>{tr("Count it again")}</Button>
      </div>
    );
  }
  const showCounters = !confirmed || editing;
  return (
    <div className={cn("space-y-2 rounded-xl border p-2.5", confirmed && !editing ? "border-emerald-300 bg-emerald-50/60" : "border-border bg-background")}>
      <p className="text-base font-bold">{tr("Count it on site, with the customer")}</p>
      {showCounters ? (<>
        <p className="text-sm text-muted-foreground">
          {planLines.length ? tr("Start from zero. Tap + once for each one the fence really needs. The agreed price is filled in; change it only if the office said so.")
            : tr("Tap + once for each one. Show them the price as you count.")}
        </p>
        <Counter stack label={tr("Pickets")} what={tr("The upright boards")} unit={tr("picket")} price={priceOf("pickets", e)}
                 onPrice={(p) => setPrice("pickets", p)} priceNote={note("pickets")}
                 art={<FencePart part="picket" />} n={e.counts.pickets || 0} onChange={(d) => bump("pickets", d)}>
          <Chips options={PICKETS} value={e.picket_type} onChange={(k) => set({ picket_type: k })} />
          {(e.counts.pickets || 0) > 0 ? <div className="mt-2"><PicketLength value={job.picket_ft || 0} onChange={(ft) => onPatch({ picket_ft: ft })} /></div> : null}
        </Counter>
        {PARTS.map((part) => (
          <Counter stack key={part.key} label={tr(part.label)} what={tr(part.what)} unit={part.unit} price={priceOf(part.key, e)}
                   onPrice={(p) => setPrice(part.key, p)} priceNote={note(part.key)}
                   art={<FencePart part={part.key as FencePartKey} />} n={e.counts[part.key] || 0} onChange={(d) => bump(part.key, d)} />
        ))}
        <Counter stack label={tr("Post replacement")} what={tr("The thick posts set in the ground")} unit={tr("post")} price={priceOf("posts", e)}
                 onPrice={(p) => setPrice("posts", p)} priceNote={note("posts")}
                 art={<FencePart part="post" />} n={e.counts.posts || 0} onChange={(d) => bump("posts", d)}>
          <Chips options={POSTS} value={e.post_type} onChange={(k) => set({ post_type: k })} />
        </Counter>
      </>) : null}
      {lines.length || planLines.length ? (
        <div className="rounded-xl bg-[#15130F] px-3 py-2.5 text-white">
          {lines.map((l) => (
            <p key={l.key} className="flex justify-between gap-2 text-sm tabular-nums">
              <span>{l.n} {tr(l.what)}{l.n === 1 ? "" : "s"} × {usd(l.price)}</span><span>{usd(l.n * l.price)}</span>
            </p>
          ))}
          <p className="mt-1 flex justify-between border-t border-white/20 pt-1 text-lg font-bold tabular-nums">
            <span>{tr("Repairs total")}</span><span>{usd(total)}</span>
          </p>
          {planLines.length ? (<>
            <p className="flex justify-between text-sm text-white/75 tabular-nums"><span>{tr("Agreed on the phone")}</span><span>{usd(planTotal)}</span></p>
            <p className={cn("flex justify-between text-base font-bold tabular-nums", diff > 0 ? "text-[#E3BE63]" : diff < 0 ? "text-emerald-300" : "text-white")}>
              <span>{diff > 0 ? tr("Their bill goes up") : diff < 0 ? tr("Their bill goes down") : tr("No change to their bill")}</span>
              <span>{diff ? usd(Math.abs(diff)) : ""}</span>
            </p>
          </>) : null}
        </div>
      ) : null}
      {below.length && showCounters ? <p className="text-sm font-semibold text-amber-800">{tr("Priced under what was agreed. Alan gets a text about it.")}</p> : null}
      {showCounters && (counted || (planLines.length && isFinal)) ? (
        <Button size="lg" className="h-auto min-h-12 w-full whitespace-normal py-2 text-base font-semibold"
                onClick={() => { onPatch({ extras_confirmed: true }); setEditing(false); }}>
          {tr("Confirm with the customer")}: {usd(total)}
        </Button>
      ) : null}
      {showCounters && planLines.length && !counted ? (
        <Button variant="outline" size="lg" className="h-11 w-full" onClick={() => save({ ...start, counts: { ...plan.counts } })}>
          {tr("Same as agreed: fill it in")}
        </Button>
      ) : null}
      {confirmed && !editing ? (
        <div className="flex flex-wrap items-center gap-2">
          <p className="flex flex-1 items-center gap-1.5 text-sm font-semibold text-emerald-800">
            <CheckCircle2 className="h-4 w-4 shrink-0" /> {tr("Confirmed with the customer")}{job.extras_confirmed_by ? ` · ${job.extras_confirmed_by}` : ""}. {tr("This is the job's repairs now.")}
          </p>
          <Button variant="outline" size="sm" className="h-9" onClick={() => setEditing(true)}>{tr("Change")}</Button>
        </div>
      ) : null}
      {confirmed && editing ? <p className="text-sm text-muted-foreground">{tr("Changing a count needs the customer's yes again.")}</p> : null}
    </div>
  );
}

/** The cleaner's steps or the stainer's, boxed together under one banner so
 *  each person sees their part of the job as one (Alan, 2026-10-16). */
function RoleGroup({ who, children }: { who: "cleaner" | "stainer"; children: React.ReactNode }) {
  const look = who === "cleaner"
    ? { title: tr("The cleaner's part"), sub: tr("Before cleaning and after cleaning"), Icon: Sparkles, ring: "ring-gold/50", band: "from-stone-700 to-ink", bg: "bg-gold/5" }
    : { title: tr("The stainer's part"), sub: tr("Before staining, after staining, and finishing up"), Icon: Paintbrush, ring: "ring-cedar/50", band: "from-cedar to-walnut", bg: "bg-cedar/5" };
  return (
    <section className={cn("overflow-hidden rounded-2xl ring-2", look.ring, look.bg)}>
      <div className={cn("flex items-center gap-3 bg-gradient-to-r px-4 py-3 text-white", look.band)}>
        <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-white/20"><look.Icon className="h-5 w-5" /></span>
        <span>
          <span className="block font-heading text-lg font-bold leading-tight">{look.title}</span>
          <span className="block text-sm text-white/85">{look.sub}</span>
        </span>
      </div>
      <div className="space-y-3.5 p-2 sm:p-3">{children}</div>
    </section>
  );
}

/** "+17135551234" -> "(713) 555-1234" */
function prettyPhone(p: string) {
  const d = p.replace(/\D/g, "").replace(/^1(?=\d{10}$)/, "");
  return d.length === 10 ? `(${d.slice(0, 3)}) ${d.slice(3, 6)}-${d.slice(6)}` : p;
}

/** The customer's address or number on the Company Cam header: tap it to
 *  open Maps or call, or Copy it. */
function ContactRow({ icon: Icon, text, copyText, href, external, label, editValue, onSave }: {
  icon: typeof Phone; text: string; copyText?: string; href: string; external?: boolean; label: string;
  /** Office only (Alan, 2026-10-21): fix a wrong address or number right here. */
  editValue?: string; onSave?: (v: string) => Promise<void>;
}) {
  const [copied, setCopied] = useState(false);
  const [editing, setEditing] = useState(false);
  const [val, setVal] = useState(editValue || "");
  const [saving, setSaving] = useState(false);
  if (editing && onSave) {
    const save = async () => {
      if (!val.trim()) return;
      setSaving(true);
      try { await onSave(val.trim()); setEditing(false); } finally { setSaving(false); }
    };
    return (
      <div className="flex items-stretch gap-1.5">
        <input autoFocus value={val} onChange={(e) => setVal(e.target.value)} aria-label={label}
               onKeyDown={(e) => { if (e.key === "Enter") void save(); if (e.key === "Escape") setEditing(false); }}
               className="min-h-14 min-w-0 flex-1 rounded-xl bg-white px-3 text-base font-semibold text-ink ring-2 ring-gold" />
        <button type="button" onClick={() => void save()} disabled={saving || !val.trim()}
                className="flex min-h-11 shrink-0 items-center rounded-xl bg-gold px-4 text-sm font-bold text-ink disabled:opacity-50">{saving ? "…" : tr("Save")}</button>
        <button type="button" onClick={() => setEditing(false)}
                className="flex min-h-11 shrink-0 items-center rounded-xl bg-white/10 px-3 text-sm font-bold text-white ring-1 ring-white/15">{tr("Cancel")}</button>
      </div>
    );
  }
  const copy = async () => {
    try { await navigator.clipboard.writeText(copyText || text); setCopied(true); setTimeout(() => setCopied(false), 1500); toast.success(isSpanish() ? `Copiado: ${label}` : `Copied the ${label}`); }
    catch { toast.error(tr("Couldn't copy. Press and hold it to copy.")); }
  };
  return (
    <div className="flex items-stretch gap-1.5">
      <a href={href} target={external ? "_blank" : undefined} rel={external ? "noreferrer" : undefined}
         className="flex min-h-14 min-w-0 flex-1 items-center gap-2 rounded-xl bg-white/10 px-3 text-base font-semibold text-white ring-1 ring-white/15 active:bg-white/20">
        <Icon className="h-4 w-4 shrink-0 text-white/80" />
        <span className="min-w-0 flex-1 py-1.5 leading-snug tabular-nums line-clamp-2">{text}</span>
        <span className="shrink-0 text-sm font-bold text-gold-light">{label === "address" ? tr("Map") : tr("Call")}</span>
      </a>
      <button type="button" onClick={() => void copy()} aria-label={isSpanish() ? `Copiar: ${label}` : `Copy the ${label}`}
              className="flex min-h-11 shrink-0 items-center gap-1 rounded-xl bg-white/10 px-3 text-sm font-bold text-white ring-1 ring-white/15 active:bg-white/20">
        {copied ? <Check className="h-4 w-4" /> : <Copy className="h-4 w-4" />} {copied ? tr("Copied") : tr("Copy")}
      </button>
      {onSave && editValue !== undefined ? (
        <button type="button" onClick={() => { setVal(editValue); setEditing(true); }} aria-label={isSpanish() ? `Editar: ${label}` : `Edit the ${label}`}
                className="flex min-h-11 shrink-0 items-center gap-1 rounded-xl bg-white/10 px-3 text-sm font-bold text-gold-light ring-1 ring-white/15 active:bg-white/20">
          <Pencil className="h-4 w-4" /> {tr("Edit")}
        </button>
      ) : null}
    </div>
  );
}


/** How this person is paid on this job (Alan, 2026-10-17): flat for the job,
 *  or hourly at a rate. Only the office sets it; the worker sees only their
 *  own, next to the job on their schedule. */
function CrewPayPicker({ username, value, onSave }: { username: string; value?: CrewPay; onSave: (v: CrewPay) => void }) {
  const [kind, setKind] = useState<CrewPay["pay_type"]>(value?.pay_type || "");
  const [amount, setAmount] = useState(value?.pay ? String(value.pay) : "");
  const save = (k: CrewPay["pay_type"], a: string) => {
    const n = Math.round((Number(a) || 0) * 100) / 100;
    if (k === (value?.pay_type || "") && n === (value?.pay || 0)) return;
    // A flat or an hourly needs its number first: tapping Flat on a line
    // showing the $16/hr default used to save "Flat $16" (Alan, 2026-10-28).
    if ((k === "flat" || k === "hourly") && !(n > 0)) return;
    onSave({ pay_type: k, pay: k ? n : 0 });
  };
  const pick = (k: CrewPay["pay_type"]) => {
    const next = kind === k ? "" : k;
    // The amount box starts blank on a new kind; it only keeps the saved
    // number when going back to the kind that's saved.
    const a = next && next === (value?.pay_type || "") && value?.pay ? String(value.pay) : "";
    setKind(next);
    setAmount(a);
    if (next === "" || next === "included") save(next, a);
  };
  return (
    <div className="flex w-full flex-wrap items-center gap-1.5">
      <span className="text-sm font-semibold">{tr("Pay this day")}</span>
      {(["flat", "hourly", "included"] as const).map((k) => (
        <button key={k} type="button" aria-pressed={kind === k}
                title={k === "included" ? tr("This day is part of a flat price on another day of this job, so it adds nothing") : undefined}
                onClick={() => pick(k)}
                className={cn("min-h-11 rounded-lg px-3 text-sm font-semibold ring-1", kind === k ? "bg-ink text-gold-light ring-ink" : "bg-background ring-border")}>
          {k === "flat" ? tr("Flat") : k === "hourly" ? tr("Hourly") : tr("In the flat")}
        </button>
      ))}
      {kind === "included" ? <span className="text-sm text-muted-foreground">{tr("part of a flat on another day of this job")}</span> : null}
      {kind && kind !== "included" ? (
        <label className="flex min-h-11 items-center gap-1 rounded-lg bg-background px-2.5 text-sm ring-1 ring-border">
          <span className="font-semibold">$</span>
          <input inputMode="decimal" value={amount} placeholder={kind === "flat" ? "100" : "16"} aria-label={`Pay for ${username}`}
                 onChange={(e) => setAmount(e.target.value.replace(/[^0-9.]/g, ""))} onBlur={() => save(kind, amount)}
                 className="h-9 w-20 bg-transparent text-base tabular-nums outline-none sm:text-sm" />
          <span className="text-muted-foreground">{kind === "hourly" ? tr("an hour") : tr("for this day")}</span>
        </label>
      ) : null}
      {kind && kind !== "included" && !(Number(amount) > 0) ? <span className="text-sm font-semibold text-amber-700">{tr("Type the amount to save it")}</span> : null}
    </div>
  );
}


/** Every change to anyone's pay on this job, newest first (Alan, 2026-10-28:
 *  "keep a history in case this happens again"). Office only; the server
 *  refuses the crew. */
function PayHistory({ leadId, version }: { leadId: string; version: string }) {
  const [open, setOpen] = useState(false);
  const [rows, setRows] = useState<CrewPayHistoryRow[] | null>(null);
  useEffect(() => {
    if (!open) return;
    api.getCrewPayHistory(leadId).then((r) => setRows(r.history)).catch((e) => toast.error(errMessage(e, "Couldn't load the pay history")));
  }, [open, leadId, version]);
  const day = (d: string) => (d ? new Date(d + "T12:00:00").toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" }) : tr("no day"));
  const when = (iso: string) => (iso ? new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : "");
  const pay = (p: CrewPay) => p.pay_type === "flat" ? `${tr("Flat")} ${usd(p.pay)}` : p.pay_type === "hourly" ? `${usd(p.pay)}/${tr("hr")}` : p.pay_type === "included" ? tr("in the flat") : tr("no pay set");
  const line = (r: CrewPayHistoryRow) =>
    r.action === "note" ? `${r.note}${r.after.pay ? ` · ${usd(r.after.pay)}` : ""}`
    : r.action === "added" ? `${tr("put on the job")}${r.after.pay_type ? ` · ${pay(r.after)}` : ""}`
    : r.action === "removed" ? `${tr("taken off")} (${tr("was")} ${pay(r.before)})`
    : `${pay(r.before)} → ${pay(r.after as CrewPay)}`;
  return (
    <div className="mt-3 border-t border-border pt-2">
      <button type="button" onClick={() => setOpen((v) => !v)} aria-expanded={open}
              className="inline-flex min-h-11 items-center gap-1.5 rounded-lg px-2 text-sm font-semibold text-muted-foreground hover:text-foreground">
        <History className="h-4 w-4" />{tr("Pay history")}{open ? " ▾" : " ▸"}
      </button>
      {open ? (
        rows === null ? <p className="px-2 text-sm text-muted-foreground">{tr("Loading…")}</p>
        : !rows.length ? <p className="px-2 text-sm text-muted-foreground">{tr("No pay changes on this job yet. From now on every change lands here, even a line that's taken off.")}</p>
        : (
          <ul className="mt-1 space-y-1 px-2">
            {rows.map((r) => (
              <li key={r.id} className="text-sm leading-snug">
                <span className="text-muted-foreground">{when(r.changed_at)} · {r.changed_by || "?"}:</span>{" "}
                <span className="font-semibold">{r.person}</span> · {day(r.work_date)}{r.task ? ` · ${taskLabel(r.task)}` : ""} · {line(r)}
              </li>
            ))}
          </ul>
        )
      ) : null}
    </div>
  );
}


/** The office's final measurement for the crew (Alan, 2026-10-18): Measure &
 *  capture in a pop-up, full screen on a phone, saved apart from the
 *  estimator's photos. Trace each side you stain (a fence stained both sides
 *  is traced twice), open Maps for Street View if the height needs checking,
 *  pick the height, and the total feet × height replaces the job's square
 *  footage. */
function JobMeasureDialog({ leadId, estimateSides, onClose, onDone }: {
  leadId: string; estimateSides: string[]; onClose: () => void; onDone: () => void;
}) {
  // The same trace as the lead page's ★ Confirm for the job (Alan,
  // 2026-11-24): every piece asks which side it is, the estimator's fence
  // sides decide inside/outside, Confirm saves the sq ft and the runs.
  const [lead, setLead] = useState<{ lat: number; lng: number; address: string; zip: string; name: string; sides: string[] } | null>(null);
  useEffect(() => {
    api.getLead(leadId)
      .then((l) => {
        setLead({ lat: l.lat || 0, lng: l.lng || 0, address: l.address || "", zip: l.zip_code || "", name: l.contact_name || "", sides: estimateSides });
      })
      .catch((e) => toast.error(errMessage(e, "Couldn't open the map")));
  }, [leadId]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => { document.body.style.overflow = prev; };
  }, []);
  return (
    <div className="fixed inset-0 z-50 bg-black/50 sm:p-4" role="dialog" aria-modal="true" aria-label="Measure this job">
      <div className="flex h-full flex-col overflow-hidden bg-background sm:mx-auto sm:max-w-5xl sm:rounded-2xl sm:shadow-2xl">
        <div className="flex items-center gap-2 border-b px-3 py-2">
          <Ruler className="h-5 w-5 text-primary" />
          <div className="min-w-0 flex-1">
            <p className="truncate text-sm font-bold">Confirm real measurement{lead?.name ? `: ${lead.name}` : ""}</p>
            <p className="truncate text-sm text-muted-foreground">Trace each piece once and say which side it is, pick the height, Confirm.</p>
          </div>
          <button type="button" onClick={onClose} aria-label="Close" className="flex h-11 w-11 items-center justify-center rounded-full hover:bg-muted"><X className="h-5 w-5" /></button>
        </div>
        <div className="flex-1 overflow-y-auto p-2 sm:p-3">
          {lead ? (
            <SatelliteMeasureCard leadId={leadId} purpose="job" jobConfirm fenceSides={lead.sides} onConfirmed={onDone} onChange={() => {}}
                                  lat={lead.lat} lng={lead.lng} address={lead.address} zipCode={lead.zip} collapsed={false} />
          ) : <div className="flex justify-center py-16"><Loader2 className="h-6 w-6 animate-spin text-muted-foreground" /></div>}
        </div>
      </div>
    </div>
  );
}


/** The stainer's gallons, big, inside After staining (Alan, 2026-11-03: the
 *  stainer couldn't find where to put the gallons he used; "it needs to be
 *  super clearly seen on the stainer's part"). Job done takes these off the
 *  shelf, so the number matters. */
/** Every other stain the stainer used, one line each: which stain and how
 *  many gallons (Alan, 2026-11-24: "he used 6 gallons of October Brown but
 *  mixed 1 gallon of black into it, or a gallon of clear on the front").
 *  Works even when nobody planned the stain: the crew just logs what they
 *  used. Each line comes off the shelf like the main stain. */
function OtherStainsBox({ lines, stains, hasMain, onSave }: {
  lines: { stain_id: string; gallons: number }[]; stains: { id: string; label: string }[]; hasMain: boolean;
  onSave: (lines: { stain_id: string; gallons: number }[]) => void;
}) {
  const es = isSpanish();
  const [rows, setRows] = useState(lines);
  useEffect(() => { setRows(lines); }, [JSON.stringify(lines)]); // eslint-disable-line react-hooks/exhaustive-deps
  const save = (next: { stain_id: string; gallons: number }[]) => { setRows(next); onSave(next); };
  const set = (i: number, p: Partial<{ stain_id: string; gallons: number }>) => save(rows.map((r, k) => (k === i ? { ...r, ...p } : r)));
  const done = rows.filter((r) => r.stain_id && r.gallons > 0);
  return (
    <div className="rounded-2xl border-2 border-black/15 bg-white p-3.5">
      <p className="text-lg font-black leading-snug">
        🎨 {hasMain ? (es ? "¿Usaste otra pintura?" : "Did you use any other stain?") : (es ? "¿Qué pintura usaste?" : "What stain did you use?")}
      </p>
      <p className="text-[15px] text-black/60">
        {hasMain
          ? (es ? "Mezclada, o en otra parte de la cerca. Pon cada una." : "Mixed in, or on another part of the fence. Put each one.")
          : (es ? "Pon cada pintura que usaste y cuántos galones." : "Put each stain you used and how many gallons.")}
      </p>
      <div className="mt-2 space-y-2">
        {rows.map((r, i) => (
          <div key={i} className="rounded-xl bg-[#FBF3DF] p-2.5 ring-1 ring-black/10">
            <div className="flex items-center gap-2">
              <span className="text-base font-black">{i + 1}.</span>
              <select value={r.stain_id} onChange={(e) => set(i, { stain_id: e.target.value })} aria-label={es ? "Pintura" : "Stain"}
                      className="h-12 min-w-0 flex-1 rounded-lg border border-black/20 bg-white px-2 text-base font-semibold">
                <option value="">{es ? "Toca para escoger la pintura" : "Tap to pick the stain"}</option>
                {stains.map((o) => <option key={o.id} value={o.id}>{o.label}</option>)}
              </select>
              <button type="button" onClick={() => save(rows.filter((_, k) => k !== i))} aria-label={es ? "Quitar" : "Remove"}
                      className="flex h-12 w-12 shrink-0 items-center justify-center rounded-lg text-xl font-bold ring-1 ring-black/15 touch-manipulation">✕</button>
            </div>
            <div className="mt-2 flex flex-wrap items-center gap-1.5">
              {[0.5, 1, 2, 3, 5].map((n) => (
                <button key={n} type="button" onClick={() => set(i, { gallons: n })}
                        className={cn("min-h-11 min-w-11 rounded-xl px-3 text-base font-bold ring-1 touch-manipulation",
                                      r.gallons === n ? "bg-ink text-white ring-ink" : "bg-white ring-black/15")}>
                  {n === 0.5 ? "½" : n}
                </button>
              ))}
              <Input type="number" inputMode="decimal" step="0.5" min="0" placeholder={es ? "otro" : "other"}
                     defaultValue={[0.5, 1, 2, 3, 5].includes(r.gallons) || !r.gallons ? "" : String(r.gallons)}
                     key={`${i}-${r.gallons}`}
                     onBlur={(e) => { const v = parseFloat(e.target.value || "0"); if (!Number.isNaN(v) && v > 0 && v !== r.gallons) set(i, { gallons: v }); }}
                     className="h-11 w-20 bg-white text-base font-bold tabular-nums" />
              <span className="text-base font-bold">{es ? "galones" : "gallons"}</span>
            </div>
          </div>
        ))}
      </div>
      <button type="button" onClick={() => setRows([...rows, { stain_id: "", gallons: 0 }])}
              className="mt-2 inline-flex min-h-12 w-full items-center justify-center gap-2 rounded-xl border-2 border-dashed border-black/25 text-base font-bold touch-manipulation">
        + {rows.length ? (es ? "Otra pintura" : "Another stain") : (es ? "Agregar pintura" : "Add a stain")}
      </button>
      {done.length ? (
        <p className="mt-2 text-base font-bold text-emerald-800">
          ✓ {es ? "Guardado" : "Saved"}: {done.map((r) => `${r.gallons} ${es ? "gal" : "gal"} ${stains.find((o) => o.id === r.stain_id)?.label.split(" · ")[0] || ""}`).join(", ")}
        </p>
      ) : null}
    </div>
  );
}

function StainUsedBox({ job, hasMain, onSave }: { job: CompanyCamJob; hasMain: boolean; onSave: (v: number) => void }) {
  const saved = Number(job.stain_gallons_used || 0);
  const [val, setVal] = useState(saved ? String(saved) : "");
  useEffect(() => { setVal(saved ? String(saved) : ""); }, [saved]);
  const color = job.final_color || job.color || "";
  const save = (raw: string) => {
    const v = parseFloat(raw || "0");
    if (!Number.isNaN(v) && v >= 0 && v !== saved) onSave(v);
  };
  // No stain planned: the crew logs what they used in the box below.
  if (!hasMain && !saved) return null;
  return (
    <div className={cn("rounded-2xl border-2 p-3.5", saved ? "border-emerald-500 bg-emerald-50" : "border-cedar bg-[#FBF3DF]")}>
      <p className="text-lg font-black leading-snug">🪣 {tr("How many gallons of stain did you use?")}</p>
      {color ? <p className="mt-0.5 text-base font-semibold">{color}</p> : null}
      {job.gallons_needed ? (
        <p className="text-[15px] text-black/60">
          {isSpanish() ? `Se trajeron unos ${job.gallons_needed}` : `Brought about ${job.gallons_needed}`}
        </p>
      ) : null}
      <div className="mt-2 flex items-center gap-2">
        <Input type="number" inputMode="decimal" step="0.5" min="0" placeholder="0" value={val}
               onChange={(e) => setVal(e.target.value)} onBlur={(e) => save(e.target.value)}
               className="h-14 w-32 bg-white text-2xl font-black tabular-nums" />
        <span className="text-lg font-bold">{isSpanish() ? "galones" : "gallons"}</span>
      </div>
      <div className="mt-2 flex flex-wrap gap-1.5">
        {[1, 2, 3, 4, 5, 10, 15].map((n) => (
          <button key={n} type="button" onClick={() => { setVal(String(n)); save(String(n)); }}
                  className={cn("min-h-11 min-w-11 rounded-xl px-3 text-base font-bold ring-1",
                                saved === n ? "bg-ink text-white ring-ink" : "bg-white ring-black/15")}>
            {n}
          </button>
        ))}
      </div>
      <p className={cn("mt-2 text-base font-bold", saved ? "text-emerald-800" : "text-cedar")}>
        {saved ? `✓ ${tr("Saved")}: ${saved} ${isSpanish() ? "galones" : saved === 1 ? "gallon" : "gallons"}` : tr("Put this in before you leave.")}
      </p>
    </div>
  );
}
