"""HOA sourcing pipeline (handoff 2026-12-25): reviewer gate, verification
job ledger, Bulko bulk API (mocked), CSV fallback, pilot minimum, kill
switch, candidate import, DNS detail, funnel. Made-up addresses only; no
network: Bulko is an httpx.MockTransport.
"""
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import hoa_models as hm
from api.auth import get_current_user
from services import hoa_bulko as bk
from services import hoa_eligibility as el
from services import hoa_outreach as ho
from services import hoa_pipeline as pl
from test_hoa_phase2 import ADMIN, OK, VA, _hoa_with_contact

LIVE = "I approve live Bulko verification"


class FakeJobs:
    """Bulko /verify/jobs as documented in openapi.yaml (read 2026-12-25)."""

    def __init__(self):
        self.calls, self.jobs, self.fail_create = [], {}, None
        self.results = {}           # email -> (status, reason, flags)
        self.status = "completed"

    def __call__(self, req: httpx.Request):
        self.calls.append((req.method, req.url.path))
        p = req.url.path
        if req.method == "POST" and p.endswith("/verify/jobs"):
            if self.fail_create == "timeout":
                raise httpx.ReadTimeout("slow", request=req)
            if self.fail_create:
                code, st = self.fail_create
                return httpx.Response(st, json={"success": False, "error": {"code": code, "message": "x"}})
            body = json.loads(req.content)
            jid = f"vj_{len(self.jobs) + 1:04d}"
            self.jobs[jid] = body
            return httpx.Response(201, json={"success": True, "job": {"id": jid, "name": body["name"], "status": "pending"}})
        if req.method == "GET" and p.endswith("/verify/jobs"):
            return httpx.Response(200, json={"success": True, "jobs": [{"id": k, "name": v["name"]} for k, v in self.jobs.items()]})
        if req.method == "GET" and "/verify/jobs/" in p and p.endswith("/results"):
            jid = p.split("/")[-2]
            rows = [{"email": e, "status": self.results.get(e, ("valid", "", []))[0],
                     "reason": self.results.get(e, ("valid", "", []))[1], "flags": self.results.get(e, ("valid", "", []))[2]}
                    for e in self.jobs[jid]["emails"]]
            return httpx.Response(200, json={"success": True, "results": rows})
        if req.method == "GET" and "/verify/jobs/" in p:
            jid = p.split("/")[-1]
            return httpx.Response(200, json={"success": True, "job": {"id": jid, "status": self.status,
                                                                       "credits_used": 2, "credits_refunded": 1}})
        return httpx.Response(404, json={"success": False, "error": {"code": "not_found", "message": "x"}})


def _api(f):
    return bk.BulkoApi("bulko_live_fullkey_test", http=httpx.MockTransport(f))


def _unchecked(db, n=2):
    out = []
    for i in range(n):
        c, _ = _hoa_with_contact(db, name=f"Oak {i} Community Association", email=f"mgr{i}@co{i}.test",
                                 contact=f"Pat Tester{i}", company=f"Mgmt {i}", valid=False)
        out.append(c)
    return out


def _approve(db, *cs):
    for c in cs:
        pl.review_contact(db, c.id, by="alan", decision="approve", reason="named manager on the official page")


def _live(db, budget=10):
    pl.set_verify_live(db, True, by="alan", confirm=LIVE)
    bk.set_approval(db, by="alan", max_checks=budget, note="test budget")


# ── Reviewer gate ────────────────────────────────────────────────────────

def test_review_is_required_before_any_mailbox_check_and_never_touches_mailbox_status(db):
    a, b = _unchecked(db)
    plan = pl.verify_plan(db)
    assert plan["ready_count"] == 0 and plan["skipped"]["awaiting_review"] == 2 and plan["provider_calls"] == 0
    with pytest.raises(pl.PipelineBlocked):
        pl.review_contact(db, a.id, by="alan", decision="approve", reason="")          # reason required
    _approve(db, a)
    pl.review_contact(db, b.id, by="alan", decision="reject", reason="resident-only inbox")
    db.refresh(a), db.refresh(b)
    assert a.mailbox_validation == "unknown" and not a.mailbox_validation_source     # status untouched
    assert "qualification_rejected" in b.eligibility_reasons_json and b.eligibility == "held"
    assert [r["contact_id"] for r in pl.verify_plan(db)["ready"]] == [a.id]
    # A later approval wins (newest decision); the reject is kept in history.
    _approve(db, b)
    assert "qualification_rejected" not in db.get(hm.HoaContact, b.id).eligibility_reasons_json
    assert db.query(hm.HoaQualificationReview).filter_by(contact_id=b.id).count() == 2


