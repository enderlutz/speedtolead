// Sales board (sprint 2026-12-01, audit §4): the one sales pipeline in five
// stages: New lead · Info needed · Estimate presented · Closed Won · Closed lost (+ Campaign completed, to the right). Closed Won means
// the $250 or a full payment came in, not "said yes". Each column shows how
// many and how much money. On a phone one column at a time (picked up top);
// on a laptop all five side by side. Tapping a card opens the lead.
// Reads GET /api/sales-board. Lives as the third tab of Opportunities;
// /sales-board opens it there.
import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Loader2, MapPin, RefreshCw, RotateCcw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { closerName, getCurrentUser, isNotLive, salesApi, type SalesBoardCard, type SalesBoardColumn, type SalesStage } from "@/lib/api";
import { cn, errMessage } from "@/lib/utils";

const TOP: Record<SalesStage, string> = {
  new_lead: "border-t-stone-400",
  info_needed: "border-t-violet-500",
  estimate_sent: "border-t-amber-500",
  won: "border-t-emerald-600",
  closed: "border-t-rose-500",
  campaign_completed: "border-t-slate-500",
};

const money = (n: number) => `$${Math.round(n).toLocaleString()}`;

function since(iso: string): string {
  if (!iso) return "";
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return "";
  const days = Math.floor((Date.now() - t) / 86_400_000);
  return days <= 0 ? "today" : days === 1 ? "1 day" : `${days} days`;
}

export default function SalesBoard() {
  const [cols, setCols] = useState<SalesBoardColumn[] | null>(null);
  const [state, setState] = useState<"loading" | "ok" | "not_live" | "error">("loading");
  const [err, setErr] = useState("");
  const [pick, setPick] = useState<SalesStage>(() => {
    try { return (sessionStorage.getItem("salesboard:col") as SalesStage) || "new_lead"; } catch { return "new_lead"; }
  });
  useEffect(() => { try { sessionStorage.setItem("salesboard:col", pick); } catch { /* private mode */ } }, [pick]);

  const load = useCallback(() => {
    salesApi.salesBoard()
      .then((c) => { setCols(c); setState("ok"); })
      .catch((e) => { setState(isNotLive(e) ? "not_live" : "error"); setErr(errMessage(e, "Couldn't load the board")); });
  }, []);
  useEffect(() => {
    load();
    const t = setInterval(load, 60_000);
    return () => clearInterval(t);
  }, [load]);

  if (state === "loading") return <p className="text-sm text-muted-foreground"><Loader2 className="mr-1 inline h-4 w-4 animate-spin" />Loading the sales board…</p>;
  if (state === "not_live") return <p className="rounded-xl border border-dashed p-6 text-center text-[15px] text-muted-foreground">The sales board isn't live yet. It fills in once the five stages reach the server.</p>;
  if (state === "error" || !cols) {
    return (
      <div className="rounded-xl border border-dashed p-6 text-center text-[15px] text-muted-foreground">
        <p>{err || "Couldn't load the board."}</p>
        <Button variant="outline" className="mt-3 min-h-11" onClick={load}><RefreshCw className="mr-1 h-4 w-4" /> Try again</Button>
      </div>
    );
  }

  return (
    <div className="space-y-3">
      {/* Phone: pick one column. */}
      <div className="flex gap-1 overflow-x-auto rounded-xl bg-muted/60 p-1 lg:hidden" role="tablist" aria-label="Stages">
        {cols.map((c) => (
          <button key={c.key} type="button" role="tab" aria-selected={pick === c.key} onClick={() => setPick(c.key)}
            className={cn("flex min-h-14 w-[22%] shrink-0 flex-col items-center justify-center rounded-lg px-0.5 leading-tight",
              pick === c.key ? "bg-ink text-white shadow-sm dark:bg-gold dark:text-ink" : "text-muted-foreground")}>
            <span className="text-center text-[13px] font-bold">{c.label}</span>
            <span className="text-sm tabular-nums">{c.count}</span>
          </button>
        ))}
      </div>
      {/* Laptop: five side by side; the sixth (Campaign completed) sits to the right, one swipe away, never stacked under. */}
      <div className="grid gap-3 lg:flex lg:overflow-x-auto lg:pb-2">
        {cols.map((c) => (
          <Column key={c.key} col={c} onChanged={load} className={cn("lg:w-[calc((100%-3rem)/5)] lg:shrink-0", pick === c.key ? "" : "hidden lg:flex")} />
        ))}
      </div>
    </div>
  );
}

