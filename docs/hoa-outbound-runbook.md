# HOA / Commercial outbound — activation runbook (V2, 2026-12-19)

Everything ships OFF. Each step below needs Alan's own OK, in order. Nothing here touches
Sequence B, residential leads, the Contacts page, payments or crew jobs.

## What ships

- 19 new tables (`hoa_*`), created at startup by `create_all`. No existing table changes.
  New in V2: `hoa_batches`, `hoa_batch_members`, `hoa_discovery_evidence`, `hoa_audit_log`,
  `hoa_daily_snapshots`.
- `/api/hoa/*` (40 routes), behind the `hoa_commercial` permission. Admin only for batches
  (build, review, approve, enroll, cancel), switches, pause, management-company settings,
  shared-inbox reasons and residential-overlap reviews.
- `/hoa` page (HOA / Commercial in the sidebar): Overview, Communities, Discovery, Management
  companies, Contacts, Batches, Tasks, Pipeline, Outreach.
- Switches (SystemConfig), all audited when changed:
  `hoa_campaign_on=0`, `hoa_sender_on=0`, `hoa_dry_run=1`, `hoa_pilot_cap=15`,
  `hoa_sender_identity={}`, `hoa_ramp_phase=pilot`, `hoa_provider_daily_limit=0`,
  `hoa_min_gap_seconds=300`, `hoa_pause_reason=""`, `hoa_case_study_approved=0`,
  `hoa_batch_max=25`, `hoa_discovery_sources=[]`.
- Send worker: **not started anywhere**. The shipped transport is `DisabledTransport`.
- Automated discovery: **no adapter ships**. Contacts are added by hand from allowed sources.

## How a contact becomes sendable (V2)

1. **Screening** (automatic): each contact gets `eligible`, `held` or `excluded`, with reason
   codes. Excluded = routing-only inbox, suppressed, bad syntax, no mail server, wrong/stale,
   existing client, active opportunity. Held = fixable (needs a current source, a role check,
   a shared-inbox reason, a geography confirm, etc.). Commercial fit is NOT checked here.
2. **Batch**: Alan builds a draft. One contact per management company unless the company is
   marked "managers work on their own". Nobody already enrolled is picked again.
3. **Review**: Alan opens every contact, reads all 4 emails, marks it OK or takes it out.
4. **Approve**: typed "I approve this HOA batch". The pilot has at most 15.
5. **Enroll**: steps are planned. Nothing is sent while the switches are off.

## Sending rules built in

- Daily limits by ramp step (first emails / all emails): pilot 5/10, week 2 10/30,
  weeks 3–4 15/60, month 2 20/80, after that 25/100. A provider limit can only lower them.
  Follow-ups count toward the total and go first. Failed attempts count.
- At least 5 minutes between emails, one email per person per day, business days 9 AM–4 PM
  Houston, holidays skipped. A late step pushes the later steps so the gaps stay.
- The ramp never moves by itself: typed "I approve the HOA ramp".
- Risk pause (stops everything until Alan turns the campaign back on): any complaint in the
  pilot or week 2 (a rate after that); 2+ hard bounces in 7 days in the pilot or week 2
  (3+ and 5%+ after that); a provider error about login, rejection or policy.
- Any reply, out-of-office, referral, bounce, opt-out or complaint stops that person.
  Opt-out, hard bounce, complaint and do-not-contact block the address for good.
- Email 3 uses a general case-study line until Alan types
  "Woodridge Forest is approved for outreach".

## Steps

1. **Commit and deploy** the `hoa-outbound` branch. Check `/health` shows the new commit and
   `/hoa` loads for an admin. The tables are empty.
2. **Import on production** (dry run first, then apply):
   ```
   cd backend
   python scripts/hoa_import.py --db "$DATABASE_URL" --registry-json <filtered registry json> \
       --pilot <community seeds> --mgmt <company seeds> --draft <first draft> \
       --screen --check-domains --production-approved --report dry.json
   # read dry.json, then add --apply
   ```
   `--check-domains` does one free DNS mail-server lookup per email domain. It contacts nobody.
   Expected (from the local run): about 4,860 records, 4,504 communities, 73 contacts,
   9 eligible / 56 held / 8 excluded, 0 in a batch, 0 enrolled. A second apply creates nothing.
3. **Give a VA the `hoa_commercial` permission** (Team page) only if a VA will fix holds.
4. **Sender** (Alan decides): sending domain and email provider, the provider's rules for
   cold B2B email, SPF/DKIM/DMARC, a working unsubscribe link, the business postal address.
   Fill every field in `hoa_sender_identity`. Do not use Gmail/Google Workspace for this,
   and do not reuse the domain customer texts and receipts come from.
5. **Wire the transport and webhooks**: a separate, reviewed change that adds the provider
   transport, delivery/bounce/complaint webhooks (`record_delivery`, `record_inbound`) and
   starts `run_due` on a schedule. Not in this branch.
6. **Pilot batch**: Batches tab → build, review all, approve, enroll.
7. **Switches on** (typed "I approve HOA sending"): campaign on, sender on, dry run off.

## Stop at any time

- Outreach tab → **Pause everything**, or set `hoa_campaign_on=0`.

## Rollback

- Turn the switches off. The tables can stay: nothing reads them outside `/hoa`.
- A code rollback is a normal revert of the branch's commit. The `hoa_*` tables stay
  in the database untouched until someone drops them on purpose.

## Never

- Never send with an unresolved `{{field}}`. The sender refuses, and the preview lists it.
- Never guess an email, harvest resident data, get past a block or CAPTCHA, or submit a
  vendor form automatically. Vendor portals become hand tasks.
- Never mix MUD 391 (side research) into HOA campaigns.
- Never claim insurance cover, or use a client project as a case study, without written OK.
