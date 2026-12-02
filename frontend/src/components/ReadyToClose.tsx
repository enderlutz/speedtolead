// Ready to close (sales sprint 2026-12-01, audit §6.5): the follow-up
// specialist hands a customer back to a closer (Alan or Amy) with a reason.
// The picker is shared by the follow-up queue and the lead page.
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { Flame, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { READY_TO_CLOSE_REASONS, isNotLive, salesApi, type ReadyToCloseReason } from "@/lib/api";
import { errMessage } from "@/lib/utils";

export function ReadyToClosePicker({ open, onOpenChange, onPick, busy }: {
  open: boolean;
  onOpenChange: (o: boolean) => void;
  onPick: (r: ReadyToCloseReason) => void;
  busy?: boolean;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle className="text-lg">Ready to close: why?</DialogTitle>
          <DialogDescription className="text-sm">A closer (Alan or Amy) gets it right away. Tell the customer: "my project manager can call you in a few minutes."</DialogDescription>
        </DialogHeader>
        <div className="grid gap-2">
          {READY_TO_CLOSE_REASONS.map((r) => (
            <Button key={r.key} variant="outline" disabled={busy} onClick={() => onPick(r.key)}
              className="min-h-12 justify-start text-base font-semibold">
              {r.label}
            </Button>
          ))}
        </div>
      </DialogContent>
    </Dialog>
  );
}

/** The lead page button: picks a reason and calls POST /api/leads/{id}/ready-to-close. */
export function ReadyToCloseButton({ leadId }: { leadId: string }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  // Hidden until closer routing is switched on (/api/closers answers).
  const [live, setLive] = useState(false);
  useEffect(() => { salesApi.closers().then(() => setLive(true)).catch(() => setLive(false)); }, []);
  const pick = async (reason: ReadyToCloseReason) => {
    setBusy(true);
    try {
      await salesApi.readyToClose(leadId, reason);
      toast.success("Sent to a closer");
      setOpen(false);
    } catch (e) {
      if (isNotLive(e)) toast.message("Ready to close isn't live yet");
      else toast.error(errMessage(e, "Couldn't hand it to a closer"));
    } finally {
      setBusy(false);
    }
  };
  if (!live) return null;
  return (
    <>
      <Button size="sm" variant="outline" onClick={() => setOpen(true)} disabled={busy}
        className="border-rose-300 text-rose-700 hover:bg-rose-50 dark:border-rose-500/50 dark:text-rose-300 dark:hover:bg-rose-500/10">
        {busy ? <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" /> : <Flame className="mr-1 h-3.5 w-3.5" />}
        Ready to close
      </Button>
      <ReadyToClosePicker open={open} onOpenChange={setOpen} onPick={(r) => void pick(r)} busy={busy} />
    </>
  );
}
