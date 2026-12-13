// The pricing screen for one Property Care inspection (brief 2026-12-12,
// Part A). Opens from Alan's text or the Sales board → Property care tab.
// Photos first, then for each service the size and our cost; the server
// works out the price and blocks anything under 30% profit. The customer text
// sits underneath, fully editable (Alan, 2026-12-12). Send stays off until
// Part B builds the customer page.
import { useCallback, useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { AlertTriangle, ArrowLeft, CheckCircle2, Loader2, MapPin, Send, X } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api, propertyCareApi, type CompanyCamPhoto, type PcDetail, type PcLine, type PcLinePatch } from "@/lib/api";
import { cn, errMessage } from "@/lib/utils";
import { MetricInputs, money } from "@/components/ATPriceGuideCard";
import PhotoViewer from "@/components/PhotoViewer";

const dollars = (c: number | null | undefined) => (c == null ? "" : (c / 100).toString());
const toCents = (s: string): number | undefined => {
  const n = parseFloat(s);
  return Number.isFinite(n) && n >= 0 ? Math.round(n * 100) : undefined;
};

function Photo({ leadId, p, onOpen }: { leadId: string; p: CompanyCamPhoto; onOpen: () => void }) {
  const [src, setSrc] = useState(p.from_storage ? p.url : "");
  useEffect(() => {
    if (p.from_storage) return;
    let live = true;
    void api.fetchCompanyCamPhotoUrl(leadId, p.id, "thumb").then((u) => { if (live && u) setSrc(u); });
    return () => { live = false; };
  }, [leadId, p.id, p.from_storage]);
  return (
    <button type="button" onClick={onOpen} className="block">
      {src ? <img src={src} alt="" className="aspect-square w-full rounded-lg object-cover" />
           : <div className="aspect-square w-full animate-pulse rounded-lg bg-muted" />}
    </button>
  );
}

