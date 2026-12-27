# Fleet: Bouncie truck trackers

Started 2026-11-29. The page is Fleet in the sidebar (`/fleet`). Only admins can see it, and only Alan has the link.

## What it does now
Rebuilt 2026-12-26 as the Fleet command center. Five tabs: **Overview, Trips, Health, Reports, Devices**. The tab, dates, truck and trip are in the address, so a view can be bookmarked.

- **Connect Bouncie.** OAuth sign-in with a one-time state and PKCE (S256). Tokens are encrypted on the server and never sent to a browser. One refresh runs at a time and the rotated refresh token is saved right away. Only a real refusal from Bouncie (400, 401, 403) shows "Needs reconnect". An outage or a rate limit (429, 5xx) is retried up to 3 more times and never forces a new sign-in.
- **Webhook.** The key is checked with a constant-time compare. Bodies over 2 MB are refused. Each event is saved before we answer 200, then processed in the background, one worker at a time. An identical payload is stored once. An older point never overwrites a newer one, and a missing number never wipes a saved one.
- **Identity.** IMEI plus time picks the assignment, and the assignment picks the truck. No assignment or a VIN that doesn't match = **on hold**. Nothing is guessed.
- **Test or company.** Setup asks; nothing is preselected. It can be changed later under Devices, and the saved trips move with it. Every change is in the audit log. Business numbers only come from `fleet_ingest.business_trips_query`.
- **Issues, not alerts.** One problem = one open issue per truck and code, with a count of reports. It can be seen, assigned, scheduled, noted, serviced. If a code comes back after it closed, a new issue opens and links to the old one. The old `fleet_alerts` table is kept but no longer written or read.
- **Sync.** Every 30 minutes, soon after a trip ends, and from **Sync now** (60 seconds between presses). A truck Bouncie stops sharing stays on the page with an issue. If trips show up in the catch-up that never came live, that truck gets a "live updates" issue.
- **Reports.** Miles, trips, moving time, idle time, gallons, weighted MPG, hard events, by truck and by day, with how many trips each number covers. Fuel cost is Bouncie's gallons times a gas price an admin types in. Trips download as a spreadsheet, without VIN or IMEI.
- **What Bouncie doesn't send** is shown as "Not reported": battery voltage, a heading, how serious a code is, a battery rating on some trucks.

Not built: maintenance log and receipts, job/stop/crew matching, notifications, satellite layer, route replay, addresses for trips. The `fleet_job_matching` and `fleet_payroll_review` flags stay off and refuse to turn on. Nothing here texts anyone.

## Deploying the 2026-12-26 version
1. Back end and front end go out together: `/fleet/alerts*` and `GET /fleet/vehicles/{id}` are gone, and the old page used them.
2. Five new tables are created at boot (fleet_issues, fleet_issue_events, fleet_vehicle_live, fleet_drivers, fleet_trip_places). No existing table is altered.
3. The first background tick reads the saved engine events once and builds the issues from them.
4. Rollback = redeploy the commit before. The new tables can stay. The old page will show the old alerts, without the ones raised since.
5. After deploy, an admin decides on the Fleet page whether a truck set up as a test is a company truck.

## Owner steps
1. **Register the app** at https://www.bouncie.dev/ (developer portal):
   - Redirect URI, exactly: `https://estimate.sterlingfencetx.com/api/integrations/bouncie/callback`
   - Webhook URL: `https://estimate.sterlingfencetx.com/api/integrations/bouncie/webhook`
   - Webhook key: make up a long random one. Turn on every event type.
2. **Set these in Railway**. Never paste them in chat or put them in Git: `BOUNCIE_CLIENT_ID`, `BOUNCIE_CLIENT_SECRET`, `BOUNCIE_REDIRECT_URI` (the URI above), `BOUNCIE_WEBHOOK_KEY`, and optionally `FLEET_TOKEN_SECRET` (it falls back to `QB_TOKEN_SECRET`).
3. **Fleet → Connect Bouncie** and sign in with the existing Bouncie account. The first catch-up pulls 30 days.
4. **Devices → set up the tracker** and choose Test or Company truck. To add a truck later, sign in again and tick **all** the trucks, because Bouncie only shares the ones ticked.
5. **Test drive** with one stop. Write down rough times, then compare them with the trip list.
6. **The move (planned 2026-11-30).** Unplug with the ignition off. Plug into the company truck and drive a few minutes. Then press **Refresh now**. The device row should say "The device moved". Check the VIN against the door sticker, enter the real plug-in time, and press **Confirm move**. Old trips stay on the test truck.
7. Once a drive on the company truck looks right, press **Start counting from this time** on its card.

