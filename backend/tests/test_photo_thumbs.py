"""Small previews for photo grids (Alan, 2026-12-04: Fence Photos → By
customer took forever because every square pulled the full original)."""
import io

from PIL import Image

from api.company_cam import make_thumb


def _jpeg(w, h, exif_orientation=None):
    buf = io.BytesIO()
    img = Image.effect_noise((w, h), 80).convert("RGB")
    if exif_orientation:
        ex = Image.Exif()
        ex[0x0112] = exif_orientation
        img.save(buf, "JPEG", quality=95, exif=ex)
    else:
        img.save(buf, "JPEG", quality=95)
    return buf.getvalue()


def test_thumb_is_small_and_jpeg():
    big = _jpeg(4032, 3024)
    out = make_thumb(big)
    img = Image.open(io.BytesIO(out))
    assert img.format == "JPEG" and max(img.size) <= 480
    assert len(out) < len(big) / 10


def test_thumb_keeps_phone_rotation():
    # A phone portrait shot is stored landscape with an EXIF "rotate" flag.
    out = make_thumb(_jpeg(4000, 3000, exif_orientation=6))
    w, h = Image.open(io.BytesIO(out)).size
    assert h > w


def test_thumb_of_png_with_alpha():
    buf = io.BytesIO()
    Image.new("RGBA", (1000, 800), (10, 20, 30, 128)).save(buf, "PNG")
    out = make_thumb(buf.getvalue())
    assert Image.open(io.BytesIO(out)).mode == "RGB"


def test_not_an_image_gives_none():
    assert make_thumb(b"not a picture") is None


def test_thumb_route_serves_and_remembers(monkeypatch):
    from types import SimpleNamespace
    import api.company_cam as cc

    photo = SimpleNamespace(image_data=_jpeg(3000, 2000), mime="image/jpeg")
    calls = {"n": 0}

    class Q:
        def filter(self, *a):
            return self

        def first(self):
            calls["n"] += 1
            return photo

    db = SimpleNamespace(query=lambda *a: Q(), close=lambda: None)
    monkeypatch.setattr(cc, "get_db", lambda: db)
    cc._thumbs.clear()
    r1 = cc.get_photo_thumb("lead-t", "ph-t", user={})
    r2 = cc.get_photo_thumb("lead-t", "ph-t", user={})
    assert r1.body == r2.body and len(r1.body) < 100_000
    assert calls["n"] == 1  # second time comes from memory, not the database
    assert "max-age" in r1.headers["cache-control"]
