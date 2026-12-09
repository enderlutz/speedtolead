// Design Lab → Follow-ups → Sequence B (new) (Alan, 2026-12-05; overview 2026-12-09).
// All 27 post-estimate follow-ups straight from the versioned blueprint
// (backend services/sequence_b_blueprint.py), the same file the engine's
// Sequence B is built from and renders at send time. Overview = all 27 on
// one screen; Details = every version of each follow-up side by side, labelled
// with the kind of customer who gets it, filled in for one example customer,
// with the real picture / video / link / email look (Alan 2026-12-09).
// Read only: GET /api/followups/sequence-b-blueprint. Nothing sends.
import { useEffect, useState } from "react";
import { AlertTriangle, ArrowDown, ChevronDown, ChevronUp, ExternalLink, Eye, Image as ImageIcon, ImageOff, Loader2, Mail, MessageSquare, Phone, Users, Voicemail } from "lucide-react";
import { Panel } from "@/components/Panel";
import { ACCENT } from "@/lib/accents";
import { salesApi, type BlueprintMedia, type BlueprintOverviewRow, type BlueprintSlot, type BlueprintVersion, type SequenceBBlueprint } from "@/lib/api";
import { cn, errMessage } from "@/lib/utils";

const CHANNEL: Record<string, { label: string; icon: React.ElementType }> = {
  sms: { label: "Text", icon: MessageSquare },
  mms: { label: "Text + photo", icon: MessageSquare },
  email: { label: "Email", icon: Mail },
  call_task: { label: "Call", icon: Phone },
  call_script: { label: "Call: what to say", icon: Phone },
  voicemail: { label: "Voicemail", icon: Voicemail },
  backup_sms: { label: "Backup text", icon: MessageSquare },
};

const STATUS: Record<BlueprintSlot["status"], { label: string; cls: string }> = {
  approved: { label: "Approved", cls: "bg-emerald-100 text-emerald-800" },
  pending: { label: "Pending", cls: "bg-amber-100 text-amber-900" },
  placeholder: { label: "Not written", cls: "bg-stone-200 text-stone-700" },
};

