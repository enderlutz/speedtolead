"""The 30-second newest-contacts check (Alan, 2026-12-19).

A new lead took ~5½ minutes to reach the dashboard because the contact mirror
only ran every 5 minutes; the lead was called in that gap with the previous
lead still on top of the Contacts list. The quick check reads GHL's newest
few contacts every 30 seconds.

What these pin:
  * a new contact is saved, with its lead, exactly as the full sweep would
  * running the quick check and the full sweep never makes two leads
  * the quick check never removes or flags anything it did not see
  * a failed GHL read changes nothing
  * if the full sweep is running, the quick round is skipped, not doubled up
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from database import Contact, Lead  # noqa: E402
from services import contact_mirror  # noqa: E402
import services.ghl as ghl  # noqa: E402


def _contact(cid, name, phone, added="2026-12-19T14:07:44Z"):
    first, _, last = name.partition(" ")
    return {"id": cid, "firstNameRaw": first, "lastNameRaw": last,
            "contactName": name.lower(), "phone": phone, "dateAdded": added, "tags": []}


@pytest.fixture
def fake_ghl(monkeypatch):
    state = {"all": [], "newest_calls": 0, "newest_n": None}

    def get_contacts(location_id, max_contacts=10000):
        return list(state["all"])

    def newest_contacts(location_id, n=20):
        state["newest_calls"] += 1
        state["newest_n"] = n
        return list(state["all"])[:n]

    monkeypatch.setattr(contact_mirror, "get_contacts", get_contacts)
    monkeypatch.setattr(ghl, "newest_contacts", newest_contacts)
    monkeypatch.setattr(
        contact_mirror, "get_settings",
        lambda: type("S", (), {"ghl_location_id": "LOC1", "ghl_location_1_label": "Cypress",
                               "ghl_location_id_at": "", "ghl_location_id_at_woodlands": ""})(),
    )
    monkeypatch.setattr(contact_mirror, "at_accounts", lambda: [])
    return state


def test_a_new_contact_is_saved_with_its_lead(db, fake_ghl):
    fake_ghl["all"] = [_contact("new1", "Test Newlead", "+12815550101")]
    stats = contact_mirror.sync_newest("LOC1", "Cypress")

    assert stats["created"] == 1
    assert stats["leads_created"] == 1
    row = db.query(Contact).filter(Contact.ghl_contact_id == "new1").one()
    assert row.name == "Test Newlead"
    assert row.date_added == "2026-12-19T14:07:44Z"
    assert row.lead_id
    lead = db.query(Lead).filter(Lead.id == row.lead_id).one()
    assert lead.ghl_contact_id == "new1"


def test_reads_one_small_page(db, fake_ghl):
    fake_ghl["all"] = [_contact(f"c{i}", f"Test Person{i}", f"+1281555{i:04d}") for i in range(60)]
    stats = contact_mirror.sync_newest("LOC1", "Cypress")

    assert fake_ghl["newest_calls"] == 1
    assert fake_ghl["newest_n"] == contact_mirror.NEWEST_BATCH
    assert stats["fetched"] == contact_mirror.NEWEST_BATCH


def test_quick_then_full_sweep_never_doubles(db, fake_ghl):
    fake_ghl["all"] = [
        _contact("new1", "Test Newlead", "+12815550101"),
        _contact("old1", "Test Oldlead", "+12815550102", added="2026-11-01T10:00:00Z"),
    ]
    contact_mirror.sync_newest("LOC1", "Cypress")
    contact_mirror.sync_newest("LOC1", "Cypress")
    full = contact_mirror.sync_contacts("LOC1", "Cypress")

    assert full["created"] == 0
    assert full["leads_created"] == 0
    assert full["not_seen_this_sweep"] == 0
    assert db.query(Contact).count() == 2
    assert db.query(Lead).count() == 2


def test_never_removes_contacts_it_did_not_see(db, fake_ghl):
    fake_ghl["all"] = [_contact(f"c{i}", f"Test Person{i}", f"+1281555{i:04d}") for i in range(30)]
    contact_mirror.sync_contacts("LOC1", "Cypress")

    stats = contact_mirror.sync_newest("LOC1", "Cypress")

    assert "not_seen_this_sweep" not in stats
    assert db.query(Contact).count() == 30
    assert db.query(Lead).filter(Lead.status == "archived").count() == 0


def test_a_failed_read_changes_nothing(db, fake_ghl, monkeypatch):
    def boom(location_id, n=20):
        raise RuntimeError("429 Too Many Requests")

    monkeypatch.setattr(ghl, "newest_contacts", boom)
    stats = contact_mirror.sync_newest("LOC1", "Cypress")

    assert "error" in stats
    assert db.query(Contact).count() == 0
    assert db.query(Lead).count() == 0
    assert not contact_mirror._SYNC_LOCK.locked()


def test_skipped_while_the_full_sweep_is_running(db, fake_ghl):
    fake_ghl["all"] = [_contact("new1", "Test Newlead", "+12815550101")]
    contact_mirror._SYNC_LOCK.acquire()
    try:
        stats = contact_mirror.sync_newest("LOC1", "Cypress")
    finally:
        contact_mirror._SYNC_LOCK.release()

    assert stats.get("skipped")
    assert fake_ghl["newest_calls"] == 0
    assert db.query(Contact).count() == 0


def test_all_locations_runs_sterling(db, fake_ghl):
    fake_ghl["all"] = [_contact("new1", "Test Newlead", "+12815550101")]
    out = contact_mirror.sync_newest_all_locations()

    assert out["location_1"]["created"] == 1
