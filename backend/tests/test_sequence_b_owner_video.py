"""Follow-up #11 video version (owner brief 2026-12-08): the V3 owner
message, its page, the video email, and the plain email staying the safe
default. Nothing here sends, publishes or enrolls anyone."""
import dataclasses
import hashlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from services import owner_letter  # noqa: E402
from services import sequence_b_blueprint as bp  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
PAGE_DIR = ROOT / "frontend" / "public" / "owner-message"
VIDEO_URL = "https://estimate.sterlingfencetx.com/owner-message?v=abcDEF123_-x"
THUMB = "https://estimate.sterlingfencetx.com/owner-message/email-thumbnail.jpg"


def _approved_video():
    """bp with the video wording approved (as if Alan said yes), for tests."""
    s = bp.slot(11)
    vs = tuple(dataclasses.replace(v, approved=True) if v.key == "video_email" else v for v in s.variants)
    return dataclasses.replace(s, variants=vs)


def _ready(**kw):
    base = dict(name="Michael Jones", owner_video_on=True, owner_video_url=VIDEO_URL,
                assets_ready={"owner_video": True})
    base.update(kw)
    return bp.LeadFacts(**base)


def test_v3_file_is_the_uploaded_original_unchanged():
    a = bp.ASSETS["owner_video"]
    f = PAGE_DIR / "sterling-owner-message-v3.mp4"
    assert f.stat().st_size == a["bytes"] == 19_701_580
    assert hashlib.sha256(f.read_bytes()).hexdigest() == a["sha256"]
    assert a["path"] == "/owner-message/sterling-owner-message-v3.mp4" and a["duration_s"] == 20.37


def test_day3_video_untouched_and_separate():
    d = bp.ASSETS["process_video"]
    assert d["version"] == "sterling-vsl-v2" and d["page"] == "/difference"
    f = ROOT / "frontend" / "public" / "difference" / "sterling-difference-v2.mp4"
    assert hashlib.sha256(f.read_bytes()).hexdigest() == d["sha256"]
    assert bp.ASSETS["owner_video"]["page"] != d["page"]


def test_page_is_plain_no_autoplay_and_route_exists():
    html = (PAGE_DIR / "index.html").read_text()
    assert "<title>A message from Alan</title>" in html
    import re
    tag = re.search(r"<video[^>]*>", html).group(0)
    assert "autoplay" not in tag and "playsinline" in tag and "controls" in tag and "muted" not in tag
    assert 'poster="/owner-message/poster.jpg"' in html and "noindex" in html
    for banned in ("<form", "estimate.sterlingfencetx.com/p/", "/b/", "deposit", "$"):
        assert banned not in html.split("<script>")[0], banned
    rewrites = json.loads((ROOT / "frontend" / "vercel.json").read_text())["rewrites"]
    srcs = [r["source"] for r in rewrites]
    assert {"source": "/owner-message", "destination": "/owner-message/index.html"} in rewrites
    assert srcs.index("/owner-message") < srcs.index("/(.*)")          # before the app catch-all
    for f in ("poster.jpg", "email-thumbnail.jpg", "preview.jpg"):
        assert (PAGE_DIR / f).stat().st_size < 300_000


def test_plain_email_is_the_default_until_everything_is_ready(monkeypatch):
    # Wording approved 2026-12-10: the video version goes only when everything below is ready.
    assert [t.variant.key for t in bp.preview(11, _ready(), None)] == ["video_email"]
    # Any one missing piece -> plain email (never a broken or missing link).
    for missing in (dict(owner_video_on=False), dict(owner_video_url=""),
                    dict(owner_video_url="http://estimate.sterlingfencetx.com/owner-message"),
                    dict(assets_ready={"owner_video": False}), dict(assets_ready={})):
        assert [t.variant.key for t in bp.preview(11, _ready(**missing), None)] == ["personal_email"], missing
    # Exactly one #11 either way.
    assert len(bp.choose(11, _ready(), None)) == 1


