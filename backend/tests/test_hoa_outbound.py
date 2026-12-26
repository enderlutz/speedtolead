"""HOA / commercial outbound (brief V2, 2026-12-19). Made-up names, emails
and certificates only: the real seeds live in private storage.

Covers: registry filtering and ids, import idempotency, historical vs new
certificates, unknown geography, source preservation, one contact for many
HOAs, the one-conversation-per-company lock, opt-out/bounce/reply stops,
switches off by default, unresolved merge fields, duplicate retries,
existing-client and residential exclusions, unapproved sends prevented, and
that nothing residential (leads, Sequence A/B) is touched.
"""
import json
import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import hoa_models as hm
from api.auth import get_current_user
from database import FollowUpEvent, FollowUpRun, Lead
from services import hoa_eligibility as el
from services import hoa_import as imp
from services import hoa_outreach as ho
from services import hoa_registry as reg




@pytest.fixture(autouse=True)
def _small_test_pilots(request):
    """These tests build 1-7 person pilots to exercise sending. The real
    minimum (10, services/hoa_pipeline.py) is tested in test_hoa_sourcing.py."""
    if "db" in request.fixturenames:
        import json as _json
        from services import hoa_pipeline as _pl
        _db = request.getfixturevalue("db")
        _pl._set(_db, _pl.PILOT_MIN_KEY, _json.dumps({"value": 1, "by": "test"}))
        _db.commit()

CERT = "https://example.test/certs/{}.pdf"


@pytest.fixture(autouse=True)
def _v2_rules_without_mailbox_validation(db):
    """These V2 tests predate Phase 2's mailbox-validation rule; they run
    with it off. tests/test_hoa_phase2.py covers the rule itself (on)."""
    from database import SystemConfig
    db.add(SystemConfig(key=el.REQUIRE_VALIDATION, value="0"))
    db.commit()


def raw_row(name, city, county, zip_="77429", type_="POA", cert=None):
    return {"name": name, "city": city, "county": county, "zip": zip_, "type": type_,
            "certificate": {"url": cert or CERT.format(uuid.uuid4().hex[:8])}}


def pilot_row(rec, gid, name="Test Oaks Community Association, Inc.", city="Cypress", email="pat.tester@mgmt-one.test",
              contact="Pat Tester", company="Mgmt One", tier="B_fence_responsibility_confirmed",
              channel="business_candidate", role="Community Manager"):
    return {k: None for k in imp.PILOT_FIELDS} | {
        "record_id": rec, "association_group_id": gid, "association_name": name, "city_reported": city,
        "county_reported": "Harris", "zip_reported": "77429", "certificate_url": CERT.format(rec),
        "management_company": company, "contact_name": contact, "contact_role": role,
        "professional_email": email, "professional_phone": "000-000-0000", "contact_source_type": "official_website",
        "contact_source_url": "https://example.test/contact", "qualification_tier": tier,
        "wood_fence_fit": "wood_cedar", "fence_ownership": "association_maintenance_documented",
        "fence_evidence_note": "Test evidence note.", "fence_evidence_urls": ["https://example.test/fence"],
        "channel_type": channel, "next_action": "Verify.",
    }


def registry_rows(n_extra=0):
    raw = [
        raw_row("Test Oaks Community Association, Inc.", "Cypress", "Harris", cert=CERT.format("oaks")),
        raw_row("Test Oaks Community Association Inc", "Cypress", "Harris", cert=CERT.format("oaks2")),   # same group
        raw_row("Fallback Village HOA", "Katy", "", zip_="77494"),            # blank county -> P3 review
        raw_row("Elsewhere HOA", "Katy", "Travis", zip_="77494"),              # a real other county -> out
        raw_row("Tower Condos", "Houston", "Harris", type_="COA"),             # condo -> out
        raw_row("Northside Business Park POA", "Houston", "Harris"),           # commercial review
        raw_row("Woodforest Owners Association", "Montgomery", "Montgomery"),  # existing client check
        raw_row("Inner Loop POA", "Houston", "Harris"),                        # P2
    ] + [raw_row(f"Extra {i} HOA", "Spring", "Harris") for i in range(n_extra)]
    return reg.filter_registry(raw, "2026-12-19")


# ── Registry ─────────────────────────────────────────────────────────────

def test_registry_filter_matches_the_appendix_rules():
    rows, summary = registry_rows()
    by_name = {r["association_name"]: r for r in rows}
    assert "Elsewhere HOA" not in by_name and "Tower Condos" not in by_name
    assert summary["metro_coa_filtered"] == 1
    assert by_name["Fallback Village HOA"]["priority"] == "P3_geography_review"
    assert by_name["Fallback Village HOA"]["geography_status"] == "city_zip_fallback_review"
    assert by_name["Northside Business Park POA"]["priority"] == "exclude_commercial_review"
    # Phase 2A: no name keyword marks a client any more (services/hoa_clients.py does, by review).
    assert by_name["Woodforest Owners Association"]["priority"] != "existing_client_check"
    assert by_name["Inner Loop POA"]["priority"] == "P2_county_match"
    oaks = [r for r in rows if r["association_name"].startswith("Test Oaks")]
    assert oaks[0]["priority"] == "P1_core_city"
    assert oaks[0]["association_group_id"] == oaks[1]["association_group_id"]
    assert oaks[0]["possible_duplicate_group_size"] == 2
    assert oaks[0]["record_id"] != oaks[1]["record_id"]
    assert oaks[0]["record_id"] == reg.record_id(oaks[0]["certificate_url"])
    assert summary["extra_records_in_duplicate_groups"] == 1


def test_registry_refuses_a_partial_download():
    with pytest.raises(ValueError):
        reg.check_complete([{}] * 10)
    with pytest.raises(ValueError):
        reg.check_complete([{}] * 50000)


# ── Import ───────────────────────────────────────────────────────────────

def test_import_is_idempotent_and_dry_run_writes_nothing(db):
    rows, summary = registry_rows()
    dry = imp.import_registry(db, rows, summary, dry_run=True)
    imp.end_dry_run(db)
    assert dry["source_records_new"] == len(rows)
    assert db.query(hm.HoaSourceRecord).count() == 0
    assert db.query(hm.HoaImportRun).filter(hm.HoaImportRun.dry_run == 1).count() == 1   # audit kept
    first = imp.import_registry(db, rows, summary, dry_run=False)
    second = imp.import_registry(db, rows, summary, dry_run=False)
    assert first["source_records_new"] == len(rows) and second["source_records_new"] == 0
    assert second["source_records_seen_again"] == len(rows)
    assert db.query(hm.HoaSourceRecord).count() == len(rows)
    groups = len({r["association_group_id"] for r in rows})
    assert db.query(hm.HoaAssociation).count() == groups
    # The provisional group is flagged, not silently merged into one record.
    a = db.query(hm.HoaAssociation).filter(hm.HoaAssociation.legal_name.like("Test Oaks%")).one()
    assert a.dedupe_status == "provisional_group"
    assert db.query(hm.HoaSourceRecord).filter(hm.HoaSourceRecord.association_id == a.id).count() == 2


