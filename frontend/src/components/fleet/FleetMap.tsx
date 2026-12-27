// The Fleet map: every truck, the routes in view, or one trip in detail.
// It only draws what was recorded. A gap in the signal stays a gap.
import { useEffect, useMemo, useRef, useState } from "react";
import { CircleMarker, MapContainer, Marker, Polyline, Popup, TileLayer, Tooltip, useMap } from "react-leaflet";
import L from "leaflet";
import "leaflet/dist/leaflet.css";
import { LocateFixed, Maximize2, Minimize2 } from "lucide-react";
import { ago, houstonTime, type FleetTrip, type FleetTripDetail, type FleetTruck, type LatLng } from "@/lib/fleetApi";
import { duration, STATE, truckColor } from "./format";
import { Btn } from "./parts";

const HOUSTON: LatLng = [29.95, -95.6];
const esc = (s: string) => s.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

function truckIcon(t: FleetTruck, color: string, below: boolean, selected: boolean) {
  const old = t.state === "stale" || t.state === "unknown";
  const label = esc(t.label.replace(/^Sterling\s+/i, ""));
  const pill = `<div style="white-space:nowrap;display:inline-flex;align-items:center;gap:6px;padding:5px 10px;border-radius:999px;font:700 13px/1.2 'Geist Variable',sans-serif;
    background:${old ? "#fff" : color};color:${old ? "#292524" : "#fff"};border:2px ${old ? "dashed " + color : "solid #fff"};box-shadow:0 1px 5px rgba(0,0,0,.4)${selected ? ",0 0 0 3px #15130F" : ""}">
    <span style="max-width:150px;overflow:hidden;text-overflow:ellipsis">${label}</span><span style="font-weight:500">${STATE[t.state].label}</span></div>`;
  const dot = `<div style="width:12px;height:12px;margin:3px auto;border-radius:50%;background:${color};border:2px solid #fff;box-shadow:0 0 0 1px rgba(0,0,0,.4)"></div>`;
  return L.divIcon({
    className: "", iconSize: [0, 0],
    html: `<div style="position:absolute;transform:translate(-50%,${below ? "-9px" : "calc(-100% + 9px)"});text-align:center">${below ? dot + pill : pill + dot}</div>`,
  });
}

function Controller({ fit, fitKey, full, touch }: { fit: LatLng[]; fitKey: string; full: boolean; touch: boolean }) {
  const map = useMap();
  const done = useRef("");
  useEffect(() => {
    // Refit when the truck, dates or trip change, not on every live refresh (that would undo your zoom).
    if (!fit.length || done.current === fitKey) return;
    done.current = fitKey;
    // No animation: Leaflet drops a second fit that lands while the first is still zooming, which cut routes off.
    if (fit.length === 1) map.setView(fit[0], 14, { animate: false }); else map.fitBounds(L.latLngBounds(fit), { padding: [56, 56], maxZoom: 15, animate: false });
  }, [map, fit, fitKey]);
  useEffect(() => {
    // On a phone the small map would swallow page scrolling, so it only drags in full screen.
    if (touch && !full) map.dragging.disable(); else map.dragging.enable();
    if (full) map.scrollWheelZoom.enable(); else map.scrollWheelZoom.disable();
    const t = window.setTimeout(() => map.invalidateSize(), 60);
    return () => window.clearTimeout(t);
  }, [map, full, touch]);
  return null;
}

