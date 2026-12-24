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

---

# Phase 2 (2026-12-21): what changed and how it is turned on

Everything new ships OFF and fails closed. No production migration, import, send, discovery
fetch, DNS change or account was made while building it.

## New pieces

- **Existing-client protection** (`services/hoa_clients.py`). The registry no longer marks a
  client from a name keyword. A client is an explicit `hoa_client_mappings` row (keyed by the
  stable registry group id) that a person confirms, linked to the project record (lead id or
  HOA opportunity id). Watch terms (config `hoa_client_watch_terms`, set per install, never in
  code) only PROPOSE matches; every proposal is held (`possible` / `related_entity_held`) until
  reviewed. Look-alike names and related entities (e.g. a townhome association) are never
  merged. Legacy keyword holds stay held until reviewed. Releasing a hold needs a reviewer and
  a reason. Confirming a client stops any pending steps for that group.
  Routes (admin): `GET /api/hoa/clients/review`, `PUT /api/hoa/clients/watch-terms`,
  `POST /api/hoa/clients/apply-holds`, `POST /api/hoa/clients/{group_id}/review`.
- **Live checks at enrollment and right before every send** (`services/hoa_guard.py`): global
  suppression, the contact's own flag, do-not-contact, open HOA opportunities, client mappings,
  residential overlap found now (lead/contact email, lead phone, active residential follow-up),
  the company conversation lock. The contact row is locked (`FOR UPDATE` on Postgres) so an
  opt-out and a send on the same person serialise. A new conflict holds the record and stops
  its sequence; nothing is auto-released.
- **Sender** (`services/hoa_transport.py`): provider-neutral. `DisabledTransport` is the
  default. `SmtpRelayTransport` (TLS verified, timeouts, one recipient, truthful From/Reply-To,
  plain text, List-Unsubscribe + List-Unsubscribe-Post) is used only when every readiness item
  is recorded AND every env var is set. The RFC Message-ID is saved before the provider call;
  the provider's queue id is kept apart. Outcomes: accepted (not "delivered"), deferred (4xx),
  rejected (5xx), uncertain (anything after the body went out). Uncertain is never resent: the
  enrollment pauses, a `reconcile_send` task opens, and sending stops until a person settles it
  (`POST /api/hoa/sends/{id}/settle`). Steps stuck in `sending` are swept to uncertain.
- **Daily caps** are reserved with one conditional UPDATE (`hoa_daily_caps`), so two workers
  can never pass a cap together; a blocked step gives its slot back.
- **Unsubscribe** (`services/hoa_unsubscribe.py`, `api/hoa_public.py`):
  `GET /api/public/hoa/u/{ref.sig}` shows a confirm page only (link scanners can't opt anyone
  out); `POST` (button or RFC 8058 one-click) suppresses globally, idempotently, and cancels
  every pending step. A broken/tampered link shows a "type your email" form
  (`POST /api/public/hoa/unsubscribe`) that answers the same way whether or not the address is
  on file. Tokens carry no email, name or row id.
- **Provider events** (`services/hoa_provider_events.py`): `POST /api/public/hoa/provider-events/bulko`.
  Signature checked on the raw body first (HMAC-SHA256 over `t.body`, constant-time, 5-minute
  window), then deduped by event id, then matched to our saved Message-ID / provider id.
  Hard bounce, complaint and provider unsubscribe suppress; soft/block/expired stop the
  sequence; a complaint in the pilot pauses everything; a late "delivered" never undoes a
  bounce; unknown message ids are kept and nothing else happens. Returns 404 while
  `HOA_WEBHOOK_SECRET` is unset.
- **Replies** (`services/hoa_replies.py`): reads an owned reply mailbox through a source
  interface (none ships; `DisabledMailbox`). Matches by thread headers, then sender; a reply on
  our thread from another domain is "ambiguous" (stops that contact, asks a person). Every
  matched reply (out-of-office, negative and referral included) stops all pending steps before
  triage; opt-out wording suppresses. Unmatched mail keeps metadata only. If the mailbox was
  not read in the last 30 minutes, sending stops.
- **Discovery** (`services/hoa_discovery.py`): owner-approved source registry (terms evidence +
  robots check date required), a bounded queue (budget per run, 10 s per host, 30-day cache,
  backoff, 3 tries), robots.txt honoured (disallowed or unknown = held), live fetching OFF
  (`hoa_discovery_live_fetch=0`). Records only professional contacts printed on the page next
  to a relevant role or a vendor/procurement channel, through `record_evidence`. Routing
  inboxes are skipped; free-mail addresses are held. Routes: `GET/POST /api/hoa/discovery/sources`,
  `POST /api/hoa/discovery/sources/{id}/decide` and `/enqueue` (admin), `POST /api/hoa/discovery/run`
  (admin; refuses while live fetching is off).
