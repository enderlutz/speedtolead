"""Test fixtures.

The app resolves its database from DATABASE_URL at import time, so that is set
to SQLite before anything from the app is imported. Keeps the suite hermetic
and stops a stray test from ever reaching production.

A file-backed temp database rather than ":memory:" — init_db() and the
migration backfills open their own sessions, and an in-memory SQLite database
is per-connection.
"""
import os
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

_DB_FILE = Path(tempfile.mkdtemp(prefix="attest-")) / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_FILE}"
os.environ.setdefault("AUTH_SECRET", "test-secret")

import pytest  # noqa: E402


@pytest.fixture
def db():
    """A session against a schema rebuilt fresh for each test."""
    import database

    if database._engine is None:
        database.init_db()

    database.Base.metadata.drop_all(bind=database._engine)
    database.Base.metadata.create_all(bind=database._engine)

    session = database._SessionLocal()
    # New-customer pricing off by default, so the suite's leads keep today's
    # prices; tests/test_new_pricing.py turns it on (services/new_pricing.py).
    session.add(database.SystemConfig(key="new_customer_uplift_percent", value="0", updated_at=""))
    session.commit()
    try:
        yield session
    finally:
        # The class method, not session.close: a test may patch the instance's
        # close to a no-op (so background code can share this session), and
        # the autouse monkeypatch is undone only after this runs. A session
        # left open keeps SQLite locked and the next test's drop_all fails.
        type(session).close(session)


@pytest.fixture(autouse=True)
def _no_real_ghl(monkeypatch):
    """No test may text, tag or note a real contact.

    The settings read the real backend/.env, keys and Alan's contact id
    included, so a new code path that reaches GHL sends for real. It did
    once (2026-10-10, the after-payment hooks). Tests that care about these
    calls monkeypatch the same names themselves; theirs win."""
    import services.ghl as ghl

    monkeypatch.setattr(ghl, "_send_message", lambda *a, **k: True)
    monkeypatch.setattr(ghl, "add_contact_tag", lambda *a, **k: True)
    monkeypatch.setattr(ghl, "add_contact_note", lambda *a, **k: "note-stub")
    # Follow-ups #1/#2 read the customer's GHL calls before going (are we on
    # the phone with them?). No test reads real GHL: no calls unless a test says so.
    import services.call_live as call_live

    monkeypatch.setattr(call_live, "_messages", lambda lead: [])
    # The new-lead name check (services/name_from_email.py) calls Claude and
    # renames the GHL contact from a background thread. Intake tests must not
    # reach either; tests/test_name_from_email.py calls check_lead directly.
    import services.name_from_email as name_from_email

    monkeypatch.setattr(name_from_email, "check_lead_soon", lambda *a, **k: None)
    # Opening a lead checks its address with Google (services/address_check.py).
    # No test reaches Google: None = "no answer", so nothing is checked.
    # tests/test_address_check.py passes its own candidates.
    import services.geocoder as geocoder

    monkeypatch.setattr(geocoder, "street_candidates", lambda *a, **k: None)