export default function SequenceBBlueprintPanel() {
  const [data, setData] = useState<SequenceBBlueprint | null>(null);
  const [err, setErr] = useState("");
  const [open, setOpen] = useState<Record<number, boolean>>({});
  const [allOpen, setAllOpen] = useState(true);
  const [mode, setMode] = useState<"overview" | "details">("overview");

  useEffect(() => {
    salesApi.sequenceBBlueprint().then(setData).catch((e) => setErr(errMessage(e, "Couldn't load the blueprint")));
  }, []);

  if (err) return <p className="rounded-xl bg-red-50 p-3 text-[15px] text-red-800">{err}</p>;
  if (!data) return <p className="flex items-center gap-2 text-[15px] text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" /> Loading…</p>;

  const live = data.slots.filter((s) => s.status !== "placeholder");
  const later = data.slots.filter((s) => s.status === "placeholder");
  const overview: BlueprintOverviewRow[] = data.overview ?? data.slots.map((s) => ({
    number: s.number, day: s.day, purpose: s.purpose, channel: (CHANNEL[s.kind] || CHANNEL.sms).label, kind: s.kind, status: s.status }));
  const showSlot = (n: number) => {
    setMode("details");
    setOpen((o) => ({ ...o, [n]: true }));
    setTimeout(() => document.getElementById(`seqb-slot-${n}`)?.scrollIntoView({ behavior: "smooth", block: "start" }), 50);
  };
  const eng = data.engine;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        {(["overview", "details"] as const).map((m) => (
          <button key={m} type="button" onClick={() => setMode(m)}
            className={cn("min-h-11 rounded-full px-5 text-[15px] font-bold ring-1",
              mode === m ? "bg-ink text-white ring-ink" : "bg-white text-ink ring-[#E4DCCB]")}>
            {m === "overview" ? "Overview (all 27)" : "Details"}
          </button>
        ))}
        <span className="text-[13px] text-muted-foreground">Version {data.version}{data.fingerprint ? ` · ${data.fingerprint}` : ""}</span>
      </div>
      {eng ? (
        <p className={cn("rounded-xl px-3 py-2 text-[14px] font-semibold",
          eng.saved && eng.matches ? "bg-emerald-50 text-emerald-900" : eng.saved ? "bg-red-50 text-red-800" : "bg-stone-100 text-stone-800")}>
          {eng.saved && eng.matches
            ? `Sending engine: same version as this screen (${eng.steps} steps, ${eng.enabled} switched on).`
            : eng.note}
        </p>
      ) : null}

      {mode === "overview" ? (
        <div className="overflow-hidden rounded-2xl border bg-white">
          <div className="hidden grid-cols-[2.25rem_8.5rem_minmax(0,1fr)_9rem] gap-x-3 border-b bg-ivory px-3 py-2 text-[13px] font-bold uppercase tracking-wide text-muted-foreground sm:grid">
            <span>#</span><span>Day</span><span>Purpose</span><span>Channel</span>
          </div>
          <ol>
            {overview.map((o) => {
              const Icon = (CHANNEL[o.kind] || CHANNEL.sms).icon;
              const st = STATUS[o.status];
              return (
                <li key={o.number} className="border-b last:border-b-0">
                  <button type="button" onClick={() => showSlot(o.number)}
                    className="grid min-h-11 w-full grid-cols-[2rem_minmax(0,1fr)] items-start gap-x-2 px-3 py-2 text-left text-[14px] hover:bg-ivory sm:grid-cols-[2.25rem_8.5rem_minmax(0,1fr)_9rem] sm:items-center sm:gap-x-3">
                    <span className="font-bold leading-snug">{o.number}</span>
                    {/* phone: purpose on top, day + channel underneath; wider: four columns */}
                    <span className="hidden text-muted-foreground sm:block">{o.day}</span>
                    <span className="min-w-0">
                      <span className="font-semibold leading-snug">{o.purpose}</span>
                      {o.status !== "approved" ? <span className={cn("ml-1.5 inline-block rounded-full px-2 py-px align-middle text-[12px] font-bold", st.cls)}>{st.label}</span> : null}
                      <span className="mt-0.5 flex flex-wrap items-center gap-x-1.5 text-[13px] text-muted-foreground sm:hidden">
                        <span>{o.day}</span><span aria-hidden>·</span>
                        <span className="inline-flex items-center gap-1 font-semibold text-ink"><Icon className="h-3.5 w-3.5" />{o.channel}</span>
                      </span>
                    </span>
                    <span className="hidden items-center gap-1 text-[13px] font-semibold sm:inline-flex"><Icon className="h-4 w-4" />{o.channel}</span>
                  </button>
                </li>
              );
            })}
          </ol>
          <p className="border-t px-3 py-2 text-[13px] text-muted-foreground">Tap a row to read its words. Approved = wording approved; it can still wait on a photo, link or setting (see Details).</p>
        </div>
      ) : null}

      {mode === "details" ? (<>
      <Panel icon={Eye} accent={ACCENT.emerald} title="Sequence B, after the estimate (new)"
        sub={`Preview only: nothing here sends or is switched on. ${data.hours}.`}>
        <div className="space-y-2 text-[15px]">
          <p>Every version of each follow-up, with who gets which. Filled in for <span className="font-semibold">{data.example_customer || "Michael in Cypress"}</span>; <Fill>highlighted</Fill> words change per customer, <Offer>gold</Offer> words are the offer sentence (only while an offer is on).</p>
          <p className="text-[14px] text-muted-foreground">
            Example times are for an estimate sent {data.example_anchor} with the walkthrough ending {data.example_walkthrough_end} (Houston).
            {data.live_offer ? ` Live offer right now: ${data.live_offer}.` : ` Offer shown: ${data.preview_offer}; no offer is approved in the Promotion Manager yet.`}
          </p>
          <button type="button" onClick={() => { setAllOpen((v) => !v); setOpen({}); }}
            className="min-h-11 rounded-full bg-white px-4 text-[14px] font-semibold text-ink ring-1 ring-[#E4DCCB]">
            {allOpen ? "Close all 27" : "Open all 27"}
          </button>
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
          <SlotRow key={s.number} s={s} channelLabel={overview.find((o) => o.number === s.number)?.channel}
            open={open[s.number] ?? allOpen} onToggle={() => setOpen((o) => ({ ...o, [s.number]: !(o[s.number] ?? allOpen) }))} />
        ))}
      </ol>

      {later.length ? (
        <div className="rounded-2xl border bg-white p-4">
          <p className="mb-2 text-[15px] font-bold">Calendar only, not written</p>
          <ul className="grid gap-1 text-[14px] text-muted-foreground sm:grid-cols-2">
            {later.map((s) => <li key={s.number}><span className="font-semibold text-ink">#{s.number}</span> {s.day}: {s.purpose}</li>)}
          </ul>
        </div>
      ) : null}

      <div className="rounded-2xl border bg-white p-4">
        <p className="mb-2 text-[15px] font-bold">Before the sequence (not counted as #1)</p>
        {data.pre_sequence.map((v) => (
          <div key={v.key} className="mb-3 last:mb-0">
            <p className="text-[14px] font-semibold">{v.when}{v.approved ? "" : " · not final"}</p>
            <p className="whitespace-pre-wrap rounded-xl bg-ivory p-3 text-[15px]">{v.body}</p>
          </div>
        ))}
      </div>
      </>) : null}
    </div>
  );
}