def test_video_email_words_and_no_email_is_skipped(monkeypatch):
    monkeypatch.setitem(bp.BY_NUMBER, 11, _approved_video())
    t = bp.preview(11, _ready(), {"clauses": {"vm_initial": "Christmas offer"}})[0]
    assert t.blocked == "" and t.variant.subject == "Just wanted to say thank you"
    assert t.rendered.text == ("Hey Michael,\n\nI just wanted to personally thank you for taking the time to "
                               "consider Sterling. I know your time is valuable, and I genuinely appreciate the "
                               "opportunity to connect with you.\n\nI put together a quick video message for you "
                               "below.\n\n" + VIDEO_URL + "\n\nHope you and your family are doing well!\n\n"
                               "Alan\nOwner | Sterling Fence Staining")
    assert "earn your business" not in t.rendered.text
    assert "Christmas" not in t.rendered.text and "[" not in t.rendered.text
    assert bp.preview(11, _ready(name=""), None)[0].rendered.text.startswith("Hey there,")
    t = bp.preview(11, _ready(email_usable=False), None)
    assert len(t) == 1 and t[0].send_kind == "email" and "skipped" in t[0].blocked   # no SMS fallback


def test_video_letter_html_text_and_blocks(monkeypatch):
    monkeypatch.setitem(bp.BY_NUMBER, 11, _approved_video())
    body = bp.preview(11, _ready(), None)[0].rendered.text
    ltr = owner_letter.build_video(body, "Anything we can do to help?", video_url=VIDEO_URL,
                                   thumbnail_url=THUMB, postal_address="123 Example St, Houston, TX")
    assert not ltr.blocked
    h = ltr.html
    assert h.count(f'href="{VIDEO_URL}"') == 2                              # picture + text link
    assert f'src="{THUMB}"' in h and 'alt="Play a quick video message from Alan"' in h
    assert ">Watch my quick video message.</a>" in h
    assert "<video" not in h and "autoplay" not in h and ".mp4" not in h      # never attached/embedded
    assert h.index("quick video message for you below") < h.index(THUMB) < h.index("Watch my quick") \
        < h.index("Hope you and your family") < h.index("Owner | Sterling")
    assert "123 Example St" in h and "UNSUBSCRIBE" in h
    assert f"below.\n\n{VIDEO_URL}\n\nHope you" in ltr.text and "UNSUBSCRIBE" in ltr.text   # plain-text version
    assert owner_letter.build_video(body, "x", video_url="", thumbnail_url=THUMB, postal_address="a").blocked
    assert owner_letter.build_video(body, "x", video_url="http://x.com/a", thumbnail_url=THUMB,
                                    postal_address="a").blocked == "owner video link not verified"
    assert owner_letter.build_video(body, "x", video_url=VIDEO_URL, thumbnail_url="",
                                    postal_address="a").blocked == "video thumbnail not hosted"
    assert owner_letter.build_video(body, "x", video_url=VIDEO_URL, thumbnail_url=THUMB,
                                    postal_address="").blocked == "business_postal_address not set"
    assert owner_letter.build_video("Hey,\n\nno link here", "x", video_url=VIDEO_URL, thumbnail_url=THUMB,
                                    postal_address="a").blocked == "video wording has no video spot"


def test_day_21_10am_and_sunday_moves_to_opening():
    from datetime import datetime
    from services.contact_hours import CENTRAL
    def at(y, mo, d, h, mi):
        return datetime(y, mo, d, h, mi, tzinfo=CENTRAL)
    d = bp.due_at(11, at(2026, 12, 7, 15, 30)).astimezone(CENTRAL)
    assert (d.month, d.day, d.hour, d.minute) == (12, 28, 10, 0)
    d = bp.due_at(11, at(2026, 12, 13, 18, 0)).astimezone(CENTRAL)          # Day 21 = Sun Jan 3
    assert d.strftime("%a %H:%M") == "Sun 11:00"
    d = bp.due_at(11, at(2027, 2, 21, 9, 0)).astimezone(CENTRAL)            # across DST (Mar 14)
    assert (d.month, d.day, d.hour) == (3, 14, 11)                         # a Sunday -> 11:00
    assert bp.due_at(12, at(2026, 12, 7, 15, 30)) is not None                 # #12 unchanged: own rules
