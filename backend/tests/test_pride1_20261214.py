"""Pride Loop Phase 1 fixes (14 Dec 2026).

1. Manual-attach licence: archive candidates carrying an allowlisted
   licence pass the guardrail; missing/non-allowlisted licences reject.
2. Fingerprint persistence: evidence stamped against the persisted
   (override-updated) scene matches the render gate's recomputation.
3. Stills are judged on the render crop: _crop_still_to_aspect removes
   edge subjects outside the 9:16 centre crop.
4. StockAttachRequest carries license/license_url end to end.
"""
from __future__ import annotations

from io import BytesIO

from PIL import Image

from backend.app import asset_relevance
from backend.app.models import StockAttachRequest


def _commons_candidate(license_text):
    return {
        "source": "wikimedia_commons",
        "external_id": "12345",
        "download_url": "https://upload.wikimedia.org/wikipedia/commons/a/ab/Example.jpg",
        "license": license_text,
    }


def test_guardrail_accepts_allowlisted_commons_licence():
    assert asset_relevance.web_archive_guardrail(_commons_candidate("CC BY-SA 4.0")) is None
    assert asset_relevance.web_archive_guardrail(_commons_candidate("Public domain")) is None
    assert asset_relevance.web_archive_guardrail(_commons_candidate("CC0")) is None


def test_guardrail_rejects_missing_and_non_allowlisted_licences():
    assert asset_relevance.web_archive_guardrail(_commons_candidate("")) == "license_not_allowed"
    assert asset_relevance.web_archive_guardrail(_commons_candidate(None)) == "license_not_allowed"
    assert asset_relevance.web_archive_guardrail(_commons_candidate("CC BY-NC 4.0")) == "license_not_allowed"
    assert asset_relevance.web_archive_guardrail(_commons_candidate("All rights reserved")) == "license_not_allowed"


def test_guardrail_rejects_untrusted_host():
    cand = _commons_candidate("CC BY 4.0")
    cand["download_url"] = "https://evil.example.com/x.jpg"
    assert asset_relevance.web_archive_guardrail(cand) == "untrusted_host"


def test_stock_attach_request_carries_licence():
    body = StockAttachRequest(
        source="wikimedia_commons", external_id="12345",
        media_type="stock_image", title="Example",
        license="CC BY-SA 4.0", license_url="https://creativecommons.org/licenses/by-sa/4.0/",
    )
    assert body.license == "CC BY-SA 4.0"
    assert body.license_url.endswith("/by-sa/4.0/")


def test_fingerprint_matches_after_override_persisted():
    candidate = {
        "source": "pexels", "external_id": "42",
        "download_url": "https://videos.pexels.com/x.mp4",
        "duration": 12, "width": 1080, "height": 1920,
        "title": "Harbour bridge steelwork",
    }
    persisted_scene = {
        "id": "scene-1",
        "narration_text": "Workers joined the arch in 1930.",
        "search_terms": ["harbour bridge arch construction 1930"],
        "visual_direction": "harbour bridge arch construction 1930",
        "_target_aspect": "9:16",
    }
    stamped = asset_relevance.relevance_fingerprint(candidate, persisted_scene, "harbour bridge arch construction 1930")
    # Render gate recomputes from the persisted scene: must match.
    recomputed = asset_relevance.relevance_fingerprint(candidate, dict(persisted_scene), "harbour bridge arch construction 1930")
    assert stamped == recomputed
    # The old bug: stamping against an in-memory modified scene differed
    # from the persisted scene's fingerprint.
    stale_scene = {**persisted_scene, "search_terms": ["bridge"], "visual_direction": "bridge"}
    assert asset_relevance.relevance_fingerprint(candidate, stale_scene, "harbour bridge arch construction 1930") != stamped


def _edge_subject_jpeg() -> bytes:
    # Wide 16:9 still: red subject block at the far left edge, grey centre.
    img = Image.new("RGB", (1600, 900), (120, 120, 120))
    for x in range(0, 120):
        for y in range(350, 550):
            img.putpixel((x, y), (255, 0, 0))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def test_crop_still_removes_edge_subject_for_9_16():
    cropped = asset_relevance._crop_still_to_aspect(_edge_subject_jpeg(), "9:16")
    assert cropped is not None
    with Image.open(BytesIO(cropped)) as img:
        assert img.size == (360, 640)
        # The red edge block is outside the centre crop: no red pixels.
        reds = sum(1 for px in img.getdata() if px[0] > 200 and px[1] < 80 and px[2] < 80)
        assert reds == 0


def test_crop_still_keeps_centre_subject_for_9_16():
    img = Image.new("RGB", (1600, 900), (120, 120, 120))
    for x in range(750, 850):
        for y in range(400, 500):
            img.putpixel((x, y), (255, 0, 0))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=95)
    cropped = asset_relevance._crop_still_to_aspect(buf.getvalue(), "9:16")
    assert cropped is not None
    with Image.open(BytesIO(cropped)) as out:
        reds = sum(1 for px in out.getdata() if px[0] > 200 and px[1] < 80 and px[2] < 80)
        assert reds > 100


def test_crop_still_aspects_and_failure():
    raw = _edge_subject_jpeg()
    with Image.open(BytesIO(asset_relevance._crop_still_to_aspect(raw, "16:9"))) as img:
        assert img.size == (640, 360)
    with Image.open(BytesIO(asset_relevance._crop_still_to_aspect(raw, "1:1"))) as img:
        assert img.size == (480, 480)
    assert asset_relevance._crop_still_to_aspect(b"not an image", "9:16") is None