- **Mailbox validation**: a contact is held until its mailbox is validated by an approved method
  (`hoa_require_mailbox_validation=1`). MX is not validation. Catch-all and personal are held;
  invalid is excluded. `POST /api/hoa/contacts/{id}/mailbox-validation` records a result from an
  approved method. No address leaves the server until a validator is approved.
- **Pilot preview** `GET /api/hoa/pilot-preview` (admin) and **coverage** `GET /api/hoa/coverage`:
  read-only; the preview applies the batch rules and the live checks and says plainly when there
  are fewer than 10.
- **Worker** (`services/hoa_worker.py`, `_hoa_worker_loop` in `main.py`): started only when
  `HOA_WORKER_ENABLED=1`. Each tick takes a cross-process lease, sweeps stuck sends, reads replies,
  then calls `run_due`, which is a no-op unless every switch, readiness item and health gate is
  open. New health gates: provider daily limit known, unsubscribe configured, no uncertain sends,
  reply mailbox fresh once anything has been sent.
- **Copy**: campaign version `2026-12-21.v3`. Only change: A2 no longer says "along with photos of
  completed projects". The footer link is now per recipient.

## Environment variable names (values never in git, logs or the UI)

`HOA_TRANSPORT` (`smtp_relay`), `HOA_SMTP_PROVIDER`, `HOA_SMTP_HOST`, `HOA_SMTP_PORT`, `HOA_SMTP_TLS`
(`starttls`|`ssl`), `HOA_SMTP_USERNAME`, `HOA_SMTP_PASSWORD`, `HOA_SMTP_TIMEOUT_SECONDS`,
`HOA_UNSUBSCRIBE_SECRET` (32+ chars), `HOA_PUBLIC_BASE_URL` (https base that serves `/api/public/...`),
`HOA_WEBHOOK_SECRET`, `HOA_WORKER_ENABLED`.

## Readiness items (each typed and recorded by an admin: `PUT /api/hoa/readiness/{item}`)

`provider_terms_confirmed`, `sender_domain_verified`, `dkim_covers_list_unsubscribe`,
`webhook_signed_test_passed`, `reply_mailbox_ingest_tested`, `unsubscribe_link_tested`,
`provider_daily_limit_known`, `health_check_passed`.

## Order (each step is its own approval)

1. Deploy with every switch off and `HOA_WORKER_ENABLED` unset. Startup adds 7 new `hoa_*` tables
   and 7 new text columns on `hoa_outreach_events` / `hoa_contacts` (idempotent `ALTER TABLE ADD
   COLUMN`); nothing else changes. Check `/health` and that `/api/hoa/readiness` shows `ready: false`.
2. Dry-run import against production (no `--apply`), with the private client-watch file. Review
   the counts and the client review report.
3. Alan reviews the client mappings (confirm the real client with its lead id; release or keep the
   look-alikes), then approves the import; `--apply` refuses until client matching is set up.
4. Owner setup (separate approval): provider account, sending domain DNS, reply mailbox, env vars,
   webhook endpoint registered with the provider. Then the owned-inbox tests: a signed test event,
   a test reply read and matched, the unsubscribe page and one-click, the DKIM `h=` check. Record
   each readiness item.
5. Approve discovery sources one by one (terms + robots), then a bounded live discovery run.
6. Mailbox validation by an approved method; pilot preview must show 10-15 appropriate contacts.
7. Pilot batch: Alan reviews each contact, approves the batch, enrolls it.
8. Sending approval: switches on, `HOA_WORKER_ENABLED=1`. Never on Dec 24/25 or Jan 1.

## Rollback

- Stop sending at once: `POST /api/hoa/pause` (or unset `HOA_WORKER_ENABLED` and restart).
- Code: revert the Phase 2 commit. The new tables/columns are additive and unused by older code;
  they can stay. No residential table is touched.
- Data: an applied import is additive (`hoa_*` only). To undo it, a person deletes `hoa_*` rows by
  `first_import_run_id`; nothing outside `hoa_*` references them.

# Phase 3 (2026-12-22): Bulko relay, events, replies, mailbox checks

Everything below is still OFF until each env var is set and each readiness item is recorded. Nothing sends because of this phase.

