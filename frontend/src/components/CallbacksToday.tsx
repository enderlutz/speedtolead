// Call-backs due today, for the whole phone team (Alan, 2026-12-10): only the
// customers who asked for a call on a certain day or time (or we promised
// one) get a call-back now; the automatic follow-ups cover everyone else.
// Anyone can make the call. A card leaves the board on its own once an
// outbound call to that customer is made; "Called" takes it off by hand.
// Hidden when there is nothing due.
import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";
import { Check, Loader2, PhoneCall } from "lucide-react";
import { api, type CallbackToday } from "@/lib/api";
import { Button } from "@/components/ui/button";

function whenLabel(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const today = new Date().toLocaleDateString("en-CA", { timeZone: "America/Chicago" });
  const day = d.toLocaleDateString("en-CA", { timeZone: "America/Chicago" });
  const time = d.toLocaleTimeString([], { timeZone: "America/Chicago", hour: "numeric", minute: "2-digit" });
  if (day === today) return time;
  return `${d.toLocaleDateString([], { timeZone: "America/Chicago", weekday: "short", month: "numeric", day: "numeric" })} ${time}`;
}

export default function CallbacksToday() {
  const [items, setItems] = useState<CallbackToday[] | null>(null);
  const [busy, setBusy] = useState("");
  const navigate = useNavigate();
  const load = useCallback(() => api.getCallbacksToday().then((d) => setItems(d.items)).catch(() => {}), []);
  useEffect(() => {
    void load();
    const t = setInterval(() => void load(), 60_000);
    return () => clearInterval(t);
  }, [load]);
  if (!items || items.length === 0) return null;

  const done = async (leadId: string) => {
    setBusy(leadId);
    try {
      await api.callbackTodayDone(leadId);
      toast.success("Taken off the board");
      await load();
    } catch {
      toast.error("Couldn't mark it called");
    } finally {
      setBusy("");
    }
  };

  return (
    <div className="rounded-xl border border-gold/40 bg-white p-3 shadow-sm dark:bg-card">
      <div className="mb-2 flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="inline-flex items-center gap-2 text-base font-semibold text-ink dark:text-foreground">
          <PhoneCall className="h-4 w-4 text-cedar" /> Call-backs today ({items.length})
        </span>
        <span className="text-sm text-muted-foreground">
          They asked for a call at this time. Anyone can make it. It comes off here once the call is made.
        </span>
      </div>
      <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
        {items.map((c) => (
          <div
            key={`${c.lead_id}-${c.source}`}
            className={`rounded-lg border p-2.5 ${c.overdue ? "border-red-300 bg-red-50 dark:border-red-500/60 dark:bg-red-950/30" : "border-border bg-background"}`}
          >
            <div className="flex items-start justify-between gap-2">
              <button
                type="button"
                onClick={() => navigate(`/leads/${c.lead_id}`)}
                className="min-w-0 truncate text-left text-[15px] font-semibold text-ink hover:underline dark:text-foreground"
              >
                {c.name || "Customer"}
              </button>
              <span className={`shrink-0 text-sm font-semibold tabular-nums ${c.overdue ? "text-red-600 dark:text-red-300" : "text-cedar"}`}>
                {c.overdue ? "Overdue · " : ""}{whenLabel(c.when)}
              </span>
            </div>
            <div className="mt-0.5 text-sm text-muted-foreground">
              {c.to_name || c.to}'s call-back{c.why ? ` · ${c.why}` : ""}
            </div>
            <div className="mt-2 flex items-center gap-2">
              {c.phone ? (
                <a href={`tel:${c.phone}`} className="inline-flex h-9 items-center rounded-md border border-border px-3 text-sm font-medium text-ink hover:bg-muted dark:text-foreground">
                  <PhoneCall className="mr-1 h-4 w-4" /> Call
                </a>
              ) : null}
              <Button size="sm" variant="outline" className="h-9" disabled={busy === c.lead_id} onClick={() => done(c.lead_id)}>
                {busy === c.lead_id ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <Check className="mr-1 h-4 w-4" />} Called
              </Button>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
