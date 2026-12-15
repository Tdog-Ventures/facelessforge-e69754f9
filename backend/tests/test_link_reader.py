"""Website-link reader: guards, extraction, project creation, prompt wiring.

13 Dec 2026. Troy ordered the link reader built into FacelessForge stage 1.
"""
from __future__ import annotations

import socket
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from backend.app import link_reader
from backend.app.generation import _source_material_block
from backend.app.link_reader import LinkReadError, extract_page, read_link
from backend.app.models import ProjectCreate
from backend.app.routes import api as api_routes

FIXTURE_HTML = """
<html><head><title>Solar Panels Explained</title>
<meta name="description" content="How solar panels turn sunlight into power.">
<style>.x{color:red}</style><script>alert('no')</script></head>
<body><nav>Home Products Contact</nav><header>Site header junk</header>
<main><h1>Solar Panels Explained</h1>
<p>Solar panels convert sunlight into electricity using photovoltaic cells.
A typical rooftop system produces enough power for a family home and feeds
surplus energy back into the grid during the middle of the day.</p>
<p>Modern panels last twenty five years or more and need very little
maintenance beyond occasional cleaning and inverter checks.</p></main>
<footer>Copyright junk footer text</footer></body></html>
"""


def _mock_public_dns(monkeypatch):
    monkeypatch.setattr(
        socket, "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )


def _mock_transport(monkeypatch, handler):
    original = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient",
        lambda **kw: original(transport=httpx.MockTransport(handler), **kw),
    )


# ---------- extraction (pure) ----------

def test_extract_page_strips_boilerplate_and_scripts():
    page = extract_page(FIXTURE_HTML)
    assert page["title"] == "Solar Panels Explained"
    assert page["meta_description"].startswith("How solar panels")
    assert "photovoltaic" in page["text"]
    assert "alert" not in page["text"]
    assert "Site header junk" not in page["text"]
    assert "Copyright junk" not in page["text"]


def test_extract_page_caps_text():
    page = extract_page("<html><body><p>" + "word " * 5000 + "</p></body></html>", max_chars=100)
    assert len(page["text"]) <= 100


# ---------- URL guards ----------

@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.com/x", "data:text/html,hi"])
async def test_non_http_schemes_rejected(url):
    with pytest.raises(LinkReadError):
        await read_link(url)


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["http://127.0.0.1/admin", "http://169.254.169.254/latest/meta-data/", "http://[::1]/"])
async def test_private_destinations_rejected_before_network(monkeypatch, url):
    reached = []
    _mock_transport(monkeypatch, lambda req: (reached.append(req), httpx.Response(200, text=FIXTURE_HTML))[1])
    with pytest.raises(LinkReadError):
        await read_link(url)
    assert reached == []


@pytest.mark.asyncio
async def test_redirect_to_private_host_rejected(monkeypatch):
    _mock_public_dns(monkeypatch)
    seen = []

    def respond(req):
        seen.append(req)
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/"})

    _mock_transport(monkeypatch, respond)
    with pytest.raises(LinkReadError):
        await read_link("https://public.example/")
    assert len(seen) == 1  # second hop never requested


@pytest.mark.asyncio
async def test_non_html_content_type_rejected(monkeypatch):
    _mock_public_dns(monkeypatch)
    _mock_transport(monkeypatch, lambda req: httpx.Response(
        200, content=b"%PDF-1.4 binary", headers={"content-type": "application/pdf"}))
    with pytest.raises(LinkReadError, match="not a readable web page"):
        await read_link("https://public.example/file.pdf")


@pytest.mark.asyncio
async def test_empty_page_is_explicit_error(monkeypatch):
    _mock_public_dns(monkeypatch)
    _mock_transport(monkeypatch, lambda req: httpx.Response(
        200, text="<html><body><p>hi</p></body></html>",
        headers={"content-type": "text/html"}))
    with pytest.raises(LinkReadError, match="almost no readable text"):
        await read_link("https://public.example/")


@pytest.mark.asyncio
async def test_http_error_status_is_explicit(monkeypatch):
    _mock_public_dns(monkeypatch)
    _mock_transport(monkeypatch, lambda req: httpx.Response(404, text="nope"))
    with pytest.raises(LinkReadError, match="HTTP 404"):
        await read_link("https://public.example/missing")


@pytest.mark.asyncio
async def test_public_page_reads_end_to_end(monkeypatch):
    _mock_public_dns(monkeypatch)
    _mock_transport(monkeypatch, lambda req: httpx.Response(
        200, text=FIXTURE_HTML, headers={"content-type": "text/html; charset=utf-8"}))
    page = await read_link("https://public.example/solar")
    assert page["title"] == "Solar Panels Explained"
    assert "photovoltaic" in page["text"]
    assert page["text_length"] >= 120


# ---------- model validation ----------

