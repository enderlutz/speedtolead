// The follow-ups switch on the dark "Estimate sent" card (Alan, 2026-12-19:
// "even after I send it ... a button on estimate sent where I can turn
// follow-ups off ... like a switch"). Off pauses Sequence B where it is;
// the lead stays in Estimate Presented. On picks it back up; a follow-up
// more than a day late is skipped, never sent in a pile.
// Endpoints: GET/POST /api/followups/leads/{id}/switch.
import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { BellOff, BellRing, Loader2 } from "lucide-react";
import { api, type FollowupsSwitchState } from "@/lib/api";
import { cn } from "@/lib/utils";

function whenNext(iso: string): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleString("en-US", {
    timeZone: "America/Chicago", weekday: "short", hour: "numeric", minute: "2-digit",
  });
}

export function FollowUpsSwitch({ leadId }: { leadId: string }) {
  const [s, setS] = useState<FollowupsSwitchState | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    api.getFollowupsSwitch(leadId).then(setS).catch(() => setS(null));
  }, [leadId]);
  useEffect(() => { load(); }, [load]);

  if (!s || s.state === "none") return null;

  const flip = async () => {
    setBusy(true);
    try {
      const next = await api.setFollowupsSwitch(leadId, !s.on);
      setS(next);
      toast.success(next.on ? "Follow-ups are on again" : "Follow-ups are off. They stay in Estimate Presented.");
    } catch (e) {
      const msg = e instanceof Error ? e.message : "";
      const m = msg.match(/^\d+: (.*)$/s);
      let detail = m ? m[1] : msg;
      try { detail = JSON.parse(detail).detail || detail; } catch { /* plain text */ }
      toast.error(detail || "Couldn't switch follow-ups");
    } finally {
      setBusy(false);
    }
  };

  const next = s.on && s.state === "running" ? whenNext(s.next_due_at) : "";
  const Icon = s.on ? BellRing : BellOff;
  return (
    <div className="relative mt-3 flex items-center gap-3 rounded-xl bg-white/10 px-3 py-2 ring-1 ring-white/20">
      <Icon className={cn("h-5 w-5 shrink-0", s.on ? "text-emerald-300" : "text-white/60")} />
      <div className="min-w-0 flex-1">
        <p className="text-sm font-bold text-white">Follow-ups {s.on ? "on" : "off"}</p>
        <p className="text-xs text-white/75">{next ? `Next one ${next}` : s.why}</p>
      </div>
      {s.can_switch ? (
        <button
          type="button"
          role="switch"
          aria-checked={s.on}
          aria-label={s.on ? "Turn follow-ups off" : "Turn follow-ups on"}
          onClick={flip}
          disabled={busy}
          className="flex h-11 w-16 shrink-0 items-center justify-center touch-manipulation disabled:opacity-60"
        >
          <span className={cn("relative inline-flex h-8 w-14 items-center rounded-full transition-colors",
            s.on ? "bg-emerald-500" : "bg-white/25")}>
            <span className={cn("inline-flex h-6 w-6 items-center justify-center rounded-full bg-white shadow transition-transform",
              s.on ? "translate-x-7" : "translate-x-1")}>
              {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin text-stone-500" /> : null}
            </span>
          </span>
        </button>
      ) : null}
    </div>
  );
}