## What Bulko does and doesn't do for the SMTP relay (KB read 2026-12-22)
- Relay: `smtp.bulko.io`, 587 STARTTLS (465 TLS, 2525 fallback). Login and password are a dedicated SMTP login from Dashboard -> SMTP Relay, not an API key.
- The 250 reply has **no provider id**. Bulko reports every event by **our Message-ID**, which we save before sending.
- `452` = hourly limit: the step goes back to scheduled and the run stops (not a failure).
- `550 5.1.1 Recipient suppressed` at RCPT = Bulko already blocks the address: we suppress it too (not counted as a bounce).
- Any other 5xx after DATA is treated as policy (content filter, credits, domain) and pauses everything.
- Our own `List-Unsubscribe` headers are always present, so Bulko adds none and **our** endpoint handles one-click.
- Webhooks are created in the Dashboard -> Webhooks.
  - Signing: `Bulko-Signature: t=..,v1=..`, an HMAC-SHA256 over `t.body`, with a 5-minute window.
  - Secret shown as `whsec_...`. We accept it with or without the prefix, and the signed test proves which.
  - Events: delivered, bounced (hard/soft/block/expired), complained, unsubscribed. Also handled: replied (stops the sequence) and resubscribed (logged, never re-enables anyone).
- Missed webhooks: `GET /api/v1/smtp/events` (read-only key) is polled by the worker. It is deduped against webhooks by event id **and** by (message, outcome), so a bounce is counted once.
- Suppressions: `GET /api/v1/suppressions` is pulled once a day, one way into ours.
- **Replies are not caught by Bulko for the relay.** Its "hosted replies" and IMAP tracking are for its campaigns and connected SMTP accounts. Replies go to our Reply-To mailbox and are read here.
- Verifier: `POST /api/v1/verify`, 1 **verification** credit per address. This is a separate balance from email credits. Unknown results are refunded, and results are kept 30 days.

## Environment variable names (Railway, backend service)
| Name | What | Secret |
|---|---|---|
| `HOA_TRANSPORT` | `smtp_relay` | no |
| `HOA_SMTP_PROVIDER` | `bulko` | no |
| `HOA_SMTP_HOST` / `HOA_SMTP_PORT` / `HOA_SMTP_TLS` | `smtp.bulko.io` / `587` / `starttls` | no |
| `HOA_SMTP_USERNAME` / `HOA_SMTP_PASSWORD` | Bulko SMTP login | **yes** |
| `HOA_SMTP_TIMEOUT_SECONDS` | `30` | no |
| `HOA_UNSUBSCRIBE_SECRET` | 64 random hex characters | **yes** |
| `HOA_PUBLIC_BASE_URL` | https host that reaches the backend `/api/public/...` | no |
| `HOA_WEBHOOK_SECRET` | Bulko webhook signing secret | **yes** |
| `HOA_BULKO_API_KEY` | Bulko **read-only** API key (required when provider is bulko) | **yes** |
| `HOA_BULKO_VERIFY_API_KEY` | Bulko **full** key, only for /verify, only after written approval | **yes** |
| `HOA_REPLY_SOURCE` | `gmail_api` (recommended) or `imap` | no |
| `HOA_REPLY_GMAIL_USER` | the reply mailbox address | no |
| `HOA_REPLY_GMAIL_SERVICE_ACCOUNT_JSON` | service-account key JSON (gmail.readonly via domain-wide delegation) | **yes** |
| `HOA_REPLY_IMAP_HOST` / `_PORT` / `_USERNAME` / `_PASSWORD` / `_FOLDER` | IMAP alternative (`[Gmail]/All Mail` recommended) | password **yes** |
| `HOA_REPLY_OWN_ADDRESSES` | extra addresses of ours (comma separated), never treated as a contact's reply | no |
| `HOA_WORKER_ENABLED` | leave unset until the sending approval | no |

## New admin routes (admin only; none sends mail)
- `GET /api/hoa/provider/status`: which keys are set (yes/no only), Bulko credit balances, reply source, reply freshness.
- `POST /api/hoa/provider/smtp-health`: connect, TLS and login, with no message. Used for `health_check_passed`.
- `POST /api/hoa/provider/sync`: event-log backfill, uncertain-send notes, suppression pull. All reads from Bulko.
- `POST /api/hoa/inbound/poll`: reads the reply mailbox once (read-only). Used for `reply_mailbox_ingest_tested`.
- `PUT /api/hoa/validation/approval`: Alan types `I approve checking up to N HOA emails with Bulko`, plus a note.
- `POST /api/hoa/validation/run?limit=`: checks unknown mailboxes, within the approved cap only.

## Rollback
Unset `HOA_TRANSPORT` (sender disabled), unset `HOA_REPLY_SOURCE` (mailbox not read), and unset `HOA_BULKO_*`. Revert the commit if needed: the code is additive, with no new tables.

## Phase 4 (2026-12-22): owner test sends and the free check plan

**Owner test send** (`POST /api/hoa/owner-test/send`, admin only). Sends ONE real campaign email to an address
listed in `HOA_TEST_RECIPIENTS` (comma-separated, set only in Railway), with the campaign, the sender switch and
the worker all still off. It is for the launch tests: SMTP login and delivery, DKIM covering List-Unsubscribe,
Reply-To, direct replies, signed webhooks, bounce suppression, unsubscribe and duplicate prevention.