const Fill = ({ children }: { children: React.ReactNode }) => <span className="rounded bg-sky-100 px-0.5 font-semibold text-sky-950">{children}</span>;
const Offer = ({ children }: { children: React.ReactNode }) => <span className="rounded bg-[#F3E3B5] px-0.5 text-[#5B4300]">{children}</span>;

// The words with the per-customer bits and the offer sentence marked.
function Marked({ v }: { v: BlueprintVersion }) {
  const marks = [...v.offer_bits.map((t) => ({ t, offer: true })), ...v.filled.map((t) => ({ t, offer: false }))]
    .filter((m) => m.t).sort((a, b) => b.t.length - a.t.length);
  if (!marks.length) return <>{v.text}</>;
  const esc = (x: string) => x.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const re = new RegExp(`(${marks.map((m) => esc(m.t)).join("|")})`, "g");
  return <>{v.text.split(re).map((part, i) => {
    const m = marks.find((x) => x.t === part);
    if (!m) return <span key={i}>{part}</span>;
    return m.offer ? <Offer key={i}>{part}</Offer> : <Fill key={i}>{part}</Fill>;
  })}</>;
}

function Media({ m, compact }: { m: BlueprintMedia; compact?: boolean }) {
  if (m.type === "image") {
    return (
      <figure className="overflow-hidden rounded-xl bg-white ring-1 ring-black/5">
        <img src={m.url} alt={m.label || ""} loading="lazy" className={cn("w-full object-cover", compact ? "aspect-[3/4]" : "max-h-[420px] object-contain")} />
        {m.label ? <figcaption className="px-2 py-1 text-[13px] font-semibold">{m.label}</figcaption> : null}
      </figure>
    );
  }
  if (m.type === "video") {
    return (
      <div className="overflow-hidden rounded-xl bg-black">
        <video controls playsInline preload="none" poster={m.poster} className="mx-auto max-h-[460px] w-full">
          <source src={m.url} type="video/mp4" />
        </video>
        <p className="bg-ink px-2 py-1 text-[13px] text-white">Opens the page {m.page} · {m.label}</p>
      </div>
    );
  }
  if (m.type === "link") {
    return (
      <a href={m.url} target="_blank" rel="noreferrer" className="flex min-h-11 items-start gap-2 rounded-xl bg-white p-3 ring-1 ring-black/10 hover:bg-ivory">
        <ExternalLink className="mt-0.5 h-4 w-4 shrink-0" />
        <span className="min-w-0"><span className="block text-[13px] font-bold uppercase tracking-wide text-muted-foreground">{m.source}</span>
          <span className="block text-[15px] font-semibold">{m.label}</span>
          <span className="block break-all text-[13px] text-muted-foreground">{m.url}</span></span>
      </a>
    );
  }
  return (
    <div className="flex items-start gap-2 rounded-xl border-2 border-dashed border-amber-300 bg-amber-50/60 p-3 text-[14px] text-amber-950">
      <ImageOff className="mt-0.5 h-4 w-4 shrink-0" />
      <span><span className="font-bold">Picture {m.label === "not picked yet" ? "not picked yet" : "not made yet"}.</span> {m.note}</span>
    </div>
  );
}

