// Sales board (Alan, 2026-12-08): the GHL pipeline A/B boards are hidden —
// "keep only the Sales board … rename tab sales board" — and the map shows
// only closed jobs (paid the $250 or the whole job). LeadsV2 / LeadsB stay in
// the code, unused, so they can come back with one change. New leads still
// arrive through the server (webhook + poller) whatever this page shows.
// Old addresses (/opportunities, /leads, /leads-b, /sales-board) all open here.
import { useSearchParams } from "react-router-dom";
import { MapPin, Trophy } from "lucide-react";
import SalesBoard from "@/pages/SalesBoard";
import ClosedJobsMap from "@/components/ClosedJobsMap";
import { HubHeader, type HubTab } from "@/components/HubHeader";

type Tab = "board" | "map";
const TABS: HubTab<Tab>[] = [
  { key: "board", label: "Sales board", icon: Trophy, hint: "New lead · Info needed · Estimate sent · Won · Closed" },
  { key: "map", label: "Closed jobs map", icon: MapPin, hint: "Everyone who paid the $250 or the whole job" },
];
const NOTE: Record<Tab, string> = {
  board: "The dashboard's own five stages · Won = $250 or full payment received · tap a card to open the lead",
  map: "Only customers who paid the $250 or the whole job · tap a pin to open the lead · tap a color to hide it",
};

/** `forced` is kept so the old routes still compile; every address opens the Sales board. */
export default function Opportunities(_props: { forced?: string } = {}) {
  const [params, setParams] = useSearchParams();
  const tab: Tab = params.get("tab") === "map" ? "map" : "board";
  const pick = (k: Tab) =>
    setParams((p) => { const n = new URLSearchParams(p); n.set("tab", k); return n; }, { replace: true });

  return (
    <div className="space-y-4 p-4 md:p-6">
      <HubHeader icon={Trophy} title="Sales board"
        subtitle="Every lead on its sales stage, and a map of the jobs we've closed."
        tabs={TABS} tab={tab} onTab={pick} note={NOTE[tab]} />
      {tab === "board" ? <SalesBoard /> : <ClosedJobsMap />}
    </div>
  );
}
