"""Bring-your-own-key storage: user provider keys, encrypted at rest.

Keys are Fernet-encrypted with BYOK_ENCRYPTION_KEY (server env). The API
never returns a stored key value — only a masked suffix. Decryption happens
server-side at generation time only. Key values are never logged.
"""
from __future__ import annotations

import logging
import os

logger = logging.getLogger("facelessforge.byok")

PROVIDERS = ("deepseek", "anthropic", "gemini", "openai", "groq", "ollama", "elevenlabs")
KEY_PROVIDERS = ("deepseek", "anthropic", "gemini", "openai", "groq", "elevenlabs")
# LLM providers only — ElevenLabs is a voice key, never an LLM route.
LLM_KEY_PROVIDERS = ("deepseek", "anthropic", "gemini", "openai", "groq")


def _fernet():
    key = (os.environ.get("BYOK_ENCRYPTION_KEY") or "").strip()
    if not key:
        return None
    try:
        from cryptography.fernet import Fernet
        return Fernet(key.encode())
    except Exception:
        logger.warning("BYOK encryption key unusable")
        return None


def encryption_available() -> bool:
    return _fernet() is not None


def encrypt_key(plaintext: str) -> str | None:
    f = _fernet()
    if f is None:
        return None
    return f.encrypt(plaintext.strip().encode()).decode()


def decrypt_key(ciphertext: str) -> str | None:
    f = _fernet()
    if f is None or not ciphertext:
        return None
    try:
        return f.decrypt(ciphertext.encode()).decode()
    except Exception:
        logger.warning("BYOK decrypt failed")
        return None


def suffix_of(plaintext: str) -> str:
    k = (plaintext or "").strip()
    return k[-4:] if len(k) >= 4 else ""


def masked_view(stored: dict | None) -> dict:
    """Frontend-safe view: saved flags + suffixes only, never ciphertext."""
    stored = stored or {}
    out = {}
    for p in KEY_PROVIDERS:
        entry = stored.get(p) or {}
        out[p] = {
            "saved": bool(entry.get("ciphertext")),
            "suffix": entry.get("suffix") or "",
        }
    return out


def decrypted_keys(stored: dict | None) -> dict:
    """{provider: plaintext} for providers with a usable saved key."""
    stored = stored or {}
    out = {}
    for p in KEY_PROVIDERS:
        entry = stored.get(p) or {}
        ct = entry.get("ciphertext")
        if ct:
            pt = decrypt_key(ct)
            if pt:
                out[p] = pt
    return out
