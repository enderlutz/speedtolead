import { useState } from "react";
import { MapPin, Check } from "lucide-react";
import { toast } from "sonner";
import { api, type Lead } from "@/lib/api";

/** What Google said about the address on file (Alan, 2026-12-18: a customer's
 *  "24816 bramblewod lane 77429" is 24816 Bramblewood Ln, Waller 77484, and the
 *  map landed on a country road). Set by services/address_check.py. */
type Suggestion = { address: string; zip_code?: string; city?: string };
type AddressState = {
  status?: "ok" | "fixed" | "suggest" | "check" | "not_found" | "kept";
  suggestion?: Suggestion;
  typed?: string;
  typed_zip?: string;
  by?: string;
};

function read(lead: Lead): AddressState {
  const raw = (lead.form_data as unknown as Record<string, unknown> | undefined)?.address_check;
  if (!raw) return {};
  if (typeof raw === "string") { try { return JSON.parse(raw) as AddressState; } catch { return {}; } }
  return raw as AddressState;
}

function line(s: Suggestion): string {
  const city = s.city && !s.address.includes(s.city) ? `, ${s.city}` : "";
  return `${s.address}${city}${s.zip_code ? ` ${s.zip_code}` : ""}`;
}

export default function AddressCheckNote({ lead, onChange }: { lead: Lead; onChange: (l: Lead) => void }) {
  const st = read(lead);
  const [busy, setBusy] = useState<"" | "use" | "keep">("");
  const act = async (action: "use" | "keep") => {
    setBusy(action);
    try {
      const l = await api.addressCheck(lead.id, action);
      onChange(l);
      toast.success(action === "use" ? `Address changed to ${l.address}${l.zip_code ? ` ${l.zip_code}` : ""}, here and in GHL` : "Kept the address as it is");
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Couldn't save that");
    } finally { setBusy(""); }
  };

  if (st.status === "fixed" && st.typed) {
    return (
      <p className="flex items-start gap-1.5 text-sm text-muted-foreground">
        <Check className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />
        Fixed a typo in the address. They typed "{[st.typed, st.typed_zip].filter(Boolean).join(" ")}".
      </p>
    );
  }
  if (st.status !== "suggest" && st.status !== "check" && st.status !== "not_found") return null;

  const s = st.suggestion;
  const text = st.status === "suggest" && s
    ? <>This address looks mistyped. Google has it as <b>{line(s)}</b>.</>
    : st.status === "check" && s
      ? <>Google can't match this address exactly. The closest house is <b>{line(s)}</b>. Check it with the customer.</>
      : <>Google can't find this address. Check it with the customer.</>;
  return (
    <div className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm text-amber-950 dark:border-amber-700 dark:bg-amber-950/40 dark:text-amber-100">
      <p className="flex items-start gap-1.5"><MapPin className="mt-0.5 h-4 w-4 shrink-0" /><span>{text}</span></p>
      <div className="mt-2 flex flex-wrap gap-2">
        {s ? (
          <button type="button" disabled={!!busy} onClick={() => void act("use")}
            className="min-h-11 rounded-lg bg-amber-600 px-4 font-semibold text-white hover:bg-amber-700 disabled:opacity-60">
            {busy === "use" ? "Saving…" : "Use it"}
          </button>
        ) : null}
        <button type="button" disabled={!!busy} onClick={() => void act("keep")}
          className="min-h-11 rounded-lg border border-amber-400 px-4 font-semibold hover:bg-amber-100 disabled:opacity-60 dark:hover:bg-amber-900/40">
          {busy === "keep" ? "Saving…" : "It's right"}
        </button>
      </div>
    </div>
  );
}