def test_routing_only_inbox_cannot_be_approved(db):
    c, _ = _hoa_with_contact(db, email="billing@mgmt-one.test", valid=False)
    with pytest.raises(pl.PipelineBlocked):
        pl.review_contact(db, c.id, by="alan", decision="approve", reason="x")


def test_old_per_address_route_also_needs_the_review(db):
    from services import hoa_discovery as disc
    a, b = _unchecked(db)
    assert disc.validation_queue(db) == []
    _approve(db, a)
    assert [c.id for c in disc.validation_queue(db)] == [a.id]


# ── Job ledger: authorize, idempotency, caps ─────────────────────────────

def test_job_is_idempotent_capped_and_calls_nobody(db):
    f = FakeJobs()
    a, b = _unchecked(db)
    _approve(db, a, b)
    with pytest.raises(pl.PipelineBlocked):
        pl.create_job(db, [a.id, b.id], by="alan", credit_cap=1)                     # cap below size
    with pytest.raises(pl.PipelineBlocked):
        pl.create_job(db, [a.id, b.id], by="alan", credit_cap=99)                    # over policy max
    j, created = pl.create_job(db, [a.id, b.id], by="alan", credit_cap=2)
    j2, created2 = pl.create_job(db, [b.id, a.id], by="alan", credit_cap=2)          # same set, other order
    assert created and not created2 and j2.id == j.id and db.query(hm.HoaVerifyJob).count() == 1
    assert pl.verify_plan(db)["ready_count"] == 0                                    # already in a job
    with pytest.raises(pl.PipelineBlocked):
        pl.create_job(db, [a.id], by="alan", credit_cap=1)                           # can't double-book
    assert f.calls == []
    assert pl.job_emails_csv(db, j.id).splitlines() == ["email", "mgr0@co0.test", "mgr1@co1.test"]


def test_unapproved_excluded_or_already_checked_contacts_cannot_join_a_job(db):
    a, b = _unchecked(db)
    c, _ = _hoa_with_contact(db, name="Valid One HOA", email="done@co9.test", valid=True)
    _approve(db, b, c)
    for cid in (a.id, c.id):                                       # no review / already has a result
        with pytest.raises(pl.PipelineBlocked):
            pl.create_job(db, [cid], by="alan", credit_cap=1)


# ── Submit (live, mocked Bulko) ──────────────────────────────────────────

def test_submit_needs_live_flag_key_and_budget_and_charges_before_the_call(db):
    f = FakeJobs()
    a, b = _unchecked(db)
    _approve(db, a, b)
    j, _ = pl.create_job(db, [a.id, b.id], by="alan", credit_cap=2)
    with pytest.raises(pl.PipelineBlocked):
        pl.submit_job(db, j.id, _api(f), by="alan")                                  # live off
    with pytest.raises(pl.PipelineBlocked):
        pl.set_verify_live(db, True, by="alan", confirm="yes")                       # typed words required
    pl.set_verify_live(db, True, by="alan", confirm=LIVE)
    with pytest.raises(pl.PipelineBlocked):
        pl.submit_job(db, j.id, _api(f), by="alan")                                  # no written budget
    with pytest.raises(pl.PipelineBlocked):
        pl.submit_job(db, j.id, bk.BulkoApi(""), by="alan")                          # no key
    assert f.calls == []
    bk.set_approval(db, by="alan", max_checks=2, note="t")
    j = pl.submit_job(db, j.id, _api(f), by="alan")
    assert j.status == "submitted" and j.provider_job_id == "vj_0001" and j.credits_charged == 2
    assert bk.approval(db)["remaining"] == 0
    assert f.jobs["vj_0001"]["name"] == f"sterling-{j.id}"
    with pytest.raises(pl.PipelineBlocked):
        pl.submit_job(db, j.id, _api(f), by="alan")                                  # at most once
    assert [c for c in f.calls if c[0] == "POST"] == [("POST", "/api/v1/verify/jobs")]


