"""Follow-up 3 v20, "I Have a Great Idea for Your Fence" (Alan, 2026-12-13).

Fence ages are the AI's sensible read of each whole conversation (Alan:
"reasonable conversational intelligence, not perfect data extraction"); the
AI is stubbed here. Checked: what the AI answer turns into, the read being
kept until something new is said, the real finish day said from the send
moment in Houston, the featured job's real town, "about the same age" only
when the two estimates are close, otherwise the job closest in age with its
own age said, and nothing made up when facts are missing.
"""
import json
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

from services import fence_age_ai as A
from services import project_examples as pe

UTC = timezone.utc


def _segs(*turns):
    return json.dumps([{"speaker": who, "text": t, "start": i, "end": i + 1} for i, (who, t) in enumerate(turns)])


TEAM_MAP = json.dumps({"0": "Team", "1": "Customer"})

# What the stubbed AI answers for a customer's words (the real one reads the whole conversation).
ANSWERS = {
    "Five years.": {"age": "years", "years": 5, "how": "plain"},
    "Five years old.": {"age": "years", "years": 5, "how": "plain"},
    "Probably six.": {"age": "years", "years": 6, "how": "rough"},
    "Twelve years.": {"age": "years", "years": 12, "how": "plain"},
    "Twenty years.": {"age": "years", "years": 20, "how": "plain"},
    "Brand new, just put it in.": {"age": "new", "years": None, "how": "new"},
    "The left side is 5 years old, the right side is 2 years old, and the back is brand new.":
        {"age": "years", "years": 5, "how": "sides"},
    "No idea.": {"age": "unknown", "years": None, "how": "unknown"},
}


@pytest.fixture(autouse=True)
def fake_ai(monkeypatch):
    calls = []

    def ask(text):
        calls.append(text)
        hits = [(text.rfind(f"Customer: {w}"), w) for w in ANSWERS if f"Customer: {w}" in text]
        if hits:                                               # the latest thing said wins
            pos, words = max(hits)
            day = text[:pos].split("=== Call on ")[-1][:10]
            return {**ANSWERS[words], "said_on": day, "quote": words, "why": "stub"}
        return {"age": "unknown", "years": None, "said_on": "", "how": "unknown"}
    monkeypatch.setattr(A, "ask", ask)
    return calls


# ── What the AI answer turns into ────────────────────────────────────────

@pytest.mark.parametrize("parsed,age,years", [
    ({"age": "years", "years": 8, "said_on": "2026-12-01"}, "years", 8),
    ({"age": "years", "years": 7.5, "said_on": "2026-12-01", "how": "range"}, "years", 7.5),
    ({"age": "years", "years": 0.5, "said_on": "2026-12-01"}, "new", A.NEW_YEARS),   # under a year = new
    ({"age": "new", "said_on": "2026-12-01"}, "new", A.NEW_YEARS),
    ({"age": "unknown"}, "unknown", None),
    ({"age": "years", "years": 8, "said_on": ""}, "unknown", None),                    # no day: can't age it
    ({"age": "years", "years": "lots", "said_on": "2026-12-01"}, "unknown", None),
    ({"age": "years", "years": 300, "said_on": "2026-12-01"}, "unknown", None),
])
def test_ai_answer_is_checked(parsed, age, years):
    f = A.from_answer(parsed)
    assert (f.age, f.years) == (age, years)


def test_age_grows_with_time():
    f = A.from_answer({"age": "years", "years": 5, "said_on": "2026-06-13"})
    assert f.years_on(date(2026, 12, 13)) == pytest.approx(5.5, abs=0.01)


def test_prompt_carries_alans_rules():
    p = A.PROMPT.lower()
    for rule in ("oldest number", "oldest side", "install year", "brand new", "house", "speaker labels",
                 "unknown"):
        assert rule in p


def test_the_read_is_kept_until_something_new_is_said(db, fake_ai):
    lead = _lead(db, address="7 Main St, Katy, TX 77494")
    _talk(db, lead, datetime(2026, 12, 1, 18, tzinfo=UTC), "Probably six.")
    assert A.read(db, lead.id).years == 6 and len(fake_ai) == 1
    assert A.read(db, lead.id).years == 6 and len(fake_ai) == 1          # kept, no second AI call
    # The whole call goes to the AI, each turn marked with who said it.
    assert "Sterling: Perfect. And how old is the fence?" in fake_ai[0]
    _talk(db, lead, datetime(2026, 12, 5, 18, tzinfo=UTC), "Twelve years.")  # a new call: read again
    assert A.read(db, lead.id).years == 12 and len(fake_ai) == 2


