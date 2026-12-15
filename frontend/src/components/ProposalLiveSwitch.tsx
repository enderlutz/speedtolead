// The lead's latest proposal as the interactive page: the per-send switch
// (admin only, Alan and Fragne), the link, the 30-day price window, and
// the "extend the quoted price" button the office uses when they decide to
// give a late customer the old price (Alan, 2026-10-11: "your decision,
// per customer, logged").
import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { Copy, Sparkles, CalendarPlus, Eye } from "lucide-react";
import { api, getCurrentUser, type ProposalLiveState } from "@/lib/api";
import { cn } from "@/lib/utils";

function when(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

/** `variant="dark"`: one compact row for the dark "Estimate sent" card
 *  (Alan, 2026-10-27: the box under Payment links took up too much space). */
export function ProposalLiveSwitch({ leadId, variant = "card" }: { leadId: string; variant?: "card" | "dark" }) {
  const [state, setState] = useState<ProposalLiveState | null>(null);
  const [busy, setBusy] = useState(false);
  const isAdmin = getCurrentUser()?.role === "admin";

  const load = useCallback(() => {
    api.getProposalLive(leadId).then(setState).catch(() => setState(null));
  }, [leadId]);
  useEffect(() => { load(); }, [load]);

  const p = state?.proposal;
  if (!p) return null;

  const flip = async () => {
    setBusy(true);
    try {
      const next = await api.setProposalInteractive(leadId, !p.interactive);
      setState(next);
      // Tell the Send as chip on this page, so Send Now does what the switch says.
      window.dispatchEvent(new CustomEvent("proposal-live-changed", { detail: { leadId, interactive: !!next.proposal?.interactive } }));
      toast.success(p.interactive ? "Back to the PDF proposal" : "Their link now opens the interactive proposal");
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Couldn't switch");
    } finally {
      setBusy(false);
    }
  };
  const extend = async () => {
    setBusy(true);
    try {
      const next = await api.extendProposalPrice(leadId, 7);
      setState(next);
      toast.success(`Quoted price now good through ${when(next.proposal?.good_through)}`);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Couldn't extend");
    } finally {
      setBusy(false);
    }
  };
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(p.url);
      toast.success("Proposal link copied");
    } catch {
      toast.error("Couldn't copy. The link is in the address bar when you open it.");
    }
  };

  if (variant === "dark") {
    const chip = "inline-flex h-7 items-center gap-1 rounded-md bg-white/10 px-2 text-xs font-semibold text-white ring-1 ring-white/25 hover:bg-white/20 disabled:opacity-50";
    return (
      <div className="relative mt-2.5 flex flex-wrap items-center gap-x-3 gap-y-1.5 text-xs text-white/80">
        <span className="inline-flex items-center gap-1"><Sparkles className="h-3 w-3 text-gold-light" /> {p.interactive ? "Interactive page" : "PDF"} <span className="text-white/50">{p.number}</span></span>
        {p.interactive ? (
          <>
            {p.price_ends === false ? (
              <span className="font-semibold text-emerald-300">Quoted price stays</span>
            ) : (
            <span className={cn("font-semibold", p.expired ? "text-rose-300" : "text-emerald-300")}>
              {p.expired ? `Price ended ${when(p.good_through)}` : `Price good through ${when(p.good_through)}`}{p.extended_until ? " (extended)" : ""}
            </span>
            )}
            <span className="inline-flex items-center gap-1"><Eye className="h-3 w-3" /> {p.view_count} {p.view_count === 1 ? "view" : "views"}{p.last_viewed_at ? `, last ${when(p.last_viewed_at)}` : ""}</span>
            {p.price_ends === false ? null : (
              <button type="button" onClick={extend} disabled={busy} className={chip}><CalendarPlus className="h-3 w-3" /> Extend 7 days</button>
            )}
            <button type="button" onClick={copy} className={chip}><Copy className="h-3 w-3" /> Copy link</button>
          </>
        ) : null}
        {isAdmin ? (
          <button type="button" onClick={flip} disabled={busy} className={chip}>{p.interactive ? "Switch to PDF" : "Switch to interactive"}</button>
        ) : null}
      </div>
    );
  }

  return (
    <div className={cn("rounded-xl p-3 ring-1", p.interactive ? "bg-amber-50 ring-amber-300" : "bg-muted/40 ring-border")}>
      <div className="flex flex-wrap items-center gap-2">
        <Sparkles className={cn("h-4 w-4", p.interactive ? "text-amber-600" : "text-muted-foreground")} />
        <p className="text-sm font-semibold">
          {p.interactive ? "Interactive proposal is on" : "PDF proposal"}
          <span className="ml-2 text-xs font-normal text-muted-foreground">{p.number}</span>
        </p>
        <div className="ml-auto flex items-center gap-1.5">
          {p.interactive ? (
            <button type="button" onClick={copy} className="inline-flex h-7 items-center gap-1 rounded-md bg-white px-2 text-xs font-semibold ring-1 ring-border hover:bg-muted">
              <Copy className="h-3 w-3" /> Copy link
            </button>
          ) : null}
          {isAdmin ? (
            <button type="button" onClick={flip} disabled={busy}
              className={cn("h-7 rounded-md px-2.5 text-xs font-bold", p.interactive ? "bg-white text-amber-800 ring-1 ring-amber-300 hover:bg-amber-100" : "bg-amber-500 text-white hover:bg-amber-600")}>
              {p.interactive ? "Switch to PDF" : "Switch to interactive"}
            </button>
          ) : null}
        </div>
      </div>
      {p.interactive ? (
        <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
          {p.price_ends === false ? (
            <span className="font-semibold text-emerald-700">Quoted price stays (it never ends)</span>
          ) : (
          <span className={cn("font-semibold", p.expired ? "text-rose-600" : "text-emerald-700")}>
            {p.expired ? `Quoted price ended ${when(p.good_through)}` : `Quoted price good through ${when(p.good_through)}`}
            {p.extended_until ? " (extended)" : ""}
          </span>
          )}
          <span className="inline-flex items-center gap-1"><Eye className="h-3 w-3" /> {p.view_count} {p.view_count === 1 ? "view" : "views"}{p.last_viewed_at ? `, last ${when(p.last_viewed_at)}` : ""}</span>
          {p.price_ends === false ? null : (
          <button type="button" onClick={extend} disabled={busy} className="inline-flex h-7 items-center gap-1 rounded-md bg-white px-2 font-semibold text-foreground ring-1 ring-border hover:bg-muted">
            <CalendarPlus className="h-3 w-3" /> Extend quoted price 7 days
          </button>
          )}
        </div>
      ) : null}
    </div>
  );
}
