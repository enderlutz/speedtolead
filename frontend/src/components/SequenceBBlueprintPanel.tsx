// Design Lab → Follow-ups → Sequence B (new) (Alan, 2026-12-05).
// The owner's approved post-estimate follow-ups from the Dec 5 handoff:
// #1-9 word for word, #10 pending, #11-27 calendar labels. Pick a made-up
// customer and offer on/off to read exactly what each would get and when.
// Read only: GET /api/followups/sequence-b-blueprint. Nothing sends.
import { useEffect, useState } from "react";
import { AlertTriangle, ChevronDown, ChevronUp, Eye, Loader2, Mail, MessageSquare, Phone, Voicemail } from "lucide-react";
import { Panel } from "@/components/Panel";
import { ACCENT } from "@/lib/accents";
import { salesApi, type BlueprintSlot, type BlueprintTouch, type SequenceBBlueprint } from "@/lib/api";
import { cn, errMessage } from "@/lib/utils";

const CHANNEL: Record<string, { label: string; icon: React.ElementType }> = {
  sms: { label: "Text", icon: MessageSquare },
  mms: { label: "Text + photo", icon: MessageSquare },
  email: { label: "Email", icon: Mail },
  call_task: { label: "Call (VA)", icon: Phone },
  call_script: { label: "Call: what to say", icon: Phone },
  voicemail: { label: "Voicemail", icon: Voicemail },
  backup_sms: { label: "Backup text", icon: MessageSquare },
};

const STATUS: Record<BlueprintSlot["status"], { label: string; cls: string }> = {
  approved: { label: "Approved", cls: "bg-emerald-100 text-emerald-800" },
  pending: { label: "Pending", cls: "bg-amber-100 text-amber-900" },
  placeholder: { label: "Not written", cls: "bg-stone-200 text-stone-700" },
};

const BLOCKED: Record<string, string> = {
  missing_agent: "needs the real caller's name",
  missing_video_url: "waits for a live, checked video page",
  missing_verified_article_url: "no article yet",
  missing_offer_clause: "offer wording missing",
  "wording not approved yet": "wording waiting on Alan",
  "not approved": "not approved",
  "calendar label only": "label only, never runs",
};

const blockedText = (b: string) => BLOCKED[b] || b.replace("asset not ready: ", "photo/file not ready: ").replace(/_/g, " ");

