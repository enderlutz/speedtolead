// Small pieces and wording shared by every Fleet tab.
import type { ReactNode } from "react";
import { Loader2 } from "lucide-react";
import { cn } from "@/lib/utils";
import { houstonTime, type FleetState } from "@/lib/fleetApi";
import { NONE, STATE } from "./format";

export function StatePill({ state }: { state: FleetState }) {
  return (
    <span className="inline-flex shrink-0 items-center gap-1.5 rounded-full border px-2.5 py-1 text-[13px] font-semibold">
      <span className="h-2 w-2 rounded-full" style={{ background: STATE[state].dot }} />{STATE[state].label}
    </span>
  );
}

export function Panel({ title, right, children, className }: { title?: ReactNode; right?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={cn("rounded-2xl border bg-card p-4 sm:p-5", className)}>
      {title || right ? (
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h2 className="font-sans text-[16px] font-bold">{title}</h2>{right}
        </div>
      ) : null}
      {children}
    </section>
  );
}

export function Btn({ children, onClick, busy, disabled, kind = "light", className, label, pressed }: {
  children: ReactNode; onClick?: () => void; busy?: boolean; disabled?: boolean; kind?: "dark" | "light" | "gold"; className?: string; label?: string; pressed?: boolean;
}) {
  return (
    <button type="button" onClick={onClick} disabled={busy || disabled} aria-label={label} aria-pressed={pressed}
      className={cn("inline-flex min-h-11 items-center justify-center gap-2 rounded-xl px-3.5 text-[14px] font-semibold transition focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring disabled:opacity-50",
        kind === "dark" ? "bg-foreground text-background" : kind === "gold" ? "bg-gold text-ink" : "border bg-background hover:bg-muted", className)}>
      {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : null}{children}
    </button>
  );
}

/** One number with its name under it, and what it covers when that matters. */
export function Stat({ value, label, note }: { value: string; label: string; note?: string }) {
  const missing = value === NONE;
  return (
    <div className="min-w-0">
      <p className={cn("tabular-nums", missing ? "text-[15px] font-medium text-muted-foreground" : "text-[22px] font-bold leading-tight")}>{value}</p>
      <p className="text-[13px] text-muted-foreground">{label}</p>
      {note ? <p className="text-[12px] text-muted-foreground">{note}</p> : null}
    </div>
  );
}

export function FuelBar({ pct, at }: { pct: number | null; at: string }) {
  if (pct == null) return <span className="text-[14px] text-muted-foreground">{NONE}</span>;
  const color = pct <= 10 ? "#b91c1c" : pct <= 25 ? "#b7791f" : "#57534e";
  return (
    <span className="flex items-center gap-2" title={`Read ${houstonTime(at)}`}>
      <span className="h-2 w-16 overflow-hidden rounded-full bg-muted" aria-hidden><span className="block h-full rounded-full" style={{ width: `${pct}%`, background: color }} /></span>
      <span className="text-[14px] font-semibold tabular-nums">{Math.round(pct)}%{pct <= 25 ? " · low" : ""}</span>
    </span>
  );
}

export function Loading({ what }: { what: string }) {
  return <div role="status" className="flex min-h-24 items-center justify-center gap-2 text-[14px] text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" />Loading {what}</div>;
}
export function Problem({ text, retry }: { text: string; retry?: () => void }) {
  return (
    <div role="alert" className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-red-300 bg-red-50 p-3 text-[14px] text-red-900">
      <span>{text}</span>{retry ? <Btn onClick={retry} className="text-foreground">Try again</Btn> : null}
    </div>
  );
}
