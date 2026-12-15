// Property Inspection Photos (brief 2026-12-12, Part A): on a cleaning job the
// cleaner ticks anything around the house that could use a cleaning and
// photographs it, or ticks "No additional cleaning needed". No prices, no
// sizes, no selling, and nothing about a bonus (Alan, 2026-12-12: not until
// he's seen it work). The crew only see this once the office switches it on;
// the office sees it always, to try it.
//
// Works on a weak signal (Alan, 2026-12-14): ticks and Submit are saved on the
// phone and go up by themselves (lib/inspectionOutbox), a photo counts the
// moment it's saved on the phone, and Submit can be tapped while photos are
// still sending: it goes once they're in, so the cleaner can leave.
import { useCallback, useEffect, useRef, useState } from "react";
import { Camera, Check, CheckCircle2, CloudUpload, Home, ImagePlus, Loader2, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Panel } from "@/components/Panel";
import { ACCENT } from "@/lib/accents";
import { api, propertyCareApi, type CompanyCamPhoto, type PcCrewState } from "@/lib/api";
import { cn, errMessage } from "@/lib/utils";
import { tr } from "@/lib/i18n";
import type { PendingPhoto } from "@/lib/photoQueue";
import { applyBody, cacheState, cachedState, onOutbox, queueSave, queueSubmit, waiting } from "@/lib/inspectionOutbox";

const SECTION = (key: string) => `pc_${key}`;

function Thumb({ leadId, photo, onDelete }: { leadId: string; photo: CompanyCamPhoto; onDelete: () => void }) {
  const [src, setSrc] = useState(photo.from_storage ? photo.url : "");
  useEffect(() => {
    if (photo.from_storage) return;
    let live = true;
    void api.fetchCompanyCamPhotoUrl(leadId, photo.id, "thumb").then((u) => { if (live && u) setSrc(u); });
    return () => { live = false; };
  }, [leadId, photo.id, photo.from_storage]);
  return (
    <div className="relative">
      {src ? <img src={src} alt="" className="aspect-square w-full rounded-lg object-cover" />
           : <div className="aspect-square w-full animate-pulse rounded-lg bg-muted" />}
      <button type="button" aria-label={tr("Delete this photo?")} onClick={onDelete}
              className="absolute right-1 top-1 flex h-9 w-9 items-center justify-center rounded-full bg-black/60 text-white">
        <Trash2 className="h-4 w-4" />
      </button>
    </div>
  );
}

