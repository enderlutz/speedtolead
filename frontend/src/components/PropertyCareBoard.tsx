// Sales board → Property care (brief 2026-12-12, Part A): every cleaner
// inspection, actionable first. Internal name only; customers never see the
// word "upsell". The owner's switch for showing the cleaners the photo boxes
// lives here too.
import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Loader2, MapPin, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { getCurrentUser, propertyCareApi, type PcItem, type PcLane } from "@/lib/api";
import { cn, errMessage } from "@/lib/utils";
import { money } from "@/components/ATPriceGuideCard";

const TONE: Record<PcLane, string> = {
  needs_pricing: "bg-amber-100 text-amber-900",
  ready_to_send: "bg-emerald-100 text-emerald-800",
  needs_review: "bg-red-100 text-red-800",
  in_progress: "bg-sky-100 text-sky-800",
  no_opportunities: "bg-muted text-muted-foreground",
  closed: "bg-muted text-muted-foreground",
};
const ACTIVE: PcLane[] = ["needs_pricing", "ready_to_send", "needs_review"];

function age(iso: string) {
  if (!iso) return "";
  const h = Math.round((Date.now() - new Date(iso).getTime()) / 3_600_000);
  return h < 24 ? `${h}h` : `${Math.round(h / 24)}d`;
}

export default function PropertyCareBoard() {
  const [data, setData] = useState<{ lanes: { key: PcLane; label: string }[]; items: PcItem[]; crew_on: boolean } | null>(null);
  const [lane, setLane] = useState<PcLane | "active">("active");
  const [q, setQ] = useState("");
  const [loading, setLoading] = useState(false);
  const owner = getCurrentUser()?.role === "admin";

  const load = useCallback(async () => {
    setLoading(true);
    try { setData(await propertyCareApi.board()); }
    catch (e) { toast.error(errMessage(e, "Couldn't load Property care")); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { void load(); }, [load]);

  if (!data) return <div className="flex items-center gap-2 p-6 text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" />Loading…</div>;

  const count = (k: PcLane) => data.items.filter((i) => i.lane === k).length;
  const needle = q.trim().toLowerCase();
  const shown = data.items
    .filter((i) => (lane === "active" ? ACTIVE.includes(i.lane) : i.lane === lane))
    .filter((i) => !needle || `${i.name} ${i.address} ${i.submitted_by}`.toLowerCase().includes(needle))
    .sort((a, b) => ACTIVE.indexOf(a.lane) - ACTIVE.indexOf(b.lane) || (a.submitted_at < b.submitted_at ? -1 : 1));
  const labelOf = (k: PcLane) => data.lanes.find((l) => l.key === k)?.label || k;

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-1.5">
        <Button size="sm" variant={lane === "active" ? "default" : "outline"} className="min-h-11" onClick={() => setLane("active")}>
          To do ({ACTIVE.reduce((n, k) => n + count(k), 0)})
        </Button>
        {data.lanes.map((l) => (
          <Button key={l.key} size="sm" variant={lane === l.key ? "default" : "outline"} className="min-h-11" onClick={() => setLane(l.key)}>
            {l.label} ({count(l.key)})
          </Button>
        ))}
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search name, address, cleaner"
               className="h-11 min-w-48 flex-1 rounded-lg border border-input bg-background px-3 text-base" />
        <Button size="sm" variant="ghost" className="min-h-11" onClick={() => void load()} disabled={loading}>
          <RefreshCw className={cn("h-4 w-4", loading && "animate-spin")} />
        </Button>
      </div>

      <div className={cn("flex flex-wrap items-center gap-3 rounded-xl px-3 py-2 text-sm",
        data.crew_on ? "bg-emerald-50 text-emerald-900" : "bg-amber-50 text-amber-900")}>
        <span className="font-semibold">
          {data.crew_on ? "Cleaners see the Property Inspection Photos on their jobs." : "Cleaners don't see the photo boxes yet. Only the office does (to try it)."}
        </span>
        {owner ? (
          <Button size="sm" variant="outline" className="min-h-11" onClick={async () => {
            if (!data.crew_on && !confirm("Show the cleaners the Property Inspection Photos on every cleaning job?")) return;
            try { const r = await propertyCareApi.crewSwitch(!data.crew_on); setData({ ...data, crew_on: r.crew_on }); }
            catch (e) { toast.error(errMessage(e, "Couldn't switch")); }
          }}>{data.crew_on ? "Hide it from the cleaners" : "Show it to the cleaners"}</Button>
        ) : null}
      </div>

      {shown.length ? (
        <div className="grid gap-2 md:grid-cols-2 xl:grid-cols-3">
          {shown.map((i) => (
            <Link key={i.id} to={`/property-care/${i.id}`}
                  className="block rounded-2xl border bg-card p-3 transition hover:border-foreground/30">
              <div className="flex items-start justify-between gap-2">
                <span className="font-bold">{i.name || "Customer"}</span>
                <span className={cn("shrink-0 rounded-full px-2 py-0.5 text-sm font-semibold", TONE[i.lane])}>{labelOf(i.lane)}</span>
              </div>
              <p className="flex items-center gap-1 text-sm text-muted-foreground"><MapPin className="h-3.5 w-3.5" />{i.address.split(",")[0]}</p>
              {i.services.length ? (
                <p className="mt-1 text-sm">{i.services.map((s) => `${s.label} (${i.photo_counts[s.key] || 0})`).join(" · ")}</p>
              ) : i.cant_reason ? <p className="mt-1 text-sm">Couldn&apos;t look: {i.cant_reason}</p> : null}
              <p className="mt-1 flex flex-wrap gap-x-3 text-sm text-muted-foreground">
                <span>{i.submitted_by || "—"}</span>
                {i.submitted_at ? <span>{age(i.submitted_at)} ago</span> : null}
                {i.total_cents ? <span className="font-semibold text-foreground">{money(i.total_cents)} if all</span> : null}
                {i.alert_status === "failed" ? <span className="text-red-700">your text didn&apos;t send</span> : null}
              </p>
            </Link>
          ))}
        </div>
      ) : (
        <p className="rounded-xl border border-dashed p-6 text-center text-[15px] text-muted-foreground">
          {lane === "active" ? "Nothing to price right now." : "None here."}
        </p>
      )}
    </div>
  );
}