def test_unknown_geography_and_held_priorities_stay_held(db):
    from services import hoa_clients
    hoa_clients.set_watch_terms(db, ["woodforest"], by="tester")
    rows, summary = registry_rows()
    imp.import_registry(db, rows, summary, dry_run=False)
    fb = db.query(hm.HoaAssociation).filter(hm.HoaAssociation.legal_name == "Fallback Village HOA").one()
    assert fb.geography_status == "city_zip_fallback_review" and fb.county == ""
    wf = db.query(hm.HoaAssociation).filter(hm.HoaAssociation.legal_name.like("Woodforest%")).one()
    # A watch-term match is HELD for review, never marked a client by itself.
    assert wf.existing_client == 0 and wf.marker == "client_review" and wf.status == "held"
    bp = db.query(hm.HoaAssociation).filter(hm.HoaAssociation.legal_name.like("Northside%")).one()
    assert bp.marker == "commercial_review" and bp.hold_reason == "commercial_review"


def test_record_dropped_from_a_new_export_is_kept_and_flagged(db):
    rows, summary = registry_rows()
    imp.import_registry(db, rows, summary, dry_run=False)
    gone = rows[-1]["record_id"]
    res = imp.import_registry(db, rows[:-1], summary, dry_run=False)
    assert res["kept_not_in_latest_export"] == 1
    src = db.get(hm.HoaSourceRecord, gone)
    assert src is not None and src.historical_only == 1 and src.review_flag == "certificate_not_in_latest_export"
    assert db.query(hm.HoaTask).filter(hm.HoaTask.dedupe_key == f"cert:{gone}").count() == 1


def test_pilot_certificate_missing_from_registry_is_preserved_as_historical(db):
    rows, summary = registry_rows()
    imp.import_registry(db, rows, summary, dry_run=False)
    oaks = next(r for r in rows if r["certificate_url"] == CERT.format("oaks"))
    old_rec = "TREC-00000000000000aa"   # an older certificate for the same community
    res = imp.import_pilot_seeds(db, [pilot_row(old_rec, oaks["association_group_id"])], dry_run=False)
    assert res["source_records_historical_only"] == 1 and res["associations_matched"] == 1
    src = db.get(hm.HoaSourceRecord, old_rec)
    assert src.historical_only == 1 and src.review_flag == "pilot_certificate_not_in_registry_import"
    assert src.association_id == db.get(hm.HoaSourceRecord, oaks["record_id"]).association_id
    assert db.query(hm.HoaTask).filter(hm.HoaTask.kind == "certificate_conflict").count() == 1


def test_research_never_overwrites_the_source_record(db):
    rows, summary = registry_rows()
    imp.import_registry(db, rows, summary, dry_run=False)
    oaks = next(r for r in rows if r["certificate_url"] == CERT.format("oaks"))
    before = db.get(hm.HoaSourceRecord, oaks["record_id"]).raw_json
    seed = pilot_row(oaks["record_id"], oaks["association_group_id"], city="Somewhere Else")
    imp.import_pilot_seeds(db, [seed], dry_run=False)
    src = db.get(hm.HoaSourceRecord, oaks["record_id"])
    assert src.raw_json == before and src.city_reported == "Cypress"
    a = db.get(hm.HoaAssociation, src.association_id)
    assert a.tier == "B" and a.status == "imported" and a.commercial_fit == "unknown"
    assert any(e["url"] == "https://example.test/fence" for e in json.loads(a.evidence_json))


def test_seed_parser_checks_the_header_and_row_lengths():
    good = json.dumps(imp.MGMT_FIELDS) + "\n" + json.dumps(["P-1", "A", "Co", "", "", "r", "a@b.test", "", "m", []])
    rows = imp.parse_matrix(good, imp.MGMT_FIELDS)
    assert rows[0]["first_name"] is None and rows[0]["email"] == "a@b.test"
    with pytest.raises(ValueError):
        imp.parse_matrix(json.dumps(["x"]) + "\n[1]", imp.MGMT_FIELDS)
    with pytest.raises(ValueError):
        imp.parse_matrix(json.dumps(imp.MGMT_FIELDS) + "\n[1, 2]", imp.MGMT_FIELDS)


def test_mailbox_kinds_and_name_mismatch():
    assert imp.mailbox_kind("webmaster@co.test", "Company routing contact", "routing_role_only", None) == "routing_only"
    assert imp.mailbox_kind("pmg.customerservice@co.test", "x", "business_candidate", None) == "routing_only"
    assert imp.mailbox_kind("servicedesk@hoa.test", "Association service desk", "business_candidate", None) == "routing_only"
    assert imp.mailbox_kind("info@co.test", "General company contact", "company_directory", None) == "generic"
    assert imp.mailbox_kind("hoamail@hoa.test", "Association mailbox", "business_candidate", None) == "generic"
    assert imp.mailbox_kind("pat.tester@co.test", "Community Manager", "business_candidate", "Pat Tester") == "named_person"
    assert imp.name_mismatch("ransomx@co.test", "Lee", "Doe")
    assert not imp.name_mismatch("ldoe@co.test", "Lee", "Doe")
    assert not imp.name_mismatch("pat.tester@co.test", "Pat", "Tester")


def _two_hoas_one_manager(db):
    rows, summary = registry_rows()
    imp.import_registry(db, rows, summary, dry_run=False)
    oaks = next(r for r in rows if r["certificate_url"] == CERT.format("oaks"))
    inner = next(r for r in rows if r["association_name"] == "Inner Loop POA")
    imp.import_pilot_seeds(db, [
        pilot_row(oaks["record_id"], oaks["association_group_id"]),
        pilot_row(inner["record_id"], inner["association_group_id"], name="Inner Loop POA", city="Houston",
                  email="PAT.TESTER@mgmt-one.test"),
    ], dry_run=False)
    return oaks, inner


