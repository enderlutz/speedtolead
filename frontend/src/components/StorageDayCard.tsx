// Start my day / End my day at the storage unit, for day-rate workers (Alan,
// 2026-12-20: "first they go to the storage unit every day and then they
// drive to their job site ... and then they arrive back to the storage
// unit", paid "$180 bucks 7am-5pm"). The job check-in and check-out stay the
// photos on the job; these two taps are the start and end of the whole day.
// Each tap sends where the phone is when it can, and never waits on it: no
// permission or no signal still saves the time. Shows only for an account
// the office set a day rate on.
import { useEffect, useState } from "react";
import { Loader2, MapPin, Warehouse } from "lucide-react";
import { toast } from "sonner";
import { api, type CrewDayToday } from "@/lib/api";
import { tr } from "@/lib/i18n";
import { errMessage } from "@/lib/utils";

type Point = { lat?: number; lng?: number; accuracy?: number };

/** The phone's spot, or nothing after 12 seconds. Never throws. */
function where(): Promise<Point> {
  return new Promise((resolve) => {
    if (typeof navigator === "undefined" || !navigator.geolocation) return resolve({});
    const done = (p: Point) => resolve(p);
    const timer = window.setTimeout(() => done({}), 12000);
    navigator.geolocation.getCurrentPosition(
      (pos) => { window.clearTimeout(timer); done({ lat: pos.coords.latitude, lng: pos.coords.longitude, accuracy: pos.coords.accuracy || 0 }); },
      () => { window.clearTimeout(timer); done({}); },
      { enableHighAccuracy: true, timeout: 11000, maximumAge: 60000 },
    );
  });
}

function hoursWords(h?: string): string {
  const m = /^(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})$/.exec(h || "");
  if (!m) return "";
  const t = (hh: number, mm: string) => `${((hh + 11) % 12) + 1}${mm === "00" ? "" : `:${mm}`} ${hh < 12 ? "AM" : "PM"}`;
  return `${t(+m[1], m[2])} – ${t(+m[3], m[4])}`;
}

export function StorageDayCard({ onState }: { onState?: (on: boolean) => void }) {
  const [s, setS] = useState<CrewDayToday | null>(null);
  const [busy, setBusy] = useState<"" | "start" | "end">("");

  useEffect(() => {
    let live = true;
    api.getCrewDayToday()
      .then((x) => { if (live) { setS(x); onState?.(!!x.on); } })
      .catch(() => { if (live) onState?.(false); });
    return () => { live = false; };
  }, [onState]);

  if (!s?.on) return null;
  const day = s.day || null;
  const started = !!day?.start_at;
  const ended = !!day?.end_at;

  const tap = async (which: "start" | "end") => {
    setBusy(which);
    try {
      const p = await where();
      const x = which === "start" ? await api.startCrewDay(p) : await api.endCrewDay(p);
      setS(x);
      toast.success(which === "start" ? tr("Day started") : tr("Day ended. Thank you!"));
    } catch (e) {
      toast.error(errMessage(e, tr("That didn't go through. Try again.")));
    } finally {
      setBusy("");
    }
  };

  const big = "flex min-h-16 w-full items-center justify-center gap-2 rounded-2xl bg-ink text-xl font-black text-white shadow-sm touch-manipulation active:scale-[0.99] disabled:opacity-60";
  return (
    <section className="mb-4 rounded-2xl border-2 border-ink bg-white p-4">
      <p className="flex items-center gap-2 text-[15px] font-black uppercase tracking-[0.08em]">
        <Warehouse className="h-5 w-5" /> {tr("Storage unit")}
      </p>
      {s.day_hours ? <p className="mt-0.5 text-[15px] text-muted-foreground">{tr("Your day")}: {hoursWords(s.day_hours)}</p> : null}

      {!started ? (
        <>
          <p className="mt-2 text-base">{tr("Tap when you get to the storage unit in the morning.")}</p>
          <button type="button" className={`mt-3 ${big}`} disabled={!!busy} onClick={() => void tap("start")}>
            {busy === "start" ? <Loader2 className="h-6 w-6 animate-spin" /> : null} {tr("Start my day")}
          </button>
        </>
      ) : (
        <>
          <p className="mt-2 text-base font-semibold">
            {tr("Started")} {day?.start_time}
            {ended ? <> · {tr("Ended")} {day?.end_time}</> : null}
          </p>
          {!ended ? (
            <>
              <p className="mt-1 text-base">{tr("Tap when you're back at the storage unit at the end of the day.")}</p>
              <button type="button" className={`mt-3 ${big}`} disabled={!!busy} onClick={() => void tap("end")}>
                {busy === "end" ? <Loader2 className="h-6 w-6 animate-spin" /> : null} {tr("End my day")}
              </button>
            </>
          ) : (
            <button type="button" disabled={!!busy} onClick={() => void tap("end")}
                    className="mt-2 min-h-11 text-[15px] font-semibold underline underline-offset-4 touch-manipulation">
              {tr("Still working? Tap again when you leave")}
            </button>
          )}
        </>
      )}
      <p className="mt-2 flex items-center gap-1.5 text-[14px] text-muted-foreground">
        <MapPin className="h-4 w-4" /> {tr("Saves the time and where your phone is.")}
      </p>
    </section>
  );
}
