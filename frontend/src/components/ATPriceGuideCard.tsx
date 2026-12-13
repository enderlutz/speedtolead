// A&T Pressure Washing's price list on the Pricing page (Property Care,
// 2026-12-12). The preferred price is what a Sterling customer is offered;
// the regular price is A&T's normal one, shown crossed out to a customer only
// once "this is A&T's real everyday price" is ticked. One price function on
// the server works out every price; the calculator here just asks it.
import { useEffect, useState } from "react";
import { Calculator, Loader2, Save, Waves } from "lucide-react";
import { toast } from "sonner";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { propertyCareApi, type PcGuide, type PcLine, type PcMetric, type PcService } from "@/lib/api";
import { errMessage } from "@/lib/utils";

export const money = (cents: number | null | undefined) =>
  cents == null ? "—" : (cents / 100).toLocaleString("en-US", { style: "currency", currency: "USD" });

export function MetricInputs({ metrics, value, onChange }: {
  metrics: PcMetric[]; value: Record<string, string | number>; onChange: (key: string, v: string) => void;
}) {
  return (
    <div className="grid gap-2 sm:grid-cols-2">
      {metrics.map((m) => (
        <label key={m.key} className="block text-sm">
          <span className="mb-0.5 block font-semibold">{m.label}</span>
          {m.kind === "choice" ? (
            <div className="flex gap-1.5">
              {(m.options || []).map((o) => (
                <Button key={o} type="button" size="sm" className="min-h-11 flex-1"
                        variant={String(value[m.key] ?? "") === String(o) ? "default" : "outline"}
                        onClick={() => onChange(m.key, String(o))}>{o}</Button>
              ))}
            </div>
          ) : (
            <Input className="h-11 text-base" inputMode={m.kind === "text" ? "text" : "decimal"}
                   value={String(value[m.key] ?? "")} onChange={(e) => onChange(m.key, e.target.value)} />
          )}
        </label>
      ))}
    </div>
  );
}

const centsFromDollars = (s: string): number | undefined => {
  const n = parseFloat(s);
  return Number.isFinite(n) && n >= 0 ? Math.round(n * 100) : undefined;
};

