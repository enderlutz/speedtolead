from __future__ import annotations
from functools import lru_cache
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # Database — SQLite for local dev, PostgreSQL (Supabase) for production
    database_url: str = "sqlite:///./at_system_lite.db"

    # GHL - Cypress
    ghl_api_key: str = ""
    ghl_location_id: str = ""

    # GHL - Woodlands
    ghl_api_key_2: str = ""
    ghl_location_id_2: str = ""

    # GHL - A&T's Pressure Washing (Alan's other business, 2026-10-23). Read
    # into the A&T's Contacts tab; nothing is sent from here yet. The
    # location ids aren't secret; each account needs its own private-
    # integration token (GHL_API_KEY_AT / GHL_API_KEY_AT_WOODLANDS) in Railway.
    ghl_api_key_at: str = ""
    ghl_location_id_at: str = "ZE5zWVoXLbod1YLAtGje"  # the new A&T account (~176 contacts), Alan 2026-11-12
    ghl_api_key_at_woodlands: str = ""
    # "A&T's Pressure Washing Woodlands" is Thomas Sellnau's own account,
    # not ours (Alan, 2026-11-12: "We don't want any of that"). Left empty so
    # it is never read.
    ghl_location_id_at_woodlands: str = ""

    # GHL - OLD account credentials moved out of env (2026-06-16). The
    # Painting Upsell import is a one-shot admin action; the API key is
    # entered into the admin form, used for the single request, and
    # never persisted. See services/painting_upsell_importer.py for the
    # hardcoded discovered pipeline + stage IDs.

    # Notifications
    owner_ghl_contact_id: str = ""  # Alan - SMS
    olga_ghl_contact_id: str = ""   # Olga - WhatsApp
    fragne_ghl_contact_id: str = "" # Fragne - SMS
    pm_ghl_contact_id: str = ""     # PM - Crew App "wrapping up" alerts (falls back to owner)
    edward_ghl_contact_id: str = "" # Edward - "30-min / almost done" crew alerts (SMS)
    edward_phone: str = "+12817449324"  # Edward's phone — resolved to a GHL contact when no contact_id is set

    # Labels
    ghl_location_1_label: str = "Cypress"
    ghl_location_2_label: str = "Woodlands"

    # URLs
    frontend_url: str = "http://localhost:5173"
    proposal_base_url: str = "http://localhost:5173"

    # Stripe (Sterling's account). Test keys first, live after the $1 test.
    # Set in Railway, never in a file. The webhook secret comes from the
    # endpoint registered in Stripe for /api/stripe/webhook.
    stripe_secret_key: str = ""
    stripe_publishable_key: str = ""
    stripe_webhook_secret: str = ""

    # Plaid (read-only bank connection for "Where the money went",
    # services/plaid_client.py). Set in Railway, never in a file, never
    # logged. PLAID_ENV is sandbox or production.
    plaid_client_id: str = ""
    plaid_secret: str = ""
    plaid_env: str = "sandbox"
    # Chase and most big banks log in through OAuth: Plaid Link jumps to the
    # bank's page and comes back here. Must be on Plaid's allowed list. Empty
    # = the dashboard's money page on the public base (production only).
    plaid_redirect_uri: str = ""

    # Google Maps
    # Server key — geocoding lead addresses (server-side only).
    google_maps_api_key: str = ""
    # Browser/maps key — the estimator drive-path Maps JavaScript map (returned
    # to the frontend) AND the Distance Matrix drive-time calls. Kept separate
    # so the geocoding key and the browser-exposed maps key can be enabled/
    # restricted independently in Google Cloud. Falls back to
    # google_maps_api_key when unset.
    google_maps_browser_key: str = ""

    # Google reviews on the proposal (services/google_reviews.py). Google's
    # own API hands out five reviews; all of them come through SerpAPI's
    # Google Maps Reviews engine (free tier covers a nightly pull). Set in
    # Railway. The place's data_id is found once from the business name and
    # cached; set it here only to pin a specific listing.
    serpapi_key: str = ""
    google_place_data_id: str = ""
    google_place_query: str = "Sterling Fence Staining Cypress TX"

    # GHL Pipeline sync
    ghl_pipeline_id: str = ""
    ghl_pipeline_id_2: str = ""

    # Brick Staining division intake. Empty name = brick intake OFF (the poller
    # skips it). Set to the brick GHL pipeline's name (case-insensitive substring
    # match) to turn it on; leads it creates are stamped division="brick".
    ghl_pipeline_brick_name: str = ""
    ghl_pipeline_brick_location_id: str = ""  # empty → same Cypress location as fence (ghl_location_id)

    # GHL user ID — required by POST /contacts/{id}/notes (every note must
    # be attributed to a real GHL user). Find yours in GHL → My Profile.
    ghl_default_user_id: str = ""

    # Google Calendar OAuth (Alan's calendar — single account, all jobs)
    google_oauth_client_id: str = ""
    google_oauth_client_secret: str = ""
    google_oauth_redirect_uri: str = ""  # e.g., https://api.../api/google/callback

    # Anthropic (Claude API for AI fence measurement + chatbot)
    anthropic_api_key: str = ""

    # Deepgram (call transcription)
    deepgram_api_key: str = ""
    # The crew line (Alan, 2026-10-30): a Twilio number to text and call the
    # crew from the dashboard, every call recorded and transcribed. Set in
    # Railway only. crew_line_ring_to is Alan's cell: calls ring it.
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_crew_number: str = ""          # +1XXXXXXXXXX
    crew_line_ring_to: str = ""           # +1XXXXXXXXXX
    twilio_webhook_base: str = "https://estimate.sterlingfencetx.com"

    # Gemini (listens to call recordings for tone, services/call_tone.py)
    gemini_api_key: str = ""

    # ElevenLabs (voice training simulator TTS). When empty, the training
    # feature still works but in text-only mode — the conversation loop runs
    # without audio so the rep can practice via transcript. Audio flips on
    # automatically the moment a real key lands here.
    elevenlabs_api_key: str = ""

    # Auth
    auth_secret: str = "change-me-in-production"

    # MCP server for the Claude app (api/mcp_server.py). Off until
    # MCP_OWNER_PASSWORD (12+ characters) is set in Railway; never in a file.
    # Bump MCP_TOKEN_VERSION to sign every connected device out.
    # MCP_PUBLIC_URL pins the address Claude is told to use (optional).
    mcp_owner_password: str = ""
    mcp_token_version: str = "1"
    mcp_public_url: str = ""

    # Shared secret for GHL webhooks. When set, /webhook/ghl/* endpoints
    # require the secret as either a `?token=...` query param OR an
    # `X-Webhook-Token` header. Defense against random POSTs to our
    # webhook URLs from anyone who guesses the path. Empty (default)
    # disables the check for local dev.
    ghl_webhook_secret: str = ""

    # Supabase Storage — used for proposal page images. Lets us serve
    # JPEGs from Supabase's CDN instead of pulling BLOBs through the DB
    # (which counts against the metered DB egress quota and saturates
    # the connection pool). The service role key bypasses RLS for
    # backend uploads — keep it secret, never expose to the frontend.
    supabase_url: str = ""
    supabase_service_key: str = ""
    # Bucket name for proposal page JPEGs. Must exist + be public.
    supabase_proposal_pages_bucket: str = "proposal-pages"
    # Bucket name for voice training simulator audio segments. Must
    # exist + be public. Each practice call uploads one segment per
    # rep utterance + one per persona reply. Tiny files (~50-300KB)
    # so storage cost is negligible — ~$0.001 per call.
    supabase_training_audio_bucket: str = "training-audio"
    # Bucket name for exterior painting estimate photos uploaded by
    # customers via the public /capture/<token> page. Must exist + be
    # public. ~500KB-2MB per photo, ~8-12 photos per lead.
    supabase_exterior_photos_bucket: str = "exterior-photos"
    # Bucket name for estimator conversation recordings. Must exist + be
    # public. Can be large (a full estimate conversation, tens of MB) —
    # keeping these out of the DB is exactly why they live in Storage.
    supabase_estimator_recordings_bucket: str = "estimator-recordings"
    # Bucket for FenceScope guided video-estimate captures (customer-recorded
    # fence walk videos + damage close-ups) via the public /v/<token> page.
    # Must exist + be public. Videos are large (tens of MB) — Storage, not DB.
    # See fencescope.md. Raw video purged after 90 days; frames/measurements kept.
    supabase_estimate_video_bucket: str = "estimate-videos"
    # Bucket for the Fence Photos gallery — reference shots of finished fences,
    # filed under the stain colour, shown to customers on sales calls. Must
    # exist + be public. Uploads are resized server-side (~250KB full,
    # ~30KB thumb) so this stays small.
    supabase_fence_photos_bucket: str = "fence-photos"
    # Raw photos and videos for social media, kept byte for byte (Alan, 2026-10-17).
    supabase_content_bucket: str = "content"

    # Server
    port: int = 8000
    allowed_origins: str = "*"  # Comma-separated for production

    # Master switch for every background loop main.py starts (texts, follow-ups,
    # pollers, syncs). ON in production. run-local.sh turns it off so a laptop
    # never runs a second copy of the workers that text customers.
    enable_background_workers: bool = True

    # T2.2 (2026-05-26): The GHL InboundMessage webhook at
    # POST /webhook/ghl/message is the real-time path for customer
    # replies and handles everything the 5-min message poller did
    # (storage, customer_responded flag, follow-up engine integration,
    # SSE publish, opt-out detection). The poller is now a fallback,
    # disabled by default. Flip this to True only if the webhook ever
    # stops firing (deploy issue, GHL config drift, etc.). Saves ~20
    # GHL API calls per 5-min cycle when off.
    # ON by default since 2026-09-09. This shipped off, as a "safety net" for
    # the GHL message webhook — which went silent in April 2026. Nobody
    # noticed, because a safety net that has to be switched on by hand is
    # not a safety net: by September, 1 of 616 open leads had any stored
    # text. The poller is now the primary way texts get in.
    enable_message_poller: bool = True

    # Sprint 4 T4.B (2026-06-08). Call recording poller (T4.A's fetcher
    # wrapped in a 10-min loop). Defaults ON now that the GHL endpoint
    # is confirmed and T4.A is shipping in production. Flip to False
    # via env var if Deepgram or DB blob ingest causes issues — the
    # admin POST /api/calls/ingest-all endpoint still works as a
    # manual fallback.
    enable_call_recording_poller: bool = True

    # Auto-drain for the transcription backlog (2026-09-08).
    #
    # New calls have always transcribed automatically — the poller fires the
    # pipeline as it ingests them. But recordings stranded by an earlier bug
    # could only be caught up by an admin remembering to press a button, and
    # 1,728 of them sat untranscribed for three months as a result. A backlog
    # that needs a human to notice it is a backlog that grows.
    #
    # Deepgram bills per minute, so this is paced rather than unleashed:
    # transcribe_backlog_batch recordings every transcribe_backlog_interval
    # seconds. At the defaults that is ~150/hour, and the loop no-ops for
    # free once the backlog is empty.
    enable_transcribe_backlog_drain: bool = True
    # Objection scanner (services/objections.py). Reads each new customer
    # text and call transcript and tags objections. Off switch + a daily cap
    # because AI analysis has exhausted the API credit before.
    enable_objection_scan: bool = True
    objection_scan_daily_cap: int = 300
    objection_scan_interval_seconds: int = 300
    # One pass over every customer's whole history (Alan, 2026-10-09: "spend
    # the night checking everyone's objections"). Runs beside the live scan,
    # newest customers first, and stops for good once nothing is left.
    enable_objection_backfill: bool = True
    objection_backfill_workers: int = 6
    objection_backfill_chunk: int = 36
    objection_backfill_daily_cap: int = 2500
    transcribe_backlog_batch: int = 25
    transcribe_backlog_interval_seconds: int = 600

    # Same idea for reading customer intent off those transcripts, but this
    # one calls Claude, which is the half that exhausted the API credits on
    # the last manual run. Scoped to open leads and paced smaller.
    # Newest calls first (the query orders by recording date desc), so the
    # reads that matter for today's list land in the first few minutes and
    # the long tail fills in behind. One read is one Claude call of a few
    # seconds, so a 100-call batch is ~10 minutes of work and ~10 requests a
    # minute — well under any tier's rate limit. Once the backlog is empty a
    # run is a single cheap query, so the short interval costs nothing.
    enable_intent_extraction_drain: bool = True
    intent_extraction_batch: int = 100
    intent_extraction_interval_seconds: int = 120

    # The same read, off each open lead's TEXT thread. Only leads with a
    # message newer than their last read are touched, so in steady state a
    # run is one cheap query and a lead is re-read exactly when a text lands.
    enable_thread_intent_drain: bool = True
    thread_intent_batch: int = 100
    thread_intent_interval_seconds: int = 120

    # How many open leads the text-message poller refreshes per 5-minute
    # run. ~2 GHL requests per lead; 60 covers all ~616 open leads hourly
    # for ~17,000 requests/day against a 200,000 cap.
    message_poller_batch: int = 60

    # W3 (2026-06-08). QuickBooks payment reconciliation. The QB webhook
    # is the primary push path that marks jobs + deposits paid; this
    # nightly loop is the safety net for missed webhooks. Runs at 3am CST
    # (low traffic), walks every outstanding invoice, pulls QB state,
    # applies the same canonical update. Idempotent. Mock mode no-ops.
    # Set False to disable the cron — the manual /api/quickbooks/reconcile
    # endpoint still works as a fallback.
    enable_qb_reconcile_poller: bool = True

    class Config:
        env_file = ".env"


@lru_cache()
def get_settings() -> Settings:
    return Settings()


# ── Where customer links live ─────────────────────────────────────────────
# PROPOSAL_BASE_URL may hold more than one address, comma separated. The
# first is Sterling's (the fence division); the second, if there is one, is
# A&T's (brick). Fragne set it to two on 2026-10-10 and the code pasted the
# whole string into the link. Every address listed is also an allowed
# origin for the API (main.py). Links already in customers' texts are
# literal and never depend on this.

def proposal_bases() -> list[str]:
    raw = get_settings().proposal_base_url or ""
    out = []
    for part in raw.replace(";", ",").split(","):
        p = part.strip().rstrip("/")
        if p and p not in out:
            out.append(p)
    return out or ["http://localhost:5173"]


def proposal_base(division: str | None = None) -> str:
    bases = proposal_bases()
    if (division or "").lower() == "brick" and len(bases) > 1:
        return bases[1]
    return bases[0]


def proposal_link(token: str, division: str | None = None) -> str:
    """The short form, /p/<token>. The app serves /proposal/<token> too, so
    every link ever sent still opens."""
    return f"{proposal_base(division)}/p/{token}"
