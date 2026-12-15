"""Website-link input: preview derivation + SSRF rejection + create stores source."""
import asyncio
import pytest
from fastapi import HTTPException

from app.routes.api import _derive_from_url_fields, preview_project_from_url, FromUrlPreviewRequest


def test_derive_fields_from_scrape():
    data = {
        "title": "Sydney Harbour Bridge",
        "text": "The Sydney Harbour Bridge is a steel through arch bridge across Sydney Harbour. It opened in 1932.",
        "keywords": ["sydney", "harbour", "bridge", "steel"],
        "products": [],
        "brand_tone": "curious-expert",
    }
    out = _derive_from_url_fields(data, "https://en.wikipedia.org/wiki/Sydney_Harbour_Bridge")
    assert out["suggested_name"] == "Sydney Harbour Bridge"
    assert len(out["suggested_niche"]) >= 3
    assert len(out["suggested_topic"]) >= 10
    assert "1932" in out["suggested_topic"]
    assert out["suggested_tone"] == "curious-expert"
    assert out["source_url"].startswith("https://")


def test_derive_fields_fallbacks():
    out = _derive_from_url_fields({"title": "", "text": "", "keywords": [], "products": [], "brand_tone": "bogus"}, "https://example.com/x")
    assert out["suggested_name"]
    assert len(out["suggested_topic"]) >= 10
    assert out["suggested_tone"] == "calm-authoritative"


def test_preview_rejects_private_ip():
    user = {"id": "u1", "role": "creator"}
    with pytest.raises(HTTPException) as exc:
        asyncio.run(preview_project_from_url(FromUrlPreviewRequest(url="http://127.0.0.1/admin"), user=user))
    assert exc.value.status_code == 422


def test_preview_blocks_viewer():
    user = {"id": "u2", "role": "viewer"}
    with pytest.raises(HTTPException) as exc:
        asyncio.run(preview_project_from_url(FromUrlPreviewRequest(url="https://example.com"), user=user))
    assert exc.value.status_code == 403


def test_project_create_model_accepts_source_fields():
    from app.models import ProjectCreate
    body = ProjectCreate(
        name="Test", niche="history", topic="A topic that is long enough",
        audience="general", tone="calm-authoritative", target_duration=90,
        source_url="https://example.com/page", source_excerpt="Some excerpt text",
    )
    assert body.source_url == "https://example.com/page"
    assert body.source_excerpt == "Some excerpt text"
