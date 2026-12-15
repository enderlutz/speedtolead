// Lead page: somebody who texted or called instead of filling a form (Alan,
// 2026-12-15). What they said, what got filled in from it, and what's still
// left to ask, so the call is only about the blanks. Gone once the estimate
// is out.
import { useState } from "react";
import { toast } from "sonner";
import { api, type Lead } from "@/lib/api";
import { errMessage } from "@/lib/utils";

type CameIn = { how?: string; at?: string; said?: string; filled?: string[] };

const HOW: Record<string, string> = {
  text: "They texted us", facebook: "They messaged us on Facebook",
  voicemail: "They left a voicemail", call: "From the phone call",
};
const WORDS: Record<string, string> = {
  name: "name", address: "address", zip_code: "ZIP", email: "email", fence_sides: "sides", sides_wanted: "sides",
  fence_height: "height", fence_age: "age", previously_stained: "stained before", service_timeline: "when", repairs: "repairs",
};
const blank = (v: unknown) => {
  const s = Array.isArray(v) ? v.join("") : String(v ?? "").trim().toLowerCase();
  return !s || s === "didn't answer" || s === "not sure" || s === "i don't know";
};

export default function CameInNote({ lead }: { lead: Lead }) {
  const [gone, setGone] = useState(false);
  const fd = (lead.form_data || {}) as unknown as Record<string, unknown>;
  const c = fd.came_in as CameIn | undefined;
  if (!c?.how || !["new", "estimated"].includes(lead.status)) return null;

  const notALead = async () => {
    if (!window.confirm("Take them off New lead? (Spam, a wrong number, or not about a fence.)")) return;
    try { await api.onCallNotALead(lead.id); setGone(true); toast.success("Taken off New lead"); }
    catch (e) { toast.error(errMessage(e, "Couldn't do that")); }
  };
  if (gone) return <p className="rounded-lg border p-3 text-[15px]">Taken off New lead.</p>;

  const when = c.at ? new Date(c.at).toLocaleString("en-US", {
    timeZone: "America/Chicago", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : "";
  const filled = [...new Set((c.filled || []).map((k) => WORDS[k]).filter(Boolean))];
  const ask = ([["name", lead.contact_name], ["address", lead.address], ["sides", fd.fence_sides], ["height", fd.fence_height],
    ["age", fd.fence_age], ["stained before", fd.previously_stained]] as [string, unknown][])
    .filter(([, v]) => blank(v)).map(([w]) => w);

  return (
    <div className="rounded-lg border border-gold/50 bg-gold/5 p-3 text-[15px]">
      <p className="font-semibold">{HOW[c.how] || "They reached out"}{when ? ` · ${when}` : ""}</p>
      {c.said && c.how !== "call" ? <p className="mt-1 whitespace-pre-line line-clamp-5">"{c.said}"</p> : null}
      {filled.length ? <p className="mt-1 text-sm text-muted-foreground">Filled in for you: {filled.join(", ")}</p> : null}
      {ask.length ? <p className="mt-1 font-medium">Still to ask: {ask.join(", ")}</p> : null}
      <button type="button" onClick={() => void notALead()} className="mt-1 min-h-[44px] text-sm underline text-muted-foreground">
        Spam or not about a fence? Take them off
      </button>
    </div>
  );
}
