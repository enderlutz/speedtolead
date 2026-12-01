// A team member's own phone or laptop opening a customer page (proposal,
// booking): tell the server so it never counts as the customer's view (Alan,
// 2026-11-12: testing a proposal made it look like the customer opened it).
// Customers have no login, so nothing changes for them. Kept apart from
// lib/api.ts so customer pages stay small.
//
// Team device (2026-11-30): the live login lasts a week and logging out
// clears it, so a link tapped later on the same phone looked like the
// customer. Every device that logs in now also keeps a copy of its login in
// at_team for five years; the server checks our signature on it (not the
// expiry). Logging out leaves it alone on purpose.

const TEAM = "at_team";
const FIVE_YEARS = 60 * 60 * 24 * 365 * 5;

function readCookie(name: string): string {
  if (typeof document === "undefined") return "";
  const m = document.cookie.match(new RegExp(`(?:^|;\\s*)${name}=([^;]*)`));
  return m && m[1] ? decodeURIComponent(m[1]) : "";
}

/** Mark this phone/browser as the team's. Called on login and on every
 *  dashboard load, so devices already logged in get marked too. */
export function markTeamDevice(token: string | null | undefined) {
  if (typeof document === "undefined" || !token) return;
  if (readCookie(TEAM) === token) return;
  document.cookie = `${TEAM}=${encodeURIComponent(token)}; path=/; max-age=${FIVE_YEARS}; SameSite=Lax`;
}

export function staffHeaders(): Record<string, string> {
  const live = readCookie("at_auth");
  if (live) markTeamDevice(live);
  const team = readCookie(TEAM);
  const h: Record<string, string> = {};
  if (live) h.Authorization = `Bearer ${live}`;
  if (team) h["X-Team-Device"] = team;
  return h;
}
