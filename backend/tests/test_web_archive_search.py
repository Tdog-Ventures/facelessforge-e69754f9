"""Web-archive fallback guardrails (Troy, 12 Dec 2026).

When stock cannot serve a scene, aggregated search also queries
Wikimedia Commons and Internet Archive. Only public-domain / CC0 /
CC BY / CC BY-SA material may pass, downloads stay on archive hosts,
and inspection re-checks both before any download.
"""
from app import stock
from app.asset_relevance import web_archive_guardrail


def test_license_allowlist():
    assert stock.license_is_allowed("Public domain")
    assert stock.license_is_allowed("CC0")
    assert stock.license_is_allowed("CC BY 4.0")
    assert stock.license_is_allowed("CC BY-SA 3.0")
    assert stock.license_is_allowed("Creative Commons Attribution 2.0")
    assert not stock.license_is_allowed("CC BY-NC 4.0")
    assert not stock.license_is_allowed("CC BY-ND 4.0")
    assert not stock.license_is_allowed("CC BY-NC-SA 4.0")
    assert not stock.license_is_allowed("Copyrighted free use")
    assert not stock.license_is_allowed("Fair use")
    assert not stock.license_is_allowed("")


def test_archive_license_url():
    assert stock._archive_license_ok("https://creativecommons.org/licenses/by/4.0/")
    assert stock._archive_license_ok("https://creativecommons.org/licenses/by-sa/3.0/")
    assert stock._archive_license_ok("https://creativecommons.org/publicdomain/zero/1.0/")
    assert not stock._archive_license_ok("https://creativecommons.org/licenses/by-nc/4.0/")
    assert not stock._archive_license_ok("https://creativecommons.org/licenses/by-nd/4.0/")
    assert not stock._archive_license_ok("")


def _commons_page(license_name="CC BY-SA 4.0", mime="video/webm", width=1280):
    return {
        "pageid": 42,
        "title": "File:Rugby league match 1970.webm",
        "imageinfo": [{
            "url": "https://upload.wikimedia.org/wikipedia/commons/x/Rugby.webm",
            "thumburl": "https://upload.wikimedia.org/thumb.jpg",
            "descriptionurl": "https://commons.wikimedia.org/wiki/File:Rugby.webm",
            "mime": mime, "width": width, "height": 720, "duration": 42,
            "extmetadata": {
                "LicenseShortName": {"value": license_name},
                "LicenseUrl": {"value": "https://creativecommons.org/licenses/by-sa/4.0/"},
                "Artist": {"value": "<a href='#'>Archivist</a>"},
            },
        }],
    }


def test_commons_normalisation_keeps_license_and_attribution():
    item = stock._normalise_commons_page(_commons_page(), "rugby league")
    assert item["source"] == "wikimedia_commons"
    assert item["media_type"] == "stock_video"
    assert item["license"] == "CC BY-SA 4.0"
    assert item["attribution_name"] == "Archivist"
    assert item["duration"] == 42


def test_commons_normalisation_rejects_nc_and_small():
    assert stock._normalise_commons_page(_commons_page("CC BY-NC 4.0"), "q") is None
    assert stock._normalise_commons_page(_commons_page(width=320), "q") is None
    assert stock._normalise_commons_page(_commons_page(mime="audio/ogg"), "q") is None


def test_guardrail_hosts_and_license():
    ok = {"source": "wikimedia_commons", "download_url": "https://upload.wikimedia.org/x.webm", "license": "CC BY 4.0"}
    assert web_archive_guardrail(ok) is None
    ia = {"source": "internet_archive", "download_url": "https://archive.org/download/id/f.mp4", "license": "https://creativecommons.org/licenses/by/4.0/"}
    assert web_archive_guardrail(ia) is None
    evil = {"source": "wikimedia_commons", "download_url": "https://evil.example/x.webm", "license": "CC BY 4.0"}
    assert web_archive_guardrail(evil) == "untrusted_host"
    nc = {"source": "internet_archive", "download_url": "https://archive.org/download/id/f.mp4", "license": "CC BY-NC 4.0"}
    assert web_archive_guardrail(nc) == "license_not_allowed"
    stock_item = {"source": "pexels", "download_url": "https://videos.pexels.com/x.mp4"}
    assert web_archive_guardrail(stock_item) is None


def test_web_archive_switch(monkeypatch):
    monkeypatch.setenv("WEB_ARCHIVE_SEARCH_ENABLED", "false")
    assert stock.web_archive_enabled() is False
    monkeypatch.setenv("WEB_ARCHIVE_SEARCH_ENABLED", "true")
    assert stock.web_archive_enabled() is True
    monkeypatch.delenv("WEB_ARCHIVE_SEARCH_ENABLED")
    assert stock.web_archive_enabled() is True


def test_web_query_variants_broaden():
    variants = stock.web_query_variants("1970s rugby league NSW Blues")
    assert variants[0] == "1970s rugby league NSW Blues"
    assert "rugby league NSW Blues" in variants
    assert variants[-1] == "rugby league"
    assert stock.web_query_variants("rugby league") == ["rugby league"]
    assert stock.web_query_variants("") == []