def test_timeout_is_uncertain_never_resubmitted_and_reconciled_by_name(db):
    f = FakeJobs()
    (a,) = _unchecked(db, 1)
    _approve(db, a)
    _live(db)
    j, _ = pl.create_job(db, [a.id], by="alan", credit_cap=1)
    f.fail_create = "timeout"
    j = pl.submit_job(db, j.id, _api(f), by="alan")
    assert j.status == "uncertain" and j.credits_charged == 1 and bk.approval(db)["used"] == 1
    with pytest.raises(pl.PipelineBlocked):
        pl.submit_job(db, j.id, _api(f), by="alan")                                  # never resubmitted
    assert pl.reconcile_job(db, j.id, _api(f), by="alan").status == "uncertain"      # not at Bulko: held
    f.jobs["vj_0042"] = {"name": f"sterling-{j.id}", "emails": [a.email_norm]}       # it did arrive
    j = pl.reconcile_job(db, j.id, _api(f), by="alan")
    assert j.status == "submitted" and j.provider_job_id == "vj_0042"
    assert len([c for c in f.calls if c[0] == "POST"]) == 1


def test_documented_refusal_fails_and_still_counts(db):
    f = FakeJobs()
    (a,) = _unchecked(db, 1)
    _approve(db, a)
    _live(db, budget=5)
    j, _ = pl.create_job(db, [a.id], by="alan", credit_cap=1)
    f.fail_create = ("insufficient_credits", 402)
    j = pl.submit_job(db, j.id, _api(f), by="alan")
    assert j.status == "failed" and j.last_error == "insufficient_credits"
    assert bk.approval(db)["used"] == 1                                              # every submission counts


# ── Poll + apply ─────────────────────────────────────────────────────────

def test_results_apply_once_with_the_agreed_mapping(db):
    f = FakeJobs()
    cs = _unchecked(db, 5)
    _approve(db, *cs)
    _live(db)
    f.results = {cs[0].email_norm: ("valid", "", []), cs[1].email_norm: ("accept_all", "accept-all", []),
                 cs[2].email_norm: ("unknown", "mail server blocked the check", []),
                 cs[3].email_norm: ("invalid", "no mailbox", []), cs[4].email_norm: ("greylisted_new", "", [])}
    j, _ = pl.create_job(db, [c.id for c in cs], by="alan", credit_cap=5)
    pl.submit_job(db, j.id, _api(f), by="alan")
    f.status = "running"
    assert pl.poll_job(db, j.id, _api(f), by="alan")["provider_status"] == "running"
    f.status = "completed"
    out = pl.poll_job(db, j.id, _api(f), by="alan")
    assert out["result"] == "applied" and out["applied"] == 5 and out["unsupported"] == [cs[4].email_norm]
    got = {c.email_norm: db.get(hm.HoaContact, c.id) for c in cs}
    assert got[cs[0].email_norm].mailbox_validation == "valid"
    assert got[cs[1].email_norm].mailbox_validation == "catch_all" and got[cs[1].email_norm].eligibility == "held"
    assert got[cs[2].email_norm].mailbox_validation == "unknown" and got[cs[2].email_norm].eligibility == "held"
    assert got[cs[3].email_norm].eligibility == "excluded"
    assert got[cs[4].email_norm].mailbox_validation == "unknown"                     # unsupported: held, never valid
    assert all(c.mailbox_validation_source == "bulko-api vj_0001" for c in got.values())
    assert pl.verify_plan(db)["ready_count"] == 0                                    # unknowns never re-queued
    j = db.get(hm.HoaVerifyJob, j.id)
    assert j.status == "applied" and j.credits_charged == 5 and j.credits_refunded >= 1
    assert pl.apply_results(db, j.id, [], by="alan")["result"] == "duplicate"        # replay: no-op
    assert db.query(hm.HoaEnrollment).count() == 0                                   # valid never enrolls


# ── Dashboard CSV fallback ───────────────────────────────────────────────

