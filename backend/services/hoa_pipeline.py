"""HOA contact sourcing pipeline (handoff 2026-12-25).

    discovery -> source evidence -> normalize/dedupe -> reviewer qualification
    -> free DNS check -> verification job (ledger) -> Bulko -> eligible or
    exception queue -> owner-approved pilot -> enrollment gate

This module adds the parts that were manual scripts before:
  * a candidate import with a no-write dry run (dedupe + evidence rules),
  * a reviewer decision per contact, stored apart from mailbox status,
  * a verification-job ledger: fixed member list, idempotency key, credit
    cap, submitted at most once, results applied at most once, every
    submitted address counted (refunds noted, never subtracted),
  * the Bulko bulk API (POST /verify/jobs) behind a live flag that starts
    OFF, plus the dashboard-CSV path as the controlled fallback,
  * a funnel + exception view that says why each contact is where it is,
  * the pilot minimum (default 10) with an audited, typed override,
  * a pipeline kill switch.

Live switches here all start OFF:
  hoa_verify_live      provider calls for verification (POST/GET /verify/jobs)
  hoa_pipeline_kill    stops verification submissions and discovery runs
  policy.auto_poll     the worker polls submitted jobs (never submits)
Nothing here sends email, enrolls anyone, or buys credits.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import uuid
from collections import Counter
from datetime import datetime, timezone

from database import SystemConfig
from hoa_models import (
    HoaBatch, HoaBatchMember, HoaContact, HoaDiscoveryEvidence, HoaEnrollment, HoaMgmtOrg,
    HoaQualificationReview, HoaVerifyJob, HoaVerifyMember,
)
from services import hoa_eligibility as el
from services.hoa_eligibility import audit, now_iso

POLICY_KEY = "hoa_pipeline_policy"
VERIFY_LIVE_KEY = "hoa_verify_live"
KILL_KEY = "hoa_pipeline_kill"
PILOT_MIN_KEY = "hoa_pilot_minimum"
DEFAULT_PILOT_MIN = 10
POLICY_DEFAULTS = {
    "geography": ["houston", "cypress", "katy", "the woodlands", "woodlands", "magnolia", "kingwood", "spring",
                  "tomball", "humble", "conroe", "sugar land", "richmond", "fulshear", "pearland", "league city",
                  "friendswood", "missouri city", "porter", "montgomery", "harris", "fort bend", "waller"],
    "source_fresh_days": 180,       # evidence older than this goes to the exception queue
    "verify_fresh_days": 30,        # a positive mailbox result older than this is stale (held)
    "max_job_size": 25,             # addresses per verification job
    "max_credit_cap": 25,           # the most credits one job may be authorized for
    "auto_poll": False,             # worker polls SUBMITTED jobs only; never submits
}
OPEN_JOB = ("authorized", "submitting", "submitted", "uncertain", "completed")
SUBMITTED_OR_LATER = ("submitting", "submitted", "uncertain", "completed", "applied", "failed")
REVIEW_DECISIONS = ("approve", "reject", "defer")
PAYMENT_WORDS = ("invoice", "invoices", "payment", "payments", "billing", "accounts payable", "remit", "ach ")
# Bulko result -> our mailbox_validation (see services/hoa_bulko.py STATUS_MAP)
RESULT_MAP = {"valid": "valid", "invalid": "invalid", "accept_all": "catch_all", "catch_all": "catch_all",
              "accept-all": "catch_all", "unknown": "unknown"}


class PipelineBlocked(Exception):
    def __init__(self, reasons: list[str] | str):
        self.reasons = [reasons] if isinstance(reasons, str) else list(reasons)
        super().__init__("; ".join(self.reasons))


# ── Config ───────────────────────────────────────────────────────────────

def _get(db, key: str) -> str:
    row = db.get(SystemConfig, key)
    return row.value if row is not None and row.value is not None else ""


def _set(db, key: str, value: str) -> None:
    row = db.get(SystemConfig, key)
    if row is None:
        db.add(SystemConfig(key=key, value=value, updated_at=now_iso()))
    else:
        row.value, row.updated_at = value, now_iso()


def policy(db) -> dict:
    try:
        saved = json.loads(_get(db, POLICY_KEY) or "{}")
    except ValueError:
        saved = {}
    out = dict(POLICY_DEFAULTS)
    out.update({k: v for k, v in (saved or {}).items() if k in POLICY_DEFAULTS})
    return out


def set_policy(db, changes: dict, *, by: str) -> dict:
    bad = [k for k in changes if k not in POLICY_DEFAULTS]
    if bad:
        raise PipelineBlocked(f"unknown policy keys: {', '.join(bad)}")
    cur = policy(db)
    for k in ("source_fresh_days", "verify_fresh_days", "max_job_size", "max_credit_cap"):
        if k in changes and int(changes[k]) <= 0:
            raise PipelineBlocked(f"{k} must be positive")
    if int(changes.get("max_job_size", cur["max_job_size"])) > 500:
        raise PipelineBlocked("max_job_size is capped at 500")
    cur.update(changes)
    _set(db, POLICY_KEY, json.dumps(cur))
    audit(db, by, "pipeline_policy", "", **changes)
    db.commit()
    return cur


def verify_live(db) -> bool:
    return _get(db, VERIFY_LIVE_KEY) == "1"


def halted(db) -> str:
    """'' or why the pipeline is stopped (kill switch or the outreach pause)."""
    from services.hoa_outreach import PAUSE_REASON
    if _get(db, KILL_KEY) == "1":
        return "pipeline kill switch is on"
    if _get(db, PAUSE_REASON):
        return "HOA outreach is paused"
    return ""


def set_kill(db, on: bool, *, by: str, reason: str = "") -> dict:
    if on and not (reason or "").strip():
        raise PipelineBlocked("say why the pipeline is being stopped")
    _set(db, KILL_KEY, "1" if on else "0")
    audit(db, by, "pipeline_kill_" + ("on" if on else "off"), "", reason=reason[:200])
    db.commit()
    return {"kill": on}


def set_verify_live(db, on: bool, *, by: str, confirm: str = "") -> dict:
    """Live provider calls need Alan's typed approval, every time it is turned on."""
    if on and confirm.strip() != "I approve live Bulko verification":
        raise PipelineBlocked('type "I approve live Bulko verification" to turn live verification on')
    _set(db, VERIFY_LIVE_KEY, "1" if on else "0")
    audit(db, by, "verify_live_" + ("on" if on else "off"), "")
    db.commit()
    return {"verify_live": on}


