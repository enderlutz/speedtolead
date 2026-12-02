// Closer controls on the On call page (sales sprint 2026-12-01, audit §6.3).
// Alan and Amy are EQUAL closers: each one sets Available / On a call / Off
// from the phone, both see each other's status, and a new lead is claimed
// with one tap so the two never call the same customer. The server holds
// the lock (POST /api/leads/{id}/claim); this only draws it. Until the
// backend is live the strip says so quietly and the cards stay as they were.
import { useState } from "react";
import { toast } from "sonner";
import { Hand, Loader2, Lock } from "lucide-react";
import { Button } from "@/components/ui/button";
import { closerName, isConflict, isNotLive, salesApi, type Closer, type CloserAvailability } from "@/lib/api";
import { meUsername } from "@/lib/salesClosers";
import { cn, errMessage } from "@/lib/utils";

const LOOK: Record<CloserAvailability, { label: string; dot: string; on: string }> = {
  available: { label: "Available", dot: "bg-emerald-500", on: "bg-emerald-600 text-white" },
  on_call: { label: "On a call", dot: "bg-amber-400", on: "bg-amber-400 text-amber-950" },
  off: { label: "Off", dot: "bg-stone-400", on: "bg-stone-700 text-white dark:bg-stone-500" },
};


export function CloserStrip({ closers, onChanged }: { closers: Closer[] | null | "not_live"; onChanged: (list: Closer[]) => void }) {
  const [busy, setBusy] = useState<CloserAvailability | "">("");
  if (closers === null) return null;
  if (closers === "not_live") {
    return <p className="rounded-xl border border-dashed p-3 text-sm text-muted-foreground">Closer status and Claim are not live yet.</p>;
  }
  const me = closers.find((c) => c.username.toLowerCase() === meUsername());
  const set = async (a: CloserAvailability) => {
    if (!me || me.availability === a) return;
    setBusy(a);
    const before = closers;
    onChanged(closers.map((c) => (c === me ? { ...c, availability: a, availability_at: new Date().toISOString() } : c)));
    try { await salesApi.setMyAvailability(a); toast.success(`You're ${LOOK[a].label.toLowerCase()}`); }
    catch (e) { onChanged(before); toast.error(isNotLive(e) ? "Not live yet" : errMessage(e, "Couldn't change your status")); }
    finally { setBusy(""); }
  };
  return (
    <div className="space-y-2 rounded-xl border bg-card p-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm font-semibold text-muted-foreground">Closers</span>
        {closers.map((c) => (
          <span key={c.username} className="inline-flex min-h-9 items-center gap-2 rounded-full bg-muted px-3 text-sm font-semibold">
            <span className={cn("h-2.5 w-2.5 rounded-full", LOOK[c.availability].dot)} />
            {closerName(c.username, c.name)} · {LOOK[c.availability].label}
          </span>
        ))}
        {!closers.length ? <span className="text-sm text-muted-foreground">No closers set up yet.</span> : null}
      </div>
      {me ? (
        <div className="grid grid-cols-3 gap-1 rounded-lg bg-muted/60 p-1" role="radiogroup" aria-label="My status">
          {(Object.keys(LOOK) as CloserAvailability[]).map((a) => (
            <button key={a} type="button" role="radio" aria-checked={me.availability === a} disabled={!!busy}
              onClick={() => void set(a)}
              className={cn("flex min-h-11 items-center justify-center gap-1.5 rounded-md px-1 text-sm font-bold transition",
                me.availability === a ? LOOK[a].on : "text-muted-foreground hover:bg-background")}>
              {busy === a ? <Loader2 className="h-4 w-4 animate-spin" /> : null}{LOOK[a].label}
            </button>
          ))}
        </div>
      ) : null}
    </div>
  );
}

/** The claim area on one new-lead card. `claimedBy` is the username holding it ("" = free). */
export function ClaimArea({ leadId, claimedBy, claimedByName, onClaimed, onLost }: {
  leadId: string;
  claimedBy: string;
  claimedByName?: string;
  onClaimed: (username: string) => void;
  onLost: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const mine = !!claimedBy && claimedBy.toLowerCase() === meUsername();
  if (mine) {
    return <p className="mt-2 flex min-h-11 items-center justify-center gap-1.5 rounded-lg bg-emerald-100 text-sm font-bold text-emerald-900 dark:bg-emerald-500/15 dark:text-emerald-200"><Hand className="h-4 w-4" /> You're on it</p>;
  }
  if (claimedBy) {
    return <p className="mt-2 flex min-h-11 items-center justify-center gap-1.5 rounded-lg bg-muted text-sm font-bold text-muted-foreground"><Lock className="h-4 w-4" /> {closerName(claimedBy, claimedByName)} is on it</p>;
  }
  const claim = async () => {
    setBusy(true);
    try {
      const r = await salesApi.claimLead(leadId);
      if (r.ok) { onClaimed(r.claimed_by || meUsername()); toast.success("It's yours. Call now."); }
      else { toast.message(`${closerName(r.claimed_by, r.claimed_by_name)} got it first`); onLost(); }
    } catch (e) {
      if (isConflict(e)) { toast.message("Someone else got it first"); onLost(); }
      else toast.error(isNotLive(e) ? "Claim isn't live yet" : errMessage(e, "Couldn't claim it"));
    } finally { setBusy(false); }
  };
  return (
    <Button className="mt-2 min-h-12 w-full text-base font-bold" disabled={busy} onClick={() => void claim()}>
      {busy ? <Loader2 className="mr-1.5 h-5 w-5 animate-spin" /> : <Hand className="mr-1.5 h-5 w-5" />} Claim
    </Button>
  );
}