def test_no_conversation_or_ai_down_is_unknown_and_not_kept(db, monkeypatch):
    lead = _lead(db, address="7 Main St, Katy, TX 77494")
    assert not A.read(db, lead.id).known
    _talk(db, lead, datetime(2026, 12, 1, 18, tzinfo=UTC), "Five years.")
    monkeypatch.setattr(A, "ask", lambda text: None)
    assert A.read(db, lead.id).why == "AI read didn't run"
    assert A.read(db, lead.id, allow_ai=False).why == "not read yet"      # nothing was stored


# ── When the job was finished ────────────────────────────────────────────

def _hou(y, m, d, h=12):
    from zoneinfo import ZoneInfo
    return datetime(y, m, d, h, tzinfo=ZoneInfo("America/Chicago"))


@pytest.mark.parametrize("finished,now,said", [
    (date(2026, 12, 17), _hou(2026, 12, 17), "today"),
    (date(2026, 12, 16), _hou(2026, 12, 17), "yesterday"),
    (date(2026, 12, 14), _hou(2026, 12, 17), "earlier this week"),        # Mon, sent Thu
    (date(2026, 12, 8), _hou(2026, 12, 14), "last Tuesday"),              # sent the next Monday
    (date(2026, 12, 10), _hou(2026, 12, 16), "last Thursday"),
    (date(2026, 12, 7), _hou(2026, 12, 20), "last week"),                 # 13 days: not "last Monday"
    (date(2026, 12, 8), _hou(2026, 12, 16), "last week"),                 # 8 days: not "last Tuesday"
    (date(2026, 12, 4), _hou(2026, 12, 16), "on December 4"),
    (date(2026, 11, 19), _hou(2026, 12, 13), "on November 19"),
    (date(2026, 12, 29), _hou(2027, 1, 20), "on December 29, 2026"),      # year boundary
    (date(2026, 12, 18), _hou(2026, 12, 17), ""),                         # never a future day
])
def test_relative_day(finished, now, said):
    assert pe.relative_day(finished, now) == said


def test_relative_day_uses_houston_time_and_daylight_saving():
    # Finished 7:30 PM Houston on Nov 2 = 01:30 UTC Nov 3: still "Nov 2" in Houston.
    done = datetime(2026, 11, 3, 1, 30, tzinfo=UTC)
    assert pe.relative_day(done, datetime(2026, 11, 3, 17, tzinfo=UTC)) == "yesterday"
    # Not finished yet at the send moment: no "today".
    assert pe.relative_day(datetime(2026, 12, 17, 22, tzinfo=UTC), datetime(2026, 12, 17, 18, tzinfo=UTC)) == ""
    # Across the March DST change: finished 11:30 PM Sun Mar 7 (CST), sent Tue Mar 9 (CDT).
    assert pe.relative_day(datetime(2027, 3, 8, 5, 30, tzinfo=UTC), datetime(2027, 3, 9, 15, tzinfo=UTC)) == "last Sunday"


# ── Picking the job ──────────────────────────────────────────────────────

def _lead(db, **kw):
    from database import Lead
    lead = Lead(id=str(uuid.uuid4()), contact_name="Test Person", contact_phone="+17135550001",
                ghl_contact_id=str(uuid.uuid4()), ghl_location_id="loc", pipeline_version="v2", status="new",
                created_at="2026-10-01T00:00:00+00:00", **kw)
    db.add(lead)
    db.commit()
    return lead


def _talk(db, lead, at, answer):
    from database import CallRecording, CallTranscript
    rid = str(uuid.uuid4())
    db.add(CallRecording(id=rid, lead_id=lead.id, created_at=at.isoformat(), is_voicemail=False))
    db.add(CallTranscript(id=str(uuid.uuid4()), recording_id=rid, lead_id=lead.id, full_text="",
                          segments=_segs((0, "Perfect. And how old is the fence?"), (1, answer)),
                          speaker_map=TEAM_MAP))
    db.commit()