def pilot_minimum(db) -> int:
    v = _get(db, PILOT_MIN_KEY)
    try:
        return max(1, int(json.loads(v)["value"])) if v else DEFAULT_PILOT_MIN
    except (ValueError, KeyError, TypeError):
        return DEFAULT_PILOT_MIN


def pilot_minimum_readiness(db) -> dict:
    """What lowering the minimum below 10 still needs: every launch check
    recorded (the controlled owner-email tests prove DKIM over the
    unsubscribe headers, a matched reply and the unsubscribe link). Free."""
    from services.hoa_transport import readiness
    r = readiness(db)
    return {"can_lower": not r["items_missing"], "launch_checks_missing": r["items_missing"],
            "current_minimum": pilot_minimum(db), "default_minimum": DEFAULT_PILOT_MIN}


def set_pilot_minimum(db, value: int, *, by: str, confirm: str, note: str = "") -> dict:
    """The only way to lower (or restore) the pilot minimum: an admin types
    the exact sentence; the change is audited. There is no default override.
    Going below 10 (e.g. the six-contact pilot) also needs every launch check
    recorded first, i.e. the controlled owner-email tests passed."""
    value = int(value)
    if value < 1 or value > 15:
        raise PipelineBlocked("the pilot minimum must be between 1 and 15")
    if value < DEFAULT_PILOT_MIN:
        miss = pilot_minimum_readiness(db)["launch_checks_missing"]
        if miss:
            raise PipelineBlocked("a pilot below 10 needs the controlled email tests recorded first: " + ", ".join(miss))
        if not (note or "").strip():
            raise PipelineBlocked("say why (e.g. which test results support a smaller pilot)")
    want = f"I approve a pilot minimum of {value} contacts"
    if (confirm or "").strip() != want:
        raise PipelineBlocked(f'type "{want}" to change the pilot minimum')
    before = pilot_minimum(db)
    _set(db, PILOT_MIN_KEY, json.dumps({"value": value, "by": by, "at": now_iso(), "note": note[:300]}))
    audit(db, by, "pilot_minimum", "", before=before, after=value, note=note[:200])
    db.commit()
    return {"pilot_minimum": value, "before": before}


# ── Reviewer qualification ───────────────────────────────────────────────

def latest_reviews(db) -> dict[str, HoaQualificationReview]:
    out: dict[str, HoaQualificationReview] = {}
    for r in db.query(HoaQualificationReview).order_by(HoaQualificationReview.at).all():
        out[r.contact_id] = r
    return out


def review_contact(db, contact_id: str, *, by: str, decision: str, reason: str, inbox_reason: str = "",
                   source_url: str = "", source_checked_at: str = "") -> dict:
    """approve | reject | defer, always with a written reason. An approval of
    a shared inbox may carry the written inbox reason (the same field the
    contact page edits). Never touches mailbox status."""
    if decision not in REVIEW_DECISIONS:
        raise PipelineBlocked("decision must be approve, reject or defer")
    if not (reason or "").strip():
        raise PipelineBlocked("a written reason is required")
    c = db.get(HoaContact, contact_id)
    if c is None:
        raise PipelineBlocked("no such contact")
    if decision == "approve":
        if not db.query(HoaDiscoveryEvidence).filter(HoaDiscoveryEvidence.contact_id == c.id).first() \
                and el.source_use(c) not in ("official_current", "corroborated", "verified_by_person"):
            raise PipelineBlocked("approve needs a current official source on file first")
        if el.channel_purpose(c) == "routing_only":
            raise PipelineBlocked("a routing-only inbox cannot be approved")
    ts = now_iso()
    db.add(HoaQualificationReview(id=str(uuid.uuid4()), contact_id=c.id, decision=decision, reason=reason.strip()[:500],
                                  source_url=source_url, source_checked_at=source_checked_at, by=by, at=ts))
    audit(db, by, "qualification_review", c.id, decision=decision, reason=reason[:200], source_url=source_url)
    if decision == "approve" and inbox_reason.strip() and el.channel_purpose(c) == "shared_inbox":
        c.generic_override_reason, c.updated_at = inbox_reason.strip()[:500], ts
        audit(db, by, "patch_contact", c.id, generic_override_reason=inbox_reason.strip()[:200])
    db.flush()
    el.rescreen(db, [c.id], by=by)
    db.commit()
    db.refresh(c)
    return {"contact_id": c.id, "decision": decision, "eligibility": c.eligibility,
            "reasons": el._j(c.eligibility_reasons_json, [])}


# ── Verification queue ───────────────────────────────────────────────────

def _jobbed(db) -> dict[str, str]:
    """contact_id -> status of a job that already holds it (open or done)."""
    out = {}
    jobs = {j.id: j.status for j in db.query(HoaVerifyJob).filter(HoaVerifyJob.status != "cancelled")}
    for m in db.query(HoaVerifyMember).all():
        if m.job_id in jobs:
            out[m.contact_id] = jobs[m.job_id]
    return out


