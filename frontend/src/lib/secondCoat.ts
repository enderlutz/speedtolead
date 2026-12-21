// The free second coat and its deadline (Alan, 2026-12-10). Mirrors
// backend/services/second_coat.py: through Sunday, December 20 (Houston) it
// was "book by Christmas, Friday, December 25". Estimates sent from Monday,
// December 21 get the New Year's special, "book by New Year's, Thursday,
// December 31". Estimates sent before December 21 keep Christmas (December 25)
// and have no deal after the 25th (Alan, 2026-12-21). After December 31 there
// is no deal. `sentAt` = when the estimate went out; none = a new estimate.
export type SecondCoatDeal = { occasion: string; weekdayDate: string; lastDay: string };

const CHRISTMAS: SecondCoatDeal = { occasion: "Christmas", weekdayDate: "Friday, December 25", lastDay: "2026-12-25" };
const NEW_YEARS: SecondCoatDeal = { occasion: "New Year's", weekdayDate: "Thursday, December 31", lastDay: "2026-12-31" };
const SWITCH_DAY = "2026-12-21";

/** Today's date in Houston, as YYYY-MM-DD. */
export function houstonToday(now: Date = new Date()): string {
  return now.toLocaleDateString("en-CA", { timeZone: "America/Chicago" });
}

/** The deal running today for an estimate sent at `sentAt`, or null once it's over. */
export function secondCoatDeal(now: Date = new Date(), sentAt?: string | null): SecondCoatDeal | null {
  const today = houstonToday(now);
  const sent = sentAt ? new Date(sentAt) : null;
  if (sent && !Number.isNaN(sent.getTime()) && houstonToday(sent) < SWITCH_DAY) {
    return today <= CHRISTMAS.lastDay ? CHRISTMAS : null;   // sent at Christmas: stays Christmas
  }
  if (today < SWITCH_DAY) return CHRISTMAS;
  if (today <= NEW_YEARS.lastDay) return NEW_YEARS;
  return null;
}

/** Days left in the deal, counting today (Houston). Null once it's over. */
export function secondCoatDaysLeft(now: Date = new Date(), sentAt?: string | null): number | null {
  const deal = secondCoatDeal(now, sentAt);
  if (!deal) return null;
  const ms = Date.parse(`${deal.lastDay}T00:00:00Z`) - Date.parse(`${houstonToday(now)}T00:00:00Z`);
  const days = Math.round(ms / 86400000) + 1;
  return days >= 1 ? days : null;
}