export function ATPriceGuideCard() {
  const [guide, setGuide] = useState<PcGuide | null>(null);
  const [services, setServices] = useState<PcService[]>([]);
  const [metrics, setMetrics] = useState<Record<string, PcMetric[]>>({});
  const [history, setHistory] = useState<{ at: string; by: string; version: number }[]>([]);
  const [saving, setSaving] = useState(false);
  const [svc, setSvc] = useState("house_wash");
  const [vals, setVals] = useState<Record<string, string>>({});
  const [cost, setCost] = useState("");
  const [result, setResult] = useState<PcLine | null>(null);

  useEffect(() => {
    propertyCareApi.guide()
      .then((r) => { setGuide(r.guide); setServices(r.services); setMetrics(r.metrics); setHistory(r.history); })
      .catch((e) => toast.error(errMessage(e, "Couldn't load A&T's prices")));
  }, []);

  useEffect(() => {
    const t = setTimeout(() => {
      propertyCareApi.calc(svc, vals, centsFromDollars(cost)).then(setResult).catch(() => setResult(null));
    }, 250);
    return () => clearTimeout(t);
  }, [svc, vals, cost]);

  if (!guide) return null;

  const setRate = (key: string, rk: string, side: "pref" | "reg", v: string) =>
    setGuide((g) => g && ({ ...g, services: { ...g.services, [key]: { ...g.services[key],
      rates: { ...g.services[key].rates, [rk]: { ...g.services[key].rates[rk], [side]: v } } } } }));
  const setMin = (key: string, side: "min_pref_cents" | "min_reg_cents", v: string) =>
    setGuide((g) => g && ({ ...g, services: { ...g.services, [key]: { ...g.services[key], [side]: centsFromDollars(v) ?? 0 } } }));

  const save = async () => {
    setSaving(true);
    try {
      const r = await propertyCareApi.saveGuide(guide);
      setGuide(r.guide); setHistory(r.history);
      toast.success("A&T's prices saved");
    } catch (e) { toast.error(errMessage(e, "Couldn't save (only the owner can change prices)")); }
    finally { setSaving(false); }
  };

  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="flex items-center gap-2 text-lg"><Waves className="h-5 w-5" /> A&T&apos;s Pressure Washing</CardTitle>
        <p className="text-sm text-muted-foreground">
          The extras a cleaner photographs on a Sterling job. Preferred = what a Sterling customer is offered (good for 7 days).
          Regular = A&T&apos;s normal price. Every price must keep at least 30% profit after costs.
        </p>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="overflow-x-auto">
          <table className="w-full min-w-[640px] text-sm">
            <thead>
              <tr className="border-b text-left text-muted-foreground">
                <th className="py-1.5 pr-2">Service</th><th className="pr-2">Rate</th>
                <th className="pr-2">Preferred</th><th className="pr-2">Regular</th>
                <th className="pr-2">Preferred min</th><th>Regular min</th>
              </tr>
            </thead>
            <tbody>
              {services.map((s) => {
                const g = guide.services[s.key];
                const rks = Object.keys(g.rates);
                return rks.map((rk, i) => (
                  <tr key={`${s.key}-${rk}`} className={i === rks.length - 1 ? "border-b" : ""}>
                    <td className="py-1.5 pr-2 font-semibold">{i === 0 ? s.label : ""}</td>
                    <td className="pr-2 text-muted-foreground">{g.rates[rk].label}</td>
                    {(["pref", "reg"] as const).map((side) => (
                      <td key={side} className="pr-2">
                        <Input className="h-9 w-24" inputMode="decimal" value={g.rates[rk][side]}
                               onChange={(e) => setRate(s.key, rk, side, e.target.value)} />
                      </td>
                    ))}
                    {i === 0 ? (["min_pref_cents", "min_reg_cents"] as const).map((side) => (
                      <td key={side} className="pr-2" rowSpan={rks.length}>
                        <Input className="h-9 w-24" inputMode="decimal" defaultValue={(g[side] / 100).toString()}
                               onBlur={(e) => setMin(s.key, side, e.target.value)} />
                      </td>
                    )) : null}
                  </tr>
                ));
              })}
            </tbody>
          </table>
        </div>
        <div className="flex flex-wrap items-center gap-4 text-sm">
          <label className="flex items-center gap-2">
            Least for a separate A&T visit $
            <Input className="h-9 w-24" inputMode="decimal" defaultValue={(guide.visit_min_cents / 100).toString()}
                   onBlur={(e) => setGuide({ ...guide, visit_min_cents: centsFromDollars(e.target.value) ?? 0 })} />
          </label>
          <label className="flex min-h-11 items-center gap-2">
            <input type="checkbox" className="h-5 w-5" checked={guide.regular_is_real}
                   onChange={(e) => setGuide({ ...guide, regular_is_real: e.target.checked })} />
            The regular prices are A&T&apos;s real everyday prices (only then a customer sees them crossed out)
          </label>
        </div>
        <div className="flex items-center gap-3">
          <Button onClick={() => void save()} disabled={saving}>
            {saving ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Save className="mr-2 h-4 w-4" />}Save A&T&apos;s prices
          </Button>
          <span className="text-sm text-muted-foreground">
            Version {guide.version}{history[0] ? ` · last saved by ${history[0].by} ${new Date(history[0].at).toLocaleDateString()}` : ""}.
            Prices already on an inspection don&apos;t change once sent.
          </span>
        </div>

        <div className="rounded-xl border bg-muted/30 p-3">
          <p className="mb-2 flex items-center gap-2 font-semibold"><Calculator className="h-4 w-4" /> Try a price (saves nothing)</p>
          <div className="mb-2 flex flex-wrap gap-1.5">
            {services.map((s) => (
              <Button key={s.key} size="sm" variant={svc === s.key ? "default" : "outline"} className="min-h-11"
                      onClick={() => { setSvc(s.key); setVals({}); }}>{s.label}</Button>
            ))}
          </div>
          <MetricInputs metrics={(metrics[svc] || []).filter((m) => m.kind !== "text")} value={vals}
                        onChange={(k, v) => setVals((x) => ({ ...x, [k]: v }))} />
          <label className="mt-2 block text-sm">
            <span className="mb-0.5 block font-semibold">Your total cost $ (optional)</span>
            <Input className="h-11 w-40 text-base" inputMode="decimal" value={cost} onChange={(e) => setCost(e.target.value)} />
          </label>
          {result ? (
            result.priced ? (
              <div className="mt-3 grid gap-2 text-sm sm:grid-cols-4">
                <div><span className="block text-muted-foreground">Preferred</span><b className="text-lg">{money(result.pref_cents)}</b>{result.at_minimum ? <span className="block text-muted-foreground">(the minimum)</span> : null}</div>
                <div><span className="block text-muted-foreground">Regular</span><b className="text-lg">{money(result.reg_cents)}</b></div>
                <div><span className="block text-muted-foreground">Most it can cost us</span><b className="text-lg">{money(result.max_cost_cents)}</b></div>
                <div><span className="block text-muted-foreground">Profit</span>
                  <b className="text-lg">{result.cost_cents != null && result.final_cents != null ? `${money(result.final_cents - result.cost_cents)} (${result.margin_pct}%)` : "type a cost"}</b></div>
                {result.needs_bundle ? <p className="sm:col-span-4 text-amber-800">Under the separate-visit minimum: only with another service.</p> : null}
              </div>
            ) : <p className="mt-3 text-sm text-muted-foreground">{result.problems.join(" · ")}</p>
          ) : null}
        </div>
      </CardContent>
    </Card>
  );
}