def _verify_skip(c: HoaContact, review: HoaQualificationReview | None, jobbed: dict) -> str:
    from services.hoa_discovery import _check_skip
    if not c.email_norm:
        return "no_email"
    why = _check_skip(c)
    if why:
        return why
    if c.mailbox_validation_source or (c.mailbox_validation or "unknown") not in ("", "unknown"):
        return "already_checked"           # incl. unknown/accept-all: never re-checked automatically
    if c.id in jobbed:
        return "already_in_a_job"
    if (c.domain_check or "") != "mx_ok":
        return "domain_not_ok"
    if el.source_use(c) not in ("official_current", "corroborated", "verified_by_person"):
        return "source_not_qualified"
    if review is None or review.decision != "approve":
        return "awaiting_review" if review is None or review.decision == "defer" else "rejected_by_reviewer"
    other = [r for r in el._j(c.eligibility_reasons_json, []) if r != "mailbox_not_validated"]
    if other:
        return "other_hold:" + other[0]
    return ""


def verify_plan(db) -> dict:
    """Free preview: who an approved job could check, who is left out and
    why, and the most credits it could use. Calls no provider."""
    reviews, jobbed = latest_reviews(db), _jobbed(db)
    pol = policy(db)
    ready, skipped, stale = [], Counter(), []
    for c in db.query(HoaContact).order_by(HoaContact.created_at, HoaContact.id).all():
        if (c.mailbox_validation == "valid" and c.mailbox_validated_at
                and el._stale(c.mailbox_validated_at, int(pol["verify_fresh_days"]))):
            stale.append({"contact_id": c.id, "email": c.email_norm, "checked_at": c.mailbox_validated_at})
        why = _verify_skip(c, reviews.get(c.id), jobbed)
        if why:
            skipped[why.split(":")[0]] += 1
        else:
            ready.append({"contact_id": c.id, "email": c.email_norm, "org_id": c.org_id})
    emails = sorted({r["email"] for r in ready})
    return {"ready": ready, "ready_count": len(ready), "max_credits": len(emails), "skipped": dict(skipped),
            "stale_positive_results": stale, "max_job_size": pol["max_job_size"],
            "verify_live": verify_live(db), "halted": halted(db), "provider_calls": 0}


def _idem_key(emails: list[str]) -> str:
    return hashlib.sha256("\n".join(sorted(emails)).encode()).hexdigest()


def create_job(db, contact_ids: list[str], *, by: str, credit_cap: int, note: str = "",
               reverify_ids: list[str] | None = None) -> tuple[HoaVerifyJob, bool]:
    """Authorize one verification job for exactly these contacts. Returns
    (job, created). The same address set again returns the existing job
    (no second job, no second charge). Calls no provider."""
    if halted(db):
        raise PipelineBlocked(halted(db))
    pol = policy(db)
    ids = list(dict.fromkeys(contact_ids or []))
    reverify = set(reverify_ids or [])
    if not ids:
        raise PipelineBlocked("no contacts given")
    if len(ids) > int(pol["max_job_size"]):
        raise PipelineBlocked(f"a job is at most {pol['max_job_size']} addresses")
    pre = [db.get(HoaContact, cid) for cid in ids]
    if all(c is not None and c.email_norm for c in pre):
        existing = db.query(HoaVerifyJob).filter(HoaVerifyJob.idem_key == _idem_key([c.email_norm for c in pre])).first()
        if existing is not None:
            return existing, False                     # same address set again: the same job, no second charge
    reviews, jobbed = latest_reviews(db), _jobbed(db)
    rows, problems = [], []
    for cid in ids:
        c = db.get(HoaContact, cid)
        if c is None:
            problems.append(f"{cid}: no such contact")
            continue
        if cid in reverify:
            ok = (c.mailbox_validation == "valid" and el._stale(c.mailbox_validated_at, int(pol["verify_fresh_days"]))
                  and cid not in {k for k, v in jobbed.items() if v in OPEN_JOB})
            if not ok:
                problems.append(f"{c.email_norm}: re-check is only for a stale positive result not already in a job")
            r = reviews.get(cid)
            if r is None or r.decision != "approve":
                problems.append(f"{c.email_norm}: needs a reviewer approval")
        else:
            why = _verify_skip(c, reviews.get(cid), jobbed)
            if why:
                problems.append(f"{c.email_norm}: {why}")
        rows.append(c)
    if problems:
        # A twin request may have committed the identical job a moment ago:
        # then this is that job, not an error.
        if rows and len(rows) == len(ids):
            twin = db.query(HoaVerifyJob).filter(HoaVerifyJob.idem_key == _idem_key([c.email_norm for c in rows])).first()
            if twin is not None:
                return twin, False
        raise PipelineBlocked(problems)
    emails = [c.email_norm for c in rows]
    if len(set(emails)) != len(emails):
        raise PipelineBlocked("duplicate addresses in one job")
    if int(credit_cap) < len(emails):
        raise PipelineBlocked(f"credit cap {credit_cap} is below the {len(emails)} addresses")
    if int(credit_cap) > int(pol["max_credit_cap"]):
        raise PipelineBlocked(f"credit cap is limited to {pol['max_credit_cap']} by policy")
    key = _idem_key(emails)
    existing = db.query(HoaVerifyJob).filter(HoaVerifyJob.idem_key == key).first()
    if existing is not None:
        return existing, False
    ts = now_iso()
    j = HoaVerifyJob(id=str(uuid.uuid4()), idem_key=key, status="authorized", member_count=len(emails),
                     credit_cap=int(credit_cap), authorized_by=by, authorized_at=ts, note=note[:300],
                     created_at=ts, updated_at=ts)
    db.add(j)
    for c in rows:
        db.add(HoaVerifyMember(id=str(uuid.uuid4()), job_id=j.id, contact_id=c.id, email_norm=c.email_norm))
    audit(db, by, "verify_job_authorized", j.id, members=len(emails), credit_cap=int(credit_cap),
          reverify=len(reverify))
    from sqlalchemy.exc import IntegrityError
    try:
        db.commit()
    except IntegrityError:                             # the same job was authorized at the same moment
        db.rollback()
        return db.query(HoaVerifyJob).filter(HoaVerifyJob.idem_key == key).one(), False
    return j, True