function LineCard({ d, line, onPatch, onView }: {
  d: PcDetail; line: PcLine; onPatch: (p: PcLinePatch) => Promise<void>; onView: (i: number) => void;
}) {
  const [vals, setVals] = useState<Record<string, string | number>>(line.metrics);
  const [cost, setCost] = useState(dollars(line.cost_cents));
  const [costNote, setCostNote] = useState(line.cost_note);
  const [source, setSource] = useState(line.source);
  const [over, setOver] = useState(dollars(line.override_cents));
  const [overWhy, setOverWhy] = useState(line.override_reason);
  const photos = d.photos[line.service] || [];
  const metricsChanged = JSON.stringify(vals) !== JSON.stringify(line.metrics);

  // Sizes save as you type (after a pause), so the price follows.
  useEffect(() => {
    if (!metricsChanged) return;
    const t = setTimeout(() => void onPatch({ metrics: vals }), 600);
    return () => clearTimeout(t);
  }, [vals]); // eslint-disable-line react-hooks/exhaustive-deps

  const saveCost = () => {
    const c = toCents(cost);
    if (cost.trim() === "") { if (line.cost_cents != null) void onPatch({ clear_cost: true }); return; }
    if (c === undefined) { toast.error("Type the cost as a number"); return; }
    if (c !== line.cost_cents || costNote !== line.cost_note) void onPatch({ cost_cents: c, cost_note: costNote });
  };
  const saveOverride = () => {
    if (over.trim() === "") { if (line.override_cents != null) void onPatch({ clear_override: true }); return; }
    const c = toCents(over);
    if (c === undefined) { toast.error("Type the price as a number"); return; }
    void onPatch({ override_cents: c, override_reason: overWhy });
  };

  return (
    <section className={cn("rounded-2xl border bg-card p-3 sm:p-4", line.excluded && "opacity-60")}>
      <div className="mb-2 flex items-center justify-between gap-2">
        <h3 className="text-lg font-bold">{line.label} <span className="text-sm font-normal text-muted-foreground">· {photos.length} photo{photos.length === 1 ? "" : "s"}</span></h3>
        {line.excluded ? (
          <Button size="sm" variant="outline" className="min-h-11" onClick={() => void onPatch({ excluded: false })}>Put back</Button>
        ) : (
          <Button size="sm" variant="ghost" className="min-h-11 text-muted-foreground" onClick={() => {
            const why = prompt("Why leave this off the offer?");
            if (why && why.trim()) void onPatch({ excluded: true, exclude_reason: why.trim() });
          }}><X className="mr-1 h-4 w-4" />Leave off</Button>
        )}
      </div>
      {photos.length ? (
        <div className="mb-3 grid grid-cols-3 gap-1.5 sm:grid-cols-5">
          {photos.map((p, i) => <Photo key={p.id} leadId={d.lead_id} p={p} onOpen={() => onView(i)} />)}
        </div>
      ) : null}
      {line.excluded ? <p className="text-sm">Left off: {line.exclude_reason}</p> : (
        <div className="space-y-3">
          <MetricInputs metrics={d.metrics[line.service] || []} value={vals}
                        onChange={(k, v) => setVals((x) => ({ ...x, [k]: v }))} />
          <label className="block text-sm">
            <span className="mb-0.5 block font-semibold">Where the size came from</span>
            <Input className="h-11 text-base" value={source} placeholder="e.g. HCAD, Google Earth, the photos"
                   onChange={(e) => setSource(e.target.value)}
                   onBlur={() => { if (source !== line.source) void onPatch({ source }); }} />
          </label>
          <div className="grid gap-2 sm:grid-cols-2">
            <label className="block text-sm">
              <span className="mb-0.5 block font-semibold">Our total cost $ (crew or sub, chemicals, drive, fees)</span>
              <Input className="h-11 text-base" inputMode="decimal" value={cost}
                     onChange={(e) => setCost(e.target.value)} onBlur={saveCost} />
            </label>
            {cost.trim() === "0" || line.cost_cents === 0 ? (
              <label className="block text-sm">
                <span className="mb-0.5 block font-semibold">Why $0?</span>
                <Input className="h-11 text-base" value={costNote} onChange={(e) => setCostNote(e.target.value)} onBlur={saveCost} />
              </label>
            ) : null}
          </div>
          <div className="grid gap-2 rounded-xl bg-muted/40 p-3 text-sm sm:grid-cols-4">
            <div><span className="block text-muted-foreground">Price from the list</span><b className="text-lg">{money(line.pref_cents)}</b></div>
            <div><span className="block text-muted-foreground">Regular</span><b className="text-lg">{money(line.reg_cents)}</b>
              <span className="block text-muted-foreground">{line.show_regular ? "shown crossed out" : "not shown to the customer"}</span></div>
            <div><span className="block text-muted-foreground">Most it can cost us</span><b className="text-lg">{money(line.max_cost_cents)}</b></div>
            <div><span className="block text-muted-foreground">Profit</span>
              <b className={cn("text-lg", line.margin_pct != null && line.margin_pct < 30 && "text-red-700")}>
                {line.margin_pct != null && line.final_cents != null && line.cost_cents != null
                  ? `${money(line.final_cents - line.cost_cents)} (${line.margin_pct}%)` : "—"}
              </b></div>
          </div>
          <div className="grid gap-2 sm:grid-cols-2">
            <label className="block text-sm">
              <span className="mb-0.5 block font-semibold">Change the price $ (optional)</span>
              <Input className="h-11 text-base" inputMode="decimal" value={over} placeholder={dollars(line.pref_cents)}
                     onChange={(e) => setOver(e.target.value)} onBlur={saveOverride} />
            </label>
            {over.trim() ? (
              <label className="block text-sm">
                <span className="mb-0.5 block font-semibold">Why?</span>
                <Input className="h-11 text-base" value={overWhy} onChange={(e) => setOverWhy(e.target.value)} onBlur={saveOverride} />
              </label>
            ) : null}
          </div>
          {line.needs_bundle ? <p className="text-sm font-semibold text-amber-800">Under the separate-visit minimum: offered only with another service.</p> : null}
          {line.note ? <p className="text-sm text-muted-foreground">{line.note}</p> : null}
          {line.problems.length ? (
            <ul className="space-y-0.5 text-sm font-semibold text-red-700">
              {line.problems.map((p) => <li key={p} className="flex gap-1.5"><AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />{p}</li>)}
            </ul>
          ) : <p className="flex items-center gap-1.5 text-sm font-semibold text-emerald-700"><CheckCircle2 className="h-4 w-4" />Ready: {money(line.final_cents)}</p>}
        </div>
      )}
    </section>
  );
}

