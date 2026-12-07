// Closed jobs map (Alan, 2026-12-08): "only close jobs on that map …
// anybody that's closed a job and paid $250, or jobs that we've already got
// paid for." Reads GET /api/closed-jobs-map; one pin per paying customer,
// colored by where the job stands. Tap a pin (or a legend row) to open the
// lead / hide that color. Lives on the Sales board tab.
import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Loader2, RefreshCw } from "lucide-react";
import { api } from "@/lib/api";
import { loadGoogleMaps } from "@/lib/googleMaps";
import { Button } from "@/components/ui/button";
import { errMessage } from "@/lib/utils";

type Job = Awaited<ReturnType<typeof api.getClosedJobsMap>>["jobs"][number];
type Group = Job["group"];

const HOUSTON = { lat: 29.7604, lng: -95.3698 };
const GROUPS: { key: Group; label: string; color: string }[] = [
  { key: "unscheduled", label: "Paid — needs a day", color: "#ec4899" },
  { key: "scheduled", label: "Paid — on the calendar", color: "#4f46e5" },
  { key: "done", label: "Job done", color: "#16a34a" },
];
const COLOR = Object.fromEntries(GROUPS.map((g) => [g.key, g.color])) as Record<Group, string>;
const LABEL = Object.fromEntries(GROUPS.map((g) => [g.key, g.label])) as Record<Group, string>;

const esc = (s: string) => s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c] as string));
function niceDate(d: string): string {
  if (!d) return "";
  const t = new Date(`${d}T12:00:00`);
  return Number.isNaN(t.getTime()) ? d : t.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
}

export default function ClosedJobsMap() {
  const navigate = useNavigate();
  const [data, setData] = useState<Awaited<ReturnType<typeof api.getClosedJobsMap>> | null>(null);
  const [status, setStatus] = useState<"loading" | "ready" | "nokey" | "error">("loading");
  const [err, setErr] = useState("");
  const [hidden, setHidden] = useState<Set<Group>>(new Set());
  const divRef = useRef<HTMLDivElement>(null);
  const mapRef = useRef<GMap | null>(null);
  const iwRef = useRef<GInfoWindow | null>(null);
  const markersRef = useRef<GMarker[]>([]);
  const fittedRef = useRef(false);

  const load = () => {
    setStatus("loading");
    api.getClosedJobsMap()
      .then((d) => setData(d))
      .catch((e) => { setStatus("error"); setErr(errMessage(e, "Couldn't load the closed jobs")); });
  };
  useEffect(load, []);

  useEffect(() => {
    if (!data) return;
    if (!data.maps_api_key) { setStatus("nokey"); return; }
    let cancelled = false;
    loadGoogleMaps(data.maps_api_key).then(() => {
      if (cancelled || !divRef.current || !window.google) return;
      if (!mapRef.current) {
        mapRef.current = new window.google.maps.Map(divRef.current, {
          center: HOUSTON, zoom: 10, mapTypeControl: false, streetViewControl: false,
        });
        iwRef.current = new window.google.maps.InfoWindow();
      }
      setStatus("ready");
    }).catch(() => { if (!cancelled) { setStatus("error"); setErr("Couldn't load Google Maps."); } });
    return () => { cancelled = true; };
  }, [data]);

  useEffect(() => {
    if (status !== "ready" || !mapRef.current || !iwRef.current || !data) return;
    const maps = window.google!.maps;
    const map = mapRef.current;
    const iw = iwRef.current;
    markersRef.current.forEach((m) => m.setMap(null));
    markersRef.current = [];
    const bounds = new maps.LatLngBounds();
    let n = 0;
    let first: GLatLngLiteral | null = null;
    for (const j of data.jobs) {
      if (hidden.has(j.group)) continue;
      const pos = { lat: j.lat, lng: j.lng };
      const marker = new maps.Marker({
        position: pos, map,
        icon: { path: maps.SymbolPath.CIRCLE, scale: 8, fillColor: COLOR[j.group], fillOpacity: 1, strokeColor: "#ffffff", strokeWeight: 2 },
      });
      const html = `<div style="font-size:14px;line-height:1.4;color:#111"><b>${esc(j.contact_name || "Customer")}</b><br>${esc(j.address)}<br>`
        + `<span style="color:${COLOR[j.group]};font-weight:600">${LABEL[j.group]}</span>`
        + (j.job_date ? ` · ${esc(niceDate(j.job_date))}` : "") + `</div>`;
      marker.addListener("mouseover", () => { iw.setContent(html); iw.open(map, marker); });
      marker.addListener("mouseout", () => iw.close());
      marker.addListener("click", () => navigate(`/leads/${j.id}`));
      markersRef.current.push(marker);
      bounds.extend(pos); n++; first = first || pos;
    }
    if (!fittedRef.current && n > 0) {
      fittedRef.current = true;
      if (n === 1 && first) { map.setCenter(first); map.setZoom(14); } else map.fitBounds(bounds);
    }
  }, [status, data, hidden, navigate]);

  const counts = useMemo(() => {
    const c: Record<Group, number> = { unscheduled: 0, scheduled: 0, done: 0 };
    for (const j of data?.jobs || []) c[j.group]++;
    return c;
  }, [data]);

  const toggle = (g: Group) => setHidden((h) => { const n = new Set(h); if (n.has(g)) n.delete(g); else n.add(g); return n; });

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        {GROUPS.map((g) => {
          const off = hidden.has(g.key);
          return (
            <button key={g.key} type="button" onClick={() => toggle(g.key)} aria-pressed={!off}
              className={`flex min-h-11 items-center gap-2 rounded-full border px-4 text-[15px] ${off ? "opacity-40" : ""}`}>
              <span className="h-3.5 w-3.5 rounded-full" style={{ background: g.color }} />
              {g.label} <span className="tabular-nums text-muted-foreground">{counts[g.key]}</span>
            </button>
          );
        })}
        <Button variant="outline" className="ml-auto min-h-11" onClick={() => { fittedRef.current = false; load(); }}>
          <RefreshCw className="mr-1 h-4 w-4" /> Refresh
        </Button>
      </div>
      <div className="relative">
        <div ref={divRef} className="h-[70vh] w-full rounded-xl border bg-muted/30" />
        {status === "loading" && (
          <div className="absolute inset-0 flex items-center justify-center"><Loader2 className="h-6 w-6 animate-spin text-muted-foreground" /></div>
        )}
        {(status === "error" || status === "nokey") && (
          <div className="absolute inset-0 flex items-center justify-center p-4 text-center text-[15px] text-amber-600">
            {status === "nokey" ? "Map unavailable — no Google Maps key on the server." : err}
          </div>
        )}
      </div>
      {data && (
        <p className="text-sm text-muted-foreground">
          {data.jobs.length} paying customers on the map
          {data.no_location > 0 ? ` · ${data.no_location} more without a location yet (they fill in on refresh)` : ""}
        </p>
      )}
    </div>
  );
}