- Body: `{"to": "...", "campaign_key": "A_community_manager", "step": 1, "confirmation": "Send one HOA test email to <to>"}`.
- Refused unless: the address is in `HOA_TEST_RECIPIENTS`, a real relay is configured, the sender identity is
  complete (postal address included), the unsubscribe link is configured, and the address is not suppressed.
- The same address + campaign + step only once per Houston day; at most 5 owner tests a day.
- The address gets an HOA contact with `source_type = owner_test`, always **excluded** (screening can never free it),
  so it never joins a batch or a campaign, while webhooks, replies and its unsubscribe link match it like a real send.
- Never retried. An unclear result is held `uncertain` and blocks campaign sends until a person reconciles it.
- The subject uses the made-up community name "Test Oaks Community (owner test)".

**Free check plan** (`GET /api/hoa/validation/plan`, admin only, calls nothing outside): who the next approved
Bulko check run would send, and the most credits it could use. Check runs now skip excluded contacts
(routing-only and the like) and suppressed ones, so no credit is spent on an address that can never be emailed.

**Order fix:** the paid checks run on the server against imported contacts, so the production import (approved)
comes before the checks, not after.

| Variable | Purpose |
|---|---|
| `HOA_TEST_RECIPIENTS` | Owner test inboxes only, comma-separated. Remove after the tests. |
| `HOA_REPLY_SOURCE=gmail_oauth` | Reads replies with an OAuth refresh token that the HOA mailbox user itself granted (scope `gmail.readonly` only). Unlike domain-wide delegation, the token can read only that one mailbox. The reader refuses to run if the token is broader than `gmail.readonly` or belongs to an address other than `HOA_REPLY_GMAIL_USER`. |
| `HOA_REPLY_OAUTH_CLIENT_ID` / `HOA_REPLY_OAUTH_CLIENT_SECRET` | An **Internal** OAuth client in Sterling's Google Cloud project (internal apps need no Google review, and their refresh tokens don't expire after 7 days). |
| `HOA_REPLY_OAUTH_REFRESH_TOKEN` | Granted once by signing in as the HOA mailbox user (for example through the OAuth Playground with "use your own OAuth credentials"). Secret. |

Domain-wide delegation (`HOA_REPLY_SOURCE=gmail_api`) is no longer recommended: its key can read every mailbox in the Workspace.

## Client management companies (2026-12-22)

A management company that already works with us is never cold-emailed. The list lives in the database setting `hoa_client_mgmt` (`{"names": [...], "domains": [...]}`), never in this repository.

- Contacts at a listed email domain, or at a company whose name matches a listed name (legal words like "Association", "Inc." ignored), are **excluded** and never sent to a paid email check. The pre-send check blocks them too.
- A company that only shares the main word of a listed name is **held** until a person reviews it.
- Set it with `scripts/hoa_import.py --client-mgmt <private file>` or `PUT /api/hoa/clients/mgmt` (admin; re-screens right away).
- `--apply` refuses to import until the list is set (an empty list only on purpose), the same way it refuses without `--client-watch`.

Sender identity defaults (from name, From, Reply-To, phone, website) were approved on 2026-12-22. The postal address is never defaulted: it must be an address that receives USPS mail. The "complimentary" assessment wording is on by default since the same approval; `PUT /api/hoa/switches {"assessment_offer_approved": false}` turns it off.

## Owner test vs launch readiness (2026-12-23)

The owner test email (`POST /api/hoa/owner-test/send`) needs: an admin, an address listed in
`HOA_TEST_RECIPIENTS`, the typed confirmation, `HOA_TRANSPORT=smtp_relay` with every SMTP setting,
the sender's details (name, From, Reply-To, postal address, phone, website), a configured
unsubscribe link, not a holiday, not suppressed, once per address/campaign/step per day, 5 a day.
It does **not** need the launch checklist or the "confirmed by" sign-offs, because some of them
can only be proven by this email. Real outreach is unchanged: the worker still needs every launch
check, every sign-off and the switches.

Proven only by a controlled test (record them only with evidence):
- Launch checks: `dkim_covers_list_unsubscribe` (received headers), `reply_mailbox_ingest_tested`
  (a reply on our thread matched), `unsubscribe_link_tested` (page, button, one-click).
- Sign-offs: `unsubscribe_endpoint_tested_by`, `reply_and_bounce_routing_confirmed_by`,
  `domain_auth_confirmed_by` (alignment seen in a received email).

Confirmable without a send: `provider_terms_confirmed` / `provider_terms_checked_by` (Bulko in
writing), `sender_domain_verified` (Bulko domain page), `provider_daily_limit_known`,
`links_and_phone_confirmed_by`, `in_house_crews_statement_confirmed_by`. Already recorded with
evidence: `health_check_passed`, `webhook_signed_test_passed`.