function Column({ col, className, onChanged }: { col: SalesBoardColumn; className?: string; onChanged: () => void }) {
  return (
    <div className={cn("flex min-w-0 flex-col overflow-hidden rounded-xl border border-t-4 bg-card", TOP[col.key], className)}>
      <div className="border-b p-3">
        <p className="text-base font-semibold">{col.label} <span className="text-sm font-normal text-muted-foreground">({col.count})</span></p>
        {/* Money per stage is an owner view (audit §4). */}
        {getCurrentUser()?.role === "admin" ? <p className="text-lg font-bold tabular-nums">{money(col.money)}</p> : null}
      </div>
      <div className="space-y-2 p-2 lg:max-h-[70vh] lg:overflow-y-auto">
        {!col.leads.length ? <p className="p-4 text-center text-sm text-muted-foreground">Nobody here.</p> : null}
        {col.leads.map((l) => <BoardCard key={l.lead_id} card={l} onChanged={onChanged} />)}
        {col.count > col.leads.length ? (
          <p className="p-2 text-center text-sm text-muted-foreground">+{col.count - col.leads.length} more not shown</p>
        ) : null}
      </div>
    </div>
  );
}

function BoardCard({ card: l, onChanged }: { card: SalesBoardCard; onChanged: () => void }) {
  const age = since(l.stage_at);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  // Alan 2026-12-13: the system moves a final no to Closed lost on its own; if it got one wrong, put them back.
  const putBack = () => {
    setBusy(true); setErr("");
    salesApi.putBack(l.lead_id).then(onChanged).catch((e) => setErr(errMessage(e, "Couldn't put them back"))).finally(() => setBusy(false));
  };
  return (
    <div className="rounded-lg border bg-background transition hover:border-gold hover:shadow-sm">
    <Link to={`/leads/${l.lead_id}`} className="block min-h-11 p-3">
      <div className="flex items-start justify-between gap-2">
        <span className="min-w-0 truncate text-[15px] font-semibold">{l.name || "Customer"}</span>
        {l.amount != null && l.amount > 0 ? <span className="shrink-0 rounded-full bg-muted px-2 py-0.5 text-[14px] font-semibold tabular-nums text-muted-foreground">{money(l.amount)}</span> : null}
      </div>
      {l.address ? <p className="flex items-center gap-1 truncate text-sm text-muted-foreground"><MapPin className="h-3.5 w-3.5 shrink-0" />{l.address}</p> : null}
      {l.owner || age || l.note ? (
        <p className="truncate text-sm text-muted-foreground">
          {[l.owner ? closerName(l.owner) : "", age ? `here ${age}` : "", l.note].filter(Boolean).join(" · ")}
        </p>
      ) : null}
      {l.lost_words ? <p className="text-sm font-semibold text-rose-700 dark:text-rose-300">{l.auto_lost ? "Moved on its own: " : ""}{l.lost_words}</p> : null}
    </Link>
    {l.auto_lost ? (
      <div className="border-t px-3 py-1.5">
        <button type="button" disabled={busy} onClick={putBack}
          className="flex min-h-11 items-center gap-1.5 text-sm font-semibold text-muted-foreground hover:text-foreground disabled:opacity-60">
          {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <RotateCcw className="h-4 w-4" />}Put back (follow-ups start again)
        </button>
        {err ? <p className="pb-1 text-sm text-red-700 dark:text-red-300">{err}</p> : null}
      </div>
    ) : null}
    </div>
  );
}