function MediaBlock({ media }: { media: BlueprintMedia[] }) {
  if (!media.length) return null;
  if (media.length > 1) return <div className="grid grid-cols-3 gap-2">{media.map((m, i) => <Media key={i} m={m} compact />)}</div>;
  return <Media m={media[0]} />;
}

// What kind of touch this is, said big: a colored band, a big icon and plain words.
const KIND: Record<string, { title: string; icon: React.ElementType; band: string; dot: string; edge: string }> = {
  call_script: { title: "PHONE CALL", icon: Phone, band: "bg-emerald-100 text-emerald-950", dot: "bg-emerald-600", edge: "border-emerald-500" },
  voicemail: { title: "VOICEMAIL", icon: Voicemail, band: "bg-violet-100 text-violet-950", dot: "bg-violet-600", edge: "border-violet-500" },
  sms: { title: "TEXT MESSAGE", icon: MessageSquare, band: "bg-sky-100 text-sky-950", dot: "bg-sky-600", edge: "border-sky-500" },
  backup_sms: { title: "BACKUP TEXT", icon: MessageSquare, band: "bg-sky-100 text-sky-950", dot: "bg-sky-600", edge: "border-sky-500" },
  mms: { title: "PICTURE TEXT", icon: ImageIcon, band: "bg-sky-100 text-sky-950", dot: "bg-sky-600", edge: "border-sky-500" },
  email: { title: "EMAIL", icon: Mail, band: "bg-amber-100 text-amber-950", dot: "bg-amber-600", edge: "border-amber-500" },
};

function kindSub(channel: string, who: string): string {
  if (channel === "call_script") return `${who} calls. This is what ${who} says when they pick up.`;
  if (channel === "voicemail") return `They don't pick up. ${who} leaves this voicemail.`;
  if (channel === "backup_sms") return "The call never happened (or no voicemail could be left). This text goes out instead.";
  if (channel === "mms") return "A text from us with a picture in it.";
  if (channel === "email") return "An email from Alan.";
  return "A text from us.";
}

