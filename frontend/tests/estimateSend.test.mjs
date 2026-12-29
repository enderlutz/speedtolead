// Run with: node --test tests/estimateSend.test.mjs (Node 22.18+).
import test from "node:test";
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { bufferedEstimateSend, estimateSentAt, estimateSmsState, firstFenceSms, insideOnlySaved } from "../src/lib/estimateSend.ts";
import { FENCE_SIDES } from "../src/lib/fenceSides.ts";

const sides = [...FENCE_SIDES.Inside];
const scope = { fence_sides: sides, linear_feet: "115" };
const estimate = { status: "pending", service_type: "fence_staining", inputs: scope };
const lead = {
  contact_phone: "test", ghl_contact_id: "test", pipeline_version: "v2",
  division: "fence", estimates: [estimate], form_data: scope,
};

test("scheduled and overdue SMS never appear as sent just because the proposal was approved", () => {
  const send_at = "2026-12-28T15:10:00Z";
  const due = Date.parse(send_at);
  const approved = { status: "sent", sent_at: "2026-12-28T15:00:00Z" };
  for (const status of ["preparing", "pending"]) {
    const queued = { ...approved, same_day_sms: { status, send_at, sent_at: null } };
    assert.equal(estimateSmsState(queued, due - 1).label, "SMS scheduled");
    assert.equal(estimateSmsState(queued, due).label, "Check SMS status");
    assert.equal(estimateSmsState(queued, due + 120_000).pending, true);
    assert.equal(estimateSentAt(queued), null);
  }
  for (const status of ["failed", "blocked", "cancelled"]) {
    const stopped = { ...approved, same_day_sms: { status, send_at, sent_at: null } };
    assert.equal(estimateSmsState(stopped, due).label, "SMS " + status);
    assert.equal(estimateSmsState(stopped, due).pending, false);
    assert.equal(estimateSentAt(stopped), null);
  }
  const sent_at = "2026-12-28T15:10:12Z";
  const sent = { ...approved, same_day_sms: { status: "sent", send_at, sent_at } };
  assert.equal(estimateSmsState(sent, due), null);
  assert.equal(estimateSentAt(sent), sent_at);
  assert.equal(estimateSentAt(approved), approved.sent_at);
  assert.equal(estimateSentAt({ ...sent, status: "pending" }), null);
});

test("only an initial fence SMS can offer the optional message", () => {
  assert.equal(firstFenceSms(lead, estimate, true), true);
  assert.equal(firstFenceSms(lead, estimate, false), false);
  for (const override of [
    { contact_phone: "" }, { ghl_contact_id: "" }, { do_not_contact: true },
    { division: "brick" }, { pipeline_version: "v1" },
    { estimates: [estimate, { status: "sent" }] },
    { estimates: [estimate, { status: "cancelled", proposal_token: "old" }] },
    { estimates: [estimate, { sent_at: "2026-12-01" }] },
  ]) assert.equal(firstFenceSms({ ...lead, ...override }, estimate, true), false);
  assert.equal(firstFenceSms(lead, { ...estimate, service_type: "exterior" }, true), false);
});

test("the picker and both saved scopes must include all four insides and no other sides", () => {
  assert.equal(insideOnlySaved(lead, estimate, [...sides].reverse(), "115"), true);
  for (const invalid of [
    [], sides.slice(1), [sides[1], ...sides.slice(1)], [...sides, "Outside Front"],
    [...sides.slice(1), "Outside Front"], sides.join(", "),
  ]) {
    const bad = { ...scope, fence_sides: invalid };
    assert.equal(insideOnlySaved(lead, estimate, invalid, "115"), false);
    assert.equal(insideOnlySaved(lead, { ...estimate, inputs: bad }, sides, "115"), false);
    assert.equal(insideOnlySaved({ ...lead, form_data: bad }, estimate, sides, "115"), false);
  }
  assert.equal(insideOnlySaved(lead, estimate, sides, "130"), false);
  assert.equal(insideOnlySaved({ ...lead, form_data: { ...scope, linear_feet: "130" } }, estimate, sides, "115"), false);
  assert.equal(insideOnlySaved(lead, { ...estimate, inputs: { ...scope, linear_feet: "130" } }, sides, "115"), false);
  const zero = { ...scope, linear_feet: "0" };
  assert.equal(insideOnlySaved({ ...lead, form_data: zero }, { ...estimate, inputs: zero }, sides, "0"), false);
});

