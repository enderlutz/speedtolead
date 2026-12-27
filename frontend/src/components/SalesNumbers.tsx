// The sales numbers under the queue (2026-12-26). Every rate shows what it is
// out of; "not known" is said in words, never shown as 0%.
import { useEffect, useState } from "react";
import { ChevronDown } from "lucide-react";
import { houston, houstonDay, plainError, salesDesk, type DeskScore, type Rate } from "@/lib/salesDesk";

const RANGES: [string, number][] = [["Today", 0], ["7 days", 6], ["30 days", 29]];
const day = (iso: string) => houston(iso, { month: "short", day: "numeric" });

export default function SalesNumbers() {
  const [open, setOpen] = useState(false);
  const [back, setBack] = useState(6);
  const [got, setGot] = useState<{ back: number; s?: DeskScore; error?: string } | null>(null);
  useEffect(() => {
    if (!open) return;
    let live = true;
    const end = new Date(), start = new Date(end.getTime() - back * 86_400_000);
    salesDesk.score(houstonDay(start), houstonDay(end))
      .then((s) => { if (live) setGot({ back, s }); })
      .catch((e) => { if (live) setGot({ back, error: plainError(e, "Couldn't load the numbers.") }); });
    return () => { live = false; };
  }, [open, back]);
  const cur = got?.back === back ? got : null, s = cur?.s;
  return (
    <section className="rounded-xl border border-border bg-white">
      <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className="flex min-h-11 w-full items-center justify-between px-4 text-base font-semibold text-ink">
        The numbers <ChevronDown className={`h-5 w-5 transition-transform ${open ? "rotate-180" : ""}`} />
      </button>
      {open ? (
        <div className="space-y-4 p-4 pt-1">
          <div className="flex gap-2">{RANGES.map(([l, n]) => (
            <button key={n} type="button" aria-pressed={back === n} onClick={() => setBack(n)}
              className={`min-h-11 rounded-lg border px-4 text-sm font-semibold ${back === n ? "border-ink bg-ink text-white" : "border-border text-ink"}`}>{l}</button>))}</div>
          {cur?.error ? <p role="alert" className="text-base font-semibold text-rose-700">{cur.error}</p> : !s ? <p className="text-base text-muted-foreground">Loading…</p> : (
            <>
              <div className="grid gap-x-8 md:grid-cols-2">
                <Line label="Call-backs on time" r={s.callbacks.on_time_rate} more={`${s.callbacks.late} late, ${s.callbacks.missed} missed. Counts call-backs saved in the queue`} />
                <Line label="Estimates walked through live" r={s.presented} more="Somebody confirmed it" />
                <Line label="New leads called within 5 minutes" r={s.new_leads.within_5} more={`${s.new_leads.not_called} never called${s.new_leads.median_minutes === null ? "" : `, middle wait ${s.new_leads.median_minutes} min`}`} />
                <Line label="Replies answered within 15 minutes" r={s.replies.within_15} more={`${s.replies.not_answered} still waiting${s.replies.median_minutes === null ? "" : `, middle wait ${s.replies.median_minutes} min`}`} />
                <Line label="Calls that became a real talk" r={s.calls.conversations} more="A minute or longer, not voicemail" />
                <Plain label="Messages sent after somebody said stop" value={String(s.sent_after_stop.n)} bad={s.sent_after_stop.n > 0}
                  more={`Goal is 0${s.sent_after_stop.stopped_no_date ? `. ${s.sent_after_stop.stopped_no_date} stopped customers have no date, so they can't be checked` : ""}`} />
                {s.money ? <Plain label="Deposits paid" value={String(s.money.deposits)} more="From payment records" /> : null}
                {s.money ? <Plain label="Money collected" value={`$${s.money.collected.toLocaleString("en-US")}`} more="All verified payments, minus refunds" /> : null}
                {s.cohorts.map((c) => <Line key={c.days} label={`Paid within ${c.days} days of the quote`} r={c} more={`Quotes first sent ${day(c.from)} to ${day(c.to)}`} />)}
              </div>
              <p className="text-sm text-muted-foreground">Minutes count only staffed time ({s.staffed_hours} hours in this range). {s.note}</p>
            </>
          )}
        </div>
      ) : null}
    </section>
  );
}

function Line({ label, r, more }: { label: string; r: Rate; more: string }) {
  const bad = r.pct !== null && r.target !== null && r.pct < r.target;
  return <Plain label={label} bad={bad} value={r.pct === null ? "None yet" : `${r.pct}%`}
    more={`${r.of ? `${r.n} of ${r.of}. ` : ""}${r.target !== null ? `Goal ${r.target}%. ` : ""}${more}`} />;
}

function Plain({ label, value, more, bad }: { label: string; value: string; more: string; bad?: boolean }) {
  return (
    <div className="flex items-start justify-between gap-4 border-b border-ink/10 py-3">
      <div><p className="text-base font-semibold text-ink">{label}</p><p className="text-sm text-muted-foreground">{more}</p></div>
      <p className={`shrink-0 text-xl font-semibold tabular-nums ${bad ? "text-rose-700" : "text-ink"}`}>{value}</p>
    </div>
  );
}