def cancel_job(db, job_id: str, *, by: str, reason: str) -> HoaVerifyJob:
    j = _job(db, job_id)
    if j.status != "authorized":
        raise PipelineBlocked("only a job that was never submitted can be cancelled")
    j.status, j.idem_key, j.updated_at = "cancelled", f"{j.idem_key}|cancelled|{j.id}", now_iso()
    j.last_error = (reason or "")[:300]
    audit(db, by, "verify_job_cancelled", j.id, reason=reason[:200])
    db.commit()
    return j


def _job(db, job_id: str) -> HoaVerifyJob:
    j = db.get(HoaVerifyJob, job_id)
    if j is None:
        raise PipelineBlocked("no such verification job")
    return j


def _members(db, j: HoaVerifyJob) -> list[HoaVerifyMember]:
    return db.query(HoaVerifyMember).filter(HoaVerifyMember.job_id == j.id).order_by(HoaVerifyMember.email_norm).all()


def job_emails_csv(db, job_id: str) -> str:
    """The upload file for the Bulko dashboard (fallback path)."""
    j = _job(db, job_id)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["email"])
    for m in _members(db, j):
        w.writerow([m.email_norm])
    return out.getvalue()


def _charge_budget(db, n: int, *, need_approval: bool) -> None:
    """Every submitted address counts against Alan's written verification
    approval, refunded unknowns included. Atomic (locked row). A dashboard
    upload Alan did himself is counted when an approval exists, and needs
    none otherwise (the job's own credit cap still applies)."""
    from services import hoa_bulko
    if not need_approval and hoa_bulko.lock_approval(db) is None:
        return
    try:
        hoa_bulko.charge(db, n)
    except hoa_bulko.VerifierStop as e:
        raise PipelineBlocked(str(e))


def _claim(db, job_id: str, from_states: tuple[str, ...], to_state: str) -> bool:
    """Move a job from one of `from_states` to `to_state` in ONE conditional
    UPDATE. Exactly one of any number of concurrent callers wins; the row
    stays locked until the caller commits or rolls back."""
    n = (db.query(HoaVerifyJob).filter(HoaVerifyJob.id == job_id, HoaVerifyJob.status.in_(from_states))
         .update({"status": to_state, "updated_at": now_iso()}, synchronize_session=False))
    return n == 1


def mark_manual_submitted(db, job_id: str, *, by: str, provider_job_id: str) -> HoaVerifyJob:
    """Alan uploaded this job's CSV to the Bulko dashboard himself. Records
    the dashboard job id and counts every address as charged."""
    j = _job(db, job_id)
    if halted(db):
        raise PipelineBlocked(halted(db))
    if j.status != "authorized":
        raise PipelineBlocked("only an authorized, never-submitted job can be marked submitted")
    pid = (provider_job_id or "").strip()
    if not pid.startswith("vj_"):
        raise PipelineBlocked("give the Bulko job id (starts with vj_)")
    if db.query(HoaVerifyJob).filter(HoaVerifyJob.provider_job_id == pid).first():
        raise PipelineBlocked("that Bulko job id is already recorded on another job")
    if pid in _legacy_job_ids(db):
        raise PipelineBlocked("that Bulko job's results were already imported")
    if not _claim(db, j.id, ("authorized",), "submitted"):
        db.rollback()
        raise PipelineBlocked("this job was just submitted by someone else")
    _charge_budget(db, j.member_count, need_approval=False)
    db.refresh(j)
    ts = now_iso()
    j.status, j.method, j.provider_job_id = "submitted", "dashboard_csv", pid
    j.credits_charged, j.submitted_by, j.submitted_at, j.updated_at = j.member_count, by, ts, ts
    audit(db, by, "verify_job_submitted", j.id, method="dashboard_csv", provider_job_id=pid, charged=j.member_count)
    db.commit()
    return j


def _legacy_job_ids(db) -> set[str]:
    """Bulko job ids already applied through the old scripts (batch 1 and 2)."""
    out = set()
    for (src,) in db.query(HoaContact.mailbox_validation_source).distinct():
        for tok in (src or "").split():
            if tok.startswith("vj_"):
                out.add(tok)
    return out


def submit_job(db, job_id: str, api, *, by: str) -> HoaVerifyJob:
    """Send an authorized job to Bulko's bulk verifier ONCE. Needs live
    verification on, no kill switch, a full key, and budget. The budget is
    charged before the call, so a timeout can never lead to a second charge
    or a second submission: an uncertain job waits for reconcile_job()."""
    from services.hoa_bulko import BulkoError
    j = _job(db, job_id)
    reasons = []
    if j.status != "authorized":
        reasons.append(f"job is {j.status}; a job is submitted at most once")
    if not verify_live(db):
        reasons.append("live verification is off")
    if halted(db):
        reasons.append(halted(db))
    if api is None or not getattr(api, "configured", False):
        reasons.append("no Bulko verification key configured")
    if j.member_count > j.credit_cap:
        reasons.append("job is larger than its credit cap")
    if reasons:
        raise PipelineBlocked(reasons)
    if not _claim(db, j.id, ("authorized",), "submitting"):
        db.rollback()
        raise PipelineBlocked("this job was just submitted by someone else; a job is submitted at most once")
    try:
        if halted(db):                                 # stop button pressed meanwhile
            raise PipelineBlocked(halted(db))
        _charge_budget(db, j.member_count, need_approval=True)
    except PipelineBlocked:
        db.rollback()                                  # claim undone: job stays authorized, nothing charged
        raise
    db.refresh(j)
    ts = now_iso()
    j.status, j.method, j.credits_charged = "submitting", "api", j.member_count
    j.submitted_by, j.submitted_at, j.updated_at = by, ts, ts
    audit(db, by, "verify_job_submitting", j.id, charged=j.member_count)
    db.commit()                                        # charged + marked before any network call
    emails = [m.email_norm for m in _members(db, j)]
    try:
        d = api.create_verify_job(name=f"sterling-{j.id}", emails=emails)
        pid = str(((d or {}).get("job") or {}).get("id") or "")
        if not pid:
            raise ValueError("no job id in the response")
        j.status, j.provider_job_id = "submitted", pid
    except BulkoError as e:
        if e.status in (400, 401, 402, 403, 404, 422, 429):
            j.status = "failed"                        # documented refusal: no job was created
        else:
            j.status = "uncertain"                     # 5xx: may or may not exist at Bulko
        j.last_error = f"{e.code or e.status}"[:200]
    except Exception as e:  # noqa: BLE001 - timeout / transport / bad body: never resend
        j.status, j.last_error = "uncertain", type(e).__name__
    j.updated_at = now_iso()
    audit(db, by, "verify_job_" + j.status, j.id, provider_job_id=j.provider_job_id, error=j.last_error)
    db.commit()
    return j