for (const [day, opens, closes] of [
  ["Monday CST", "2026-12-28T14:00Z", "2026-12-29T01:30Z"],
  ["Friday CDT", "2026-07-03T13:00Z", "2026-07-04T00:30Z"],
  ["Saturday CST", "2026-12-26T16:00Z", "2026-12-27T00:00Z"],
  ["Sunday CDT", "2026-07-05T16:00Z", "2026-07-05T22:00Z"],
]) {
  test(`${day} opens on time and switches to immediate delivery at ten minutes to close`, () => {
    const start = Date.parse(opens);
    const end = Date.parse(closes);
    const ten = 600_000;
    assert.equal(bufferedEstimateSend(start - 1).open, false);
    assert.equal(bufferedEstimateSend(start).sendAt.getTime(), start + ten);
    assert.equal(bufferedEstimateSend(end - ten - 60_001).sendAt.getTime(), end - 60_001);
    assert.equal(bufferedEstimateSend(end - ten - 60_000).capped, false);
    for (const offset of [59_999, 5_000, 1]) {
      const capped = bufferedEstimateSend(end - ten - offset);
      assert.equal(capped.capped, true);
      assert.equal(capped.sendAt.getTime(), end - 60_000);
    }
    for (const time of [end - ten, end - 1]) {
      const plan = bufferedEstimateSend(time);
      assert.equal(plan.open, true);
      assert.equal(plan.sendAt, null);
      assert.equal(plan.capped, false);
      assert.equal(plan.closes.getTime(), end);
    }
    assert.equal(bufferedEstimateSend(end).open, false);
    assert.equal(bufferedEstimateSend(end + 1).sendAt, null);
  });
}

test("approval flags the preset separately from the opt-in text and keeps existing options", async t => {
  // Stub Vite and browser modules, and intercept requests before they reach any network.
  const stubs = {
    "@/lib/apiBase": "export const API_BASE = ''",
    "@/lib/crewLocation": "export const sendCrewLocation = () => {}",
    "@/lib/staffView": "export const markTeamDevice = () => {}",
    sonner: "export const toast = {}",
  };
  const hooks = registerHooks({
    resolve(specifier, context, nextResolve) {
      return Object.hasOwn(stubs, specifier)
        ? { url: "data:text/javascript," + encodeURIComponent(stubs[specifier]), shortCircuit: true }
        : nextResolve(specifier, context);
    },
  });
  t.after(() => hooks.deregister());
  const bodies = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    assert.equal(url, "/api/estimates/test/approve");
    bodies.push(JSON.parse(options.body || "{}"));
    return Response.json({});
  });
  const { api } = await import("../src/lib/api.ts");
  const scheduledSendAt = "2026-12-28T14:10:00.000Z";
  await api.approveEstimate("test");
  await api.approveEstimate("test", { unconfirmedSections: false, tenMinutePreset: false });
  await api.approveEstimate("test", { scheduledSendAt });
  await api.approveEstimate("test", { tenMinutePreset: true, scheduledSendAt });
  await api.approveEstimate("test", { tenMinutePreset: true });
  await api.approveEstimate("test", { unconfirmedSections: true, tenMinutePreset: true });
  await api.approveEstimate("test", { unconfirmedSections: true });
  await api.approveEstimate("test", {
    unconfirmedSections: true, tenMinutePreset: true, scheduledSendAt,
    followups: false, applyTag: false, alsoEmail: true,
  });
  assert.deepEqual(bodies, [
    {}, {},
    { scheduled_send_at: scheduledSendAt },
    { ten_minute_preset: true, scheduled_send_at: scheduledSendAt },
    { ten_minute_preset: true },
    { unconfirmed_sections: true, ten_minute_preset: true },
    { unconfirmed_sections: true },
    {
      unconfirmed_sections: true, ten_minute_preset: true, scheduled_send_at: scheduledSendAt,
      followups: false, apply_tag: false, also_email: true,
    },
  ]);
});