export default function PropertyInspectionPanel({ leadId, photos, queuedFor, upload, reload, manager, cleaningDone = false }: {
  leadId: string;
  photos: Record<string, CompanyCamPhoto[]>;
  /** Photos saved on the phone, still going up. */
  queuedFor: (section: string) => PendingPhoto[];
  upload: (section: string, files: FileList | File[] | null) => Promise<void>;
  reload: () => Promise<void> | void;
  manager: boolean;
  /** The cleaner's after-cleaning photos are in: the box folds up. */
  cleaningDone?: boolean;
}) {
  const [st, setSt] = useState<PcCrewState | null>(null);
  const [cant, setCant] = useState(false);
  // Submit tapped, waiting on the phone for the photos / the signal.
  const [submitWaiting, setSubmitWaiting] = useState(() => waiting(leadId).submit);
  // null = follow the job (open until the after-cleaning photos are in);
  // a tap on the header sets it by hand.
  const [openByHand, setOpenByHand] = useState<boolean | null>(null);
  const inputs = useRef<Record<string, HTMLInputElement | null>>({});

  // Ticks still waiting on the phone are laid over whatever the server says.
  const load = useCallback(async () => {
    let base: PcCrewState | null = null;
    try { base = await propertyCareApi.crewState(leadId); cacheState(leadId, base); }
    catch { base = cachedState(leadId); }   // no signal: the boxes as last seen
    setSt(base ? applyBody(base, waiting(leadId).body) : null);
  }, [leadId]);
  useEffect(() => { void load(); }, [load]);
  useEffect(() => onOutbox((ev) => {
    if (ev.leadId !== leadId) return;
    if (ev.kind === "state") setSt(ev.st);
    if (ev.kind === "submitted") { setSt(ev.st); setSubmitWaiting(false); toast.success(tr("Inspection sent. Thank you!")); }
    if (ev.kind === "error") { setSubmitWaiting(false); toast.error(ev.message || tr("Couldn't send")); void load(); }
    if (ev.kind === "changed") setSubmitWaiting(waiting(leadId).submit);
  }), [leadId, load]);

  if (!st || !st.visible) return null;

  // Shows at once and goes up by itself, signal or not.
  const save = (body: { services?: string[]; no_extra?: boolean; cant_reason?: string }) => {
    setSt((cur) => (cur ? applyBody(cur, body) : cur));
    queueSave(leadId, body);
  };
  // A photo saved on the phone counts: it will get there.
  const count = (key: string) => (photos[SECTION(key)] || []).length + queuedFor(SECTION(key)).length;
  const toggle = (key: string) => {
    const on = st.picked.includes(key);
    if (on && count(key) && !confirm(tr("Untick this? Its photos stay on the job."))) return;
    void save({ services: on ? st.picked.filter((k) => k !== key) : [...st.picked, key] });
  };
  const noExtra = () => {
    if (st.picked.length && !confirm(tr("Untick everything above and mark nothing needed?"))) return;
    void save({ no_extra: !st.no_extra });
  };
  const missing = st.picked.filter((k) => !count(k));
  const sending = st.picked.some((k) => queuedFor(SECTION(k)).length > 0);
  const canSubmit = (st.picked.length > 0 || st.no_extra || !!st.cant_reason.trim()) && !missing.length;
  const submitted = st.status === "submitted";

  const submit = () => {
    setSubmitWaiting(true);
    queueSubmit(leadId);
    if (sending || !navigator.onLine) {
      toast.success(tr("Saved on the phone. It sends by itself when the photos are in. You can leave."), { duration: 8000 });
    }
  };

  return (
    <Panel icon={Home} accent={ACCENT.bronze}
           collapsed={openByHand === null ? cleaningDone : !openByHand}
           onToggle={() => setOpenByHand(openByHand === null ? cleaningDone : !openByHand)}
           title={tr("Property Inspection Photos")}
           sub={tr("Select any areas that could benefit from cleaning. Upload clear photos showing the dirt or buildup.")}
           right={submitted ? (
             <span className="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2 py-0.5 text-sm font-bold text-emerald-700">
               <Check className="h-3 w-3" />{tr("Sent")}
             </span>
           ) : null}>
      {manager && !st.on ? (
        <p className="rounded-xl bg-amber-50 px-3 py-2 text-sm font-semibold text-amber-900 ring-1 ring-amber-200">
          {tr("Only the office sees this. The crew see it once it's switched on (Sales board → Property care).")}
        </p>
      ) : null}
      <div className="space-y-2">
        {st.services.map((s) => {
          const on = st.picked.includes(s.key);
          const sec = SECTION(s.key);
          const list = photos[sec] || [];
          const waitingPics = queuedFor(sec);
          const q = waitingPics.length;
          return (
            <div key={s.key} className={cn("rounded-2xl border p-2.5", on ? "border-bronze/60 bg-gold/10" : "border-border bg-card")}>
              <label className="flex min-h-11 cursor-pointer items-start gap-3">
                <input type="checkbox" className="mt-1 h-5 w-5 accent-amber-700" checked={on} onChange={() => toggle(s.key)} />
                <span className="min-w-0 flex-1">
                  <span className="block text-[15px] font-bold">{tr(s.label)}</span>
                  {s.hint ? <span className="block text-sm text-muted-foreground">{tr(s.hint)}</span> : null}
                </span>
                {on ? (
                  <span className={cn("shrink-0 rounded-full px-2 py-0.5 text-sm font-bold",
                    list.length + q ? "bg-emerald-100 text-emerald-700" : "bg-red-100 text-red-700")}>
                    {list.length + q ? `${list.length + q} 📷` : tr("Photo needed")}
                  </span>
                ) : null}
              </label>
              {on ? (
                <div className="mt-2 space-y-2">
                  {list.length + q ? (
                    <div className="grid grid-cols-3 gap-1.5 sm:grid-cols-4">
                      {waitingPics.map((p) => (
                        <div key={p.id} className="relative">
                          <img src={p.url} alt="" className="aspect-square w-full rounded-lg object-cover opacity-80" />
                          <span className="absolute bottom-1 right-1 flex h-7 w-7 items-center justify-center rounded-full bg-black/60 text-white">
                            <CloudUpload className="h-4 w-4" />
                          </span>
                        </div>
                      ))}
                      {list.map((p) => (
                        <Thumb key={p.id} leadId={leadId} photo={p} onDelete={async () => {
                          if (!confirm(tr("Delete this photo?"))) return;
                          try { await api.deleteCompanyCamPhoto(leadId, p.id); await reload(); }
                          catch (e) { toast.error(errMessage(e, tr("Couldn't delete"))); }
                        }} />
                      ))}
                    </div>
                  ) : null}
                  {q ? (
                    <p className="flex items-center gap-1.5 text-sm font-semibold">
                      <Loader2 className="h-4 w-4 animate-spin" />{tr("Photos saved, sending")} ({q})
                      <span className="font-normal text-muted-foreground">{tr("· safe on the phone")}</span>
                    </p>
                  ) : null}
                  <input ref={(el) => { inputs.current[`${sec}:cam`] = el; }} data-pc={sec} type="file" accept="image/*" capture="environment" hidden
                         onChange={(e) => { void upload(sec, e.target.files); e.target.value = ""; }} />
                  <input ref={(el) => { inputs.current[sec] = el; }} type="file" accept="image/*" multiple hidden
                         onChange={(e) => { void upload(sec, e.target.files); e.target.value = ""; }} />
                  <div className="flex gap-2">
                    <Button type="button" className="min-h-11 flex-1 text-sm font-semibold"
                            onClick={() => inputs.current[`${sec}:cam`]?.click()}>
                      <Camera className="mr-1.5 h-4 w-4" />{tr("Take photo")}
                    </Button>
                    <Button type="button" variant="outline" className="min-h-11 text-sm font-semibold"
                            onClick={() => inputs.current[sec]?.click()}>
                      <ImagePlus className="mr-1.5 h-4 w-4" />{tr("Gallery")}
                    </Button>
                  </div>
                </div>
              ) : null}
            </div>
          );
        })}
        <label className={cn("flex min-h-12 cursor-pointer items-center gap-3 rounded-2xl border p-3",
          st.no_extra ? "border-emerald-300 bg-emerald-50" : "border-border bg-card")}>
          <input type="checkbox" className="h-5 w-5 accent-emerald-600" checked={st.no_extra} onChange={noExtra} />
          <span className="text-[15px] font-bold">{tr("No additional cleaning needed")}</span>
        </label>
        {cant || st.cant_reason ? (
          <div className="rounded-2xl border border-border bg-card p-3">
            <p className="mb-1 text-sm font-bold">{tr("Couldn't look around? Say why")}</p>
            <textarea defaultValue={st.cant_reason} rows={2}
                      className="w-full rounded-lg border border-input bg-background px-3 py-2 text-base"
                      placeholder={tr("e.g. Gate locked, dog in the yard, customer asked us not to")}
                      onBlur={(e) => { if (e.target.value.trim() !== st.cant_reason) void save({ cant_reason: e.target.value }); }} />
          </div>
        ) : (
          <button type="button" className="min-h-11 text-sm font-semibold text-muted-foreground underline" onClick={() => setCant(true)}>
            {tr("Couldn't look around the house?")}
          </button>
        )}
        <p className="text-sm text-muted-foreground">
          {tr("Only from where it's safe and you're allowed: no ladders, no roofs, no opening gates without asking, no photos inside the house.")}
        </p>
        {missing.length ? (
          <p className="text-sm font-semibold text-red-700">{tr("Add a photo for:")} {missing.map((k) => tr(st.services.find((s) => s.key === k)?.label || k)).join(", ")}</p>
        ) : null}
        {submitWaiting ? (
          <div className="flex min-h-12 w-full items-center justify-center gap-2 rounded-xl bg-emerald-50 px-3 text-center text-[15px] font-bold text-emerald-800 ring-1 ring-emerald-200">
            <Loader2 className="h-4 w-4 shrink-0 animate-spin" />
            {tr("Submitted. It sends by itself when there's signal. You can leave.")}
          </div>
        ) : (
          <Button type="button" size="lg" disabled={!canSubmit} onClick={submit}
                  className="min-h-12 w-full text-base font-bold">
            <CheckCircle2 className="mr-2 h-4 w-4" />
            {submitted ? tr("Send the changes") : tr("Submit inspection")}
          </Button>
        )}
      </div>
    </Panel>
  );
}
