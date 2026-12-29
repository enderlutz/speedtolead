import type { EstimateDetail, LeadDetail } from "./api.ts";
import { centralToUTC, ctDateOf, weekdayLabel } from "./date.ts";
import { FENCE_SIDES } from "./fenceSides.ts";

export const SEND_BUFFER_MINUTES = 10;

/** Approval alone changes estimate.status to sent. For same-day texts, the
 *  queue is authoritative until the worker reports the actual send. */
export function estimateSmsState(estimate: EstimateDetail, now: number) {
  const sms = estimate.status === "sent" ? estimate.same_day_sms : undefined;
  if (!sms || sms.status === "sent") return null;
  const pending = sms.status === "pending" || sms.status === "preparing";
  const upcoming = pending && Date.parse(sms.send_at) > now;
  const label = sms.status === "blocked" ? "SMS blocked"
    : sms.status === "failed" ? "SMS failed"
    : sms.status === "cancelled" ? "SMS cancelled"
    : upcoming ? "SMS scheduled" : "Check SMS status";
  return { pending, upcoming, label, sendAt: sms.send_at };
}

export function estimateSentAt(estimate: EstimateDetail) {
  if (estimate.status !== "sent") return null;
  const sms = estimate.same_day_sms;
  return !sms ? estimate.sent_at : sms.status === "sent" ? sms.sent_at : null;
}

/** The first proposal only. A prior or cancelled proposal can be hidden
 *  from the estimate switcher, so check the complete list. */
export function firstFenceSms(lead: LeadDetail | null, estimate: EstimateDetail | undefined, sms: boolean) {
  return !!(sms && lead?.contact_phone && lead.ghl_contact_id && !lead.do_not_contact &&
    lead.pipeline_version !== "v1" && lead.division !== "brick" &&
    estimate?.status === "pending" && estimate.service_type === "fence_staining" &&
    !lead.estimates.some(e => e.status === "sent" || e.sent_at || e.proposal_token));
}

function allInsides(sides: unknown) {
  return Array.isArray(sides) && sides.length === FENCE_SIDES.Inside.length &&
    FENCE_SIDES.Inside.every(side => sides.includes(side));
}

/** The picker can differ from the saved quote. Interactive and PDF proposals
 *  use different saved copies, so all three must agree before offering this SMS. */
export function insideOnlySaved(lead: LeadDetail | null, estimate: EstimateDetail | undefined, sides: string[], feet: string) {
  const length = Number(feet);
  return allInsides(sides) && allInsides(lead?.form_data?.fence_sides) &&
    allInsides(estimate?.inputs?.fence_sides) && Number.isFinite(length) && length > 0 &&
    length === Number(estimate?.inputs?.linear_feet) &&
    length === Number(lead?.form_data?.linear_feet);
}

/** Only for the ten-minute preset. Mirror backend/services/contact_hours.py.
 *  The closing instant is outside the window. Never roll a send into tomorrow. */
export function bufferedEstimateSend(now: number) {
  const day = ctDateOf(new Date(now).toISOString());
  const weekday = weekdayLabel(day, true);
  const [start, end] = weekday === "Sat" ? ["10:00", "18:00"]
    : weekday === "Sun" ? ["11:00", "17:00"] : ["08:00", "19:30"];
  const opens = centralToUTC(day, start);
  const closes = centralToUTC(day, end);
  const open = now >= opens.getTime() && now < closes.getTime();
  const target = now + SEND_BUFFER_MINUTES * 60_000;
  // Leave one full minute for the worker to poll and dispatch. Once the
  // ten-minute wait reaches closing, ask the rep to send immediately instead.
  const latest = closes.getTime() - 60_000;
  const sendAt = open && target < closes.getTime() ? new Date(Math.min(target, latest)) : null;
  return { opens, closes, open, sendAt, capped: !!sendAt && target > latest };
}