def test_csv_fallback_checks_membership_and_applies_once(db):
    a, b = _unchecked(db)
    _approve(db, a, b)
    j, _ = pl.create_job(db, [a.id, b.id], by="alan", credit_cap=2)
    with pytest.raises(pl.PipelineBlocked):
        pl.mark_manual_submitted(db, j.id, by="alan", provider_job_id="12345")       # needs a vj_ id
    # A Bulko job already imported by the old scripts can't be reused.
    x, _ = _hoa_with_contact(db, name="Old HOA", email="old@co8.test", valid=False)
    x.mailbox_validation_source = "bulko-dashboard vj_old1"
    db.commit()
    with pytest.raises(pl.PipelineBlocked):
        pl.mark_manual_submitted(db, j.id, by="alan", provider_job_id="vj_old1")
    pl.mark_manual_submitted(db, j.id, by="alan", provider_job_id="vj_new1")
    extra = "\ufeffemail,bulko_status,bulko_score,bulko_reason,bulko_flags\nmgr0@co0.test,valid,90,,\nnot.member@x.test,valid,90,,\n"
    with pytest.raises(pl.PipelineBlocked):
        pl.import_results_csv(db, j.id, extra, by="alan")                            # extra + missing: held
    assert db.get(hm.HoaContact, a.id).mailbox_validation == "unknown"               # nothing written
    good = "\ufeffemail,bulko_status,bulko_score,bulko_reason,bulko_flags\nMGR0@co0.test,valid,90,,\nmgr1@co1.test,accept_all,50,,\n"
    out = pl.import_results_csv(db, j.id, good, by="alan")
    assert out["applied"] == 2 and db.get(hm.HoaContact, a.id).mailbox_validation_source == "bulko-dashboard vj_new1"
    assert pl.import_results_csv(db, j.id, good, by="alan")["result"] == "duplicate"


# ── Freshness ────────────────────────────────────────────────────────────

def test_stale_positive_result_is_held_and_can_only_be_rechecked_by_an_approved_job(db):
    c, _ = _hoa_with_contact(db)
    assert c.eligibility == "eligible"
    c.mailbox_validated_at = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
    db.commit()
    el.screen_all(db, domain_checker=OK)
    c = db.get(hm.HoaContact, c.id)
    assert c.eligibility == "held" and "mailbox_check_stale" in c.eligibility_reasons_json
    assert [s["contact_id"] for s in pl.verify_plan(db)["stale_positive_results"]] == [c.id]
    with pytest.raises(pl.PipelineBlocked):
        pl.create_job(db, [c.id], by="alan", credit_cap=1, reverify_ids=[c.id])       # needs a review
    _approve(db, c)
    j, created = pl.create_job(db, [c.id], by="alan", credit_cap=1, reverify_ids=[c.id])
    assert created and j.status == "authorized"


# ── Eligibility can't be reached sideways ────────────────────────────────

def test_valid_mailbox_alone_never_makes_a_contact_eligible(db):
    c, _ = _hoa_with_contact(db, email="info@mgmt-one.test", contact="")           # valid mailbox
    c.role = "Office"                                                                # a plain shared inbox
    db.commit()
    el.screen_all(db, domain_checker=OK)
    c = db.get(hm.HoaContact, c.id)
    assert c.eligibility == "held" and "shared_inbox_needs_reason" in c.eligibility_reasons_json
    c.source_type, c.corroborated_url = "public_secondary_source_review_required", ""
    c.evidence_json = json.dumps([{"source_type": "public_secondary_source_review_required"}])   # only a secondary source
    c.generic_override_reason = "x"
    db.commit()
    el.screen_all(db, domain_checker=OK)
    c = db.get(hm.HoaContact, c.id)
    assert c.eligibility != "eligible" and "source_needs_corroboration" in c.eligibility_reasons_json
    for state in ("catch_all", "unknown"):
        c.source_type, c.evidence_json, c.mailbox_validation = "official_website", "[]", state
        db.commit()
        el.screen_all(db, domain_checker=OK)
        assert db.get(hm.HoaContact, c.id).eligibility == "held"


# ── Pilot minimum, kill switch ───────────────────────────────────────────

