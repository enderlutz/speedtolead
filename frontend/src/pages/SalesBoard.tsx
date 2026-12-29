// Sales board (sprint 2026-12-01, audit §4): the one sales pipeline in five
// stages: New lead · Info needed · Estimate presented · Closed Won · Closed lost (+ Campaign completed, to the right). Closed Won means
// the $250 or a full payment came in, not "said yes". Each column shows how
// many and how much money. On a phone one column at a time (picked up top);
// on a laptop all five side by side. Tapping a card opens the lead.
// Reads GET /api/sales-board. Lives as the third tab of Opportunities;
// /sales-board opens it there.
import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { ChevronDown, ChevronUp, Loader2, MapPin, RefreshCw } from "lucide-react";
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

/** Cards a column shows before "Show more" is tapped (the server sends this many). */
const FIRST_CARDS = 50;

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

  // Columns opened all the way; they stay open through the one-minute refresh.
  const [opened, setOpened] = useState<SalesStage[]>([]);
  const toggle = (key: SalesStage) => setOpened((o) => (o.includes(key) ? o.filter((k) => k !== key) : [...o, key]));

  const turn = useRef(0);
  const load = useCallback(() => {
    const mine = ++turn.current;   // a slower, older answer never closes a column just opened
    salesApi.salesBoard(opened)
      .then((c) => { if (mine === turn.current) { setCols(c); setState("ok"); } })
      .catch((e) => {
        if (mine !== turn.current) return;
        setState(isNotLive(e) ? "not_live" : "error"); setErr(errMessage(e, "Couldn't load the board"));
      });
  }, [opened]);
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
          <Column key={c.key} col={c} open={opened.includes(c.key)} onToggle={() => toggle(c.key)} className={cn("lg:w-[calc((100%-3rem)/5)] lg:shrink-0", pick === c.key ? "" : "hidden lg:flex")} />
        ))}
      </div>
    </div>
  );
}

function Column({ col, open, onToggle, className }: { col: SalesBoardColumn; open: boolean; onToggle: () => void; className?: string }) {
  const shown = open ? col.leads : col.leads.slice(0, FIRST_CARDS);
  const hidden = col.count - shown.length;
  return (
    <div className={cn("flex min-w-0 flex-col overflow-hidden rounded-xl border border-t-4 bg-card", TOP[col.key], className)}>
      <div className="border-b p-3">
        <p className="text-base font-semibold">{col.label} <span className="text-sm font-normal text-muted-foreground">({col.count})</span></p>
        {/* Money per stage is an owner view (audit §4). */}
        {getCurrentUser()?.role === "admin" ? <p className="text-lg font-bold tabular-nums">{money(col.money)}</p> : null}
      </div>
      <div className="space-y-2 p-2 lg:max-h-[70vh] lg:overflow-y-auto">
        {!col.leads.length ? <p className="p-4 text-center text-sm text-muted-foreground">Nobody here.</p> : null}
        {shown.map((l) => <BoardCard key={l.lead_id} card={l} />)}
        {hidden > 0 || (open && col.count > FIRST_CARDS) ? (
          <Button variant="outline" className="min-h-11 w-full text-[15px]" onClick={onToggle} disabled={open && hidden > 0} aria-expanded={open}>
            {open && hidden > 0 ? <><Loader2 className="mr-1 h-4 w-4 animate-spin" /> Opening…</>
              : open ? <><ChevronUp className="mr-1 h-4 w-4" /> Show less</>
              : <><ChevronDown className="mr-1 h-4 w-4" /> Show {hidden} more</>}
          </Button>
        ) : null}
      </div>
    </div>
  );
}

// Closed lost reasons (Alan 2026-12-14): small red pills under the age, primary
// first, never cut short. Open the customer for the quote, date and Put back.
export function LostPills({ words }: { words: string[] }) {
  return (
    <div className="mt-1 flex flex-wrap gap-1">
      {words.map((w) => (
        <span key={w} className="rounded-full bg-[#FEE2E2] px-[7px] py-[3px] text-[12px] font-semibold leading-none text-[#991B1B]">{w}</span>
      ))}
    </div>
  );
}

function BoardCard({ card: l }: { card: SalesBoardCard }) {
  const age = since(l.stage_at);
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
      {l.lost_badges && l.lost_badges.length ? <LostPills words={l.lost_badges} /> : null}
    </Link>
    </div>
  );
}
