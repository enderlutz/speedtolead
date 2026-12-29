#!/usr/bin/env bash
# Start the backend for local development, cut off from production.
# These values win over backend/.env: a local SQLite file instead of the live
# database, no GoHighLevel keys, and no background workers.
set -euo pipefail
cd "$(dirname "$0")"

export DATABASE_URL="sqlite:///./local_dev.db"
export ENABLE_BACKGROUND_WORKERS=0
export HOA_WORKER_ENABLED=0
export AUTH_SECRET="local-dev-only"

export GHL_API_KEY="" GHL_API_KEY_2="" GHL_API_KEY_AT="" GHL_API_KEY_AT_WOODLANDS=""
export OWNER_GHL_CONTACT_ID="" OLGA_GHL_CONTACT_ID="" FRAGNE_GHL_CONTACT_ID=""
export PM_GHL_CONTACT_ID="" EDWARD_GHL_CONTACT_ID="" EDWARD_PHONE=""

export FRONTEND_URL="http://localhost:5173"
export PROPOSAL_BASE_URL="http://localhost:5173"

exec .venv/bin/python -m uvicorn main:app --reload --reload-exclude '.venv*' --host 127.0.0.1 --port "${PORT:-8000}"