def test_pilot_minimum_of_ten_blocks_approval_until_a_typed_audited_change(db):
    c, _ = _hoa_with_contact(db)
    assert pl.pilot_minimum(db) == 10 and ho.pilot_preview(db)["enough_for_pilot"] is False
    b = ho.build_batch(db, "pilot", by="alan")
    for m in db.query(hm.HoaBatchMember).filter_by(batch_id=b.id):
        ho.review_member(db, m.id, by="alan", ok=True)
    with pytest.raises(ho.Blocked) as e:
        ho.approve_batch(db, b.id, by="alan")
    assert "at least 10" in str(e.value.reasons)
    with pytest.raises(pl.PipelineBlocked):
        pl.set_pilot_minimum(db, 1, by="alan", confirm="ok")
    want = "I approve a pilot minimum of 1 contacts"
    with pytest.raises(pl.PipelineBlocked) as e:
        pl.set_pilot_minimum(db, 1, by="alan", confirm=want, note="test")          # launch tests not recorded
    assert "controlled email tests" in str(e.value)
    assert pl.pilot_minimum_readiness(db)["can_lower"] is False
    from services.hoa_transport import READINESS_ITEMS
    db.add(pl.SystemConfig(key="hoa_provider_readiness", updated_at="x",
                           value=json.dumps({k: "alan 2026-12-28: passed" for k in READINESS_ITEMS})))
    db.commit()
    with pytest.raises(pl.PipelineBlocked):
        pl.set_pilot_minimum(db, 1, by="alan", confirm=want, note="")               # needs a written why
    pl.set_pilot_minimum(db, 1, by="alan", confirm=want, note="owner tests passed 12/28")
    assert db.query(hm.HoaAuditLog).filter_by(action="pilot_minimum").count() == 1
    assert ho.approve_batch(db, b.id, by="alan").status == "approved"
    with pytest.raises(ho.Blocked):
        ho.approve_batch(db, b.id, by="alan")                                       # approved once only


def test_kill_switch_stops_jobs_and_imports(db):
    f = FakeJobs()
    (a,) = _unchecked(db, 1)
    _approve(db, a)
    _live(db)
    j, _ = pl.create_job(db, [a.id], by="alan", credit_cap=1)
    with pytest.raises(pl.PipelineBlocked):
        pl.set_kill(db, True, by="alan")                                             # needs a reason
    pl.set_kill(db, True, by="alan", reason="test")
    with pytest.raises(pl.PipelineBlocked):
        pl.submit_job(db, j.id, _api(f), by="alan")
    with pytest.raises(pl.PipelineBlocked):
        pl.import_candidates(db, [], by="alan", apply=True)
    assert f.calls == [] and pl.scheduled_tick(db, _api(f))["ran"] is False
    pl.set_kill(db, False, by="alan")
    assert pl.submit_job(db, j.id, _api(f), by="alan").status == "submitted"


def test_scheduler_is_off_by_default_and_never_submits(db):
    f = FakeJobs()
    (a,) = _unchecked(db, 1)
    _approve(db, a)
    _live(db)
    pl.create_job(db, [a.id], by="alan", credit_cap=1)
    assert pl.scheduled_tick(db, _api(f))["ran"] is False                            # auto_poll off
    pl.set_policy(db, {"auto_poll": True}, by="alan")
    out = pl.scheduled_tick(db, _api(f))
    assert out["ran"] and out["polled"] == 0 and f.calls == []                       # authorized job untouched


# ── Candidate import ─────────────────────────────────────────────────────

EVID = {"source_url": "https://example-mgmt.test/contact", "source_kind": "published_business_contact_page",
        "retrieved_at": "2026-12-25", "inquiry_evidence": "Community manager listed for vendor questions",
        "evidence_excerpt": "Cypress office", "geography": "Cypress, TX"}


def test_candidate_import_dry_run_writes_nothing_and_explains_each_row(db):
    existing, _ = _hoa_with_contact(db, email="pat.tester@mgmt-one.test", valid=False)
    before = (db.query(hm.HoaContact).count(), db.query(hm.HoaAuditLog).count())
    rows = [
        {**EVID, "email": "New.Manager@Example-Mgmt.test", "name": "New Manager", "role": "Community Manager", "company": "Example Mgmt"},
        {**EVID, "email": "ap@example-mgmt.test", "role": "Accounts", "inquiry_evidence": "Send invoices here"},
        {**EVID, "email": "billing@example-mgmt.test"},
        {**EVID, "email": "x@example-mgmt.test", "source_url": ""},
        {**EVID, "email": "pat.tester@mgmt-one.test"},
        {**EVID, "email": "someone@mgmt-one.test", "company": "Totally Different Co"},
        {**EVID, "email": "far@away-mgmt.test", "geography": "Dallas", "evidence_excerpt": "Dallas office"},
        {**EVID, "email": "new.manager@example-mgmt.test"},
    ]
    out = pl.import_candidates(db, rows, by="alan")
    dec = [d["decision"] for d in out["decisions"]]
    assert dec == ["import", "reject", "reject", "hold", "add_evidence", "hold", "hold", "skip"]
    assert out["dry_run"] and out["writes"] == 0
    assert (db.query(hm.HoaContact).count(), db.query(hm.HoaAuditLog).count()) == before


