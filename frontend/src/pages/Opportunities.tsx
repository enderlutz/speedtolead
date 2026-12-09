// Sales board (Alan, 2026-12-08): the GHL pipeline A/B boards are hidden —
// "keep only the Sales board … rename tab sales board" — and the map shows
// only closed jobs (paid the $250 or the whole job). LeadsV2 / LeadsB stay in
// the code, unused, so they can come back with one change. New leads still
// arrive through the server (webhook + poller) whatever this page shows.
// Old addresses (/opportunities, /leads, /leads-b, /sales-board) all open here.
import { useSearchParams } from "react-router-dom";
import { ListOrdered, MapPin, Trophy } from "lucide-react";
import SalesBoard from "@/pages/SalesBoard";
import ClosedJobsMap from "@/components/ClosedJobsMap";
import FollowUpTrack from "@/components/FollowUpTrack";
import { HubHeader, type HubTab } from "@/components/HubHeader";

type Tab = "board" | "track" | "map";
const TABS: HubTab<Tab>[] = [
  { key: "board", label: "Sales board", icon: Trophy, hint: "New lead · Info needed · Estimate presented · Closed Won · Closed lost" },
  { key: "track", label: "Follow-up track", icon: ListOrdered, hint: "Follow-ups 1 to 27 · who is on which one · calls to make today" },
  { key: "map", label: "Closed jobs map", icon: MapPin, hint: "Everyone who paid the $250 or the whole job" },
];
const NOTE: Record<Tab, string> = {
  board: "Closed Won = $250 or full payment received · swipe right for Campaign completed · tap a card to open the lead",
  track: "Only customers enrolled in Sequence B, on follow-up 1 to 27 · tap a number to see who is on it · tap a card to open the lead",
  map: "Only customers who paid the $250 or the whole job · tap a pin to open the lead · tap a color to hide it",
};

/** `forced` is kept so the old routes still compile; every address opens the Sales board. */
export default function Opportunities(_props: { forced?: string } = {}) {
  const [params, setParams] = useSearchParams();
  const t = params.get("tab");
  const tab: Tab = t === "map" ? "map" : t === "track" ? "track" : "board";
  const pick = (k: Tab) =>
    setParams((p) => { const n = new URLSearchParams(p); n.set("tab", k); return n; }, { replace: true });

  return (
    <div className="space-y-4 p-4 md:p-6">
      <HubHeader icon={Trophy} title="Sales board"
        subtitle="Every lead on its sales stage, and a map of the jobs we've closed."
        tabs={TABS} tab={tab} onTab={pick} note={NOTE[tab]} />
      {tab === "board" ? <SalesBoard /> : tab === "track" ? <FollowUpTrack /> : <ClosedJobsMap />}
    </div>
  );
}