function VersionCard({ v, who, step, forWho }: { v: BlueprintVersion; who: string; step?: number; forWho?: "who" | "when" }) {
  const k = KIND[v.channel] || KIND.sms;
  const KI = k.icon;
  const isText = ["sms", "mms", "backup_sms"].includes(v.channel);
  return (
    <div className="flex min-w-0 flex-col overflow-hidden rounded-2xl border bg-white">
      <div className={cn("flex items-center gap-3 p-3", k.band)}>
        <span className={cn("flex h-12 w-12 shrink-0 items-center justify-center rounded-full text-white", k.dot)}><KI className="h-6 w-6" /></span>
        <span className="min-w-0 flex-1">
          <span className="block text-[18px] font-extrabold leading-tight tracking-wide">{step ? `${step}. ` : ""}{k.title}</span>
          <span className="block text-[14px] leading-snug">{kindSub(v.channel, who)}</span>
        </span>
      </div>
      <div className="flex flex-1 flex-col gap-2 p-3">
        {forWho ? (
          <p className="flex items-start gap-2 text-[15px] font-bold leading-snug"><Users className="mt-0.5 h-4 w-4 shrink-0" /><span><span className="font-normal text-muted-foreground">{forWho === "who" ? "Goes to: " : "Goes out when: "}</span>{v.when}</span></p>
        ) : null}

        {isText ? (
          <div className="max-w-[26rem] space-y-1.5 rounded-[1.25rem] rounded-bl-md bg-sky-50 p-2.5 text-[15px] leading-relaxed ring-1 ring-sky-200">
            <MediaBlock media={v.media} />
            <p className="whitespace-pre-wrap px-1">{v.text ? <Marked v={v} /> : null}</p>
          </div>
        ) : v.channel === "email" ? (
          <div className="overflow-hidden rounded-xl border">
            <div className="border-b bg-amber-50 px-3 py-2 text-[14px]">
              <p><span className="text-muted-foreground">From:</span> <span className="font-semibold">Alan | Sterling Fence Staining</span></p>
              <p><span className="text-muted-foreground">Subject:</span> <span className="font-semibold">{v.subject || "(no subject)"}</span></p>
            </div>
            <div className="space-y-3 p-3 text-[15px] leading-relaxed">
              {v.media.filter((m) => m.type === "image").map((m, i) => (
                <img key={i} src={m.url} alt={m.label || ""} className="h-20 w-20 rounded-full object-cover ring-2 ring-[#C9A44C]" />))}
              <p className="whitespace-pre-wrap"><Marked v={v} /></p>
              {v.media.filter((m) => m.type !== "image").map((m, i) => <Media key={i} m={m} />)}
            </div>
          </div>
        ) : (
          <div className={cn("rounded-r-xl border-l-4 py-2 pl-3 pr-2 text-[15px] leading-relaxed", k.edge, v.channel === "voicemail" ? "bg-violet-50" : "bg-emerald-50")}>
            <p className="whitespace-pre-wrap"><Marked v={v} /></p>
          </div>
        )}

        <p className="mt-auto flex flex-wrap items-center gap-2 pt-1 text-[13px]">
          <span className={cn("rounded-full px-2 py-0.5 font-bold", v.approved ? "bg-emerald-100 text-emerald-800" : "bg-amber-100 text-amber-900")}>
            {v.approved ? "Words approved" : "Words not approved yet"}</span>
          {v.segments > 1 ? <span className="text-muted-foreground">{v.segments} texts long</span> : null}
        </p>
      </div>
    </div>
  );
}

// A call step: per kind of customer, the call, then the voicemail, then the backup text, left to right.
function CallFlow({ versions, who }: { versions: BlueprintVersion[]; who: string }) {
  const order = ["call_script", "voicemail", "backup_sms"];
  const groups: { name: string; items: BlueprintVersion[] }[] = [];
  // Which kind of customer each set is for. Worked out here too, so the split never depends on the server's copy.
  const offerSplit = versions.some((v) => v.uses_offer) && versions.some((v) => !v.uses_offer);
  const groupOf = (v: BlueprintVersion) =>
    v.group
    || (v.key.startsWith("no_walkthrough") ? "No walkthrough (missed the call, voicemail or busy)"
      : v.key.startsWith("walkthrough") ? "Had the full walkthrough"
      : offerSplit ? (v.uses_offer ? "An offer is running" : "No offer running") : "");
  for (const v of versions) {
    const name = groupOf(v);
    const g = groups.find((x) => x.name === name);
    if (g) g.items.push(v); else groups.push({ name, items: [v] });
  }
  return (
    <div className={cn("grid items-start gap-4", groups.length > 1 && "lg:grid-cols-2")}>
      {groups.map((g) => {
        const items = [...g.items].sort((a, b) => order.indexOf(a.channel) - order.indexOf(b.channel));
        return (
          <section key={g.name || "all"} className="rounded-2xl border-2 border-dashed p-3">
            {g.name ? (
              <p className="mb-3 flex items-start gap-2 text-[17px] font-extrabold leading-snug">
                <span className="shrink-0 rounded-lg bg-ink px-2.5 py-0.5 text-[15px] tracking-wide text-white">IF</span>
                <span>{g.name}</span>
              </p>
            ) : null}
            <div className="flex flex-col items-stretch gap-2">
              {items.map((v, i) => (
                <div key={v.key} className="contents">
                  {i > 0 ? (
                    <span className="flex flex-col items-center justify-center text-muted-foreground">
                      <ArrowDown className="h-7 w-7" aria-hidden />
                      <span className="text-[13px] font-semibold">{v.channel === "voicemail" ? "no answer" : v.channel === "backup_sms" ? "call never happened" : "then"}</span>
                    </span>
                  ) : null}
                  <VersionCard v={v} who={who} step={i + 1} />
                </div>
              ))}
            </div>
          </section>
        );
      })}
    </div>
  );
}