export function FleetMap({ trucks, allTrucks, selected, onPick, trips = [], trip, onTrip, fitKey, className = "h-[300px] lg:h-full lg:min-h-[440px]" }: {
  trucks: FleetTruck[]; allTrucks: FleetTruck[]; selected?: string; onPick?: (id: string) => void; trips?: FleetTrip[];
  trip?: FleetTripDetail | null; onTrip?: (id: string) => void; fitKey: string; className?: string;
}) {
  const [full, setFull] = useState(false);
  const [again, setAgain] = useState(0);
  const touch = useMemo(() => window.matchMedia("(pointer: coarse)").matches, []);
  useEffect(() => {
    if (!full) return;
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setFull(false); };
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, [full]);
  // North to south, so of two trucks close together one label goes above and the other below.
  const placed = trip ? [] : trucks.filter((t) => t.lat != null && t.lng != null).sort((a, b) => b.lat! - a.lat!);
  const fit = useMemo<LatLng[]>(() => {
    if (trip) return trip.legs.flat().map((p) => [p[1], p[2]]);
    return [...placed.map((t): LatLng => [t.lat!, t.lng!]), ...trips.flatMap((t) => t.path || [])];
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [trip, trucks, trips]);
  const color = trip ? truckColor(allTrucks, trip.vehicle_id) : "";
  const first = trip?.legs[0]?.[0], lastLeg = trip?.legs[trip.legs.length - 1], last = lastLeg?.[lastLeg.length - 1];
  return (
    <div className={full ? "fixed inset-0 z-[1000] bg-background" : `relative isolate overflow-hidden rounded-2xl border ${className}`}>
      <MapContainer center={HOUSTON} zoom={10} scrollWheelZoom={false} style={{ height: "100%", width: "100%" }}>
        <TileLayer attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors' url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png" />
        <Controller fit={fit} fitKey={`${fitKey}|${again}`} full={full} touch={touch} />
        {!trip && trips.map((t) => (t.path && t.path.length > 1 ? (
          <Polyline key={t.id} positions={t.path} pathOptions={{ color: truckColor(allTrucks, t.vehicle_id), weight: 4, opacity: 0.75 }}
            eventHandlers={onTrip ? { click: () => onTrip(t.id) } : undefined}>
            <Tooltip sticky>{t.vehicle_label} · {houstonTime(t.start_at)}{t.distance_mi != null ? ` · ${t.distance_mi.toFixed(1)} mi` : ""}</Tooltip>
          </Polyline>
        ) : null))}
        {trip?.legs.map((leg, i) => (leg.length > 1 ? <Polyline key={`${trip.id}-${i}`} positions={leg.map((p): LatLng => [p[1], p[2]])} pathOptions={{ color, weight: 5, opacity: 0.85 }} /> : null))}
        {trip?.stops.map((s, i) => (
          <CircleMarker key={i} center={[s.lat, s.lng]} radius={7} pathOptions={{ color: "#fff", weight: 2, fillColor: "#b7791f", fillOpacity: 1 }}>
            <Tooltip>Engine on, not moving for {duration(s.seconds)} from {houstonTime(s.at, false)}</Tooltip>
          </CircleMarker>
        ))}
        {first ? <CircleMarker center={[first[1], first[2]]} radius={8} pathOptions={{ color, weight: 4, fillColor: "#fff", fillOpacity: 1 }}><Tooltip permanent direction="top" offset={[0, -8]}>Start</Tooltip></CircleMarker> : null}
        {last ? <CircleMarker center={[last[1], last[2]]} radius={8} pathOptions={{ color: "#fff", weight: 3, fillColor: color, fillOpacity: 1 }}><Tooltip permanent direction="bottom" offset={[0, 8]}>{trip!.status === "active" ? "Now" : "End"}</Tooltip></CircleMarker> : null}
        {placed.map((t, i) => (
          <Marker key={t.id} position={[t.lat!, t.lng!]} icon={truckIcon(t, truckColor(allTrucks, t.id), i % 2 === 1, t.id === selected)}
            title={t.label} alt={`${t.label}, ${STATE[t.state].label}`} zIndexOffset={t.id === selected ? 500 : 0}
            eventHandlers={onPick ? { click: () => onPick(t.id) } : undefined}>
            <Popup><b>{t.label}</b><br />{t.address || "Address not reported"}<br />Last signal {ago(t.last_seen_at)}</Popup>
          </Marker>
        ))}
      </MapContainer>
      <div className="absolute right-2 top-2 z-[900] flex gap-2">
        <Btn onClick={() => setAgain((n) => n + 1)} label="Fit everything on the map" className="bg-background shadow"><LocateFixed className="h-4 w-4" /><span className="hidden sm:inline">Recenter</span></Btn>
        <Btn onClick={() => setFull(!full)} label={full ? "Close full screen" : "Full screen map"} className="bg-background shadow">
          {full ? <Minimize2 className="h-4 w-4" /> : <Maximize2 className="h-4 w-4" />}{full ? "Close" : touch ? "Open map" : <span className="hidden sm:inline">Full screen</span>}
        </Btn>
      </div>
      {trip && !fit.length ? <p className="absolute inset-x-4 bottom-4 z-[900] rounded-xl bg-background p-3 text-center text-[14px] shadow">Bouncie didn't send a route for this trip.</p> : null}
    </div>
  );
}
