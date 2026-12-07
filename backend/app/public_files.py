"""Resolve public SPA assets without allowing traversal or symlink escapes."""
import html
import re
from pathlib import Path
from fastapi import HTTPException

# Paths copied into HTML attributes. Quotes, angle brackets, and other markup
# are rejected so a crafted /app/... URL cannot break out of og:url.
_CANONICAL_PATH = re.compile(r"^[A-Za-z0-9._~/-]+$")


# Document routes the React app actually renders. Anything else, including
# /docs, is a real 404 instead of the marketing page.
SPA_EXACT = {
    "",
    "login",
    "register",
    "forgot-password",
    "reset-password",
    "privacy",
    "terms",
    "license",
    "pricing",
    "ph",
    "billing",
}


def is_spa_document(full_path: str) -> bool:
    path = (full_path or "").strip("/")
    if path in SPA_EXACT:
        return True
    if path == "app" or path.startswith("app/"):
        return True
    # Public share links are /s/<token> with a single segment.
    if path.startswith("s/") and "/" not in path[2:]:
        return True
    return False


def canonical_url(site: str, full_path: str) -> str:
    """Absolute URL for a public route, or the site root when the path is unsafe."""
    path = (full_path or "").strip("/")
    if not path:
        return site.rstrip("/") + "/"
    segments = path.split("/")
    if ".." in segments or not _CANONICAL_PATH.fullmatch(path):
        return site.rstrip("/") + "/"
    return site.rstrip("/") + "/" + path


def html_text(value: str) -> str:
    """Escape text before it is written into an HTML attribute or element."""
    return html.escape(value, quote=True)


def public_file(root: Path, name: str) -> Path | None:
    root = root.resolve()
    # Reject NUL and backslashes before resolving: Path.resolve() raises
    # ValueError on an embedded NUL, which would surface as a 500 rather than
    # the intended 404.
    if '\\' in name or '\x00' in name:
        raise HTTPException(status_code=404, detail='Not found')
    path = (root / name).resolve()
    if not path.is_relative_to(root):
        raise HTTPException(status_code=404, detail='Not found')
    return path if path.is_file() else None