def test_one_contact_for_many_hoas_and_across_both_seed_sets(db):
    _two_hoas_one_manager(db)
    imp.import_mgmt_seeds(db, [{"prospect_id": "MGMT-T1", "priority": "A", "company": "MGMT ONE", "first_name": "Pat",
                                "last_name": "Tester", "role": "Directory representative", "email": "pat.tester@mgmt-one.test",
                                "phone": "", "market": "Cypress", "source_urls": ["https://example.test/dir"]}], dry_run=False)
    cs = db.query(hm.HoaContact).all()
    assert len(cs) == 1                                    # normalized email = one person
    assert db.query(hm.HoaContactLink).filter(hm.HoaContactLink.contact_id == cs[0].id).count() == 3
    assert db.query(hm.HoaMgmtOrg).count() == 1            # "Mgmt One" == "MGMT ONE"
    assert len(json.loads(cs[0].evidence_json)) == 3       # every sighting kept
    c = cs[0]
    assert (c.verification_status, c.deliverability, c.consent, c.send_approved) == ("unverified", "unverified", "none", 0)


# ── V2 helpers ───────────────────────────────────────────────────────────

IDENT = {"from_name": "Test Sender", "from_email": "sender@example.test",
         "valid_company_postal_address": "1 Test Way, Testville, TX 00000",
         "reply_to_email": "replies@example.test", "unsubscribe_endpoint_tested_by": "tester",
         "domain_auth_confirmed_by": "tester", "in_house_crews_statement_confirmed_by": "tester",
         "provider_terms_checked_by": "tester", "reply_and_bounce_routing_confirmed_by": "tester",
         "links_and_phone_confirmed_by": "tester"}
MONDAY_10AM = datetime(2027, 1, 11, 16, 0, tzinfo=timezone.utc)   # Mon 10:00 Houston
OK = lambda domain: "mx_ok"  # noqa: E731  fake DNS: no network in tests


def H(dt):  # Houston date of a UTC time
    return dt.astimezone(ho.HOUSTON).date().isoformat()


def at_local(y, m, d, h=10):
    return datetime(y, m, d, h, 0, tzinfo=ho.HOUSTON).astimezone(timezone.utc)


def _one_hoa(db, **kw):
    rows, summary = registry_rows()
    imp.import_registry(db, rows, summary, dry_run=False)
    oaks = next(r for r in rows if r["certificate_url"] == CERT.format("oaks"))
    seed = pilot_row(oaks["record_id"], oaks["association_group_id"])
    seed.update(kw)
    imp.import_pilot_seeds(db, [seed], dry_run=False)
    el.screen_all(db, domain_checker=OK)
    c = db.query(hm.HoaContact).one()
    a = db.get(hm.HoaAssociation, db.get(hm.HoaSourceRecord, oaks["record_id"]).association_id)
    return c, a


def _many(db, n):
    """n communities, each with its own company and manager."""
    seeds = [pilot_row(f"TREC-{i:016x}", f"HOA-many-{i}", name=f"Many {i} HOA", email=f"alex.lee@co{i}.test",
                       contact="Alex Lee", company=f"Co {i}") for i in range(n)]
    imp.import_pilot_seeds(db, seeds, dry_run=False)
    el.screen_all(db, domain_checker=OK)


def _all_on(db, monkeypatch, transport):
    # Phase 2 health gates: a per-recipient unsubscribe link, a known
    # provider limit and a fresh reply mailbox (tests stub the mailbox).
    from services import hoa_replies
    monkeypatch.setenv("HOA_UNSUBSCRIBE_SECRET", "t" * 40)
    monkeypatch.setenv("HOA_PUBLIC_BASE_URL", "https://example.test")
    monkeypatch.setattr(hoa_replies, "inbound_fresh", lambda db, now=None: True)
    ho.set_cfg(db, ho.PROVIDER_DAILY_LIMIT, "100")
    ho.set_cfg(db, ho.IDENTITY, json.dumps(IDENT))
    ho.set_cfg(db, ho.CAMPAIGN_ON, "1")
    ho.set_cfg(db, ho.SENDER_ON, "1")
    ho.set_cfg(db, ho.DRY_RUN, "0")
    ho.set_cfg(db, ho.MIN_GAP_SECONDS, "0")
    monkeypatch.setattr(ho, "_TRANSPORT", transport)


def _pilot(db, start=MONDAY_10AM):
    b = ho.build_batch(db, "pilot", by="alanbonner")
    for m in db.query(hm.HoaBatchMember).filter(hm.HoaBatchMember.batch_id == b.id):
        ho.review_member(db, m.id, by="alanbonner", ok=True)
    ho.approve_batch(db, b.id, by="alanbonner")
    return b, ho.enroll_batch(db, b.id, by="alanbonner", start=start)


def _setup_enrolled(db, monkeypatch, transport):
    c, a = _one_hoa(db)
    _all_on(db, monkeypatch, transport)
    _pilot(db)
    e = db.query(hm.HoaEnrollment).one()
    return c, a, e


# ── Screening (contact eligibility, apart from fence fit) ────────────────

def test_eligible_contact_with_unknown_fence_fit_goes_to_a_preview_batch_without_research(db):
    c, a = _one_hoa(db, qualification_tier="C_research_candidate", wood_fence_fit="unknown", fence_ownership="unknown",
                    fence_evidence_note=None, fence_evidence_urls=[])
    assert (a.wood_fence_fit, a.fence_ownership, a.commercial_fit) == ("unknown", "unknown", "unknown")
    assert c.eligibility == "eligible" and json.loads(c.eligibility_reasons_json) == []
    assert a.status == "eligible" and a.contact_eligibility == "eligible"
    assert db.query(hm.HoaTask).filter(hm.HoaTask.kind.in_(("verify_research", "verify_contact"))).count() == 0
    b = ho.build_batch(db, "pilot", by="alanbonner")
    m = db.query(hm.HoaBatchMember).filter(hm.HoaBatchMember.batch_id == b.id).one()
    assert m.contact_id == c.id and m.campaign_key == "A_community_manager" and m.association_id == a.id
    p = ho.preview(db, c.id, "A_community_manager", a.id)
    assert p["contact_blocks"] == ["not in an approved batch"] and not p["would_send"]