function SlotRow({ s, open, onToggle, channelLabel }: { s: BlueprintSlot; open: boolean; onToggle: () => void; channelLabel?: string }) {
  const ch = CHANNEL[s.kind] || CHANNEL.sms;
  const Icon = ch.icon;
  const versions = s.versions ?? [];
  const st = STATUS[s.status];
  const who = s.assignee === "alan" ? "Alan" : "Lilly";
  return (
    <li id={`seqb-slot-${s.number}`} className="scroll-mt-4 rounded-2xl border bg-white">
      <button type="button" onClick={onToggle} className="flex min-h-14 w-full items-center gap-3 p-3 text-left">
        <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-ink text-[15px] font-bold text-white">{s.number}</span>
        <span className="min-w-0 flex-1">
          <span className="block text-[15px] font-bold">{s.purpose}</span>
          <span className="flex flex-wrap items-center gap-x-2 text-[14px] text-muted-foreground">
            <span>{s.day}</span>
            <span className="inline-flex items-center gap-1"><Icon className="h-4 w-4" />{channelLabel || ch.label}</span>
            {versions.length > 1 ? <span>· {versions.length} versions</span> : null}
            {s.example_due ? <span>· e.g. {s.example_due}</span> : null}
          </span>
        </span>
        <span className={cn("shrink-0 rounded-full px-2.5 py-1 text-[13px] font-bold", st.cls)}>{st.label}</span>
        {open ? <ChevronUp className="h-5 w-5 shrink-0" /> : <ChevronDown className="h-5 w-5 shrink-0" />}
      </button>
      {open ? (
        <div className="space-y-3 border-t p-3">
          {s.call_day ? (
            <p className="text-[14px] text-muted-foreground">{who} has the whole day. One team reminder in the afternoon (4 PM weekdays, 3 PM weekends) · backup text 15 min before closing if never called · no answer and no voicemail = text right away. Voicemail left = no text.</p>
          ) : null}
          {s.grace_min ? (
            <p className="text-[14px] text-muted-foreground">Reminder to the VA {s.reminder_min} min after due · backup text {s.grace_min} min after due if never called. Voicemail left = no text.</p>
          ) : null}
          {s.kind === "call_task" ? <CallFlow versions={versions} who={who} /> : (
            <div className={cn("grid gap-3", versions.length > 1 && "lg:grid-cols-2")}>
              {versions.map((v) => <VersionCard key={v.key} v={v} who={who} forWho={versions.length > 1 ? "who" : "when"} />)}
            </div>
          )}
          {s.waiting?.length ? (
            <div className="rounded-xl bg-amber-50 p-3 text-[14px] text-amber-950">
              <p className="mb-1 font-bold">Waiting on</p>
              <ul className="list-disc space-y-0.5 pl-5">{s.waiting.map((w) => <li key={w}>{w}</li>)}</ul>
            </div>
          ) : null}
          {s.notes ? <p className="text-[14px] text-muted-foreground">{s.notes}</p> : null}
        </div>
      ) : null}
    </li>
  );
}