def _job(db, address, finished, *, said=None, said_at=None, photo_day=None, approved=True, bucket="1-6 years",
         color="Chocolate Chip · Valspar · Solid"):
    """A finished job of ours in the piggy bank: lead + job + after photo + approved example."""
    from database import CompanyCamJob, CompanyCamPhoto, ProjectExample
    lead = _lead(db, address=address, form_data=json.dumps({"fence_age": bucket}))
    db.add(CompanyCamJob(id=str(uuid.uuid4()), lead_id=lead.id, completed_at=finished.isoformat()))
    pid = str(uuid.uuid4())
    shot = photo_day or finished
    db.add(CompanyCamPhoto(id=pid, lead_id=lead.id, section="stain_after", seq=1, image_data=b"x", mime="image/jpeg",
                           uploaded_at=shot.isoformat(), taken_at=shot.isoformat()))
    db.add(ProjectExample(id=str(uuid.uuid4()), lead_id=lead.id, city="Somewhere", fence_age=bucket,
                          completed_on=finished.date().isoformat(), stain_color=color, approved_for_public=approved,
                          assets_json=json.dumps([{"kind": "photo", "ref": pe.JOB_PHOTO + pid}])))
    db.commit()
    if said:
        _talk(db, lead, said_at or (finished - timedelta(days=20)), said)
    return lead, pid


NOW = datetime(2026, 12, 14, 17, tzinfo=UTC)          # Monday 11 AM Houston


@pytest.fixture
def site(monkeypatch):
    monkeypatch.setattr(pe, "_public_base", lambda: "https://estimate.example.com")


def _theirs(years, day=date(2026, 12, 12), how="plain"):
    return A.from_answer({"age": "years" if years else "new", "years": years, "said_on": day.isoformat(),
                          "how": how})


def test_about_the_same_age_then_newest_then_closest(db, site):
    _job(db, "1 Elm St, League City, TX 77573", datetime(2026, 12, 8, 22, tzinfo=UTC), said="Five years.")  # Tue
    _job(db, "2 Oak St, Katy, TX 77494", datetime(2026, 12, 10, 22, tzinfo=UTC), said="Five years old.")   # Thu, newer
    _job(db, "3 Ash St, Cypress, TX 77429", datetime(2026, 12, 11, 22, tzinfo=UTC), said="Twelve years.")  # too old
    m = pe.great_idea_pick(db, _theirs(5), "Cypress", now=NOW)
    # Two jobs about the same age: the newer one wins, never the 12-year-old.
    assert (m["version"], m["city"], m["relative_day"], m["job_age"]) == ("A", "Katy", "last Thursday", 5)
    # Same day finished: the closer town wins.
    _job(db, "4 Pine St, Tomball, TX 77375", datetime(2026, 12, 10, 21, tzinfo=UTC), said="Five years.")
    assert pe.great_idea_pick(db, _theirs(5), "Tomball", now=NOW)["city"] == "Tomball"


def test_not_close_shows_the_closest_age_with_its_own_age(db, site):
    _job(db, "1 Elm St, League City, TX 77573", datetime(2026, 12, 8, 22, tzinfo=UTC), said="Five years.")
    _job(db, "3 Ash St, Cypress, TX 77429", datetime(2026, 12, 11, 22, tzinfo=UTC), said="Twelve years.")
    m = pe.great_idea_pick(db, _theirs(9), "Cypress", now=NOW)
    # 9 is close to neither 5 nor 12: no "same age" claim, the nearer age (12) is shown with its age.
    assert (m["version"], m["same_age"], m["city"], m["job_age"]) == ("B", False, "Cypress", 12)
    # Old fences get some room: 18 and 20 are about the same.
    _job(db, "5 Bay St, Pearland, TX 77584", datetime(2026, 12, 9, 22, tzinfo=UTC), said="Twenty years.")
    assert pe.great_idea_pick(db, _theirs(18), now=NOW)["version"] == "A"
    # Both new.
    _job(db, "6 Fir St, Spring, TX 77379", datetime(2026, 12, 7, 22, tzinfo=UTC), said="Brand new, just put it in.")
    m = pe.great_idea_pick(db, _theirs(0), now=NOW)
    assert (m["version"], m["city"], m["job_age"]) == ("A", "Spring", 0)


