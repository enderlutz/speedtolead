// Sales board (Alan, 2026-12-08): the GHL pipeline A/B boards are hidden —
// "keep only the Sales board … rename tab sales board" — and the map shows
// only closed jobs (paid the $250 or the whole job). LeadsV2 / LeadsB stay in
// the code, unused, so they can come back with one change. New leads still
// arrive through the server (webhook + poller) whatever this page shows.
// Old addresses (/opportunities, /leads, /leads-b, /sales-board) all open here.
import { useSearchParams } from "react-router-dom";
import { Home, ListOrdered, MapPin, PhoneCall, Trophy } from "lucide-react";
import SalesBoard from "@/pages/SalesBoard";
import SalesBoard3 from "@/components/SalesBoard3";
import { useCommandCenter } from "@/hooks/useCommandCenter";
import ClosedJobsMap from "@/components/ClosedJobsMap";
import CallCountsBoard from "@/components/CallCountsBoard";
import FollowUpTrack from "@/components/FollowUpTrack";
import PropertyCareBoard from "@/components/PropertyCareBoard";
import { HubHeader, type HubTab } from "@/components/HubHeader";

type Tab = "desk" | "board" | "track" | "map" | "care";
const TABS: HubTab<Tab>[] = [
  { key: "track", label: "Follow-up track", icon: ListOrdered, hint: "Follow-ups 1 to 27 · who is on which one · calls to make today" },
  // Alan and Amy only: the same list as On call (Alan, 2026-12-28).
  { key: "desk", label: "Command center", icon: PhoneCall, hint: "New leads · call-backs · follow-up calls" },
  { key: "board", label: "Sales board", icon: Trophy, hint: "New lead · Info needed · Estimate presented · Closed Won · Closed lost" },
  { key: "map", label: "Closed jobs map", icon: MapPin, hint: "Everyone who paid the $250 or the whole job" },
  // A&T extras the cleaners photograph (Property Care, 2026-12-12).
  { key: "care", label: "Property care", icon: Home, hint: "A&T extras the cleaners photographed · price them · send" },
];
const NOTE: Record<Tab, string> = {
  desk: "Who to call next · the same list as the On call page · tap a name to open the lead",
  board: "Closed Won = $250 or full payment received · swipe right for Campaign completed · tap a card to open the lead",
  track: "Only customers enrolled in Sequence B, on follow-up 1 to 27 · tap a number to see who is on it · tap a card to open the lead",
  map: "Only customers who paid the $250 or the whole job · tap a pin to open the lead · tap a color to hide it",
  care: "A&T Pressure Washing extras from the cleaners' photos · nothing goes to a customer until you press Send",
};

/** `forced` is kept so the old routes still compile; every address opens this page, on the Follow-up track. */
export default function Opportunities(_props: { forced?: string } = {}) {
  const [params, setParams] = useSearchParams();
  const t = params.get("tab");
  // Follow-up track is the first tab and the one the page opens on (Alan, 2026-12-09).
  const { desk, three } = useCommandCenter();
  const center = !!desk?.on && !!three?.on;
  const tab: Tab = t === "desk" && center ? "desk" : t === "map" ? "map" : t === "board" ? "board" : t === "care" ? "care" : "track";
  const pick = (k: Tab) =>
    setParams((p) => { const n = new URLSearchParams(p); n.set("tab", k); return n; }, { replace: true });

  return (
    <div className="space-y-4 p-4 md:p-6">
      {/* The calls board sits top-right, as on On call and the Hit List (Alan, 2026-12-10). */}
      <div className="flex flex-col gap-3 lg:flex-row lg:items-start">
        <div className="order-2 min-w-0 flex-1 lg:order-1">
          <HubHeader icon={Trophy} title="Sales board"
            subtitle="Every lead on its sales stage, and a map of the jobs we've closed."
            tabs={center ? TABS : TABS.filter((x) => x.key !== "desk")} tab={tab} onTab={pick} note={NOTE[tab]} />
        </div>
        <div className="order-1 shrink-0 lg:order-2"><CallCountsBoard /></div>
      </div>
      {tab === "desk" && desk && three ? <SalesBoard3 status={three} desk={desk} />
        : tab === "board" ? <SalesBoard /> : tab === "track" ? <FollowUpTrack /> : tab === "care" ? <PropertyCareBoard /> : <ClosedJobsMap />}
    </div>
  );
}