def reconcile_job(db, job_id: str, api, *, by: str) -> HoaVerifyJob:
    """An uncertain submission: look for it at Bulko by our job name. Found =
    submitted; not found = stays uncertain for a person. Never resubmits."""
    j = _job(db, job_id)
    if j.status != "uncertain":
        raise PipelineBlocked("only an uncertain job needs reconciling")
    d = api.list_verify_jobs()
    name = f"sterling-{j.id}"
    hit = [x for x in (d.get("jobs") or d.get("items") or []) if str(x.get("name")) == name]
    if len(hit) == 1 and hit[0].get("id"):
        j.status, j.provider_job_id = "submitted", str(hit[0]["id"])
        note = "found at Bulko"
    else:
        note = "not found at Bulko (or more than one match): held for a person; never resubmitted"
    j.last_error, j.updated_at = note, now_iso()
    audit(db, by, "verify_job_reconcile", j.id, result=note, provider_job_id=j.provider_job_id)
    db.commit()
    return j


def poll_job(db, job_id: str, api, *, by: str, max_pages: int = 50) -> dict:
    """Read a submitted job's status; when completed, fetch every result
    page and apply them once."""
    j = _job(db, job_id)
    if j.status not in ("submitted", "completed") or j.method != "api":
        raise PipelineBlocked("only a submitted API job can be polled")
    d = api.verify_job(j.provider_job_id)
    pj = d.get("job") or d
    st = str(pj.get("status") or "")
    if st in ("failed", "cancelled"):
        j.status, j.last_error, j.updated_at = "failed", f"Bulko job {st}", now_iso()
        audit(db, by, "verify_job_failed", j.id, provider_status=st)
        db.commit()
        return {"status": j.status}
    if st != "completed":
        return {"status": j.status, "provider_status": st}
    j.status = "completed"
    j.credits_refunded = int(pj.get("credits_refunded") or 0)
    db.commit()
    rows, page = [], 1
    for _ in range(max_pages):
        r = api.verify_job_results(j.provider_job_id, page=page, per_page=500)
        items = r.get("results") or r.get("items") or []
        rows += [{"email": x.get("email"), "status": x.get("status"), "reason": x.get("reason") or "",
                  "flags": x.get("flags") or []} for x in items]
        if len(items) < 500:
            break
        page += 1
    else:
        raise PipelineBlocked("result pages did not end; held")
    return apply_results(db, j.id, rows, by=by, provider_job_id=j.provider_job_id)


def parse_bulko_csv(text: str) -> list[dict]:
    """A Bulko dashboard export (email, bulko_status, bulko_reason, bulko_flags...)."""
    text = (text or "").lstrip("\ufeff")
    rd = csv.DictReader(io.StringIO(text))
    cols = {c.lower().strip(): c for c in (rd.fieldnames or [])}
    ecol = cols.get("email")
    scol = cols.get("bulko_status") or cols.get("status")
    if not ecol or not scol:
        raise PipelineBlocked("the file needs an email column and a bulko_status (or status) column")
    rcol, fcol = cols.get("bulko_reason") or cols.get("reason"), cols.get("bulko_flags") or cols.get("flags")
    out = []
    for r in rd:
        flags = (r.get(fcol) or "") if fcol else ""
        out.append({"email": r.get(ecol), "status": r.get(scol), "reason": (r.get(rcol) or "") if rcol else "",
                    "flags": [f.strip() for f in flags.replace(";", ",").split(",") if f.strip()]})
    return out


def import_results_csv(db, job_id: str, text: str, *, by: str, provider_job_id: str = "") -> dict:
    j = _job(db, job_id)
    if j.method != "dashboard_csv" and j.status != "applied":
        raise PipelineBlocked("CSV results are for a job submitted through the Bulko dashboard")
    return apply_results(db, j.id, parse_bulko_csv(text), by=by, provider_job_id=provider_job_id or j.provider_job_id)


def _map(status: str, flags: list[str]) -> tuple[str, bool]:
    """(our state, supported?)"""
    st = (status or "").strip().lower()
    fl = {str(f).strip().lower() for f in flags or []}
    if st not in RESULT_MAP:
        return "unknown", False
    state = RESULT_MAP[st]
    if "disposable" in fl:
        state = "invalid"
    elif "free" in fl and state in ("valid", "catch_all"):
        state = "personal"                          # free-mail = a person's own box: held
    return state, True


