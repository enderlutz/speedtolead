// The free second coat and its deadline (Alan, 2026-12-10). Mirrors
// backend/services/second_coat.py: through Monday, December 21 (Houston) it is
// "book by Christmas, Friday, December 25"; from Tuesday, December 22 it is
// "book by New Year's, Thursday, December 31". From Dec 30, book by Jan 31, 2027.
export type SecondCoatDeal = { occasion: string; weekdayDate: string; lastDay: string };

const CHRISTMAS: SecondCoatDeal = { occasion: "Christmas", weekdayDate: "Friday, December 25", lastDay: "2026-12-25" };
const NEW_YEARS: SecondCoatDeal = { occasion: "New Year's", weekdayDate: "Thursday, December 31", lastDay: "2026-12-31" };
const JANUARY: SecondCoatDeal = { occasion: "January 31", weekdayDate: "Sunday, January 31", lastDay: "2027-01-31" };
const SWITCH_DAY = "2026-12-22";

/** Today's date in Houston, as YYYY-MM-DD. */
export function houstonToday(now: Date = new Date()): string {
  return now.toLocaleDateString("en-CA", { timeZone: "America/Chicago" });
}

/** The deal running today, or null once it's over. */
export function secondCoatDeal(now: Date = new Date()): SecondCoatDeal | null {
  const today = houstonToday(now);
  if (today < SWITCH_DAY) return CHRISTMAS;
  if (today < "2026-12-30") return NEW_YEARS;
  if (today <= JANUARY.lastDay) return JANUARY;
  return null;
}

/** Days left in the deal, counting today (Houston). Null once it's over. */
export function secondCoatDaysLeft(now: Date = new Date()): number | null {
  const deal = secondCoatDeal(now);
  if (!deal) return null;
  const ms = Date.parse(`${deal.lastDay}T00:00:00Z`) - Date.parse(`${houstonToday(now)}T00:00:00Z`);
  const days = Math.round(ms / 86400000) + 1;
  return days >= 1 ? days : null;
}
