// A&B sequence -> Piggy bank (Alan, 2026-12-09: "we create the piggy bank").
// Follow-up 3 can send a customer a picture of a fence the same age as
// theirs that we finished. This is where those jobs get picked: every
// finished job with after photos, grouped by fence age. Pick one after photo
// (and a before photo if you want), save, then approve. Only approved jobs
// are ever sent, and only their picked photos become reachable by a link.
// Saving and approving send nothing.
import { useEffect, useMemo, useState } from "react";
import { CheckCircle2, ImageIcon, Loader2, PiggyBank as PiggyIcon } from "lucide-react";
import { Panel } from "@/components/Panel";
import { ACCENT } from "@/lib/accents";
import { salesApi, type PiggyBank, type PiggyJob } from "@/lib/api";
import { cn, errMessage } from "@/lib/utils";

const SHOWN = 6;   // photos shown per row before "show all"

function Thumb({ id, picked, onPick, label }: { id: string; picked: boolean; onPick: () => void; label: string }) {
  const [src, setSrc] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    let made: string | null = null;
    salesApi.piggyThumb(id).then((u) => { made = u; if (live) setSrc(u); });
    return () => { live = false; if (made) URL.revokeObjectURL(made); };
  }, [id]);
  return (
    <button type="button" onClick={onPick} aria-pressed={picked} aria-label={label}
      className={cn("relative h-24 w-24 shrink-0 overflow-hidden rounded-xl border-2 bg-stone-100",
        picked ? "border-emerald-600 ring-2 ring-emerald-300" : "border-transparent")}>
      {src ? <img src={src} alt="" className="h-full w-full object-cover" /> : <span className="flex h-full items-center justify-center"><Loader2 className="h-5 w-5 animate-spin text-muted-foreground" /></span>}
      {picked ? <span className="absolute right-1 top-1 rounded-full bg-emerald-600 p-0.5 text-white"><CheckCircle2 className="h-4 w-4" /></span> : null}
    </button>
  );
}

function PhotoRow({ title, ids, picked, onPick }: { title: string; ids: string[]; picked: string; onPick: (id: string) => void }) {
  const [all, setAll] = useState(false);
  const shown = all ? ids : ids.slice(0, SHOWN);
  if (!ids.length) return null;
  return (
    <div>
      <p className="mb-1 text-[14px] font-semibold">{title}</p>
      <div className="flex flex-wrap gap-2">
        {shown.map((id) => <Thumb key={id} id={id} picked={picked === id} onPick={() => onPick(picked === id ? "" : id)} label={title} />)}
        {ids.length > SHOWN && !all ? (
          <button type="button" onClick={() => setAll(true)} className="h-24 rounded-xl border px-3 text-[14px] font-semibold">Show all {ids.length}</button>
        ) : null}
      </div>
    </div>
  );
}

const FENCE_AGES = ["Brand new (less than 6 months)", "1-6 years", "6-15 years", "Older than 15 years"];