def test_typed_path_still_requires_niche_and_topic():
    with pytest.raises(ValidationError):
        ProjectCreate(name="x", niche="", topic="", audience="", tone="calm", target_duration=30)
    ok = ProjectCreate(name="x", niche="solar", topic="How solar panels work",
                       audience="homeowners", tone="calm", target_duration=30)
    assert ok.source_url is None


def test_link_path_makes_typed_fields_optional():
    body = ProjectCreate(source_url="https://public.example/solar", tone="calm", target_duration=30)
    assert body.source_url.endswith("/solar")


# ---------- project creation ----------

class _Projects:
    def __init__(self):
        self.inserted = []

    async def insert_one(self, doc):
        self.inserted.append(doc)


class _Attempts:
    def __init__(self):
        self.rows = []

    async def count_documents(self, _q):
        return len(self.rows)

    async def insert_one(self, doc):
        self.rows.append(doc)


class _DB:
    def __init__(self):
        self.projects = _Projects()
        self.link_read_attempts = _Attempts()


_USER = {"id": "user-1", "role": "creator"}


@pytest.mark.asyncio
async def test_create_with_link_stores_source_and_derives_topic(monkeypatch):
    db = _DB()
    monkeypatch.setattr(api_routes, "get_db", lambda: db)

    async def fake_read(url):
        return {"url": url, "title": "Solar Panels Explained",
                "meta_description": "", "text": "photovoltaic cells " * 20,
                "text_length": 400, "products": [], "keywords": ["solar"],
                "brand_tone": "curious-expert"}

    monkeypatch.setattr(link_reader, "read_link", fake_read)
    body = ProjectCreate(source_url="https://public.example/solar", tone="calm", target_duration=30)
    result = await api_routes.create_project(body, user=dict(_USER))
    assert db.projects.inserted, "project was not inserted"
    proj = db.projects.inserted[0]
    assert proj["source_url"] == "https://public.example/solar"
    assert proj["source_title"] == "Solar Panels Explained"
    assert "photovoltaic" in proj["source_text"]
    assert proj["topic"] == "Solar Panels Explained"
    assert proj["name"] == "Solar Panels Explained"
    assert proj["source_excerpt"].startswith("photovoltaic")
    assert result["id"] == proj["id"]


@pytest.mark.asyncio
async def test_preview_derives_reviewable_fields(monkeypatch):
    db = _DB()
    monkeypatch.setattr(api_routes, "get_db", lambda: db)

    async def fake_read(url):
        return {"url": url, "title": "Solar Panels Explained",
                "meta_description": "", "text": "photovoltaic cells " * 20,
                "text_length": 400, "products": ["Solar Panel Kit"],
                "keywords": ["solar", "panels"], "brand_tone": "curious-expert"}

    monkeypatch.setattr(link_reader, "read_link", fake_read)
    body = api_routes.FromUrlPreviewRequest(url="https://public.example/solar")
    result = await api_routes.preview_project_from_url(body, user=dict(_USER))
    assert result["suggested_name"] == "Solar Panels Explained"
    assert "Solar Panels Explained" in result["suggested_topic"]
    assert result["excerpt"].startswith("photovoltaic")
    assert db.projects.inserted == []  # preview creates nothing


@pytest.mark.asyncio
async def test_create_with_bad_link_fails_loudly_and_creates_nothing(monkeypatch):
    db = _DB()
    monkeypatch.setattr(api_routes, "get_db", lambda: db)

    async def bad_read(url):
        raise LinkReadError("That page could not be reached.")

    monkeypatch.setattr(link_reader, "read_link", bad_read)
    body = ProjectCreate(source_url="https://dead.example/", tone="calm", target_duration=30)
    with pytest.raises(HTTPException) as exc:
        await api_routes.create_project(body, user=dict(_USER))
    assert exc.value.status_code == 422
    assert "could not be reached" in exc.value.detail
    assert db.projects.inserted == []


@pytest.mark.asyncio
async def test_typed_create_unchanged(monkeypatch):
    db = _DB()
    monkeypatch.setattr(api_routes, "get_db", lambda: db)
    body = ProjectCreate(name="Launch", niche="solar", topic="How solar panels work",
                         audience="homeowners", tone="calm", target_duration=30)
    await api_routes.create_project(body, user=dict(_USER))
    proj = db.projects.inserted[0]
    assert proj["topic"] == "How solar panels work"
    assert proj["source_url"] is None
    assert proj["source_text"] is None


# ---------- prompt wiring ----------

def test_source_material_block_only_when_text_present():
    assert _source_material_block({"topic": "x"}) == ""
    block = _source_material_block({
        "source_url": "https://public.example/solar",
        "source_title": "Solar Panels Explained",
        "source_text": "photovoltaic cells convert sunlight",
    })
    assert "SOURCE MATERIAL" in block
    assert "photovoltaic" in block
    assert "do not invent" in block.lower()
