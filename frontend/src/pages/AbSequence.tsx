// A&B sequence (Alan, 2026-12-09): the two Sterling sequences on a page of
// their own in the left menu ("make it its own tab on the left side"), so
// they are easy to find. Sterling A / B = the A (info needed) and B
// (estimate sent) sequences, the shadow report and the sales switches;
// Sequence B (new) = the 27 post-estimate follow-ups. They used to be two
// views under Design Lab > Follow-ups; those addresses redirect here.
// The picked one lives in the address (?view=ab | b2).
import { useSearchParams } from "react-router-dom";
import { ListOrdered, MessageSquare } from "lucide-react";
import { HubHeader } from "@/components/HubHeader";
import SalesSequencesPanel from "@/components/SalesSequencesPanel";
import SequenceBBlueprintPanel from "@/components/SequenceBBlueprintPanel";
import { SEQUENCE_VIEWS } from "@/pages/followUpViews";

type Key = "ab" | "b2";
const ICON: Record<Key, React.ElementType> = { ab: MessageSquare, b2: ListOrdered };

export default function AbSequence() {
  const [params, setParams] = useSearchParams();
  const view: Key = params.get("view") === "b2" ? "b2" : "ab";
  const current = SEQUENCE_VIEWS.find((v) => v.key === view);
  return (
    <div className="mx-auto max-w-6xl space-y-4 p-4 md:p-6">
      <HubHeader icon={ListOrdered} title="A&B sequence"
        subtitle="Sterling Sequence A (info needed) and Sequence B (estimate sent)."
        tabs={SEQUENCE_VIEWS.map((v) => ({ key: v.key as Key, label: v.label, icon: ICON[v.key as Key], hint: v.hint }))}
        tab={view} onTab={(k) => setParams({ view: k }, { replace: true })}
        note={current?.hint} />
      {view === "ab" ? <SalesSequencesPanel /> : <SequenceBBlueprintPanel />}
    </div>
  );
}