def test_candidate_import_apply_is_repeatable_and_new_contacts_wait_for_review(db):
    existing, _ = _hoa_with_contact(db, email="pat.tester@mgmt-one.test", valid=False)
    existing.mailbox_validation, existing.mailbox_validation_source = "unknown", "bulko-dashboard vj_x"
    db.commit()
    rows = [{**EVID, "email": "new.manager@example-mgmt.test", "name": "New Manager", "role": "Community Manager",
             "company": "Example Mgmt"}, {**EVID, "email": "pat.tester@mgmt-one.test"}]
    pl.import_candidates(db, rows, by="alan", apply=True)
    n = db.query(hm.HoaContact).count()
    pl.import_candidates(db, rows, by="alan", apply=True)                            # again: no new contacts
    assert db.query(hm.HoaContact).count() == n
    new = db.query(hm.HoaContact).filter_by(email_norm="new.manager@example-mgmt.test").one()
    assert new.org_id and db.get(hm.HoaMgmtOrg, new.org_id).name == "Example Mgmt"
    assert new.eligibility == "held" and pl.verify_plan(db)["ready_count"] == 0       # waits for review
    ex = db.get(hm.HoaContact, existing.id)
    assert ex.mailbox_validation_source == "bulko-dashboard vj_x"                     # prior result kept
    assert len(json.loads(ex.evidence_json)) >= 2                                     # evidence retained


# ── DNS detail ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("answers,want", [
    ({"MX": ("NOERROR", ["10 mx.example.test."])}, "mx_ok"),
    ({"MX": ("NOERROR", ["0 ."])}, "null_mx"),
    ({"MX": ("NXDOMAIN", [])}, "nxdomain"),
    ({"MX": ("SERVFAIL", [])}, "temp_error"),
    ({"MX": ("NOERROR", []), "A": ("NOERROR", ["192.0.2.1"])}, "implicit_mx"),
    ({"MX": ("NOERROR", []), "A": ("NOERROR", []), "AAAA": ("NOERROR", [])}, "no_mail_route"),
    ({"MX": None}, "temp_error"),
])
def test_dns_detail_separates_the_cases(answers, want):
    got = el.dns_detail("example.test", query=lambda rtype, d: answers.get(rtype, ("NOERROR", [])))
    assert got == want
    assert el.DNS_TO_DOMAIN_CHECK[got] in ("mx_ok", "no_mx", "error")


# ── Overview + routes ────────────────────────────────────────────────────

def test_overview_says_why_and_everything_is_off(db):
    a, b = _unchecked(db)
    c, _ = _hoa_with_contact(db, name="Ready HOA", email="ready.manager@co7.test", contact="Ready Manager",
                             company="Mgmt 7")
    ov = pl.overview(db)
    assert ov["funnel"]["discovered"] == 3 and ov["funnel"]["fully_eligible"] == 1
    assert ov["exceptions"]["awaiting_review"] == 2
    assert ov["pilot"] == {"would_pick": 1, "minimum": 10, "meets_minimum": False}
    fl = ov["flags"]
    assert not fl["campaign_on"] and not fl["sender_on"] and fl["dry_run"] and not fl["verify_live"] \
        and not fl["auto_poll"] and not fl["auto_enroll"] and not fl["discovery_live"]
    row = next(r for r in ov["contacts"] if r["contact_id"] == a.id)
    assert row["reason_text"] and "awaiting_review" in row["exceptions"]


def test_sourcing_routes_are_admin_only(db):
    import api.hoa as api_hoa
    app = FastAPI()
    app.include_router(api_hoa.router, prefix="/api")
    who = {"u": VA}
    app.dependency_overrides[get_current_user] = lambda: who["u"]
    cl = TestClient(app)
    assert cl.get("/api/hoa/sourcing").status_code == 403
    assert cl.post("/api/hoa/sourcing/verify-live", json={"on": True, "confirm": LIVE}).status_code == 403
    who["u"] = ADMIN
    assert cl.get("/api/hoa/sourcing").status_code == 200
    assert cl.post("/api/hoa/sourcing/verify-live", json={"on": True, "confirm": "no"}).status_code == 409
    assert cl.post("/api/hoa/validation/run").status_code == 409                     # live off: old route refused too


