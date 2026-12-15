"""Follow-up #6 video page: anonymous codes, events, robots and team (2026-12-05)."""
import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from jose import jwt  # noqa: E402

from api import video_page as vp  # noqa: E402
from config import get_settings  # noqa: E402
from database import VideoEvent, VideoLink, get_db  # noqa: E402
from services import followup_copy as fc  # noqa: E402
from services import sequence_b_blueprint as bp  # noqa: E402

PHONE = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148"}
ROOT = Path(__file__).resolve().parents[2]


def _client():
    app = FastAPI()
    app.include_router(vp.router, prefix="/api")
    return TestClient(app)


def _link(lead_id="lead-1"):
    db = get_db()
    try:
        url = vp.make_link(db, "https://estimate.sterlingfencetx.com/difference", lead_id=lead_id, run_id="run-1")
        db.commit()
        return url, url.split("?v=")[1]
    finally:
        db.close()


def _events(code):
    db = get_db()
    try:
        return sorted((e.event, e.team) for e in db.query(VideoEvent).filter(VideoEvent.code == code))
    finally:
        db.close()


def test_link_is_https_and_has_no_customer_details():
    url, code = _link()
    assert url.startswith("https://estimate.sterlingfencetx.com/difference?v=")
    assert len(code) >= 8 and "lead-1" not in url
    db = get_db()
    try:
        assert vp.make_link(db, "http://example.com/difference", lead_id="x") == ""     # never insecure
    finally:
        db.close()


def test_open_play_and_marks_recorded_once_each():
    _, code = _link("lead-2")
    c = _client()
    for e in ("open", "open", "play", "p25", "p50", "p75", "p100", "p100"):
        assert c.post("/api/public/video/event", json={"v": code, "e": e, "ver": "sterling-vsl-v2"}, headers=PHONE).status_code == 200
    assert _events(code) == sorted((e, "") for e in ("open", "play", "p25", "p50", "p75", "p100"))
    db = get_db()
    try:
        s = vp.lead_video_summary(db, "lead-2")
        assert set(s) == {"open", "play", "p25", "p50", "p75", "p100"}
    finally:
        db.close()


def test_open_alone_is_not_a_play():
    _, code = _link("lead-3")
    _client().post("/api/public/video/event", json={"v": code, "e": "open"}, headers=PHONE)
    assert _events(code) == [("open", "")]


def test_tap_for_sound_is_recorded_on_its_own():
    _, code = _link("lead-sound")
    c = _client()
    for e in ("open", "play", "sound", "sound"):
        c.post("/api/public/video/event", json={"v": code, "e": e}, headers=PHONE)
    assert _events(code) == [("open", ""), ("play", ""), ("sound", "")]


def test_page_starts_by_itself_muted_with_a_sound_button():
    page = (ROOT / "frontend/public/difference/index.html").read_text()
    for must in ("v.muted = true", "Tap for sound", 'send("sound")', 'id="play"'):
        assert must in page


def test_preview_robots_never_count():
    _, code = _link("lead-4")
    c = _client()
    for ua in ("facebookexternalhit/1.1", "WhatsApp/2.23", ""):
        c.post("/api/public/video/event", json={"v": code, "e": "open"}, headers={"User-Agent": ua})
    assert _events(code) == []


def test_unknown_or_bad_codes_and_events_are_ignored():
    c = _client()
    c.post("/api/public/video/event", json={"v": "madeupcode123", "e": "open"}, headers=PHONE)
    c.post("/api/public/video/event", json={"v": "bad code!", "e": "open"}, headers=PHONE)
    _, code = _link("lead-5")
    c.post("/api/public/video/event", json={"v": code, "e": "deleteeverything"}, headers=PHONE)
    assert _events("madeupcode123") == [] and _events(code) == []


def test_team_phone_is_recorded_as_team_not_customer():
    _, code = _link("lead-6")
    tok = jwt.encode({"sub": "alanbonner", "name": "Alan", "role": "admin"}, get_settings().auth_secret, algorithm="HS256")
    _client().post("/api/public/video/event", json={"v": code, "e": "play"},
                   headers={**PHONE, "Authorization": "Bearer " + tok})
    ev = _events(code)
    assert len(ev) == 1 and ev[0][0] == "play" and ev[0][1]
    db = get_db()
    try:
        assert vp.lead_video_summary(db, "lead-6") == {}
    finally:
        db.close()


def test_6_text_blocks_without_a_secure_link():
    body = bp.slot(6).variants[0].body
    assert fc.render(body, {"first_name": "Ana"}).blocked == "missing_video_url"
    assert fc.render(body, {"first_name": "Ana", "video_url": "http://x.com/difference"}).blocked == "unverified_video_url"
    r = fc.render(body, {"first_name": "Ana", "video_url": "https://estimate.sterlingfencetx.com/difference?v=abcdEFGH1234"})
    assert not r.blocked and r.text.endswith("https://estimate.sterlingfencetx.com/difference?v=abcdEFGH1234")
    assert r.text.startswith("Hey Ana! I wanted to give you a behind-the-scenes look")


def test_page_and_video_are_the_approved_files():
    a = bp.ASSETS["process_video"]
    mp4 = (ROOT / "frontend/public" / a["path"].lstrip("/")).read_bytes()
    assert len(mp4) == a["bytes"] and hashlib.sha256(mp4).hexdigest() == a["sha256"]
    page = (ROOT / "frontend/public/difference/index.html").read_text()
    for must in ('<title>The Sterling Difference</title>', 'og:image" content="https://',
                 'playsinline', a["path"], "See What Goes Into Restoring Your Fence"):
        assert must in page
    import re
    assert not re.search(r"\$\d", page)                             # no prices
    for never in ("<form", "discount", "Book now", "password"):
        assert never not in page
    assert '"source": "/difference"' in (ROOT / "frontend/vercel.json").read_text()


def test_11_owner_message_links_kept_apart_from_6():
    db = get_db()
    try:
        url = vp.make_link(db, "https://estimate.sterlingfencetx.com/owner-message", lead_id="lead-11", slot=11)
        url6 = vp.make_link(db, "https://estimate.sterlingfencetx.com/difference", lead_id="lead-11", slot=6)
        assert vp.make_link(db, "https://estimate.sterlingfencetx.com/x", lead_id="lead-11", slot=99) == ""
        db.commit()
        code, code6 = url.split("?v=")[1], url6.split("?v=")[1]
        assert url.startswith("https://estimate.sterlingfencetx.com/owner-message?v=") and "lead-11" not in url
        link = db.query(VideoLink).filter(VideoLink.code == code).one()
        assert link.slot == 11 and link.asset_version == "sterling-owner-message-v3"
    finally:
        db.close()
    c = _client()
    c.post("/api/public/video/event", json={"v": code, "e": "play", "ver": "sterling-owner-message-v3"}, headers=PHONE)
    c.post("/api/public/video/event", json={"v": code6, "e": "open", "ver": "sterling-vsl-v2"}, headers=PHONE)
    db = get_db()
    try:
        s11 = vp.lead_video_summary(db, "lead-11", "sterling-owner-message-v3")
        s6 = vp.lead_video_summary(db, "lead-11", "sterling-vsl-v2")
        assert set(s11) == {"play"} and set(s6) == {"open"}          # a #6 open never counts as #11
    finally:
        db.close()
