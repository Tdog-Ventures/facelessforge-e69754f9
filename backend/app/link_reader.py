"""Website-link reader for project creation (13 Dec 2026).

Fetches a public web page through the SSRF-hardened public_http layer and
extracts title + readable text to seed a FacelessForge project. Every failure
is an explicit, user-facing LinkReadError — never a silent empty result.
"""
from __future__ import annotations

import logging
import re

import httpx
from bs4 import BeautifulSoup

from .public_http import public_stream

logger = logging.getLogger("facelessforge.link_reader")

MAX_TEXT_CHARS = 8000
MIN_TEXT_CHARS = 120
_ALLOWED_CONTENT_TYPES = ("text/html", "application/xhtml+xml", "text/plain")
_TIMEOUT_SECONDS = 10.0
_MAX_BYTES = 2 * 1024 * 1024


class LinkReadError(ValueError):
    """User-facing link-read failure. Message is safe to show verbatim."""


def _normalise_url(raw: str) -> str:
    url = (raw or "").strip()
    if not url:
        raise LinkReadError("Paste a website link first.")
    if len(url) > 2048:
        raise LinkReadError("That link is too long — paste the page address only.")
    scheme_match = re.match(r"^([a-zA-Z][a-zA-Z0-9+.-]*):", url)
    if scheme_match and scheme_match.group(1).lower() not in ("http", "https"):
        raise LinkReadError("Only http:// or https:// links can be read.")
    if "://" not in url:
        url = "https://" + url
    parsed = httpx.URL(url)
    if parsed.scheme not in ("http", "https"):
        raise LinkReadError("Only http:// or https:// links can be read.")
    if not parsed.host:
        raise LinkReadError("That does not look like a website link.")
    return url


# Boilerplate markers: Wikipedia's "Jump to content / Search / 65 languages"
# chrome lives in divs, not <nav> tags, so tag removal alone missed it
# (13 Dec 2026). Drop elements whose id/class names say navigation.
_BOILERPLATE_RE = re.compile(
    r"(nav|menu|sidebar|toc|breadcrumb|cookie|popup|banner|share|social|"
    r"related|newsletter|jump|language|langlinks|mw-navigation|vector-header|"
    r"vector-menu|mw-portlet|catlinks|navbox|reflist|references|siteSub|"
    r"contentSub|mw-indicators|printfooter)",
    re.IGNORECASE,
)
_CONTENT_ROOT_SELECTORS = (
    "#mw-content-text .mw-parser-output",
    "#mw-content-text",
    "main",
    "article",
    "[role='main']",
    ".mw-parser-output",
)


def _drop_boilerplate(soup) -> None:
    for tag in soup(["script", "style", "noscript", "nav", "header", "footer",
                     "aside", "form", "svg", "iframe", "button", "select"]):
        tag.decompose()
    for tag in list(soup.find_all(True)):
        # Never drop structural containers: Wikipedia's <html> carries
        # "vector-feature-language-..." classes, which match the language
        # marker and would otherwise delete the whole document.
        if tag.name in ("html", "body", "main", "article"):
            continue
        if not getattr(tag, "attrs", None):
            continue
        marker = " ".join(
            [str(tag.get("id") or "")]
            + [str(c) for c in (tag.get("class") or [])]
        )
        if marker.strip() and _BOILERPLATE_RE.search(marker):
            tag.decompose()


def extract_page(html: str, max_chars: int = MAX_TEXT_CHARS) -> dict:
    """Pure extraction: title, meta description, readable text, products, keywords, tone."""
    soup = BeautifulSoup(html, "lxml")
    title = soup.title.string.strip() if soup.title and soup.title.string else ""
    meta_desc = ""
    meta = soup.find("meta", attrs={"name": "description"}) or soup.find(
        "meta", attrs={"property": "og:description"})
    if meta and meta.get("content"):
        meta_desc = " ".join(str(meta["content"]).split())
    # Products/keywords/tone reuse the proven scraper heuristics.
    from .scraper import _detect_brand_tone, _extract_products

    products = _extract_products(soup)
    _drop_boilerplate(soup)
    # Prefer the main/article content root; fall back to the whole body
    # only when the root carries too little text.
    root = None
    for selector in _CONTENT_ROOT_SELECTORS:
        candidate = soup.select_one(selector)
        if candidate is not None:
            root = candidate
            break
    text = ""
    if root is not None:
        text = " ".join(root.get_text(separator=" ").split()).strip()
    if len(text) < MIN_TEXT_CHARS:
        text = " ".join(soup.get_text(separator=" ").split()).strip()
    # Strip residual chrome phrases and a duplicated leading title.
    text = re.sub(r"\bJump to content\b", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if title and text.lower().startswith(title.lower()):
        text = text[len(title):].lstrip(" -–—|")
    text = text[:max_chars].strip()
    words = re.findall(r"[a-z]{4,}", text.lower())
    seen: set[str] = set()
    keywords: list[str] = []
    for w in words:
        if w not in seen:
            seen.add(w)
            keywords.append(w)
        if len(keywords) >= 8:
            break
    return {"title": title, "meta_description": meta_desc, "text": text,
            "products": products, "keywords": keywords,
            "brand_tone": _detect_brand_tone(text + " " + title + " " + meta_desc)}


async def read_link(raw_url: str) -> dict:
    """Fetch + extract a public page. Returns {url, title, meta_description, text, text_length}.

    Raises LinkReadError with a plain-English reason on any failure.
    """
    url = _normalise_url(raw_url)
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS, trust_env=False) as client:
            async with public_stream(client, url) as response:
                if response.status_code >= 400:
                    raise LinkReadError(
                        f"That page answered with an error (HTTP {response.status_code}). "
                        "Check the link opens in a browser, then try again.")
                ctype = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
                if ctype and ctype not in _ALLOWED_CONTENT_TYPES:
                    raise LinkReadError(
                        "That link is not a readable web page (it is "
                        f"{ctype}). Paste the address of a normal web page.")
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > _MAX_BYTES:
                        raise LinkReadError("That page is too large to read (over 2 MB).")
                    body.extend(chunk)
                html = bytes(body).decode(response.encoding or "utf-8", errors="replace")
    except LinkReadError:
        raise
    except ValueError as exc:
        # public_http raises ValueError for blocked/non-public destinations.
        msg = str(exc)
        if "public" in msg.lower() or "resolve" in msg.lower():
            raise LinkReadError(
                "That link cannot be read: the address is not a public website "
                "(private or internal addresses are blocked).") from exc
        raise LinkReadError(f"That link could not be read: {msg}") from exc
    except httpx.HTTPError as exc:
        raise LinkReadError(
            "That page could not be reached. Check the link and your connection, then try again."
        ) from exc

    page = extract_page(html)
    if len(page["text"]) < MIN_TEXT_CHARS:
        raise LinkReadError(
            "That page has almost no readable text (it may need JavaScript or a login). "
            "Try a different page, or type the topic instead.")
    page["url"] = url
    page["text_length"] = len(page["text"])
    return page
