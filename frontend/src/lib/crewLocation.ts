// Where the worker's phone is when they check in (first live before photo of
// the day) and check out (Alan, 2026-11-28: "turn on our workers'
// location"). Step 1 of docs/ideas/crew-location-app.md. It never blocks the
// photo or the check-out: no permission, no signal or a slow GPS just means
// no point is saved. Typed-in times send nothing.
import { API_BASE } from "@/lib/apiBase";

type Kind = "arrive" | "leave";

const sentToday = new Set<string>();

function dayKey(leadId: string, kind: Kind): string {
  return `${leadId}|${kind}|${new Date().toDateString()}`;
}

export function sendCrewLocation(leadId: string, kind: Kind, token: string | null): void {
  if (typeof navigator === "undefined" || !navigator.geolocation) return;
  const key = dayKey(leadId, kind);
  // The server keeps the first arrival anyway; this saves the GPS a wake-up.
  if (kind === "arrive" && sentToday.has(key)) return;
  sentToday.add(key);
  navigator.geolocation.getCurrentPosition(
    (pos) => {
      fetch(`${API_BASE}/api/company-cam/${leadId}/location`, {
        method: "POST",
        headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
        body: JSON.stringify({
          kind,
          lat: pos.coords.latitude,
          lng: pos.coords.longitude,
          accuracy: pos.coords.accuracy || 0,
        }),
      }).catch(() => {});
    },
    () => {
      // Said no or no fix: let a later photo try again.
      sentToday.delete(key);
    },
    { enableHighAccuracy: true, timeout: 15000, maximumAge: 60000 },
  );
}