def apply_results(db, job_id: str, rows: list[dict], *, by: str, provider_job_id: str = "") -> dict:
    """Apply one job's results exactly once, all or nothing. The address set
    must equal the job's members; anything off is held, nothing written."""
    j = _job(db, job_id)
    if j.status == "applied":
        return {"result": "duplicate", "job_id": j.id, "applied": 0}     # second import / callback: no-op
    if j.status not in ("submitted", "completed"):
        raise PipelineBlocked(f"job is {j.status}; results apply only to a submitted job")
    if provider_job_id and j.provider_job_id and provider_job_id != j.provider_job_id:
        raise PipelineBlocked("results belong to a different Bulko job")
    members = {m.email_norm: m for m in _members(db, j)}
    seen, problems = {}, []
    for r in rows:
        e = (r.get("email") or "").strip().lower()
        if not e:
            problems.append("a result row has no email")
            continue
        if e in seen:
            problems.append(f"{e}: appears twice in the results")
        seen[e] = r
    extra = sorted(set(seen) - set(members))
    missing = sorted(set(members) - set(seen))
    if extra:
        problems.append(f"{len(extra)} result(s) not in this job")
    if missing:
        problems.append(f"{len(missing)} member(s) have no result")
    if problems:
        j.last_error, j.updated_at = "; ".join(problems)[:300], now_iso()
        audit(db, by, "verify_results_held", j.id, problems=problems[:10])
        db.commit()
        raise PipelineBlocked(problems)
    label = f"bulko-{'api' if j.method == 'api' else 'dashboard'} {j.provider_job_id}".strip()
    counts, unsupported, ts, ids = Counter(), [], now_iso(), []
    if not _claim(db, j.id, ("submitted", "completed"), "applying"):
        db.rollback()                                  # someone else applied it first
        db.refresh(j)
        return {"result": "duplicate", "job_id": j.id, "applied": 0}
    try:
        for e, m in members.items():
            r = seen[e]
            state, ok = _map(r.get("status"), r.get("flags"))
            m.provider_status = str(r.get("status") or "")[:40]
            m.provider_reason = str(r.get("reason") or "")[:200]
            m.provider_flags = ",".join(str(f) for f in (r.get("flags") or []))[:200]
            m.mapped_state = state
            counts[m.provider_status.lower() if ok else "unsupported"] += 1
            if not ok:
                unsupported.append(e)
            c = db.get(HoaContact, m.contact_id)
            if c is None:
                continue
            if c.mailbox_validation_source == label:
                continue                                   # already recorded from this job
            prev = (c.mailbox_validation, c.mailbox_validation_source)
            c.mailbox_validation, c.mailbox_validated_at, c.mailbox_validation_source = state, ts, label
            m.applied = 1
            ids.append(c.id)
            audit(db, by, "mailbox_validation", c.id, state=state, source=label, provider_status=m.provider_status,
                  previous=list(prev), supported=ok)
        db.flush()
        el.rescreen(db, ids, by=by)
        j.status, j.applied_by, j.applied_at, j.updated_at = "applied", by, ts, ts
        j.result_counts_json = json.dumps(dict(counts))
        j.credits_refunded = max(j.credits_refunded or 0, counts.get("unknown", 0))
        if unsupported:
            j.last_error = f"{len(unsupported)} unsupported status(es) held as unknown"
            audit(db, by, "verify_results_unsupported", j.id, emails=unsupported[:25])
        audit(db, by, "verify_results_applied", j.id, counts=dict(counts), source=label)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"result": "applied", "job_id": j.id, "applied": len(ids), "counts": dict(counts),
            "unsupported": unsupported}


def jobs(db) -> list[dict]:
    out = []
    for j in db.query(HoaVerifyJob).order_by(HoaVerifyJob.created_at.desc()).all():
        out.append({k: getattr(j, k) for k in (
            "id", "status", "method", "provider_job_id", "member_count", "credit_cap", "credits_charged",
            "credits_refunded", "authorized_by", "authorized_at", "submitted_by", "submitted_at", "applied_by",
            "applied_at", "last_error", "note")} | {"result_counts": el._j(j.result_counts_json, {}),
                                                     "members": [{"email": m.email_norm, "contact_id": m.contact_id,
                                                                  "provider_status": m.provider_status,
                                                                  "reason": m.provider_reason,
                                                                  "mapped_state": m.mapped_state}
                                                                 for m in _members(db, j)]})
    return out


def scheduled_tick(db, api, *, by: str = "pipeline-worker") -> dict:
    """For the worker. OFF unless policy.auto_poll AND live verification are
    on. Only POLLS jobs already submitted; never authorizes or submits."""
    if not policy(db)["auto_poll"] or not verify_live(db):
        return {"ran": False, "why": "auto poll or live verification is off"}
    if halted(db):
        return {"ran": False, "why": halted(db)}
    if api is None:
        return {"ran": False, "why": "no Bulko verification key"}
    out = {"ran": True, "polled": 0, "errors": 0}
    for j in db.query(HoaVerifyJob).filter(HoaVerifyJob.status.in_(("submitted", "completed")),
                                          HoaVerifyJob.method == "api").all():
        try:
            poll_job(db, j.id, api, by=by)
            out["polled"] += 1
        except Exception:  # noqa: BLE001 - held on the job; never retried by resubmitting
            db.rollback()
            out["errors"] += 1
    return out


# ── Candidate import (discovery results, a person's research, an adapter) ──

def _norm_email(e: str) -> str:
    e = (e or "").strip()
    if "@" not in e:
        return e.lower()
    local, dom = e.rsplit("@", 1)
    try:
        dom = dom.strip().lower().encode("idna").decode("ascii")
    except UnicodeError:
        pass
    return f"{local.strip().lower()}@{dom}"         # no alias stripping, no rewrites


def _org_domains(db) -> dict[str, set[str]]:
    """Verified business domains per org, from its existing contacts."""
    from services.hoa_discovery import FREEMAIL
    out: dict[str, set[str]] = {}
    for c in db.query(HoaContact).filter(HoaContact.org_id != "", HoaContact.email_norm.isnot(None)).all():
        d = c.email_norm.rsplit("@", 1)[-1]
        if d not in FREEMAIL:
            out.setdefault(d, set()).add(c.org_id)
    return out


def _in_geography(text: str, pol: dict) -> bool:
    t = (text or "").lower()
    return any(g in t for g in pol["geography"])


