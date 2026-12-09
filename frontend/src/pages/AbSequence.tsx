// A&B sequence (Alan, 2026-12-09): the two Sterling sequences on a page of
// their own in the left menu ("make it its own tab on the left side"), so
// they are easy to find. Sterling A / B = the A (info needed) and B
// (estimate sent) sequences, the shadow report and the sales switches;
// Sequence B (new) = the 27 post-estimate follow-ups. They used to be two
// views under Design Lab > Follow-ups; those addresses redirect here.
// The picked one lives in the address (?view=b2 | ab). It opens on Sequence
// B (new), the part worth reading; the control-room tab is second and called
// "Switches & report" here (Alan, 2026-12-09: "what's the point of this page").
import { useSearchParams } from "react-router-dom";
import { ListOrdered, MessageSquare } from "lucide-react";
import { HubHeader } from "@/components/HubHeader";
import SalesSequencesPanel from "@/components/SalesSequencesPanel";
import SequenceBBlueprintPanel from "@/components/SequenceBBlueprintPanel";

type Key = "b2" | "ab";
const TABS: { key: Key; label: string; icon: React.ElementType; hint: string }[] = [
  { key: "b2", label: "Sequence B (new)", icon: ListOrdered, hint: "The 27 follow-ups after an estimate, word for word, with timing. Preview only" },
  { key: "ab", label: "Switches & report", icon: MessageSquare, hint: "The on/off switches, the practice report and the step approvals for Sequence A and B. Everything is off" },
];

export default function AbSequence() {
  const [params, setParams] = useSearchParams();
  const view: Key = params.get("view") === "ab" ? "ab" : "b2";
  const current = TABS.find((v) => v.key === view);
  return (
    <div className="mx-auto max-w-6xl space-y-4 p-4 md:p-6">
      <HubHeader icon={ListOrdered} title="A&B sequence"
        subtitle="Sterling Sequence A (info needed) and Sequence B (estimate sent)."
        tabs={TABS}
        tab={view} onTab={(k) => setParams({ view: k }, { replace: true })}
        note={current?.hint} />
      {view === "ab" ? <SalesSequencesPanel /> : <SequenceBBlueprintPanel />}
    </div>
  );
}