def test_unknown_channel_or_source_stays_held_until_fixed(db):
    c, a = _one_hoa(db)
    c.domain_check = "unchecked"
    db.commit()
    el.rescreen(db, [c.id])
    assert c.eligibility == "held" and "domain_not_checked" in json.loads(c.eligibility_reasons_json)
    # Old certificate / OCR / secondary source: held until a current official source backs it.
    o = hm.HoaContact(id="ocr1", email_norm="ann.doe@co.test", email="ann.doe@co.test", name="Ann Doe", first_name="Ann",
                      mailbox_kind="named_person", source_type="certificate_ocr_review_required", domain_check="mx_ok",
                      evidence_json=json.dumps([{"source_type": "certificate_ocr_review_required"}]))
    s_ = hm.HoaContact(id="sh1", email_norm="hello@co.test", email="hello@co.test", mailbox_kind="generic",
                       source_type="official_website", domain_check="mx_ok", role="Association mailbox")
    r = hm.HoaContact(id="rt1", email_norm="webmaster@co.test", email="webmaster@co.test", mailbox_kind="routing_only",
                      source_type="official_website", domain_check="mx_ok")
    d = hm.HoaContact(id="dir1", email_norm="bo.ray@co2.test", email="bo.ray@co2.test", name="Bo Ray", first_name="Bo",
                      mailbox_kind="named_person", source_type="directory", domain_check="mx_ok", channel_type="company_directory")
    nx = hm.HoaContact(id="nx1", email_norm="cy.lo@nowhere.test", email="cy.lo@nowhere.test", name="Cy Lo", first_name="Cy",
                       mailbox_kind="named_person", source_type="official_website", domain_check="no_mx")
    db.add_all([o, s_, r, d, nx])
    db.commit()
    el.screen_all(db)
    reasons = lambda cid: json.loads(db.get(hm.HoaContact, cid).eligibility_reasons_json)  # noqa: E731
    assert db.get(hm.HoaContact, "ocr1").eligibility == "held" and "source_needs_corroboration" in reasons("ocr1")
    assert "shared_inbox_needs_reason" in reasons("sh1")
    assert db.get(hm.HoaContact, "rt1").eligibility == "excluded" and "routing_only_mailbox" in reasons("rt1")
    assert "company_contact_needs_role_review" in reasons("dir1")
    assert db.get(hm.HoaContact, "nx1").eligibility == "excluded"
    # Fixes: a current official page, and Alan's written reason for a shared inbox.
    el.corroborate(db, "ocr1", by="va", source_url="https://co.test/team", source_kind="management_company_community_page",
                   retrieved_at="2026-12-19")
    assert db.get(hm.HoaContact, "ocr1").eligibility == "eligible"
    db.get(hm.HoaContact, "sh1").generic_override_reason = "Company page says vendors write here"
    db.commit()
    el.rescreen(db, ["sh1"])
    assert db.get(hm.HoaContact, "sh1").eligibility == "eligible"
    with pytest.raises(el.EvidenceError):    # a routing inbox can't be "corroborated" into a pitch either
        el.corroborate(db, "rt1", by="va", source_url="https://co.test", source_kind="scraped_list", retrieved_at="x")


def test_known_no_fit_prohibitions_existing_clients_and_geography_stay_out(db):
    c, a = _one_hoa(db, qualification_tier="hold_stain_policy")
    assert a.marker == "stain_policy" and a.status == "held"
    assert c.eligibility == "held" and "all_linked_communities_held" in json.loads(c.eligibility_reasons_json)
    a.marker, a.tier, a.existing_client = "", "B", 1
    db.commit()
    el.screen_all(db)
    assert db.get(hm.HoaContact, c.id).eligibility == "held"
    a.existing_client, a.priority, a.geography_status = 0, "P3_geography_review", "city_zip_fallback_review"
    db.commit()
    el.screen_all(db)
    assert "community_geography_review" in json.loads(db.get(hm.HoaContact, c.id).eligibility_reasons_json)
    a.geography_status = "confirmed"
    db.commit()
    el.screen_all(db)
    assert db.get(hm.HoaContact, c.id).eligibility == "eligible"
    # Registry-only communities: P1/P2 wait in contact discovery; held ones stay held.
    st = {x.legal_name: x.status for x in db.query(hm.HoaAssociation)}
    assert st["Inner Loop POA"] == "contact_discovery" and st["Fallback Village HOA"] == "held"   # P3: geography first
    # Phase 2A: a look-alike name is no longer held as a "client" by keyword; it waits for discovery
    # like any other community unless a reviewed mapping or a watch-term hold says otherwise.
    assert st["Woodforest Owners Association"] == "contact_discovery" and st["Northside Business Park POA"] == "held"


def test_residential_customer_and_suppressed_addresses_are_excluded(db):
    db.add(Lead(id=str(uuid.uuid4()), contact_name="Test Homeowner", contact_email="home.owner@example.test"))
    db.commit()
    c, a = _one_hoa(db, professional_email="Home.Owner@example.test", contact_name="Home Owner")
    assert c.residential_overlap == "residential_lead" and c.eligibility == "held"
    c.residential_overlap = "reviewed:residential_lead:alanbonner"
    db.commit()
    el.rescreen(db, [c.id])
    assert c.eligibility == "eligible"
    ho.record_inbound(db, c.email, "do_not_contact")
    assert db.get(hm.HoaContact, c.id).eligibility == "excluded"
    with pytest.raises(ho.Blocked):
        ho.build_batch(db, "pilot", by="alanbonner") and ho.approve_batch(db, db.query(hm.HoaBatch).one().id, by="x")
    assert db.query(hm.HoaBatchMember).count() == 0


def test_shared_manager_is_one_conversation_across_both_campaigns(db):
    _two_hoas_one_manager(db)
    imp.import_mgmt_seeds(db, [{"prospect_id": "MGMT-T1", "priority": "A", "company": "MGMT ONE", "first_name": "Pat",
                                "last_name": "Tester", "role": "Directory representative", "email": "pat.tester@mgmt-one.test",
                                "phone": "", "market": "Cypress", "source_urls": ["https://example.test/dir"]}], dry_run=False)
    db.add(hm.HoaContact(id="sam", email_norm="sam.other@mgmt-one.test", email="sam.other@mgmt-one.test", name="Sam Other",
                         first_name="Sam", mailbox_kind="named_person", source_type="official_website",
                         org_id=db.query(hm.HoaMgmtOrg).one().id))
    db.commit()
    el.screen_all(db, domain_checker=OK)
    pat = db.query(hm.HoaContact).filter(hm.HoaContact.email_norm == "pat.tester@mgmt-one.test").one()
    assert db.query(hm.HoaContact).count() == 2
    assert pat.suggested_campaign == "B_mgmt_company"        # several HOAs, one manager: one partnership email
    b = ho.build_batch(db, "pilot", by="alanbonner")
    members = db.query(hm.HoaBatchMember).filter(hm.HoaBatchMember.batch_id == b.id).all()
    assert len(members) == 1                                 # one per company unless Alan says otherwise
    db.delete(b)
    for m in members:
        db.delete(m)
    org = db.query(hm.HoaMgmtOrg).one()
    org.independent_managers_ok = 1
    db.commit()
    b2 = ho.build_batch(db, "pilot", by="alanbonner")
    assert db.query(hm.HoaBatchMember).filter(hm.HoaBatchMember.batch_id == b2.id).count() == 2