function JobCard({ job, onChanged }: { job: PiggyJob; onChanged: () => void }) {
  const saved = job.example?.photos ?? [];
  const [open, setOpen] = useState(false);
  const [after, setAfter] = useState(saved.find((p) => job.after.includes(p)) ?? "");
  const [before, setBefore] = useState(saved.find((p) => job.before.includes(p)) ?? "");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const approved = !!job.example?.approved;
  const [color, setColor] = useState(job.color || "");
  useEffect(() => { setColor(job.color || ""); }, [job.color]);
  const [age, setAge] = useState(job.fence_age || "");
  useEffect(() => { setAge(job.fence_age || ""); }, [job.fence_age]);
  const picks = [before, after].filter(Boolean);
  const dirty = picks.join() !== saved.join();

  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true); setErr("");
    try { await fn(); onChanged(); } catch (e) { setErr(errMessage(e, "That didn't save")); } finally { setBusy(false); }
  };
  const approve = () => run(async () => {
    let id = job.example?.id ?? "";
    if (dirty || !id) id = (await salesApi.piggySave(job.lead_id, picks)).id;
    await salesApi.piggyApprove(id, true);
  });

  return (
    <div className={cn("rounded-2xl border p-3", approved ? "border-emerald-300 bg-emerald-50" : "bg-white")}>
      <button type="button" onClick={() => setOpen((o) => !o)} className="flex min-h-11 w-full flex-wrap items-center gap-x-3 gap-y-1 text-left">
        <span className="text-[15px] font-bold">{job.name || "Customer"}</span>
        <span className="text-[14px] text-muted-foreground">{job.city || "No city on the address"} · finished {job.finished_on || "?"}{job.color ? ` · ${job.color}` : ""}</span>
        <span className="ml-auto flex items-center gap-2">
          {approved ? <span className="inline-flex items-center gap-1 rounded-full bg-emerald-600 px-2.5 py-1 text-[13px] font-bold text-white"><CheckCircle2 className="h-4 w-4" />In the piggy bank</span>
            : job.example ? <span className="rounded-full bg-amber-100 px-2.5 py-1 text-[13px] font-bold text-amber-900">Saved, not approved</span> : null}
          <span className="text-[13px] text-muted-foreground">{job.after.length} after · {job.before.length} before</span>
        </span>
      </button>
      {open ? (
        <div className="mt-3 space-y-3">
          <div className="flex flex-wrap items-center gap-2">
            <label className="text-[14px] font-semibold" htmlFor={`color-${job.lead_id}`}>Color</label>
            <input id={`color-${job.lead_id}`} value={color} onChange={(e) => setColor(e.target.value)}
              placeholder="e.g. Pine Bark · Valspar · Solid"
              className="min-h-11 min-w-[260px] flex-1 rounded-xl border px-3 text-[15px]" />
            {color.trim() && color.trim() !== (job.color || "") ? (
              <button type="button" disabled={busy} onClick={() => run(() => salesApi.piggyJobColor(job.lead_id, color.trim()))}
                className="min-h-11 rounded-xl border bg-white px-4 text-[15px] font-semibold disabled:opacity-40">Save color</button>
            ) : null}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <label className="text-[14px] font-semibold" htmlFor={`age-${job.lead_id}`}>Fence age</label>
            <select id={`age-${job.lead_id}`} value={FENCE_AGES.includes(age) ? age : ""} onChange={(e) => setAge(e.target.value)}
              className="min-h-11 min-w-[260px] flex-1 rounded-xl border bg-white px-3 text-[15px]">
              <option value="" disabled>{job.fence_age ? `On file: ${job.fence_age}` : "Not known yet"}</option>
              {FENCE_AGES.map((a) => <option key={a} value={a}>{a}</option>)}
            </select>
            {age && age !== (job.fence_age || "") && FENCE_AGES.includes(age) ? (
              <button type="button" disabled={busy} onClick={() => run(() => salesApi.piggyJobAge(job.lead_id, age))}
                className="min-h-11 rounded-xl border bg-white px-4 text-[15px] font-semibold disabled:opacity-40">Save age</button>
            ) : null}
          </div>
          <p className="text-[13px] text-muted-foreground">Saving the age changes it everywhere for this customer: their profile, their estimates (prices stay the same), the piggy bank and GHL.</p>
          <PhotoRow title="1. Pick the AFTER photo (needed)" ids={job.after} picked={after} onPick={setAfter} />
          <PhotoRow title="2. Pick a BEFORE photo (optional)" ids={job.before} picked={before} onPick={setBefore} />
          {!job.city ? <p className="text-[14px] font-semibold text-red-700">This job has no city or known zip on its address. The text names the city, so it can&apos;t be used.</p> : null}
          {err ? <p className="text-[14px] font-semibold text-red-700">{err}</p> : null}
          <div className="flex flex-wrap items-center gap-2">
            {!approved || dirty ? (
              <button type="button" disabled={busy || !after || !job.city} onClick={approve}
                className="min-h-11 rounded-xl bg-emerald-600 px-4 text-[15px] font-bold text-white disabled:opacity-40">
                {busy ? "Saving…" : "Approve for follow-up 3"}
              </button>
            ) : null}
            {approved ? (
              <button type="button" disabled={busy} onClick={() => run(() => salesApi.piggyApprove(job.example!.id, false))}
                className="min-h-11 rounded-xl border px-4 text-[15px] font-semibold disabled:opacity-40">Take it out</button>
            ) : null}
            <span className="text-[13px] text-muted-foreground">Approving sends nothing. It only lets follow-up 3 use this job.</span>
          </div>
        </div>
      ) : null}
    </div>
  );
}

export default function PiggyBankPanel() {
  const [data, setData] = useState<PiggyBank | null>(null);
  const [err, setErr] = useState("");
  const load = () => salesApi.piggyBank().then(setData).catch((e) => setErr(errMessage(e, "Couldn't load the piggy bank")));
  useEffect(() => { load(); }, []);
  const groups = useMemo(() => (data?.brackets ?? []).map((b) => ({ ...b, list: (data?.jobs ?? []).filter((j) => j.bracket === b.key) })), [data]);
  const unknown = useMemo(() => (data?.jobs ?? []).filter((j) => !j.bracket), [data]);

  if (err) return <p className="rounded-xl bg-red-50 p-4 text-[15px] font-semibold text-red-800">{err}</p>;
  if (!data) return <p className="flex items-center gap-2 p-4 text-[15px]"><Loader2 className="h-5 w-5 animate-spin" />Loading the piggy bank…</p>;

  return (
    <div className="space-y-4">
      <Panel icon={PiggyIcon} accent={ACCENT.gold} title="Piggy bank: finished fences for follow-up 3"
        sub="Follow-up 3 can send a customer a picture of a fence the same age as theirs. It only uses jobs approved here.">
        <div className="grid grid-cols-2 gap-2 md:grid-cols-4">
          {data.brackets.map((b) => (
            <div key={b.key} className={cn("rounded-xl border p-3", b.approved ? "border-emerald-300 bg-emerald-50" : "border-amber-300 bg-amber-50")}>
              <p className="text-[14px] font-semibold">{b.label}</p>
              <p className="text-[22px] font-bold tabular-nums">{b.approved} <span className="text-[14px] font-semibold text-muted-foreground">approved</span></p>
              <p className="text-[13px] text-muted-foreground">{b.jobs} finished job{b.jobs === 1 ? "" : "s"} to pick from</p>
            </div>
          ))}
        </div>
        <p className="mt-3 text-[14px] text-muted-foreground">
          A fence age with 0 approved gets the words-only version of follow-up 3. Tap a job, pick the photos, approve.
        </p>
      </Panel>
      {groups.map((g) => (
        <Panel key={g.key} icon={ImageIcon} accent={ACCENT.slate} title={`${g.label} · ${g.list.length} job${g.list.length === 1 ? "" : "s"}`}>
          {g.list.length ? <div className="space-y-2">{g.list.map((j) => <JobCard key={j.lead_id} job={j} onChanged={load} />)}</div>
            : <p className="text-[15px] text-muted-foreground">No finished job with after photos at this fence age yet.</p>}
        </Panel>
      ))}
      {unknown.length ? (
        <p className="text-[14px] text-muted-foreground">{unknown.length} more finished job{unknown.length === 1 ? " has" : "s have"} after photos but no fence age on file, so they can't be matched.</p>
      ) : null}
    </div>
  );
}