def test_age_unknown_gets_color_then_newest_and_the_jobs_age_when_known(db, site):
    _job(db, "1 Elm St, League City, TX 77573", datetime(2026, 12, 8, 22, tzinfo=UTC), said="Five years.")
    _job(db, "2 Oak St, Katy, TX 77494", datetime(2026, 12, 10, 22, tzinfo=UTC), said="No idea.",
         color="Cedar · Valspar · Semi")
    for theirs in (None, A.FenceAge(), A.from_answer({"age": "unknown"})):
        m = pe.great_idea_pick(db, theirs, "Katy", now=NOW)
        assert (m["version"], m["city"], m["job_age"]) == ("B", "Katy", None)       # newest; its age unknown
    # The color they liked beats newest; that job's age is known, so it's said.
    m = pe.great_idea_pick(db, None, "Katy", color="Chocolate Chip", now=NOW)
    assert (m["version"], m["city"], m["job_age"]) == ("B", "League City", 5)


def test_a_job_whose_facts_cant_be_shown_true_is_skipped(db, site):
    # The after photo was taken a different day than the finish: skipped.
    _job(db, "1 Elm St, League City, TX 77573", datetime(2026, 12, 8, 22, tzinfo=UTC),
         photo_day=datetime(2026, 12, 6, 22, tzinfo=UTC))
    # No town on the address and no zip: skipped.
    _job(db, "9 Nowhere Rd", datetime(2026, 12, 9, 22, tzinfo=UTC))
    # Not approved: never shown.
    _job(db, "2 Oak St, Katy, TX 77494", datetime(2026, 12, 10, 22, tzinfo=UTC), approved=False)
    assert pe.great_idea_pick(db, None, "Katy", now=NOW) is None
    why = {j["skipped"] for j in pe.great_idea_pool(db, NOW)}
    assert "the photo's day and the finish day don't match" in why and "no town on the job's address or zip" in why
    # A job finished after the send moment can't be said yet.
    _job(db, "5 Bay St, Pearland, TX 77584", datetime(2026, 12, 14, 23, tzinfo=UTC))
    assert pe.great_idea_pick(db, None, "Katy", now=NOW) is None


def test_job_ages_are_read_a_few_at_a_time(db, site, fake_ai):
    for i in range(4):
        _job(db, f"{i} Elm St, Katy, TX 77494", datetime(2026, 12, 8, 22, tzinfo=UTC), said="Five years.")
    pool = pe.great_idea_pool(db, NOW, ai_budget=2)
    assert len(fake_ai) == 2 and sum(j["age_at_finish"] is not None for j in pool) == 2
    pe.great_idea_pool(db, NOW, ai_budget=2)
    assert len(fake_ai) == 4                                   # the other two on the next send


def test_never_their_own_fence(db, site):
    own, _ = _job(db, "1 Elm St, League City, TX 77573", datetime(2026, 12, 8, 22, tzinfo=UTC), said="Five years.")
    assert pe.great_idea_pick(db, _theirs(5), now=NOW)["version"] == "A"
    assert pe.great_idea_pick(db, _theirs(5), now=NOW, exclude_lead=own.id) is None


def test_the_real_town_of_the_job_not_the_customers(db, site):
    _job(db, "1 Elm St, montgomery, TX 77316", datetime(2026, 12, 8, 22, tzinfo=UTC))
    m = pe.great_idea_pick(db, None, "Cypress", now=NOW)
    assert m["city"] == "Montgomery"                         # the job's real town, not "Conroe", not "Cypress"