# ── Batches ──────────────────────────────────────────────────────────────

def test_batches_need_alans_review_and_approval(db, monkeypatch):
    _many(db, 3)
    with pytest.raises(ho.Blocked):
        ho.build_batch(db, "expansion", by="alanbonner")       # pilot first
    b = ho.build_batch(db, "pilot", by="alanbonner")
    with pytest.raises(ho.Blocked):
        ho.build_batch(db, "pilot", by="alanbonner")           # one pilot
    with pytest.raises(ho.Blocked):
        ho.enroll_batch(db, b.id, by="alanbonner")             # not approved
    with pytest.raises(ho.Blocked) as x:
        ho.approve_batch(db, b.id, by="alanbonner")
    assert any("one by one" in r for r in x.value.reasons)
    ms = db.query(hm.HoaBatchMember).filter(hm.HoaBatchMember.batch_id == b.id).all()
    assert len(ms) == 3 and all(db.get(hm.HoaContact, m.contact_id).send_approved == 0 for m in ms)
    ho.review_member(db, ms[0].id, by="alanbonner", ok=False, note="not this one")
    for m in ms[1:]:
        ho.review_member(db, m.id, by="alanbonner", ok=True)
    ho.approve_batch(db, b.id, by="alanbonner")
    assert db.get(hm.HoaContact, ms[0].contact_id).send_approved == 0
    res = ho.enroll_batch(db, b.id, by="alanbonner", start=MONDAY_10AM)
    assert len(res["enrolled"]) == 2 and db.query(hm.HoaOutreachEvent).count() == 8
    assert ho.switches(db)["campaign_on"] is False                 # enrolling never switches sending on


def test_no_automatic_re_enrollment(db, monkeypatch):
    t = ho.MockTransport()
    c, a, e = _setup_enrolled(db, monkeypatch, t)
    ho.record_inbound(db, c.email, "reply", sentiment="negative", at=MONDAY_10AM)
    exp = ho.build_batch(db, "expansion", by="alanbonner")
    assert db.query(hm.HoaBatchMember).filter(hm.HoaBatchMember.batch_id == exp.id).count() == 0


# ── Schedule, caps, retries ──────────────────────────────────────────────

def test_day_offsets_and_holiday_deferral():
    s = ho.plan_schedule(MONDAY_10AM)
    assert [H(s[d]) for d in (1, 5, 12, 24)] == ["2027-01-11", "2027-01-15", "2027-01-22", "2027-02-03"]
    fri_5pm = datetime(2027, 12, 24, 23, 0, tzinfo=timezone.utc)   # Christmas Eve, Friday 5 PM Houston
    sched = ho.plan_schedule(fri_5pm)
    for when in sched.values():
        local = when.astimezone(ho.HOUSTON)
        assert ho.is_business_day(local.date()) and ho.SEND_START <= local.time() <= ho.SEND_END
    assert H(sched[1]) == "2027-12-27"
    assert (sched[5] - sched[1]).days >= 4 and (sched[12] - sched[5]).days >= 7 and (sched[24] - sched[12]).days >= 12
    assert not ho.is_business_day(datetime(2027, 1, 18).date())   # MLK Day
    assert not ho.is_business_day(datetime(2027, 1, 16).date())   # Saturday


def test_a_late_step_pushes_the_next_ones_back(db, monkeypatch):
    t = ho.MockTransport()
    c, a, e = _setup_enrolled(db, monkeypatch, t)
    ho.run_due(db, now=at_local(2027, 1, 13), transport=t)       # day 1 went out two days late
    steps = {ev.step: ev for ev in db.query(hm.HoaOutreachEvent)}
    assert steps[1].status == "sent"
    s5 = datetime.fromisoformat(steps[5].scheduled_for)
    assert H(s5) == "2027-01-19"                                  # Jan 17 is Sunday, Jan 18 MLK Day
    assert (datetime.fromisoformat(steps[12].scheduled_for) - s5).days >= 7


def test_first_touch_cap_is_independent_of_the_total(db, monkeypatch):
    _many(db, 7)
    t = ho.MockTransport()
    _all_on(db, monkeypatch, t)
    _pilot(db)
    caps = ho.daily_caps(db)
    assert (caps["phase"], caps["first"], caps["total"]) == ("pilot", 5, 10)
    r = ho.run_due(db, now=MONDAY_10AM, transport=t)
    assert r["sent"] == 5 and r["deferred"] == 2 and len(t.sent) == 5
    assert ho.run_due(db, now=MONDAY_10AM + timedelta(hours=1), transport=t)["sent"] == 0


def test_follow_ups_count_toward_the_daily_total(db, monkeypatch):
    _many(db, 7)
    t = ho.MockTransport()
    _all_on(db, monkeypatch, t)
    ho.set_cfg(db, ho.PROVIDER_DAILY_LIMIT, "3")                  # a smaller provider limit always wins
    _pilot(db)
    assert ho.run_due(db, now=MONDAY_10AM, transport=t)["sent"] == 3
    r = ho.run_due(db, now=at_local(2027, 1, 15), transport=t)    # day-5 follow-ups + 4 waiting first touches
    assert r["sent"] == 3 and [m["subject"] for m in t.sent[3:]] == ["A little more about Sterling"] * 3
    assert r["today"] == {"first": 0, "total": 3}