def import_candidates(db, rows: list[dict], *, by: str, apply: bool = False) -> dict:
    """Each row: email, name, role, company, source_url, source_kind,
    retrieved_at, evidence_excerpt, inquiry_evidence, geography, [org_id,
    association_id]. Dry run (default) writes nothing. Apply records only
    rows decided 'import' or 'add_evidence', through record_evidence (the
    same rules as a person entering a contact). Every row gets a decision
    and a reason; nothing is merged destructively."""
    from services.hoa_discovery import FREEMAIL, ROUTING_LOCAL
    from services.hoa_import import mailbox_kind, org_key
    if halted(db) and apply:
        raise PipelineBlocked(halted(db))
    pol = policy(db)
    org_by_key = {o.name_key: o for o in db.query(HoaMgmtOrg)}
    dom_orgs = _org_domains(db)
    seen_in_file: set[str] = set()
    decisions = []
    for i, r in enumerate(rows or []):
        e = _norm_email(r.get("email") or "")
        d = {"row": i, "email": e, "company": r.get("company") or "", "decision": "", "reason": ""}
        decisions.append(d)
        missing = [k for k in ("source_url", "source_kind", "retrieved_at", "inquiry_evidence")
                   if not str(r.get(k) or "").strip()]
        if missing:
            d.update(decision="hold", reason="missing evidence: " + ", ".join(missing))
            continue
        if r.get("source_kind") not in el.DISCOVERY_SOURCE_KINDS:
            d.update(decision="hold", reason="source kind not allowed (directories need corroboration)")
            continue
        if not e or not el.syntax_ok(e):
            d.update(decision="reject", reason="no valid published email")
            continue
        if e in seen_in_file:
            d.update(decision="skip", reason="duplicate row in this file")
            continue
        seen_in_file.add(e)
        local, dom = e.split("@", 1)
        excerpt = f"{r.get('evidence_excerpt') or ''} {r.get('inquiry_evidence') or ''} {r.get('role') or ''}".lower()
        if ROUTING_LOCAL.search(local) or mailbox_kind(e, r.get("role"), "", r.get("name")) == "routing_only":
            d.update(decision="reject", reason="routing-only inbox (billing, support, compliance...)")
            continue
        if any(w in excerpt for w in PAYMENT_WORDS):
            d.update(decision="reject", reason="published for invoices or payments")
            continue
        existing = db.query(HoaContact).filter(HoaContact.email_norm == e).first()
        if existing is not None:
            d.update(decision="add_evidence", reason=f"already a contact ({existing.eligibility}); evidence is "
                     "added, holds and results stay", contact_id=existing.id)
            continue
        org = None
        if r.get("org_id"):
            org = db.get(HoaMgmtOrg, r["org_id"])
            if org is None:
                d.update(decision="hold", reason="org_id not found")
                continue
        elif r.get("company"):
            org = org_by_key.get(org_key(r["company"]))
        if dom not in FREEMAIL and dom in dom_orgs:
            others = dom_orgs[dom] - ({org.id} if org else set())
            if others and (org is None or len(dom_orgs[dom]) > 1 or org.id not in dom_orgs[dom]):
                d.update(decision="hold", reason="email domain belongs to a different company on file: "
                         "resolve the company match first")
                continue
            if org is None and len(dom_orgs[dom]) == 1:
                org = db.get(HoaMgmtOrg, next(iter(dom_orgs[dom])))
        if not _in_geography(f"{r.get('geography') or ''} {r.get('evidence_excerpt') or ''}", pol):
            d.update(decision="hold", reason="Greater Houston relevance not shown in the evidence")
            continue
        d["org_id"] = org.id if org else ""
        d["new_org"] = bool(r.get("company")) and org is None
        d["free_mail"] = dom in FREEMAIL
        d.update(decision="import", reason="new contact; needs reviewer approval before any mailbox check"
                 + (" (free-mail: will be held as personal)" if dom in FREEMAIL else ""))
    summary = Counter(d["decision"] for d in decisions)
    if not apply:
        return {"dry_run": True, "decisions": decisions, "summary": dict(summary), "writes": 0}
    from services.hoa_import import _org as find_or_create_org
    written = 0
    for d, r in zip(decisions, rows):
        if d["decision"] not in ("import", "add_evidence"):
            audit(db, by, "candidate_decision", d.get("contact_id", ""), email=d["email"], decision=d["decision"],
                  reason=d["reason"])
            continue
        org_id = d.get("org_id") or ""
        if d["decision"] == "import" and not org_id and r.get("company"):
            o, _ = find_or_create_org(db, r["company"], now_iso())
            org_id = o.id if o else ""
        c = el.record_evidence(db, by=by, source_url=r["source_url"], source_kind=r["source_kind"],
                               retrieved_at=r["retrieved_at"], inquiry_evidence=r["inquiry_evidence"],
                               email_seen_on_source=True, email=d["email"], name=r.get("name") or "",
                               role=r.get("role") or "", association_id=r.get("association_id") or "",
                               org_id=org_id if d["decision"] == "import" else "",
                               match_note=(r.get("evidence_excerpt") or "")[:300], adapter=r.get("adapter") or "import")
        if c is not None and d.get("free_mail") and c.mailbox_validation in ("", "unknown") \
                and not c.mailbox_validation_source:
            c.mailbox_validation, c.mailbox_validation_source = "personal", "free-mail domain"
            el.rescreen(db, [c.id], by=by)
        audit(db, by, "candidate_decision", c.id if c else "", email=d["email"], decision=d["decision"],
              reason=d["reason"])
        db.commit()
        written += 1
    return {"dry_run": False, "decisions": decisions, "summary": dict(summary), "writes": written}


# ── Funnel + exception queue ─────────────────────────────────────────────

