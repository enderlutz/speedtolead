// Lead page: "moved to Closed lost on its own" with the customer's words and
// the only Put back (Alan 2026-12-14: off the board card so a stray tap can't
// restart texts). Putting back asks first, and the follow-ups stay paused
// until a person resumes them in the follow-up panel. A STOP text or a number
// that can't get texts is never put back from here.
import { useCallback, useEffect, useState } from "react";
import { Loader2, RotateCcw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { salesApi, type AutoLostInfo } from "@/lib/api";
import { errMessage } from "@/lib/utils";

const STAGE_WORDS: Record<string, string> = {
  new_lead: "New Lead", info_needed: "Information Needed", estimate_sent: "Estimate Presented",
};

export default function AutoLostNote({ leadId, name, onChanged }: { leadId: string; name?: string; onChanged?: () => void }) {
  const [info, setInfo] = useState<AutoLostInfo | null>(null);
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [done, setDone] = useState(false);

  const load = useCallback(() => {
    salesApi.autoLost(leadId).then((r) => setInfo(r.auto_lost)).catch(() => setInfo(null));
  }, [leadId]);
  useEffect(() => { load(); }, [load]);

  if (done) {
    return (
      <div className="rounded-lg border border-gold/50 bg-gold/5 p-3 text-[15px]">
        Put back on the sales board. Their follow-ups are still paused: resume them in the follow-up panel below when you're ready.
      </div>
    );
  }
  if (!info) return null;
  const stage = STAGE_WORDS[info.from_stage] || "where they were";
  const who = (name || "this customer").trim();

  const putBack = () => {
    setBusy(true); setErr("");
    salesApi.putBack(leadId)
      .then(() => { setDone(true); onChanged?.(); })
      .catch((e) => setErr(errMessage(e, "Couldn't put them back")))
      .finally(() => setBusy(false));
  };

  return (
    <div className="rounded-lg border border-rose-300 bg-rose-50 p-3 text-[15px] dark:border-rose-800 dark:bg-rose-950/40">
      <p className="font-semibold text-rose-800 dark:text-rose-200">Moved to Closed lost on its own: {info.words}</p>
      {info.quote ? <p className="mt-1 text-foreground">They said: "{info.quote}"</p> : null}
      {!info.can_put_back ? (
        <p className="mt-1 text-muted-foreground">This one can't be put back from here (a STOP text or a number that can't get texts).</p>
      ) : asking ? (
        <div className="mt-2 space-y-2 rounded-md border bg-background p-3">
          <p>Put {who} back on {stage}? Their follow-ups stay paused. Nothing is sent until someone resumes them.</p>
          <div className="flex flex-wrap gap-2">
            <Button className="min-h-11" disabled={busy} onClick={putBack}>
              {busy ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : null}Yes, put them back
            </Button>
            <Button variant="outline" className="min-h-11" disabled={busy} onClick={() => setAsking(false)}>Cancel</Button>
          </div>
        </div>
      ) : (
        <button type="button" onClick={() => setAsking(true)}
          className="mt-1 flex min-h-11 items-center gap-1.5 text-sm font-semibold text-muted-foreground hover:text-foreground">
          <RotateCcw className="h-4 w-4" />This was wrong, put them back
        </button>
      )}
      {err ? <p className="mt-1 text-sm text-red-700 dark:text-red-300">{err}</p> : null}
    </div>
  );
}