def test_a_full_send_happens_once_even_with_retries_and_failures(db, monkeypatch):
    t = ho.MockTransport()
    c, a, e = _setup_enrolled(db, monkeypatch, t)
    r1 = ho.run_due(db, now=MONDAY_10AM, transport=t)
    r2 = ho.run_due(db, now=MONDAY_10AM, transport=t)
    assert r1["sent"] == 1 and r2["sent"] == 0 and len(t.sent) == 1
    body = t.sent[0]["body"]
    assert "Hi Pat," in body and "{{" not in body and "reply unsubscribe" in body
    assert t.sent[0]["headers"]["List-Unsubscribe"].startswith("<https://example.test/api/public/hoa/u/")
    assert t.sent[0]["headers"]["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert t.sent[0]["message_id"].startswith("<hoa.") and "example.test" not in t.sent[0]["body"].split("use ")[0]
    db.add(hm.HoaOutreachEvent(id="dup", idempotency_key="other-key", contact_id=c.id, campaign_key="A_community_manager",
                               campaign_version=ho.CAMPAIGN_VERSION, step=1))
    with pytest.raises(Exception):
        db.commit()
    db.rollback()
    ev5 = db.query(hm.HoaOutreachEvent).filter(hm.HoaOutreachEvent.step == 5).one()
    # Same person, same day: the follow-up waits even if it were due.
    ev5.scheduled_for = MONDAY_10AM.isoformat()
    db.commit()
    assert ho.run_due(db, now=MONDAY_10AM + timedelta(hours=1), transport=t)["deferred"] == 1
    # A failed send is never retried by itself, and it used up its place in the cap.
    bad = ho.MockTransport(fail="temporary")
    r = ho.run_due(db, now=at_local(2027, 1, 15), transport=bad)
    assert r["failed"] == 1
    assert ho.run_due(db, now=at_local(2027, 1, 15, 11), transport=t)["sent"] == 0
    assert ho.day_counts(db, "2027-01-15")["total"] == 1
    assert ho._claim(db, ev5.id, MONDAY_10AM) is False


def test_one_email_at_a_time_when_spacing_is_on(db, monkeypatch):
    _many(db, 3)
    t = ho.MockTransport()
    _all_on(db, monkeypatch, t)
    ho.set_cfg(db, ho.MIN_GAP_SECONDS, "300")
    _pilot(db)
    assert ho.run_due(db, now=MONDAY_10AM, transport=t)["sent"] == 1
    assert ho.run_due(db, now=MONDAY_10AM + timedelta(minutes=2), transport=t)["sent"] == 0
    assert ho.run_due(db, now=MONDAY_10AM + timedelta(minutes=6), transport=t)["sent"] == 1


# ── Switches, provider, risk pause ───────────────────────────────────────

def test_switches_start_off_and_nothing_sends(db, monkeypatch):
    sw = ho.switches(db)
    assert (sw["campaign_on"], sw["sender_on"], sw["dry_run"]) == (False, False, True)
    assert sw["transport"] == "none" and not sw["transport_ready"] and sw["case_study_approved"] is False
    assert sw["caps"]["phase"] == "pilot" and sw["pause_reason"] == ""
    assert "valid_company_postal_address" in sw["identity_missing"]           # never defaulted
    assert sw["identity"]["from_email"] == "alan@hoa.sterlingfencetx.com"   # approved default (2026-12-22)
    c, a, e = _setup_enrolled(db, monkeypatch, ho.MockTransport())
    ho.set_cfg(db, ho.CAMPAIGN_ON, "0")
    t = ho.MockTransport()
    res = ho.run_due(db, now=MONDAY_10AM, transport=t)
    assert res["ran"] is False and t.sent == []
    assert db.query(hm.HoaOutreachEvent).filter(hm.HoaOutreachEvent.status == "scheduled").count() == 4


def test_the_shipped_transport_never_sends(db, monkeypatch):
    c, a, e = _setup_enrolled(db, monkeypatch, ho.DisabledTransport())
    res = ho.run_due(db, now=MONDAY_10AM)
    assert res == {"ran": False, "why": "no sender configured", "sent": 0}
    assert "no sender configured (provider and domain not approved yet)" in ho.global_blocks(db)


@pytest.mark.parametrize("trigger", ["complaint", "auth", "bounces"])
def test_risk_pause_stops_everything(db, monkeypatch, trigger):
    t = ho.MockTransport(fail="auth") if trigger == "auth" else ho.MockTransport()
    c, a, e = _setup_enrolled(db, monkeypatch, t)
    if trigger == "auth":
        ho.run_due(db, now=MONDAY_10AM, transport=t)
    elif trigger == "complaint":
        ho.run_due(db, now=MONDAY_10AM, transport=t)
        ho.record_inbound(db, "someone.else@example.test", "complaint", at=MONDAY_10AM)
    else:
        ho.run_due(db, now=MONDAY_10AM, transport=t)
        ho.record_inbound(db, "a@bounce.test", "bounce_hard", at=MONDAY_10AM)
        ho.record_inbound(db, "b@bounce.test", "bounce_hard", at=MONDAY_10AM)
    sw = ho.switches(db)
    assert sw["pause_reason"] and sw["campaign_on"] is False
    db.refresh(e)
    assert e.status == "paused"
    assert db.query(hm.HoaTask).filter(hm.HoaTask.kind == "risk_pause").count() >= 1
    ho.set_cfg(db, ho.CAMPAIGN_ON, "1")                       # the pause reason still blocks
    assert ho.run_due(db, now=at_local(2027, 1, 15), transport=ho.MockTransport())["ran"] is False


def test_unresolved_merge_fields_block_the_send(db, monkeypatch):
    t = ho.MockTransport()
    c, a, e = _setup_enrolled(db, monkeypatch, t)
    ident = dict(IDENT)
    ident["valid_company_postal_address"] = ""
    ho.set_cfg(db, ho.IDENTITY, json.dumps(ident))
    p = ho.preview(db, c.id, "A_community_manager", a.id)
    assert all("valid_company_postal_address" in s["unresolved"] for s in p["steps"]) and not p["would_send"]
    assert ho.run_due(db, now=MONDAY_10AM, transport=t)["ran"] is False and t.sent == []
    ho.set_cfg(db, ho.IDENTITY, json.dumps(IDENT))
    c.first_name = ""
    c.name = ""
    db.get(hm.HoaMgmtOrg, c.org_id).name = ""
    a.legal_name = ""
    db.commit()
    res = ho.run_due(db, now=MONDAY_10AM, transport=t)
    assert res["blocked"] == 1 and t.sent == []
    ev = db.query(hm.HoaOutreachEvent).filter(hm.HoaOutreachEvent.step == 1).one()
    assert ev.status == "blocked" and "first_name_or_team" in ev.reason


# ── Templates ────────────────────────────────────────────────────────────

def test_previews_for_both_campaigns_links_footer_and_case_study(db, monkeypatch):
    monkeypatch.setenv("HOA_UNSUBSCRIBE_SECRET", "t" * 40)
    monkeypatch.setenv("HOA_PUBLIC_BASE_URL", "https://example.test")
    c, a = _one_hoa(db)
    ho.set_cfg(db, ho.IDENTITY, json.dumps(IDENT))
    for key in ("A_community_manager", "B_mgmt_company"):
        p = ho.preview(db, c.id, key, a.id if key.startswith("A") else "")
        bodies = [s["body"] for s in p["steps"]]
        assert [s["day"] for s in p["steps"]] == [1, 5, 12, 24]
        assert ho.HOA_PAGE_URL in bodies[0] and ho.GOOGLE_REVIEWS_URL in bodies[1] and ho.WEBSITE_URL in bodies[3]
        found = {u for b in bodies for u in re.findall(r"https?://\S+", b) if "example.test" not in u}
        assert found == set(ho.APPROVED_LINKS)
        for b in bodies:                                       # footer + phone + address on every email, day 24 too
            assert "(832) 334-6528 | https://sterlingfencetx.com/" in b
            assert "1 Test Way, Testville, TX 00000" in b and "Commercial outreach from Sterling Fence Staining" in b
            assert "Woodridge" not in b and "3.6" not in b and "{{" not in b
        assert ho.CASE_STUDY_DEFAULT in bodies[2]
    assert p["steps"][0]["subject"] == "Houston HOA fence maintenance vendor"
    pa = ho.preview(db, c.id, "A_community_manager", a.id)
    assert pa["steps"][0]["subject"] == "Fence maintenance at Test Oaks Community Association"
    ho.set_cfg(db, ho.CASE_STUDY_OK, "1")
    assert ho.CASE_STUDY_APPROVED in ho.preview(db, c.id, "A_community_manager", a.id)["steps"][2]["body"]


def test_role_inbox_greeting_falls_back_to_the_company_team(db):
    c, a = _one_hoa(db, professional_email="hoamgr@mgmt-one.test", contact_name=None, contact_role="Community Manager mailbox")
    ho.set_cfg(db, ho.IDENTITY, json.dumps(IDENT))
    p = ho.preview(db, c.id, "A_community_manager", a.id)
    assert p["steps"][0]["body"].startswith("Hi Mgmt One team,")


# ── Replies, stops, qualification ────────────────────────────────────────

@pytest.mark.parametrize("kind,suppressed", [("reply", False), ("out_of_office", False), ("opt_out", True),
                                             ("bounce_hard", True), ("complaint", True), ("referral", False)])
def test_any_reply_optout_or_bounce_stops_automation(db, monkeypatch, kind, suppressed):
    t = ho.MockTransport()
    c, a, e = _setup_enrolled(db, monkeypatch, t)
    ho.run_due(db, now=MONDAY_10AM, transport=t)
    res = ho.record_inbound(db, "Pat.Tester@MGMT-ONE.test", kind, at=MONDAY_10AM)
    assert res["stopped_enrollments"] == 1
    db.refresh(e)
    assert e.status == "stopped"
    assert db.query(hm.HoaOutreachEvent).filter(hm.HoaOutreachEvent.status == "scheduled").count() == 0
    ho.set_cfg(db, ho.CAMPAIGN_ON, "1")
    ho.set_cfg(db, ho.PAUSE_REASON, "")
    ho.run_due(db, now=datetime(2027, 3, 1, 16, 0, tzinfo=timezone.utc), transport=t)
    assert len(t.sent) == 1
    assert (db.get(hm.HoaSuppression, "pat.tester@mgmt-one.test") is not None) == suppressed
    if suppressed:
        assert db.get(hm.HoaContact, c.id).eligibility == "excluded"
    if kind in ("reply", "referral"):
        assert db.get(hm.HoaAssociation, a.id).status == "responded"
    if kind in ("reply", "out_of_office", "referral"):
        task = db.query(hm.HoaTask).filter(hm.HoaTask.kind == "reply_triage").one()
        assert task.due_at > MONDAY_10AM.isoformat()


def test_qualification_happens_only_after_a_reply(db, monkeypatch):
    t = ho.MockTransport()
    c, a, e = _setup_enrolled(db, monkeypatch, t)
    with pytest.raises(ho.Blocked):
        ho.qualify(db, a.id, by="va", outcome="qualified")
    ho.run_due(db, now=MONDAY_10AM, transport=t)
    ho.record_inbound(db, c.email, "reply", sentiment="positive", at=MONDAY_10AM)
    task = db.query(hm.HoaTask).filter(hm.HoaTask.kind == "reply_triage").one()
    assert "one business day" in task.title
    ho.qualify(db, a.id, by="va", outcome="qualified", controls_wood="yes, perimeter", decision_maker="board")
    a = db.get(hm.HoaAssociation, a.id)
    assert a.commercial_fit == "confirmed" and a.status == "commercial_qualification"
    opp = db.query(hm.HoaOpportunity).one()
    assert opp.stage == "commercial_qualification" and opp.quoted_value_cents is None
    assert db.query(hm.HoaTask).filter(hm.HoaTask.kind == "walkthrough").count() == 1
    m = ho.metrics(db)
    assert (m["positive_replies"], m["commercial_qualifications"], m["sent"], m["wins"]) == (1, 1, 1, 0)


def test_no_fit_after_a_reply_is_held_for_good(db, monkeypatch):
    t = ho.MockTransport()
    c, a, e = _setup_enrolled(db, monkeypatch, t)
    ho.run_due(db, now=MONDAY_10AM, transport=t)
    ho.record_inbound(db, c.email, "reply", at=MONDAY_10AM)
    ho.qualify(db, a.id, by="va", outcome="no_fit", controls_wood="no, all masonry")
    el.screen_all(db)
    assert db.get(hm.HoaAssociation, a.id).status == "held"
    assert db.get(hm.HoaContact, c.id).eligibility == "held"


def test_open_opportunity_stops_cold_outreach(db, monkeypatch):
    c, a, e = _setup_enrolled(db, monkeypatch, ho.MockTransport())
    ho.open_opportunity(db, a.id, by="alanbonner", decision_maker_contact_id=c.id)
    db.refresh(e)
    assert e.status == "stopped" and e.stop_reason == "active opportunity"


# ── Discovery ────────────────────────────────────────────────────────────

def test_discovery_only_saves_what_an_allowed_source_printed(db):
    rows, summary = registry_rows()
    imp.import_registry(db, rows, summary, dry_run=False)
    a = db.query(hm.HoaAssociation).filter(hm.HoaAssociation.legal_name == "Inner Loop POA").one()
    base = dict(by="va", source_url="https://innerloop.test/contact", source_kind="official_association_site",
                retrieved_at="2026-12-19", inquiry_evidence="Contact page lists the manager for vendor questions",
                email="lee.ray@innerloop-mgmt.test", name="Lee Ray", role="Community Manager", association_id=a.id)
    with pytest.raises(el.EvidenceError):
        el.record_evidence(db, email_seen_on_source=False, **base)          # never a guessed address
    with pytest.raises(el.EvidenceError):
        el.record_evidence(db, email_seen_on_source=True, **(base | {"source_kind": "people_search_site"}))
    with pytest.raises(el.EvidenceError):
        el.record_evidence(db, email_seen_on_source=True, **(base | {"inquiry_evidence": ""}))
    c = el.record_evidence(db, email_seen_on_source=True, **base)
    assert c.source_use == "official_current" and c.eligibility == "held"   # domain not checked yet
    assert db.query(hm.HoaDiscoveryEvidence).count() == 1
    el.screen_all(db, domain_checker=OK)
    assert db.get(hm.HoaContact, c.id).eligibility == "eligible"
    assert db.get(hm.HoaAssociation, a.id).status == "eligible"


# ── Isolation from residential ───────────────────────────────────────────

def test_residential_sequences_and_leads_untouched(db, monkeypatch):
    leads0 = db.query(Lead).count()
    runs0, events0 = db.query(FollowUpRun).count(), db.query(FollowUpEvent).count()
    t = ho.MockTransport()
    c, a, e = _setup_enrolled(db, monkeypatch, t)
    ho.run_due(db, now=MONDAY_10AM, transport=t)
    ho.record_inbound(db, c.email, "reply", at=MONDAY_10AM)
    assert db.query(Lead).count() == leads0
    assert db.query(FollowUpRun).count() == runs0 and db.query(FollowUpEvent).count() == events0


# ── API roles ────────────────────────────────────────────────────────────

VA = {"sub": "va_tester", "name": "VA", "role": "va", "perms": ["hoa_commercial"]}
VA_NO = {"sub": "va_other", "name": "VA2", "role": "va", "perms": []}
ADMIN = {"sub": "alanbonner", "name": "Alan", "role": "admin"}


@pytest.fixture
def api(db, monkeypatch):
    import api.hoa as api_hoa
    import api.permissions as perms

    def fake(key):
        def check(user):
            if user.get("role") == "admin" or key in (user.get("perms") or []):
                return user
            from fastapi import HTTPException
            raise HTTPException(403, "no")
        return check
    monkeypatch.setattr(perms, "require_perm", fake)
    app = FastAPI()
    app.include_router(api_hoa.router, prefix="/api")
    who = {"u": VA}
    app.dependency_overrides[get_current_user] = lambda: who["u"]
    c, a = _one_hoa(db)
    return {"c": TestClient(app), "who": who, "contact": c.id, "assoc": a.id}


def test_api_va_researches_alan_approves(api):
    c, who = api["c"], api["who"]
    who["u"] = VA_NO
    assert c.get("/api/hoa/summary").status_code == 403
    who["u"] = VA
    s = c.get("/api/hoa/summary").json()
    assert s["switches"]["campaign_on"] is False and s["metrics"]["channel_eligible"] == 1
    assert s["planning"]["goal"] == 1020000 and s["planning"]["proposals_needed"] == 136
    assert c.post("/api/hoa/screen").status_code == 200
    assert c.patch(f"/api/hoa/associations/{api['assoc']}", json={"fence_material": "cedar"}).status_code == 200
    assert c.patch(f"/api/hoa/associations/{api['assoc']}", json={"status": "eligible"}).status_code == 400
    assert c.patch(f"/api/hoa/associations/{api['assoc']}", json={"status": "won"}).status_code == 409
    assert c.patch(f"/api/hoa/contacts/{api['contact']}", json={"generic_override_reason": "x"}).status_code == 403
    assert c.post("/api/hoa/batches", json={"kind": "pilot"}).status_code == 403
    assert c.put("/api/hoa/switches", json={"campaign_on": True}).status_code == 403
    assert c.post("/api/hoa/enroll", json={"contact_id": api["contact"], "campaign_key": "B_mgmt_company"}).status_code in (404, 405)
    p = c.post("/api/hoa/preview", json={"contact_id": api["contact"], "campaign_key": "A_community_manager",
                                         "association_id": api["assoc"]}).json()
    assert p["would_send"] is False and "HOA campaign switch is off" in p["global_blocks"]
    who["u"] = ADMIN
    b = c.post("/api/hoa/batches", json={"kind": "pilot"}).json()
    assert len(b["members"]) == 1 and b["status"] == "draft"
    mid = b["members"][0]["id"]
    assert c.post(f"/api/hoa/batches/{b['id']}/approve", json={"confirm": "yes"}).status_code == 400
    assert c.post(f"/api/hoa/batches/{b['id']}/approve", json={"confirm": "I approve this HOA batch"}).status_code == 409
    assert c.post(f"/api/hoa/batches/members/{mid}/review", json={"ok": True}).status_code == 200
    assert c.post(f"/api/hoa/batches/{b['id']}/approve", json={"confirm": "I approve this HOA batch"}).status_code == 200
    assert c.put("/api/hoa/switches", json={"campaign_on": True}).status_code == 400          # typed confirmation
    assert c.put("/api/hoa/switches", json={"ramp_phase": "week2"}).status_code == 400         # never ramps silently
    assert c.put("/api/hoa/switches", json={"case_study_approved": True}).status_code == 400
    assert c.patch(f"/api/hoa/associations/{api['assoc']}", json={"linear_ft": 500}).status_code == 400
    assert c.get("/api/hoa/audit").json()[0]["action"] in ("approve_batch", "patch_association")


def test_api_inbound_logged_by_a_person_suppresses(api):
    c = api["c"]
    r = c.post("/api/hoa/inbound", json={"email": "pat.tester@mgmt-one.test", "kind": "opt_out", "detail": "asked to stop"})
    assert r.status_code == 200 and r.json()["suppressed"] is True
    assert c.get("/api/hoa/suppressions").json()[0]["email_norm"] == "pat.tester@mgmt-one.test"
    d = c.get("/api/hoa/discovery").json()
    assert d["automated"] is False and "off" in d["why_off"]