EXCEPTION_OF = {
    "source_needs_corroboration": "missing_or_conflicting_source",
    "no_allowed_source": "missing_or_conflicting_source",
    "company_contact_needs_role_review": "unclear_role",
    "name_does_not_match_email": "unclear_role",
    "shared_inbox_needs_reason": "needs_written_reason",
    "management_company_client_review": "customer_conflict",
    "management_company_existing_client": "customer_conflict",
    "residential_overlap_review": "customer_conflict",
    "active_opportunity": "customer_conflict",
    "all_linked_communities_held": "community_held",
    "mailbox_invalid": "invalid",
    "mailbox_catch_all": "accept_all",
    "mailbox_not_validated": "awaiting_verification",
    "mailbox_check_stale": "stale_result",
    "personal_mailbox_needs_review": "personal_mailbox",
    "inappropriate_mailbox": "inappropriate",
    "routing_only_mailbox": "inappropriate",
    "suppressed": "suppressed",
    "domain_not_checked": "domain_check",
    "domain_check_failed": "domain_check",
    "domain_cannot_receive_mail": "domain_check",
    "qualification_rejected": "rejected",
    "marked_wrong_or_stale": "stale_evidence",
}


def overview(db) -> dict:
    """Funnel counts and one line per contact saying why it is where it is."""
    from services import hoa_outreach as ho
    pol = policy(db)
    reviews, jobbed = latest_reviews(db), _jobbed(db)
    contacts = db.query(HoaContact).order_by(HoaContact.created_at).all()
    orgs = {o.id: o.name for o in db.query(HoaMgmtOrg)}
    ev_latest: dict[str, str] = {}
    ev_url: dict[str, str] = {}
    for e in db.query(HoaDiscoveryEvidence).all():
        if e.retrieved_at >= ev_latest.get(e.contact_id, ""):
            ev_latest[e.contact_id], ev_url[e.contact_id] = e.retrieved_at, e.source_url
    preview = ho.pilot_preview(db)
    picked = {p["contact_id"] for p in preview["picked"]}
    picked_orgs = {p["org_id"] for p in preview["picked"] if p["org_id"]}
    approved_members = {m.contact_id for m in db.query(HoaBatchMember).join(HoaBatch, HoaBatch.id == HoaBatchMember.batch_id)
                        .filter(HoaBatch.status.in_(("approved", "enrolled")), HoaBatchMember.review_status == "ok")}
    enrolled = {e.contact_id for e in db.query(HoaEnrollment)}
    rows, cats = [], Counter()
    for c in contacts:
        reasons = el._j(c.eligibility_reasons_json, [])
        ex = sorted({EXCEPTION_OF.get(r, "other") for r in reasons})
        last_ev = ev_latest.get(c.id) or c.source_date or ""
        if last_ev and el._stale(last_ev + ("T00:00:00+00:00" if len(last_ev) == 10 else ""),
                                 int(pol["source_fresh_days"])):
            ex.append("stale_evidence")
        if c.eligibility == "eligible" and c.id not in picked and c.org_id in picked_orgs:
            ex.append("duplicate_company")
        mv = c.mailbox_validation or "unknown"
        if mv == "unknown" and c.mailbox_validation_source:
            ex.append("blocked_or_unreachable")
        r = reviews.get(c.id)
        if r is None and c.eligibility != "excluded" and not c.mailbox_validation_source and c.email_norm:
            ex.append("awaiting_review")
        ex = sorted(set(ex))
        for x in ex:
            cats[x] += 1
        rows.append({
            "contact_id": c.id, "email": c.email_norm or "", "name": c.name, "role": c.role,
            "company": orgs.get(c.org_id, ""), "org_id": c.org_id, "eligibility": c.eligibility,
            "reasons": reasons, "reason_text": [el.REASONS.get(x, x) for x in reasons], "exceptions": ex,
            "source_use": c.source_use, "channel_purpose": c.channel_purpose, "source_url": ev_url.get(c.id) or c.source_url,
            "evidence_date": last_ev, "domain_check": c.domain_check, "mailbox": mv,
            "mailbox_source": c.mailbox_validation_source, "mailbox_checked_at": c.mailbox_validated_at,
            "verify_job_status": jobbed.get(c.id, ""), "review": ({"decision": r.decision, "reason": r.reason,
                                                                   "by": r.by, "at": r.at} if r else None),
            "campaign": c.suggested_campaign, "in_pilot_preview": c.id in picked,
            "approved_for_pilot": c.id in approved_members, "enrolled": c.id in enrolled,
            "last_outreach_at": c.last_outreach_at, "replies": c.reply_count or 0,
        })
    plan = verify_plan(db)
    funnel = {
        "discovered": len(contacts),
        "unique_addresses": len({c.email_norm for c in contacts if c.email_norm}),
        "source_qualified": sum(1 for c in contacts if c.source_use in ("official_current", "corroborated",
                                                                         "verified_by_person")),
        "awaiting_review": cats.get("awaiting_review", 0),
        "awaiting_verification": plan["ready_count"],
        "valid": sum(1 for c in contacts if c.mailbox_validation == "valid"),
        "held": sum(1 for c in contacts if c.eligibility == "held"),
        "excluded": sum(1 for c in contacts if c.eligibility == "excluded"),
        "fully_eligible": sum(1 for c in contacts if c.eligibility == "eligible"),
        "pilot_preview": preview["would_pick"],
        "approved_for_pilot": len(approved_members),
        "enrolled": len(enrolled),
    }
    sw = ho.switches(db)
    return {"funnel": funnel, "exceptions": dict(cats), "contacts": rows,
            "pilot": {"would_pick": preview["would_pick"], "minimum": pilot_minimum(db),
                      "meets_minimum": preview["would_pick"] >= pilot_minimum(db)},
            "flags": {"campaign_on": sw["campaign_on"], "sender_on": sw["sender_on"], "dry_run": sw["dry_run"],
                      "verify_live": verify_live(db), "discovery_live": _get(db, "hoa_discovery_live_fetch") == "1",
                      "auto_poll": bool(pol["auto_poll"]), "auto_enroll": False, "halted": halted(db)},
            "policy": pol, "verify_plan": {k: v for k, v in plan.items() if k != "ready"},
            "at": datetime.now(timezone.utc).isoformat()}