# ── Caps can't be bypassed (retries, resets, older code) ─────────────────

def test_cap_survives_retries_resets_and_a_rollback_to_older_code(db):
    f = FakeJobs()
    cs = _unchecked(db, 3)
    _approve(db, *cs)
    _live(db, budget=2)
    j, _ = pl.create_job(db, [cs[0].id, cs[1].id], by="alan", credit_cap=2)
    f.fail_create = ("rate_limited", 429)
    assert pl.submit_job(db, j.id, _api(f), by="alan").status == "failed"           # refused: still counted
    with pytest.raises(pl.PipelineBlocked):
        pl.submit_job(db, j.id, _api(f), by="alan")                                  # a retry is refused
    assert bk.approval(db)["remaining"] == 0
    # Someone edits the counter back to 0: the job ledger is the floor.
    row = db.get(pl.SystemConfig, bk.APPROVAL_KEY)
    d = json.loads(row.value); d["used"] = 0; row.value = json.dumps(d); db.commit()
    assert bk.approval(db)["used"] == 2 and bk.approval(db)["remaining"] == 0
    # A new approval raises the cap but never resets what was used.
    assert bk.set_approval(db, by="alan", max_checks=3, note="more")["remaining"] == 1
    j2, _ = pl.create_job(db, [cs[2].id], by="alan", credit_cap=1)
    f.fail_create = None
    assert pl.submit_job(db, j2.id, _api(f), by="alan").status == "submitted"
    j3, _ = pl.create_job(db, [cs[0].id, cs[1].id], by="alan", credit_cap=2)          # same set as the failed job
    assert j3.id == j.id and j3.status == "failed"                                   # no second job for it
    # Code from before this change reads the OLD key: it finds a zero budget.
    legacy = json.loads(db.get(pl.SystemConfig, bk.LEGACY_APPROVAL_KEY).value)
    assert legacy["max_checks"] == 0 and not legacy["approved_by"]
    assert len([c for c in f.calls if c[0] == "POST"]) == 2


def test_old_one_at_a_time_checker_cannot_overspend(db):
    f = FakeJobs()
    cs = _unchecked(db, 3)
    _approve(db, *cs)
    bk.set_approval(db, by="alan", max_checks=1, note="one")
    v = bk.BulkoVerifier(db, bk.BulkoApi("bulko_live_x", http=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"success": True, "result": {"status": "unknown"}}))))
    from services import hoa_discovery as disc
    out = disc.validate_pending(db, v, limit=10, by="alan")
    assert out["checked"] + out["skipped"] == 1 and bk.approval(db)["remaining"] == 0
    with pytest.raises(bk.VerifierStop):
        v.check("another@co.test")


def test_stop_button_blocks_every_submission_path(db):
    f = FakeJobs()
    cs = _unchecked(db, 3)
    _approve(db, *cs)
    _live(db)
    j, _ = pl.create_job(db, [cs[0].id], by="alan", credit_cap=1)
    j2, _ = pl.create_job(db, [cs[1].id], by="alan", credit_cap=1)
    pl.set_kill(db, True, by="alan", reason="stop")
    with pytest.raises(pl.PipelineBlocked):
        pl.create_job(db, [cs[2].id], by="alan", credit_cap=1)                       # new job
    with pytest.raises(pl.PipelineBlocked):
        pl.submit_job(db, j.id, _api(f), by="alan")                                  # API submission
    with pytest.raises(pl.PipelineBlocked):
        pl.mark_manual_submitted(db, j2.id, by="alan", provider_job_id="vj_manual")   # dashboard upload record
    from services import hoa_discovery as disc
    v = bk.BulkoVerifier(db, _api(f))
    assert disc.validate_pending(db, v, limit=5, by="alan")["ran"] is False          # old one-at-a-time path
    assert f.calls == [] and bk.approval(db)["used"] == 0
    assert {db.get(hm.HoaVerifyJob, x.id).status for x in (j, j2)} == {"authorized"}
    # The outreach pause stops it too.
    pl.set_kill(db, False, by="alan")
    ho.set_cfg(db, ho.PAUSE_REASON, "complaint")
    with pytest.raises(pl.PipelineBlocked):
        pl.submit_job(db, j.id, _api(f), by="alan")
