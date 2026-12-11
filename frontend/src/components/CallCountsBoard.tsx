// Calls per person, this week and today (Alan, 2026-11-11). Counts only when
// the caller's name reached the customer; double dials are one call. The
// same board sits on the On call page and in the top-right corner of the
// Hit List (Alan, 2026-12-10: "so it's visible").
import { useEffect, useState } from "react";
import { api, type OnCallCallCounts } from "@/lib/api";

export default function CallCountsBoard() {
  const [data, setData] = useState<OnCallCallCounts | null>(null);
  useEffect(() => {
    let live = true;
    const load = () => api.onCallCallCounts().then((d) => { if (live) setData(d); }).catch(() => {});
    load();
    const t = setInterval(load, 60_000);
    return () => { live = false; clearInterval(t); };
  }, []);
  const checking = (n: number) => (n > 0 ? <span className="ml-1 text-sm font-normal text-muted-foreground">(+{n} checking)</span> : null);
  return (
    <div className="w-full rounded-lg border border-gold/40 bg-white p-3 shadow-sm dark:bg-card sm:w-80">
      <div className="mb-1 text-base font-semibold text-ink dark:text-foreground">Calls</div>
      <table className="w-full text-[15px]">
        <thead>
          <tr className="text-left text-sm text-muted-foreground">
            <th className="py-1 font-medium">Name</th>
            <th className="py-1 text-right font-medium">This week</th>
            <th className="py-1 text-right font-medium">Today</th>
          </tr>
        </thead>
        <tbody>
          {(data?.people ?? []).map((p) => (
            <tr key={p.name} className="border-t border-ink/10 dark:border-border">
              <td className="py-1.5 font-medium text-ink dark:text-foreground">{p.name}</td>
              <td className="py-1.5 text-right text-xl font-bold tabular-nums text-ink dark:text-foreground">{p.week}{checking(p.waiting_week)}</td>
              <td className="py-1.5 text-right text-xl font-bold tabular-nums text-cedar">{p.today}{checking(p.waiting_today)}</td>
            </tr>
          ))}
          {!data ? <tr><td colSpan={3} className="py-2 text-sm text-muted-foreground">Loading…</td></tr> : null}
        </tbody>
      </table>
      <p className="mt-1 text-sm text-muted-foreground">Counts when your name reaches the customer · double dials = 1</p>
    </div>
  );
}