export default function SequenceBBlueprintPanel() {
  const [data, setData] = useState<SequenceBBlueprint | null>(null);
  const [err, setErr] = useState("");
  const [who, setWho] = useState("michael");
  const [offer, setOffer] = useState(true);
  const [open, setOpen] = useState<Record<number, boolean>>({ 1: true });

  useEffect(() => {
    salesApi.sequenceBBlueprint().then(setData).catch((e) => setErr(errMessage(e, "Couldn't load the blueprint")));
  }, []);

  if (err) return <p className="rounded-xl bg-red-50 p-3 text-[15px] text-red-800">{err}</p>;
  if (!data) return <p className="flex items-center gap-2 text-[15px] text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" /> Loading…</p>;

  const live = data.slots.filter((s) => s.status !== "placeholder");
  const later = data.slots.filter((s) => s.status === "placeholder");

  return (
    <div className="space-y-4">
      <Panel icon={Eye} accent={ACCENT.emerald} title="Sequence B, after the estimate (new)"
        sub={`Preview only: nothing here sends or is switched on. ${data.hours}.`}>
        <div className="space-y-3 text-[15px]">
          <div>
            <p className="mb-1.5 font-bold">Show it for</p>
            <div className="flex flex-wrap gap-2">
              {Object.entries(data.samples).map(([k, label]) => (
                <button key={k} type="button" onClick={() => setWho(k)}
                  className={cn("min-h-11 rounded-full px-4 text-left text-[14px] font-semibold ring-1",
                    who === k ? "bg-ink text-white ring-ink" : "bg-white text-ink ring-[#E4DCCB]")}>
                  {label}
                </button>
              ))}
            </div>
          </div>
          <div className="flex flex-wrap gap-2">
            {[true, false].map((on) => (
              <button key={String(on)} type="button" onClick={() => setOffer(on)}
                className={cn("min-h-11 rounded-full px-4 text-[14px] font-semibold ring-1",
                  offer === on ? "bg-ink text-white ring-ink" : "bg-white text-ink ring-[#E4DCCB]")}>
                {on ? `With offer: ${data.preview_offer}` : "No active offer"}
              </button>
            ))}
          </div>
          <p className="text-[14px] text-muted-foreground">
            Times shown for an estimate sent {data.example_anchor} with the walkthrough ending {data.example_walkthrough_end} (Houston).
            {data.live_offer ? ` Live offer right now: ${data.live_offer}.` : " No offer is approved in the Promotion Manager yet."}
          </p>
        </div>
      </Panel>

      <div className="rounded-2xl border border-amber-300 bg-amber-50 p-4">
        <p className="mb-2 flex items-center gap-2 text-[15px] font-bold text-amber-950"><AlertTriangle className="h-5 w-5" /> Before it can go live</p>
        <ul className="list-disc space-y-1 pl-5 text-[14px] text-amber-950">
          {data.blockers.map((b) => <li key={b}>{b}</li>)}
        </ul>
        {data.problems.length ? <p className="mt-2 text-[14px] font-bold text-red-700">Blueprint problems: {data.problems.join("; ")}</p> : null}
      </div>

      <ol className="space-y-2">
        {live.map((s) => (
          <SlotRow key={s.number} s={s} who={who} offer={offer}
            open={!!open[s.number]} onToggle={() => setOpen((o) => ({ ...o, [s.number]: !o[s.number] }))} />
        ))}
      </ol>

      <div className="rounded-2xl border bg-white p-4">
        <p className="mb-2 text-[15px] font-bold">#11 to #27: calendar only, not written</p>
        <ul className="grid gap-1 text-[14px] text-muted-foreground sm:grid-cols-2">
          {later.map((s) => <li key={s.number}><span className="font-semibold text-ink">#{s.number}</span> {s.day}: {s.purpose}</li>)}
        </ul>
      </div>

      <div className="rounded-2xl border bg-white p-4">
        <p className="mb-2 text-[15px] font-bold">Before the sequence (not counted as #1)</p>
        {data.pre_sequence.map((v) => (
          <div key={v.key} className="mb-3 last:mb-0">
            <p className="text-[14px] font-semibold">{v.when}{v.approved ? "" : " · not final"}</p>
            <p className="whitespace-pre-wrap rounded-xl bg-ivory p-3 text-[15px]">{v.body}</p>
          </div>
        ))}
      </div>
    </div>
  );
}

function SlotRow({ s, who, offer, open, onToggle }: { s: BlueprintSlot; who: string; offer: boolean; open: boolean; onToggle: () => void }) {
  const ch = CHANNEL[s.kind] || CHANNEL.sms;
  const Icon = ch.icon;
  const touches: BlueprintTouch[] = s.previews?.[who]?.[offer ? "offer" : "no_offer"] ?? [];
  const st = STATUS[s.status];
  return (
    <li className="rounded-2xl border bg-white">
      <button type="button" onClick={onToggle} className="flex min-h-14 w-full items-center gap-3 p-3 text-left">
        <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-ink text-[15px] font-bold text-white">{s.number}</span>
        <span className="min-w-0 flex-1">
          <span className="block text-[15px] font-bold">{s.purpose}</span>
          <span className="flex flex-wrap items-center gap-x-2 text-[14px] text-muted-foreground">
            <span>{s.day}</span>
            <span className="inline-flex items-center gap-1"><Icon className="h-4 w-4" />{ch.label}</span>
            {s.example_due ? <span>· e.g. {s.example_due}</span> : null}
          </span>
        </span>
        <span className={cn("shrink-0 rounded-full px-2.5 py-1 text-[13px] font-bold", st.cls)}>{st.label}</span>
        {open ? <ChevronUp className="h-5 w-5 shrink-0" /> : <ChevronDown className="h-5 w-5 shrink-0" />}
      </button>
      {open ? (
        <div className="space-y-3 border-t p-3">
          {s.grace_min ? (
            <p className="text-[14px] text-muted-foreground">Reminder to the VA {s.reminder_min} min after due · backup text {s.grace_min} min after due if never called. Voicemail left = no text.</p>
          ) : null}
          {touches.map((t) => {
            const c = CHANNEL[t.channel] || CHANNEL.sms;
            const CI = c.icon;
            return (
              <div key={t.variant}>
                <p className="mb-1 flex flex-wrap items-center gap-2 text-[14px] font-semibold">
                  <CI className="h-4 w-4" />{c.label}<span className="font-normal text-muted-foreground">· {t.when}</span>
                </p>
                {t.subject ? <p className="text-[14px]"><span className="font-semibold">Subject:</span> {t.subject}</p> : null}
                {t.text ? <p className="whitespace-pre-wrap rounded-xl bg-ivory p-3 text-[15px] leading-relaxed">{t.text}</p> : null}
                <p className="mt-1 flex flex-wrap gap-2 text-[13px]">
                  {t.blocked ? <span className="rounded-full bg-amber-100 px-2 py-0.5 font-semibold text-amber-900">Can't go out yet: {blockedText(t.blocked)}</span> : null}
                  {t.dropped.map((d) => <span key={d} className="rounded-full bg-stone-100 px-2 py-0.5">{d === "first_name" ? "no first name: \"there\"" : `${d.replace(/_/g, " ")} unknown: left out`}</span>)}
                  {t.segments ? <span className="rounded-full bg-stone-100 px-2 py-0.5">{t.segments} text{t.segments > 1 ? "s" : ""} ({t.encoding})</span> : null}
                </p>
              </div>
            );
          })}
          {s.notes ? <p className="text-[14px] text-muted-foreground">{s.notes}</p> : null}
        </div>
      ) : null}
    </li>
  );
}