Moving the device needs no new sign-in. The authorization belongs to the account, so the same app, tokens and subscription keep working.

## Bouncie facts (checked against docs.bouncie.dev/openapi.json on 2026-11-29)
- Authorize: `https://auth.bouncie.com/dialog/authorize` with `client_id`, `response_type=code`, `redirect_uri`, `state`, `code_challenge`, `code_challenge_method=S256`.
- Token: `POST https://auth.bouncie.com/oauth/token`, JSON body. `grant_type=authorization_code` sends code, redirect_uri, code_verifier. `grant_type=refresh_token` sends refresh_token. The response has `access_token`, `refresh_token`, `expires_in`, `token_type=Bearer`. Each refresh makes the old refresh token stop working.
- REST: `https://api.bouncie.dev/v1`, header `Authorization: <token>` (the Bearer prefix is optional).
  - `/user` returns {id, name, email}.
  - `/vehicles` takes vin, imei, limit, skip. It returns model{make,name,year}, nickName, vin, imei, and stats{localTimeZone, odometer, lastUpdated, location{lat,lon,heading,address}, fuelLevel, isRunning, speed, mil{milOn, qualifiedDtcList, battery{status}}}.
  - `/trips` takes imei, transaction-id, gps-format polyline|geojson, starts-after, ends-before. The window is at most 7 days, back to 2020-05-21. Distance is in miles, speeds in mph, fuel in gallons, idle time in seconds.
- Webhook events: connect, disconnect, battery, mil, vinChange, tripStart, tripData, tripMetrics, tripEnd, applicationGeozone, userGeozone. The exact fields are listed at the top of `backend/services/fleet_ingest.py`.
  - One unplug can send two disconnect events.
  - tripData arrives on two streams, so duplicates are normal.
  - **Returning an `Authorization` header in our reply changes the webhook key.** Our endpoint never does that.
- **Seen live (2026-12-26):** times are ISO with Z; polyline precision is 5; the field is `timezone`; there is no heading; `fuelLevelInput` comes with about every 9th point and bounces about 4%; engine codes come as `"P0420,P0430"`; only MIL `ON` is documented, and `qualifiedDtcList` is often empty while the light is on; `tripStart` has `reportedPids`.
- **Still unknown:** how long a refresh token lasts, the rate limits, and whether webhooks are signed beyond the key.

## Code
- `backend/services/fleet_models.py`: the tables (fleet_integrations, fleet_vehicles, fleet_device_assignments, fleet_events, fleet_trips, fleet_positions, fleet_alerts, fleet_audit, plus the five above). They're new tables only; nothing existing is altered. Rollback = turn the flags off and switch the webhook off in the portal. The tables can stay.
- `backend/services/bouncie_client.py`: OAuth, tokens, REST.
- `backend/services/fleet_ingest.py`: webhook checks, processing, identity, move, classification, catch-up.
- `backend/services/fleet_issues.py`: open, count, close and reopen issues.
- `backend/services/fleet_stats.py`: page data, metrics, reports, trips, spreadsheet.
- `backend/api/fleet.py`: routes and the 2-minute background tick (`_fleet_loop` in main.py).
- `frontend/src/pages/Fleet.tsx`, `frontend/src/components/fleet/`, `frontend/src/lib/fleetApi.ts`.
- `backend/tests/test_fleet.py` and `test_fleet_center.py`: 43 tests, all on fixtures.

## Status
- [x] Phase 0: repo checked, plan written
- [x] Phase 1 code: OAuth, PKCE, refresh, REST, encrypted tokens
- [x] Phase 2 code: webhook, events, quarantine, trips and points, alerts, catch-up, the move
- [x] Phase 3 code: Fleet page
- [x] Live: connected, both trucks shared, Truck 001 counting since 2026-11-30
- [x] Command center code (2026-12-26), checked on a copy of the live fleet data
- [ ] Owner: OK the deploy, then say if Truck 002 is a company truck
- [ ] Live: Truck 002's first live updates (all its trips so far came from the catch-up)
- [ ] Phase 4 job and stop matching, phase 5 pay review, phase 6 maintenance
- [ ] Owner and lawyer: tracking and retention policy (raw points proposed at 90 days; nothing gets deleted automatically yet)