def test_end_to_end_wording(db, site):
    from services import sequence_b_blueprint as bp, sequence_b_live as live
    _job(db, "1 Elm St, League City, TX 77573", datetime(2026, 12, 8, 22, tzinfo=UTC), said="Five years.")
    lead = _lead(db, address="7 Main St, Katy, TX 77494", form_data=json.dumps({"fence_age": "1-6 years"}))
    _talk(db, lead, datetime(2026, 12, 12, 18, tzinfo=UTC),
          "The left side is 5 years old, the right side is 2 years old, and the back is brand new.")
    facts = live.lead_facts(db, lead, assets={"project_photos": True}, now=NOW)
    out = bp.preview(3, facts, None)
    # Their oldest side (5) matches the 5-year-old job: version A says the job's age.
    assert out[0].variant.key == "age_match" and not out[0].blocked
    assert out[0].rendered.text == ("Hey Test! I have a great idea for your fence. Here's a 5-year-old fence we "
                                    "finished last Tuesday in League City. Thought something like this might look "
                                    "great in your backyard!")
    assert facts.project_match["photos"][0].startswith("https://estimate.example.com/api/public/example-photo/")
    # The send moved two weeks: the day is worded again from the new moment.
    later = live.lead_facts(db, lead, assets={"project_photos": True}, now=NOW + timedelta(days=14))
    assert "Here's a 5-year-old fence we finished on December 8 in League City" in \
        bp.preview(3, later, None)[0].rendered.text
    # A customer whose age we don't know: version B, no age at all.
    other = _lead(db, address="8 Main St, Katy, TX 77494")
    _talk(db, other, datetime(2026, 12, 12, 18, tzinfo=UTC), "No idea.")
    out = bp.preview(3, live.lead_facts(db, other, assets={"project_photos": True}, now=NOW), None)
    assert out[0].variant.key == "project" and not out[0].blocked
    assert out[0].rendered.text == ("Hey Test! I have a great idea for your fence. We finished this one last Tuesday "
                                    "in League City. Thought something like this might look great in your backyard!")


def test_a_rough_job_age_reads_roughly(db, site):
    from services import sequence_b_blueprint as bp, sequence_b_live as live
    _job(db, "1 Elm St, League City, TX 77573", datetime(2026, 12, 8, 22, tzinfo=UTC), said="Probably six.")
    lead = _lead(db, address="7 Main St, Katy, TX 77494")
    _talk(db, lead, datetime(2026, 12, 12, 18, tzinfo=UTC), "Probably six.")
    out = bp.preview(3, live.lead_facts(db, lead, assets={"project_photos": True}, now=NOW), None)
    assert "Here's a roughly 6-year-old fence we finished last Tuesday in League City." in out[0].rendered.text


def test_warm_up_reads_every_approved_job(db, site, fake_ai):
    for i in range(3):
        _job(db, f"{i} Elm St, Katy, TX 77494", datetime(2026, 12, 8, 22, tzinfo=UTC), said="Five years.")
    _job(db, "9 Elm St, Katy, TX 77494", datetime(2026, 12, 8, 22, tzinfo=UTC), said="Five years.", approved=False)
    assert pe.warm_job_ages(db) == {"jobs": 3, "known": 3, "unknown": 0, "failed": 0}
    assert len(fake_ai) == 3
    pe.warm_job_ages(db)
    assert len(fake_ai) == 3                                   # kept reads cost nothing
    assert all(j["age_at_finish"] is not None for j in pe.great_idea_pool(db, NOW, ai_budget=0) if not j["skipped"])


def test_phone_test_sends_the_customers_text_only_to_the_test_phone_once(db, site, monkeypatch):
    from database import SystemConfig
    from services import followup_engine as fe, fu3_phone_test
    _job(db, "1 Elm St, League City, TX 77573", datetime(2026, 12, 8, 22, tzinfo=UTC), said="Five years.")
    customer = _lead(db, address="7 Main St, Katy, TX 77494")
    _talk(db, customer, datetime(2026, 12, 12, 18, tzinfo=UTC), "Five years.")
    me = _lead(db, address="1 Test Rd, Katy, TX 77494")
    sent = []
    monkeypatch.setattr(fe, "_family_send", lambda db, run, step, lead, kind, subject, body, key, pictures=None,
                        html="": sent.append((lead.id, body, pictures)) or (True, "m1", "mycrmsim", ""))
    SystemConfig.set(db, fu3_phone_test.REQUEST_KEY,
                     json.dumps({"facts_lead_ids": [customer.id], "to_lead_id": me.id}))
    res = fu3_phone_test.run_if_requested(db)
    assert [s[0] for s in sent] == [me.id]                     # only the test phone, never the customer
    assert sent[0][1].startswith("Hey Test! I have a great idea for your fence. Here's a 5-year-old fence we finished")
    assert sent[0][2][0].startswith("https://estimate.example.com/api/public/example-photo/")
    t = res["texts"][0]
    assert (t["version"], t["sent"], t["town"]) == ("age_match", True, "League City")
    assert json.loads(SystemConfig.get(db, fu3_phone_test.RESULT_KEY))["texts"][0]["sent"] is True
    assert fu3_phone_test.run_if_requested(db) is None and len(sent) == 1     # taken: never twice
