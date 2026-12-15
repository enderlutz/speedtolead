// Customer pages live on another web address, where our login can't be seen,
// so Alan opening a customer's estimate counted as the customer (2026-12-15). Once a
// month the dashboard steps through that address for an instant, leaves our
// mark there (backend api/team_device.py) and comes right back.
import { API_BASE } from "@/lib/apiBase";
import { getToken } from "@/lib/api";

const KEY = "team_device_at";
const EVERY = 30 * 24 * 3600 * 1000;

export async function rememberTeamDevice() {
  try {
    if (window.top !== window.self || window.location.protocol !== "https:") return;
    // A home-screen app opens other addresses in a separate window: skip it.
    if (window.matchMedia("(display-mode: standalone)").matches) return;
    if (Date.now() - Number(localStorage.getItem(KEY) || 0) < EVERY) return;
    const back = window.location.href;
    const r = await fetch(`${API_BASE}/api/team-device/link?back=${encodeURIComponent(back)}`, {
      headers: { Authorization: `Bearer ${getToken() || ""}` } });
    if (!r.ok) return;
    const { url } = await r.json();
    // Marked before leaving, so it can never go round in a loop, and only if
    // they're still on the page they loaded.
    if (!url || window.location.href !== back) return;
    localStorage.setItem(KEY, String(Date.now()));
    window.location.replace(url);
  } catch { /* best effort: the next load tries again */ }
}
