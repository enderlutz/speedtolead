# Fleet: Bouncie truck trackers

Started 2026-11-29. The page is Fleet in the sidebar (`/fleet`). Only admins can see it, and only Alan has the link.

## What it does now (phases 1–3)
- **Connect Bouncie.** OAuth sign-in with a one-time state and PKCE (S256). Tokens are encrypted on the server and never sent to a browser. A token refreshes itself before it expires. Only one refresh runs at a time, and the rotated refresh token is saved right away. If Bouncie answers 401, the app refreshes once and tries again. If that fails, it shows "Needs reconnect".
- **Webhook.** The Authorization key (or X-Bouncie-Authorization) is checked with a constant-time compare. If both headers are present and don't match, the request is rejected. Bodies over 2 MB are refused. Each event is saved before we answer 200, then processed in the background. An identical payload is stored only once. A route point is unique per (trip, time, lat, lng). An older point never overwrites a newer position.
- **Identity.** IMEI plus time picks the device assignment, and the assignment picks the vehicle. If there's no assignment, the VIN doesn't match, or the vehicle is off, the event goes **on hold** (quarantined). Nothing is guessed. Events on hold are run again after a device is set up or a move is confirmed.
- **Test data.** Every trip, point and alert copies `is_test` from its vehicle and keeps it. Business reports must read trips through `fleet_ingest.business_trips_query`. That query only returns trips that are not test, from a business vehicle, on or after the start time the owner approved.
- **REST catch-up.** Every 30 minutes the app refreshes `/v1/vehicles` and pulls the last 2 days of `/v1/trips` in windows of 7 days or less. The first connect pulls 30 days. If Bouncie has a trip that ended more than an hour after our last webhook, a "webhook stale" alert goes up (Bouncie turns a webhook off after repeated failures).
- **Page.** Shows the connection, devices (set up, confirm a move), truck cards (moving / parked / no fresh signal, today's trips and miles, battery, check engine), one day's trips on a map, alerts with Seen and Resolved, events on hold, and Start/Stop counting for the business.

Not built yet: phase 4 (job and stop matching), phase 5 (hours and pay review, never automatic), phase 6 (maintenance). The `fleet_job_matching` and `fleet_payroll_review` flags stay off and refuse to turn on.

## Owner steps
1. **Register the app** at https://www.bouncie.dev/ (developer portal):
   - Redirect URI, exactly: `https://estimate.sterlingfencetx.com/api/integrations/bouncie/callback`
   - Webhook URL: `https://estimate.sterlingfencetx.com/api/integrations/bouncie/webhook`
   - Webhook key: make up a long random one. Turn on every event type.
2. **Set these in Railway**. Never paste them in chat or put them in Git: `BOUNCIE_CLIENT_ID`, `BOUNCIE_CLIENT_SECRET`, `BOUNCIE_REDIRECT_URI` (the URI above), `BOUNCIE_WEBHOOK_KEY`, and optionally `FLEET_TOKEN_SECRET` (it falls back to `QB_TOKEN_SECRET`).
3. **Fleet → Connect Bouncie** and sign in with the existing Bouncie account. The first catch-up pulls 30 days.
4. **Devices → Set up this device** as a **Test vehicle** (the temporary test truck). All of its history stays test, forever.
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
- **The docs don't say:**
  - the timestamp format (we accept ISO or epoch, and need to check a live event)
  - the polyline precision (we assume 5, and need to check a live trip)
  - how long a refresh token lasts
  - the rate limits
  - whether webhooks are signed beyond the key

## Code
- `backend/services/fleet_models.py`: the tables (fleet_integrations, fleet_vehicles, fleet_device_assignments, fleet_events, fleet_trips, fleet_positions, fleet_alerts, fleet_audit). They're new tables only; nothing existing is altered. Rollback = turn the flags off and switch the webhook off in the portal. The tables can stay.
- `backend/services/bouncie_client.py`: OAuth, tokens, REST.
- `backend/services/fleet_ingest.py`: webhook checks, processing, identity, move, catch-up, page data.
- `backend/api/fleet.py`: routes and the 2-minute background tick (`_fleet_loop` in main.py).
- `frontend/src/pages/Fleet.tsx`, `frontend/src/lib/fleetApi.ts`.
- `backend/tests/test_fleet.py`: 16 tests, all on fixtures.

## Status
- [x] Phase 0: repo checked, plan written
- [x] Phase 1 code: OAuth, PKCE, refresh, REST, encrypted tokens
- [x] Phase 2 code: webhook, events, quarantine, trips and points, alerts, catch-up, the move
- [x] Phase 3 code: Fleet page
- [ ] Owner: register the app and set the Railway variables
- [ ] Live: connect, then check the first real events (timestamp format, polyline, which headers arrive through the Vercel proxy)
- [ ] Live: test drive compared with the app
- [ ] Live: move to the company truck confirmed and the counting start approved
- [ ] Phase 4 job and stop matching, phase 5 pay review, phase 6 maintenance
- [ ] Owner and lawyer: tracking and retention policy (raw points proposed at 90 days; nothing gets deleted automatically yet)