export default function PropertyCareQuote() {
  const { id = "" } = useParams();
  const [d, setD] = useState<PcDetail | null>(null);
  const [err, setErr] = useState("");
  const [msg, setMsg] = useState("");
  const [viewer, setViewer] = useState<{ service: string; i: number } | null>(null);

  const load = useCallback(async () => {
    try { const r = await propertyCareApi.detail(id); setD(r); setMsg(r.message); }
    catch (e) { setErr(errMessage(e, "Couldn't load this inspection")); }
  }, [id]);
  useEffect(() => { void load(); }, [load]);

  if (err) return <p className="p-6 text-red-700">{err}</p>;
  if (!d) return <div className="flex items-center gap-2 p-6 text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" />Loading…</div>;

  const patchLine = async (service: string, p: PcLinePatch) => {
    try { setD(await propertyCareApi.patch(id, { lines: { [service]: p } })); }
    catch (e) { toast.error(errMessage(e, "Couldn't save")); }
  };
  const offered = d.lines.filter((l) => !l.excluded);
  const regularTotal = offered.every((l) => l.show_regular) ? offered.reduce((n, l) => n + (l.reg_cents || 0), 0) : null;
  const closed = d.lane === "closed";

  return (
    <div className="mx-auto max-w-3xl space-y-4 p-4 md:p-6">
      <Link to="/sales-board?tab=care" className="inline-flex min-h-11 items-center gap-1 text-sm font-semibold text-muted-foreground">
        <ArrowLeft className="h-4 w-4" /> Property care
      </Link>
      <header className="rounded-2xl border bg-card p-4">
        <h1 className="text-xl font-bold"><Link to={`/leads/${d.lead_id}`} className="hover:underline">{d.name || "Customer"}</Link></h1>
        <p className="flex items-center gap-1 text-sm text-muted-foreground"><MapPin className="h-4 w-4" />{d.address}</p>
        <p className="mt-1 text-sm text-muted-foreground">
          Inspection by {d.submitted_by || "—"}{d.submitted_at ? ` · ${new Date(d.submitted_at).toLocaleString()}` : ""}
          {d.revision ? ` · changed ${d.revision}×` : ""} · <Link to={`/leads/${d.lead_id}`} className="underline">open the lead</Link>
        </p>
        {d.cant_reason ? <p className="mt-2 rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-900">Couldn&apos;t look around: {d.cant_reason}</p> : null}
        {closed ? <p className="mt-2 rounded-lg bg-muted px-3 py-2 text-sm">Closed: {d.close_reason}</p> : null}
      </header>

      {d.lines.length ? d.lines.map((l) => (
        <LineCard key={l.service} d={d} line={l} onPatch={(p) => patchLine(l.service, p)}
                  onView={(i) => setViewer({ service: l.service, i })} />
      )) : <p className="rounded-2xl border bg-card p-4 text-sm">The cleaner found nothing to offer here.</p>}

      {d.lines.length ? (
        <section className="space-y-3 rounded-2xl border bg-card p-4">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h2 className="text-lg font-bold">If they pick everything</h2>
            <span className="text-lg font-bold">{money(d.total_cents)}
              {regularTotal ? <span className="ml-2 text-sm font-normal text-muted-foreground line-through">{money(regularTotal)}</span> : null}
            </span>
          </div>
          <label className="block">
            <span className="mb-1 block text-sm font-semibold">The text to the customer (edit it however you like; [link] becomes their page)</span>
            <textarea rows={5} value={msg} onChange={(e) => setMsg(e.target.value)}
                      className="w-full rounded-lg border border-input bg-background px-3 py-2 text-base" />
          </label>
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="outline" className="min-h-11" disabled={msg === d.message} onClick={async () => {
              try { const r = await propertyCareApi.patch(id, { message: msg }); setD(r); setMsg(r.message); toast.success("Text saved"); }
              catch (e) { toast.error(errMessage(e, "Couldn't save the text")); }
            }}>Save the text</Button>
            <span className={cn("text-sm", msg.length > 320 ? "text-amber-800" : "text-muted-foreground")}>
              {msg.length} characters{msg.length > 320 ? " (goes as 2+ texts)" : ""}
            </span>
          </div>
          <Button size="lg" className="min-h-12 w-full" disabled title="Comes in Part B, with the customer page">
            <Send className="mr-2 h-4 w-4" /> Send to the customer (coming next, with the customer page)
          </Button>
          <p className="text-sm text-muted-foreground">
            {d.lane === "ready_to_send" ? "Everything is priced and keeps 30%." : "Price every service (or leave it off) before this can go."}
          </p>
        </section>
      ) : null}

      <div className="flex justify-end">
        {closed ? (
          <Button variant="outline" className="min-h-11" onClick={async () => setD(await propertyCareApi.patch(id, { reopen: true }))}>Reopen</Button>
        ) : (
          <Button variant="ghost" className="min-h-11 text-muted-foreground" onClick={async () => {
            const why = prompt("Why close it? (e.g. customer not interested, moving)");
            if (why && why.trim()) setD(await propertyCareApi.patch(id, { close_reason: why.trim() }));
          }}>Close this one</Button>
        )}
      </div>

      {viewer ? (
        <PhotoViewer leadId={d.lead_id} photos={d.photos[viewer.service] || []} start={viewer.i}
                     title={d.lines.find((l) => l.service === viewer.service)?.label || ""}
                     onClose={() => setViewer(null)} />
      ) : null}
    </div>
  );
}
