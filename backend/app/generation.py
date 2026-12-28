"""LLM-based generation — local Ollama primary, Anthropic Claude backup.

Produces structured JSON for: Script, Scene plan, Metadata, Thumbnail concepts.
Falls back to deterministic generation if no LLM is available.
"""
from __future__ import annotations
from app.scene_terms import derive_search_terms, derive_visual_query
from app.visual_query import extract_visual_keywords, is_garbage_token, truncate_words
from app.timing import TimingContract, normalize_scene_timeline, target_word_count, words_per_minute

import json
import logging
import os
from dotenv import load_dotenv
try:
    # Production configuration is supplied by systemd.  The repository .env
    # file is intentionally not readable by the service account, so it must
    # remain optional when this module is imported by the API router.
    load_dotenv()
except OSError:
    pass

import math
import random
import re
import uuid
from pathlib import Path
from typing import Optional

import httpx

logger = logging.getLogger("facelessforge.generation")

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"

# FIX 1: Strip BEAT markers and other structural labels from text paths.
# LLMs sometimes leak section labels like "BEAT 1", "Beat 2: ...", or
# "INTRO/OUTRO/CTA" into narration/caption text — these are internal
# scaffolding and must never reach the renderer (would burn into the video).
_BEAT_MARKER_RE = re.compile(r"BEAT\s*\d+", re.IGNORECASE)
_SECTION_LABEL_RE = re.compile(
    r"^\s*(HOOK|INTRO|OUTRO|CTA|SCENE\s*\d*|BEAT\s*\d*)\s*[:\-–—]\s*",
    re.IGNORECASE | re.MULTILINE,
)


def strip_beat_markers(text: str) -> str:
    """Remove BEAT markers and leading section labels from script text.

    Applied to every narration/caption path before it reaches the renderer.
    Safe to call on empty/None values.
    """
    if not text:
        return ""
    cleaned = _BEAT_MARKER_RE.sub("", text or "")
    cleaned = _SECTION_LABEL_RE.sub("", cleaned)
    # Collapse whitespace introduced by removals
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\n{2,}", "\n", cleaned)
    return cleaned.strip()


# Backwards-compat: also exported as `strip_beat_artifacts` for any importer
# that uses the old name.
strip_beat_artifacts = strip_beat_markers


UNSUPPORTED_TOOL_CLAIMS = ("zapier", "notion", "airtable", "canva", "airtasker")

# Common words that are only "unsupported tool claims" when the brand itself
# is named. Matching case-insensitively discarded scripts for trivial words —
# e.g. every educational script about the *notion* of discipline died on the
# lowercase token "notion".
CASE_SENSITIVE_TOOL_CLAIMS = frozenset({"notion"})


def find_unsupported_tool_claims(script: dict, project: dict) -> list[str]:
    """Return third-party tools the model invented for an unrelated topic.

    The old script prompt actively told the model to name Zapier/Notion/etc.
    A generated script may only mention one of these when the project brief
    already names it. Manual scripts are user-authored and are not rewritten.
    """
    if not isinstance(script, dict):
        return []
    project = project or {}
    brief = project.get("structured_brief") or {}
    raw_grounded = " ".join(str(value or "") for value in (
        project.get("topic"), project.get("niche"), project.get("audience"),
        project.get("name"), brief.get("service"), brief.get("offer"),
        brief.get("audience"), brief.get("location"), brief.get("problem"),
    ))
    raw_generated = " ".join(str(value or "") for value in (
        script.get("full_script"), script.get("selected_hook"),
        script.get("cta_block"),
        " ".join(str(x) for x in (script.get("retention_beats") or [])),
    ))

    def _claims(term: str, raw: str) -> bool:
        # Case-sensitive terms require the brand casing ("Notion"); all
        # others match the lowercased text like before.
        if term in CASE_SENSITIVE_TOOL_CLAIMS:
            return bool(re.search(rf"\b{re.escape(term.capitalize())}\b", raw))
        return bool(re.search(rf"\b{re.escape(term)}\b", raw.lower()))

    return [
        term for term in UNSUPPORTED_TOOL_CLAIMS
        if _claims(term, raw_generated) and not _claims(term, raw_grounded)
    ]


def _load_prompt_template(name: str) -> Optional[str]:
    """Load a prompt template from app/prompts/, None if missing/unreadable."""
    try:
        return (PROMPTS_DIR / name).read_text(encoding="utf-8")
    except OSError as e:
        logger.warning("Prompt template %s unavailable: %s", name, e)
        return None


def _is_educational_topic(project: dict) -> bool:
    """Route pet / educational topics to the educational script template."""
    topic = (project.get("topic") or project.get("title") or "").lower()
    audience = (project.get("audience") or "").strip().lower()
    return True if any(k in (topic+" "+audience) for k in ["pet","dog","cat","mental","health","how much"]) else False


def _source_material_block(project: dict) -> str:
    """Source-material prompt block when the project was created from a link."""
    text = (project.get("source_text") or project.get("source_excerpt") or "").strip()
    if not text:
        return ""
    title = (project.get("source_title") or "").strip()
    url = (project.get("source_url") or "").strip()
    header = "SOURCE MATERIAL"
    if title:
        header += f" — from the page titled \"{title}\""
    if url:
        header += f" ({url})"
    return (
        f"\n\n{header}:\n{text}\n\n"
        "Base the script on this source material. Use its facts, names and "
        "offerings; do not invent facts, prices or claims that are not in it. "
        "If the material is thin on a point, stay general rather than making "
        "details up."
    )


def _render_educational_prompt(project: dict, template: str, target_words: int) -> str:
    """Fill the educational template placeholders from the project."""
    filled = template
    replacements = {
        "{topic}": project.get("topic") or project.get("title") or "this subject",
        "{audience}": project.get("audience") or "general audience",
        "{tone}": project.get("tone") or "documentary",
        "{voice}": project.get("voice_style") or "neutral male narrator",
        "{visual}": project.get("visual_style") or "cinematic b-roll",
        "{cta}": (goal_cta_directive(project) + " " + (project.get("cta") or "")).strip() or "Subscribe for more videos like this.",
    }
    for key, value in replacements.items():
        filled = filled.replace(key, str(value))
    return filled + f"""

Respond with strict JSON in this exact shape:
{{
  "hook_option_one": "short curiosity hook under 15 words",
  "hook_option_two": "second hook option",
  "hook_option_three": "third hook option",
  "selected_hook": "the best hook from the three",
  "answer_sentence": "one sentence stating the core answer to the topic question",
  "full_script": "THE FULL SCRIPT AS ONE SINGLE STRING. Do NOT use a list or array here.",
  "retention_beats": ["beat 1", "beat 2", "beat 3"],
  "cta_block": "call to action"
}}

CRITICAL: full_script must be ONE continuous string of ~{target_words} words, not a list or object. Count words before responding.
PAYOFF RULE: the first two sentences of full_script must state the core answer to the topic plainly — the viewer gets the payoff within the first five seconds, then the script explains and expands. Put that answer in answer_sentence exactly as it appears in full_script. Do not bury the answer later in the script."""


def _llm_available() -> bool:
    """Return True if any LLM provider is configured."""
    return bool(os.environ.get("OLLAMA_MODEL", "").strip()) or bool(
        os.environ.get("ANTHROPIC_API_KEY", "").strip()
    )


def _extract_json(text: str) -> Optional[dict]:
    """Extract the first JSON object from a string, stripping markdown fences."""
    if not text:
        return None
    text = text.strip()
    text = re.sub(r"^```json\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^```\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    # Extract first balanced JSON object
    match = re.search(r"(\{.*\})", text, re.DOTALL)
    if not match:
        return None
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError:
        return None



def _ollama_reachability_hint(url: str) -> str:
    """Tell operators why a localhost Ollama URL fails inside a bridge container."""
    host = (url or "").lower()
    if "127.0.0.1" not in host and "localhost" not in host:
        return ""
    return (
        " A container on a Docker bridge cannot reach the host at 127.0.0.1. "
        "Keep Ollama bound to the host loopback, start the app with "
        "--add-host=host.docker.internal:host-gateway, and set "
        "OLLAMA_URL=http://host.docker.internal:11434/api/generate."
    )



def _preferred_provider_key() -> str:
    try:
        from .cost_telemetry import get_context
        raw = str(get_context().get("preferred_provider") or "").strip().lower()
    except Exception:
        raw = ""
    if raw.startswith("anthropic") or raw.startswith("claude"):
        return "anthropic"
    if raw.startswith("gemini") or raw.startswith("google"):
        return "gemini"
    if raw.startswith("openai") or raw.startswith("gpt"):
        return "openai"
    if raw.startswith("groq"):
        return "groq"
    if raw.startswith("ollama") or raw.startswith("local"):
        return "ollama"
    return "deepseek"


def provider_chain() -> list:
    """Cloud provider order: the user's preferred provider first."""
    # Kimi removed 13 Dec 2026: its fallback key is dead (401 on probe) —
    # a silently-failing chain step helps no one. Live providers only.
    order = ["deepseek", "anthropic", "gemini", "openai", "groq"]
    pref = _preferred_provider_key()
    if pref == "ollama":
        return order
    return [pref] + [p for p in order if p != pref]


def provider_status() -> list:
    """Per-provider key configuration (never the key itself)."""
    def _set(*names):
        return any((os.environ.get(n) or "").strip() for n in names)
    models = provider_models()
    return [
        {"id": "deepseek", "label": "DeepSeek", "model": models["deepseek"], "configured": _set("DEEPSEEK_API_KEY")},
        {"id": "anthropic", "label": "Anthropic (Claude)", "model": models["anthropic"], "configured": _set("ANTHROPIC_API_KEY")},
        {"id": "gemini", "label": "Google Gemini", "model": models["gemini"], "configured": _set("GOOGLE_API_KEY", "GOOGLE_GENAI_API_KEY", "GEMINI_API_KEY")},
        {"id": "openai", "label": "OpenAI", "model": models["openai"], "configured": _set("OPENAI_API_KEY")},
        {"id": "groq", "label": "Groq", "model": models["groq"], "configured": _set("GROQ_API_KEY")},
        {"id": "ollama", "label": "Local model (Ollama)", "model": models["ollama"], "configured": bool(models["ollama"])},
    ]



async def _record_llm_cost(provider: str, model: str, response_data, byok: bool = False) -> None:
    """Record real tokens + computed cost for one answered LLM call."""
    try:
        from .cost_telemetry import record_model_call
        await record_model_call(call_kind="llm_json", model=model, provider=provider, response=response_data, byok=byok)
    except Exception:
        logger.warning("llm cost telemetry failed", exc_info=True)


def _google_api_key() -> str:
    """One Google key name: GOOGLE_API_KEY. GOOGLE_GENAI_API_KEY is a
    read-fallback for one release so a lagging env cannot break Gemini."""
    return (os.environ.get("GOOGLE_API_KEY") or os.environ.get("GOOGLE_GENAI_API_KEY") or os.environ.get("GEMINI_API_KEY") or "").strip()


def provider_models() -> dict:
    return {
        "deepseek": "deepseek-chat",
        "anthropic": (os.environ.get("ANTHROPIC_MODEL") or os.environ.get("LLM_MODEL") or "claude-sonnet-4-5-20250929").strip(),
        "gemini": os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash",
        "kimi": os.environ.get("KIMI_MODEL", "kimi-k2-0711-preview").strip() or "kimi-k2-0711-preview",
        "openai": os.environ.get("OPENAI_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini",
        "groq": os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile").strip() or "llama-3.3-70b-versatile",
        "ollama": _ollama_model(),
    }

def _user_provider_keys() -> dict:
    try:
        from .cost_telemetry import get_context
        return dict(get_context().get("provider_keys") or {})
    except Exception:
        return {}


def _resolve_key(provider: str) -> tuple[str, bool]:
    """(key, byok): the user's own key wins; else the EthinX server key."""
    user_key = (_user_provider_keys().get(provider) or "").strip()
    if user_key:
        return user_key, True
    env_names = {
        "deepseek": ("DEEPSEEK_API_KEY",),
        "anthropic": ("ANTHROPIC_API_KEY",),
        "openai": ("OPENAI_API_KEY",),
        "groq": ("GROQ_API_KEY",),
    }
    if provider == "gemini":
        return _google_api_key(), False
    for name in env_names.get(provider, ()):
        v = (os.environ.get(name) or "").strip()
        if v:
            return v, False
    return "", False


def _plain_provider_error(provider: str, status: int, body: str) -> str:
    b = (body or "").lower()
    label = {"deepseek": "DeepSeek", "anthropic": "Claude", "gemini": "Gemini",
             "openai": "OpenAI", "groq": "Groq", "ollama": "the local model"}.get(provider, provider)
    if status in (401, 403) or "invalid" in b and "key" in b or "authentication" in b:
        return f"{label} rejected that key — check the key and try again."
    if "credit" in b or "balance" in b or "quota" in b or "insufficient" in b:
        return f"{label} says that account has no credit left."
    if status == 429:
        return f"{label} is rate-limiting right now — wait a moment and try again."
    if status == 404:
        return f"{label} could not find that model — the model name may have changed."
    return f"{label} returned an error ({status})."


async def _openai_compatible_json(provider: str, url: str, model: str, system: str, user: str, cache_key: str):
    key, byok = _resolve_key(provider)
    if not key:
        return None, None
    async with httpx.AsyncClient(timeout=90.0) as client:
        resp = await client.post(
            url,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={"model": model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}], "temperature": 0.7, "max_tokens": 4096},
        )
    if resp.status_code == 200:
        _data = resp.json()
        parsed = _extract_json(_data["choices"][0]["message"]["content"])
        if parsed:
            logger.info("%s OK %s", provider, cache_key)
            await _record_llm_cost(provider, model, _data, byok=byok)
            return parsed, None
        return None, f"{provider} non-JSON for {cache_key}"
    return None, _plain_provider_error(provider, resp.status_code, resp.text[:300])


OLLAMA_DEFAULT_MODEL = "qwen2.5:3b-instruct"


def ollama_base_url() -> str:
    url = (os.environ.get("OLLAMA_URL") or "http://localhost:11434/api/generate").strip()
    return url.split("/api/")[0].rstrip("/")


def _ollama_model() -> str:
    """User's Settings choice first, then env, then the built-in default."""
    try:
        from .cost_telemetry import get_context as _gc
        chosen = str(_gc().get("ollama_model") or "").strip()
        if chosen:
            return chosen
    except Exception:
        pass
    return (os.environ.get("OLLAMA_MODEL") or "").strip() or OLLAMA_DEFAULT_MODEL


async def test_provider_key(provider: str, key_override: str | None = None,
                            ollama_model: str | None = None) -> dict:
    """Minimal live call to prove a key works. Never logs the key."""
    provider = (provider or "").strip().lower()
    try:
        if provider == "ollama":
            model = (ollama_model or "").strip() or _ollama_model()
            try:
                async with httpx.AsyncClient(timeout=httpx.Timeout(connect=3.0, read=60.0, write=5.0, pool=2.0)) as client:
                    resp = await client.post(
                        ollama_base_url() + "/api/generate",
                        json={"model": model, "prompt": "Reply with the single word OK.",
                              "stream": False, "options": {"num_predict": 4}},
                    )
            except Exception:
                return {"ok": False, "message": "Local model unreachable — the Ollama server did not answer."}
            if resp.status_code == 200:
                text = (resp.json().get("response") or "").strip()
                if text:
                    return {"ok": True, "message": f"Local model works — {model} answered."}
                return {"ok": False, "message": f"Local model {model} answered with no text."}
            return {"ok": False, "message": _plain_provider_error("ollama", resp.status_code, resp.text[:200])}
        key = (key_override or "").strip()
        byok = bool(key)
        if not key:
            key, byok = _resolve_key(provider)
        if not key:
            return {"ok": False, "message": "No key saved for this provider yet."}
        models = provider_models()
        if provider in ("deepseek", "openai", "groq"):
            url = {"deepseek": "https://api.deepseek.com/chat/completions",
                   "openai": "https://api.openai.com/v1/chat/completions",
                   "groq": "https://api.groq.com/openai/v1/chat/completions"}[provider]
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(url, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                    json={"model": models[provider], "messages": [{"role": "user", "content": "hi"}], "max_tokens": 1})
        elif provider == "anthropic":
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post("https://api.anthropic.com/v1/messages",
                    headers={"x-api-key": key, "anthropic-version": "2023-06-01", "Content-Type": "application/json"},
                    json={"model": models["anthropic"], "messages": [{"role": "user", "content": "hi"}], "max_tokens": 1})
        elif provider == "gemini":
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(f"https://generativelanguage.googleapis.com/v1beta/models/{models['gemini']}:generateContent",
                    headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                    json={"contents": [{"parts": [{"text": "hi"}]}], "generationConfig": {"maxOutputTokens": 1}})
        else:
            return {"ok": False, "message": "Unknown provider."}
        if resp.status_code == 200:
            src = "your key" if byok else "the server key"
            return {"ok": True, "message": f"Works — {src} answered a live test call."}
        return {"ok": False, "message": _plain_provider_error(provider, resp.status_code, resp.text[:300])}
    except httpx.TimeoutException:
        return {"ok": False, "message": "Timed out reaching the provider — try again."}
    except Exception as e:
        return {"ok": False, "message": f"Could not reach the provider ({type(e).__name__})."}


async def _cloud_provider_json(provider: str, system: str, user: str, cache_key: str):
    """One cloud provider attempt. Returns (parsed_or_None, error_or_None)."""
    try:
        if provider == "deepseek":
            key, byok = _resolve_key("deepseek")
            if not key:
                return None, None
            async with httpx.AsyncClient(timeout=60.0) as client:
                resp = await client.post(
                    "https://api.deepseek.com/chat/completions",
                    headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                    json={"model": "deepseek-chat", "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}], "temperature": 0.7, "max_tokens": 4096},
                )
            if resp.status_code == 200:
                _data = resp.json()
                parsed = _extract_json(_data["choices"][0]["message"]["content"])
                if parsed:
                    logger.info("DeepSeek OK %s", cache_key)
                    await _record_llm_cost("deepseek", "deepseek-chat", _data, byok=byok)
                    return parsed, None
                return None, f"DeepSeek non-JSON for {cache_key}"
            return None, _plain_provider_error("deepseek", resp.status_code, resp.text[:300])
        if provider == "kimi":
            key = os.environ.get("KIMI_API_KEY", "").strip() or os.environ.get("MOONSHOT_API_KEY", "").strip()
            if not key:
                return None, None
            model = os.environ.get("KIMI_MODEL", "kimi-k2-0711-preview").strip() or "kimi-k2-0711-preview"
            async with httpx.AsyncClient(timeout=90.0) as client:
                resp = await client.post(
                    "https://api.moonshot.cn/v1/chat/completions",
                    headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                    json={"model": model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}], "temperature": 0.7, "max_tokens": 4096},
                )
            if resp.status_code == 200:
                _data = resp.json()
                parsed = _extract_json(_data["choices"][0]["message"]["content"])
                if parsed:
                    logger.info("Kimi OK %s", cache_key)
                    await _record_llm_cost("kimi", model, _data)
                    return parsed, None
            return None, f"Kimi {resp.status_code}"
        if provider == "anthropic":
            key, byok = _resolve_key("anthropic")
            if not key:
                return None, None
            model = (os.environ.get("ANTHROPIC_MODEL") or os.environ.get("LLM_MODEL") or "claude-sonnet-4-5-20250929").strip()
            async with httpx.AsyncClient(timeout=90.0) as client:
                resp = await client.post(
                    "https://api.anthropic.com/v1/messages",
                    headers={"x-api-key": key, "anthropic-version": "2023-06-01", "Content-Type": "application/json"},
                    json={"model": model, "system": system, "messages": [{"role": "user", "content": user}], "max_tokens": 4096, "temperature": 0.7},
                )
            if resp.status_code == 200:
                _data = resp.json()
                text = "".join([b.get("text", "") for b in _data.get("content", [])])
                parsed = _extract_json(text)
                if parsed:
                    logger.info("Claude OK %s", cache_key)
                    await _record_llm_cost("anthropic", model, _data, byok=byok)
                    return parsed, None
            return None, _plain_provider_error("anthropic", resp.status_code, resp.text[:300])
        if provider == "gemini":
            key, byok = _resolve_key("gemini")
            if not key:
                return None, None
            model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
            async with httpx.AsyncClient(timeout=90.0) as client:
                resp = await client.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                    headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                    json={
                        "systemInstruction": {"parts": [{"text": system}]},
                        "contents": [{"parts": [{"text": user}]}],
                        "generationConfig": {"temperature": 0.7, "responseMimeType": "application/json"},
                    },
                )
            if resp.status_code == 200:
                _data = resp.json()
                parts = (((_data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
                text = "".join(p.get("text", "") for p in parts)
                parsed = _extract_json(text)
                if parsed:
                    logger.info("Gemini OK %s", cache_key)
                    await _record_llm_cost("gemini", model, _data, byok=byok)
                    return parsed, None
            return None, _plain_provider_error("gemini", resp.status_code, resp.text[:300])
        if provider == "openai":
            return await _openai_compatible_json("openai", "https://api.openai.com/v1/chat/completions", provider_models()["openai"], system, user, cache_key)
        if provider == "groq":
            return await _openai_compatible_json("groq", "https://api.groq.com/openai/v1/chat/completions", provider_models()["groq"], system, user, cache_key)
    except Exception as e:
        return None, f"{provider} {e}"
    return None, None


async def _llm_json(system: str, user: str, cache_key: str = "") -> Optional[dict]:
    """Ollama PRIMARY, then DeepSeek, Kimi, Claude backup.

    Ollama is local, private, no API costs — always tried first.
    Cloud providers are fallbacks if Ollama is unavailable or returns non-JSON.
    """
    from dotenv import load_dotenv
    try:
        load_dotenv()
    except OSError:
        pass
    last_error: str = ""

    # 0. Preferred provider first: when the user picked one in Settings,
    # their cloud provider leads; Ollama and the rest follow as fallback.
    _pref_set = False
    try:
        from .cost_telemetry import get_context as _gc
        _pref_set = bool(str(_gc().get("preferred_provider") or "").strip())
    except Exception:
        _pref_set = False
    _pref_key = _preferred_provider_key() if _pref_set else ""
    if _pref_set and _pref_key != "ollama":
        from . import api_limits as _al
        _paid = _al.paid_call_permitted()
        for _provider in provider_chain():
            # BYOK calls spend the user's money — the EthinX paid gate
            # only blocks server-key calls.
            if not _paid and not (_user_provider_keys().get(_provider) or "").strip():
                continue
            _parsed, _err = await _cloud_provider_json(_provider, system, user, cache_key)
            if _parsed:
                return _parsed
            if _err:
                last_error = _err

    # 1. Local Ollama only when a model is configured. A blank OLLAMA_MODEL
    # must not spend two 600s attempts on llama3 before the cloud fallbacks,
    # and a bad timeout value must not block the cloud providers either.
    ollama_model = _ollama_model()
    ollama_read = 60.0
    ollama_timeout = httpx.Timeout(connect=2.0, read=ollama_read, write=10.0, pool=2.0)
    ollama_url = os.environ.get("OLLAMA_URL", "http://localhost:11434/api/generate").strip() or "http://localhost:11434/api/generate"
    use_chat = ollama_url.rstrip("/").endswith("/chat")
    if not ollama_model:
        logger.info("Ollama skipped for %s; OLLAMA_MODEL is not set", cache_key)
    else:
        try:
            ollama_read = min(90.0, float(os.environ.get("OLLAMA_TIMEOUT_SECONDS", "60") or 60))
        except (TypeError, ValueError):
            ollama_read = 60.0
        ollama_timeout = httpx.Timeout(connect=2.0, read=ollama_read, write=10.0, pool=2.0)
    for attempt in range(2 if ollama_model else 0):
        try:
            logger.info(
                "Ollama (%s) request for %s attempt %d url=%s connect_timeout=2s",
                ollama_model, cache_key, attempt + 1, ollama_url,
            )
            async with httpx.AsyncClient(timeout=ollama_timeout) as client:
                if use_chat:
                    resp = await client.post(
                        ollama_url,
                        json={
                            "model": ollama_model,
                            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                            "stream": False,
                            "format": "json",
                            "options": {"temperature": 0.7, "num_ctx": 8192},
                        },
                    )
                    if resp.status_code == 200:
                        data = resp.json()
                        text = data.get("message", {}).get("content", "") or data.get("response", "")
                        parsed = _extract_json(text)
                        if parsed:
                            logger.info("Ollama (%s) returned valid JSON for %s", ollama_model, cache_key)
                            try:
                                from .cost_telemetry import record_model_call as _rmc
                                _data = resp.json()
                                await _rmc(call_kind="llm_json", model=ollama_model, provider="ollama",
                                           input_tokens=_data.get("prompt_eval_count"),
                                           output_tokens=_data.get("eval_count"))
                            except Exception:
                                pass
                            return parsed
                        logger.warning("Ollama (%s) returned non-JSON for %s: %s", ollama_model, cache_key, text[:500])
                        last_error = "Ollama non-JSON response"
                    else:
                        logger.warning("Ollama non-200 %s %s - %s", resp.status_code, resp.reason_phrase, resp.text[:500])
                        last_error = f"Ollama HTTP {resp.status_code}"
                else:
                    resp = await client.post(
                        ollama_url,
                        json={
                            "model": ollama_model,
                            "system": system,
                            "prompt": user,
                            "stream": False,
                            "format": "json",
                            "options": {"temperature": 0.7, "num_ctx": 8192},
                        },
                    )
                    if resp.status_code == 200:
                        text = resp.json().get("response", "")
                        parsed = _extract_json(text)
                        if parsed:
                            logger.info("Ollama (%s) returned valid JSON for %s", ollama_model, cache_key)
                            try:
                                from .cost_telemetry import record_model_call as _rmc
                                _data = resp.json()
                                await _rmc(call_kind="llm_json", model=ollama_model, provider="ollama",
                                           input_tokens=_data.get("prompt_eval_count"),
                                           output_tokens=_data.get("eval_count"))
                            except Exception:
                                pass
                            return parsed
                        logger.warning("Ollama (%s) returned non-JSON for %s: %s", ollama_model, cache_key, text[:500])
                        last_error = "Ollama non-JSON response"
                    else:
                        logger.warning("Ollama non-200 %s %s - %s", resp.status_code, resp.reason_phrase, resp.text[:500])
                        last_error = f"Ollama HTTP {resp.status_code}"
        except httpx.TimeoutException as e:
            last_error = f"Ollama timeout (connect 2s, read {ollama_read}s)"
            logger.warning(
                "Ollama (%s) timeout for %s attempt %d url=%s: %s%s",
                ollama_model, cache_key, attempt + 1, ollama_url, e, _ollama_reachability_hint(ollama_url),
            )
        except Exception as e:
            last_error = f"Ollama {type(e).__name__}: {e}"
            logger.warning(
                "Ollama (%s) call failed for %s attempt %d url=%s: %s%s",
                ollama_model, cache_key, attempt + 1, ollama_url, e, _ollama_reachability_hint(ollama_url),
            )

    # 2. Cloud providers, preferred first. The user's Settings preference
    # (carried in the cost context) leads the chain; the rest follow in a
    # fixed order. Every provider uses EthinX server keys only.
    from . import api_limits
    cloud_allowed = api_limits.paid_call_permitted()
    if not _pref_set or _pref_key == "ollama":
        for _provider in provider_chain():
            if not cloud_allowed and not (_user_provider_keys().get(_provider) or "").strip():
                continue
            _parsed, _err = await _cloud_provider_json(_provider, system, user, cache_key)
            if _parsed:
                return _parsed
            if _err:
                last_error = _err

    logger.error(f"All LLMs failed {cache_key}: {last_error}")
    return None


# ------------------------------ SCRIPT ------------------------------

SCRIPT_SYSTEM = (
    "You are a real business owner talking to a friend. Use contractions, short sentences, 8th grade words. No AI phrases. Start with a personal story. "
    "Never invent software, tools, integrations, brands, or product names that the user did not provide. "
    "Always respond with strict JSON, no commentary. All text in English."
)


def _coerce_script(result: dict) -> dict:
    """Normalize a parsed script JSON into the expected schema.
    All text fields are scrubbed of BEAT markers and structural labels."""
    if not isinstance(result, dict):
        return None
    raw_fs = result.get("full_script")
    fs_text = ""
    if isinstance(raw_fs, str):
        fs_text = strip_beat_markers(raw_fs)
    elif isinstance(raw_fs, list):
        # Some models return a list of {time, text} objects or plain strings
        parts = []
        for item in raw_fs:
            if isinstance(item, dict):
                parts.append(strip_beat_markers(str(item.get("text") or "")))
            elif isinstance(item, str):
                parts.append(strip_beat_markers(item))
        fs_text = " ".join(parts)
    out = {
        "hook_option_one": strip_beat_markers(str(result.get("hook_option_one") or "")),
        "hook_option_two": strip_beat_markers(str(result.get("hook_option_two") or "")),
        "hook_option_three": strip_beat_markers(str(result.get("hook_option_three") or "")),
        "selected_hook": strip_beat_markers(str(result.get("selected_hook") or "")),
        "answer_sentence": strip_beat_markers(str(result.get("answer_sentence") or "")),
        "full_script": fs_text,
        "retention_beats": [],
        "cta_block": strip_beat_markers(str(result.get("cta_block") or "")),
    }
    beats = result.get("retention_beats")
    if isinstance(beats, list):
        out["retention_beats"] = [strip_beat_markers(str(b)) for b in beats if b]
    return out


# Spoken narration must contain no digit strings, phone numbers, or URLs.
# The renderer's word aligner matches Whisper's spoken words to the script,
# and Whisper hears "08 7073 5044" as merged digit groups ("808", "-70073",
# "-5044") that can never match the script tokens, so the render fails at
# 34% ("Scene 1 does not match the spoken words at '08'") — and the
# voiceover speaks a wrong number. Contact details belong in cta_block
# (shown on screen / in metadata), never in the spoken narration.
# Ordinary numbers and years are NOT deleted (13 Dec 2026 fix): deleting
# them left holes like "Construction began in…" / "But in the bridge
# opened". They are converted to spoken words so the aligner still sees
# words and the narration keeps its facts.
_PHONE_RE = re.compile(r"\(?\d[\d\s().-]{5,}\d")
_URL_RE = re.compile(r"(?:https?://|www\.)\S+|\b[\w-]+(?:\.[\w-]+)+\.[a-z]{2,}\b", re.IGNORECASE)
_DIGIT_TOKEN_RE = re.compile(r"\S*\d\S*")
_TLD_TOKEN_RE = re.compile(r"\b(?:com|net|org|io|au)\b", re.IGNORECASE)

_ONES = [
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight",
    "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen",
    "sixteen", "seventeen", "eighteen", "nineteen",
]
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_ORDINAL_ONES = {
    "one": "first", "two": "second", "three": "third", "five": "fifth",
    "eight": "eighth", "nine": "ninth", "twelve": "twelfth",
}


def _int_to_words(n: int) -> str:
    if n < 0:
        return "minus " + _int_to_words(-n)
    if n < 20:
        return _ONES[n]
    if n < 100:
        tens, ones = divmod(n, 10)
        return _TENS[tens] + (f"-{_ONES[ones]}" if ones else "")
    if n < 1000:
        hundreds, rest = divmod(n, 100)
        return f"{_ONES[hundreds]} hundred" + (f" and {_int_to_words(rest)}" if rest else "")
    for scale, name in ((1_000_000_000, "billion"), (1_000_000, "million"), (1_000, "thousand")):
        if n >= scale:
            head, rest = divmod(n, scale)
            tail = ""
            if rest:
                tail = (" and " if rest < 100 else " ") + _int_to_words(rest)
            return f"{_int_to_words(head)} {name}{tail}"
    return str(n)


def _ordinal_to_words(n: int) -> str:
    words = _int_to_words(n)
    head, sep, last = words.rpartition(" ")
    hyphen_head, hyphen_sep, hyphen_last = last.rpartition("-")
    target = hyphen_last if hyphen_sep else last
    if target in _ORDINAL_ONES:
        ordinal = _ORDINAL_ONES[target]
    elif target.endswith("y"):
        ordinal = target[:-1] + "ieth"
    else:
        ordinal = target + "th"
    if hyphen_sep:
        last = f"{hyphen_head}-{ordinal}"
    else:
        last = ordinal
    return f"{head} {last}" if sep else last


def _year_to_words(year: int) -> str:
    if 2000 <= year <= 2009:
        return "two thousand" + (f" and {_ONES[year % 100]}" if year % 100 else "")
    if 2010 <= year <= 2099:
        return f"twenty {_int_to_words(year % 100)}"
    if 1100 <= year <= 1999:
        hi, lo = divmod(year, 100)
        if lo == 0:
            return f"{_int_to_words(hi)} hundred"
        if lo < 10:
            return f"{_int_to_words(hi)} oh {_ONES[lo]}"
        return f"{_int_to_words(hi)} {_int_to_words(lo)}"
    return _int_to_words(year)


def _spoken_number(raw: str) -> str:
    """One numeric token (no surrounding punctuation) as spoken words."""
    token = raw.strip()
    prefix = ""
    if token.startswith("$"):
        prefix, token = "dollars", token[1:]
    suffix = ""
    if token.endswith("%"):
        suffix, token = "percent", token[:-1]
    ordinal_match = re.fullmatch(r"(\d[\d,]*)(st|nd|rd|th)", token, re.IGNORECASE)
    if ordinal_match:
        words = _ordinal_to_words(int(ordinal_match.group(1).replace(",", "")))
        return " ".join(p for p in (words, suffix, prefix) if p)
    if re.fullmatch(r"\d{4}", token) and 1100 <= int(token) <= 2099:
        return " ".join(p for p in (_year_to_words(int(token)), suffix, prefix) if p)
    if re.fullmatch(r"\d[\d,]*(\.\d+)?", token):
        whole, dot, frac = token.partition(".")
        words = _int_to_words(int(whole.replace(",", "")))
        if dot:
            words += " point " + " ".join(_ONES[int(d)] for d in frac)
        return " ".join(p for p in (words, suffix, prefix) if p)
    # Mixed token (e.g. "3D", "1080p"): speak each numeric run, keep letters.
    return re.sub(r"\d[\d,]*", lambda m: _int_to_words(int(m.group(0).replace(",", ""))), token)


_YEAR_RANGE_RE = re.compile(r"\b(\d{4})\s*[-–—]\s*(\d{4})\b")
_YEAR_RE = re.compile(r"\b(1[1-9]\d\d|20\d\d)\b")


def _numbers_to_words(text: str) -> str:
    """Convert numeric tokens to spoken words; punctuation is preserved."""

    def convert_token(match: re.Match) -> str:
        token = match.group(0)
        lead = re.match(r"^[^\w$]*", token).group(0)
        trail = re.search(r"[^\w%]*$", token).group(0)
        core = token[len(lead): len(token) - len(trail) if trail else len(token)]
        if not core:
            return token
        return f"{lead}{_spoken_number(core)}{trail}"

    return _DIGIT_TOKEN_RE.sub(convert_token, text)


def _sanitize_narration(text: str) -> str:
    """Make narration speakable: URLs/phones out, numbers as spoken words.

    A trailing contact clause left dangling by the removal ("Call or visit
    today.") is replaced with a speakable call to action.
    """
    if not text:
        return text
    cleaned = _URL_RE.sub(" ", text)
    # Years (and year ranges) first: the phone pattern would otherwise eat
    # "1932-1934" as a phone-shaped digit run.
    cleaned = _YEAR_RANGE_RE.sub(
        lambda m: f"{_year_to_words(int(m.group(1)))} to {_year_to_words(int(m.group(2)))}",
        cleaned,
    )
    cleaned = _YEAR_RE.sub(lambda m: _year_to_words(int(m.group(1))), cleaned)
    cleaned = _PHONE_RE.sub(" ", cleaned)
    cleaned = _numbers_to_words(cleaned)
    # A bare domain split across two tokens ("texasdiner com") — drop both.
    cleaned = re.sub(r"\b[\w-]+\s+(?:com|net|org|io|au)\b", " ", cleaned)
    cleaned = _TLD_TOKEN_RE.sub(" ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = re.sub(r"\s+([,.!?])", r"\1", cleaned)
    cleaned = re.sub(
        r"\b[Cc]all\s+or\s+visit\b(?:\s+today)?\s*\.",
        "Call us today or visit our website.",
        cleaned,
    )
    cleaned = re.sub(r"\b[Cc]all\s+or\s+visit\b[^.]*$", "Call us today or visit our website.", cleaned)
    cleaned = re.sub(r"\bor\s+visit\s*$", "or visit our website.", cleaned)
    cleaned = re.sub(r"\b[Cc]all\s*\.\s*$", "Call us today.", cleaned)
    cleaned = re.sub(r"\b[Cc]all\s*$", "Call us today.", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = re.sub(r"\s+([,.!?])", r"\1", cleaned)
    if cleaned != text:
        logger.info("Narration sanitized for alignment: %r -> %r", text[:200], cleaned[:200])
    return cleaned


def _norm_sentence(sentence: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", (sentence or "").lower()).split())


def estimate_payoff_seconds(script_text: str, answer_sentence: str, duration: float) -> float:
    """Pride2/Astra#2: when does the viewer get the answer?

    Estimates the narration second at which the answer sentence starts,
    from its word position in the script. Returns duration (worst case)
    when the answer sentence cannot be located.
    """
    words = str(script_text or "").split()
    if not words or duration <= 0:
        return float(duration or 0)
    answer_words = str(answer_sentence or "").split()
    if not answer_words:
        return float(duration)
    norm = lambda ws: " ".join(w.strip(".,!?;:").lower() for w in ws)
    hay = norm(words)
    needle = norm(answer_words[:6])
    pos = hay.find(needle)
    if pos < 0:
        return float(duration)
    words_before = len(hay[:pos].split()) if pos else 0
    return round(words_before / len(words) * float(duration), 2)


def payoff_limit_seconds(duration: float) -> float:
    """The answer must land within 5s or the first 10% (Astra #2)."""
    return min(5.0, float(duration or 0) * 0.10)


def _dedupe_opening_hook(text: str, hook: str = "") -> str:
    """Drop a duplicated opening hook line (13 Dec 2026: the 180s test
    script opened with the same hook sentence twice)."""
    if not text or not text.strip():
        return text
    stripped = text.strip()
    parts = re.split(r"(?<=[.!?])\s+", stripped, maxsplit=2)
    if len(parts) >= 2 and _norm_sentence(parts[0]) and _norm_sentence(parts[0]) == _norm_sentence(parts[1]):
        logger.info("Dropped duplicated opening hook sentence: %r", parts[0][:120])
        return " ".join([parts[0]] + parts[2:]).strip()
    hook_norm = _norm_sentence(hook)
    if hook_norm:
        text_norm = _norm_sentence(stripped)
        if text_norm.startswith(hook_norm + " " + hook_norm):
            # Same hook twice back-to-back at the very start: cut the second
            # occurrence by character position of the repeated sentence.
            hook_len = len(hook.strip())
            rest = stripped[hook_len:].lstrip()
            if _norm_sentence(rest).startswith(hook_norm):
                logger.info("Dropped duplicated selected hook at script start")
                return (hook.strip() + " " + rest[hook_len:].lstrip()).strip()
    return text


def _finalize_script(out: dict, narration_duration: float = None, voice=None) -> dict:
    """Attach derived stats so API consumers never see missing fields. Enforce target duration if given."""
    full = out.get("full_script") or ""
    # Narration must be speakable AND alignable: strip phone numbers and
    # URLs, speak numbers as words, before any truncation/stats
    # (see _sanitize_narration).
    sanitized = _sanitize_narration(full)
    sanitized = _dedupe_opening_hook(sanitized, out.get("selected_hook") or "")
    if sanitized != full:
        out["full_script"] = sanitized
        full = sanitized
    # Enforce target duration: truncate to target words if too long (LLM often ignores word count)
    if narration_duration is not None:
        try:
            target_dur = float(narration_duration)
            target_words = target_word_count(target_dur, voice=voice)
            # Voiceover rejects speech outside 5% of this budget. A draft only
            # 7% over used to be stored, so the page showed 2:23 against a 2:16 target.
            words_list = re.findall(r"\b\w+\b", full)
            high = max(target_words, math.ceil(target_words * 1.05))
            low = max(1, math.floor(target_words * 0.95))
            if len(words_list) > high:
                truncated = " ".join(words_list[:target_words])
                if "." in truncated:
                    last_dot = truncated.rfind(".")
                    if last_dot > len(truncated) * 0.7:
                        snapped = truncated[: last_dot + 1]
                        if len(re.findall(r"\b\w+\b", snapped)) >= low:
                            truncated = snapped
                out["full_script"] = truncated
                full = truncated
                logger.info("Script truncated from %s to %s words for narration budget %.2fs", len(words_list), len(re.findall(r"\b\w+\b", truncated)), target_dur)
        except Exception:
            pass
    words = len(re.findall(r"\b\w+\b", full))
    out["word_count"] = words
    out["estimated_duration"] = int(words * 60 / words_per_minute())
    # Duration-awareness: record the word budget the narration called for so
    # shortfalls are visible early instead of surfacing later as a render
    # "rebuild" (e.g. a 48-word script against a 30s target).
    try:
        budget = target_word_count(float(narration_duration), voice=voice) if narration_duration else None
    except Exception:
        budget = None
    out["word_budget"] = budget
    out["budget_coverage"] = round(words / budget, 3) if budget else None
    return out



def _script_words(text: str) -> int:
    return len(re.findall(r"\b\w+\b", text or ""))


def _word_window(target_words: int) -> tuple[int, int]:
    """Same 5% band as the voiceover tempo gate."""
    low = max(1, math.floor(target_words * 0.95))
    high = max(low, math.ceil(target_words * 1.05))
    return low, high


async def _rewrite_to_word_budget(coerced: dict, target_words: int, cache_key: str, voice=None) -> dict:
    """Retry when a draft is too short or too long for the narration budget.

    The voiceover fit loop speaks whatever this returns. A short draft burns
    the correction budget, returns 400, and drops scenes. Up to four
    rewrites (13 Dec 2026: two attempts left a 180s script 14% short),
    accepting only a draft inside the ±5% window; otherwise the draft
    closest to the budget is kept and the shortfall logged. A caller whose
    model returns one fixed script still receives that script.
    """
    if not coerced or not (coerced.get("full_script") or "").strip():
        return coerced
    low, high = _word_window(target_words)
    best = coerced
    best_words = _script_words(best.get("full_script"))
    best_gap = abs(best_words - target_words)
    if low <= best_words <= high:
        return best
    # Short scripts (≈30s) rarely need eight rewrite rounds; cap them so a
    # 30-second video is not stuck in a multi-minute rewrite loop.
    max_attempts = 3 if target_words <= 120 else 8
    for attempt in range(max_attempts):  # Troy's duration rule: rewrite past the old 4-try cap until inside +-5%
        words = _script_words(best.get("full_script"))
        if words < low:
            direction = (
                f"The draft is {words} words, which is short. Rewrite full_script to "
                f"between {low} and {high} words by adding about {target_words - words} "
                "more words of concrete steps, times, and examples from the same "
                "topic. Do not repeat the opening line."
            )
        else:
            direction = (
                f"The draft is {words} words, which is long. Rewrite full_script to "
                f"between {low} and {high} words by cutting about {words - target_words} "
                "words without changing the topic. Do not repeat the opening line."
            )
        user = (
            "Rewrite this faceless narration as strict JSON with keys "
            "hook_option_one, hook_option_two, hook_option_three, selected_hook, "
            "full_script, retention_beats, cta_block. "
            f"{direction} full_script must be one string. Count the words before answering. "
            "Do not add BEAT markers or section labels.\n\n"
            f"DRAFT full_script:\n{best.get('full_script')}"
        )
        result = await _llm_json(SCRIPT_SYSTEM, user, f"{cache_key}-words-{attempt + 1}")
        if not result:
            break
        rewritten = _coerce_script(result)
        if not rewritten or not (rewritten.get("full_script") or "").strip():
            break
        got = _script_words(rewritten.get("full_script"))
        logger.info(
            "Script word rewrite %s attempt %s: %s words, target %s, window %s-%s",
            cache_key, attempt + 1, got, target_words, low, high,
        )
        if abs(got - target_words) < best_gap:
            best = rewritten
            best_gap = abs(got - target_words)
        if low <= got <= high:
            return rewritten
    final_words = _script_words(best.get("full_script"))
    if not (low <= final_words <= high):
        logger.warning(
            "Script %s stayed outside the word window: %s words, target %s, window %s-%s",
            cache_key, final_words, target_words, low, high,
        )
    return best


async def _accept_script(coerced: dict, project: dict, target_words: int, narration_dur: float, cache_key: str) -> dict:
    rewritten = await _rewrite_to_word_budget(coerced, target_words, cache_key, voice=(project.get('voice_id') or project.get('voice_style')))
    if find_unsupported_tool_claims(rewritten, project):
        logger.warning("Keeping the pre-rewrite script; the length rewrite named an unsupported tool")
        rewritten = coerced
    # Pride2/Astra#2: the word-budget rewrite returns a fresh dict; carry
    # the payoff fields over and re-estimate against the final text.
    if coerced.get("answer_sentence") and not rewritten.get("answer_sentence"):
        rewritten["answer_sentence"] = coerced["answer_sentence"]
    rewritten["payoff_start_seconds"] = estimate_payoff_seconds(
        rewritten.get("full_script") or "",
        rewritten.get("answer_sentence") or "", narration_dur)
    return _finalize_script(rewritten, narration_dur, voice=(project.get('voice_id') or project.get('voice_style')))



SECTIONED_SCRIPT_THRESHOLD_WORDS = 1200
SECTION_TARGET_WORDS = 800


async def _generate_script_sectioned(project: dict, target_words: int, target_dur: int):
    """Long-form script generation in sections.

    A single LLM call cannot reliably emit a ~6,000-word JSON script
    (output truncation -> non-JSON -> total failure, 13 Dec 2026
    1800s proof). Outline first, then one call per ~800-word section
    with continuity context; assemble and let the normal accept path
    (word-window rewrite + finalize) judge the whole.
    """
    cache_key = f"script-{project.get('id') or 'x'}"
    n_sections = max(2, round(target_words / SECTION_TARGET_WORDS))
    per_section = max(300, round(target_words / n_sections))
    outline_user = f"""Plan a long faceless YouTube narration as strict JSON with this exact shape:
{{
  "hook_option_one": "short curiosity hook under 15 words",
  "hook_option_two": "second hook option",
  "hook_option_three": "third hook option",
  "selected_hook": "the best hook from the three",
  "sections": [{{"title": "section title", "beats": "what this section covers, in order", "words": {per_section}}}]
}}

Topic: {project.get('topic', project.get('title', 'business success story'))}
Niche: {project.get('niche', 'business')}
Target duration: {target_dur}s (~{target_words} words total)
Tone: {project.get('tone', 'documentary')}

Give exactly {n_sections} sections whose words sum to about {target_words}. Sections must flow as one continuous story with no repeated ground. Write specifically about the Topic. Never invent software, tools, integrations, brands, or product names the user did not provide.
""" + _source_material_block(project)
    outline = await _llm_json(SCRIPT_SYSTEM, outline_user, f"{cache_key}-outline")
    if not outline or not isinstance(outline.get("sections"), list) or not outline["sections"]:
        return None
    sections = [sec for sec in outline["sections"] if isinstance(sec, dict)][:n_sections + 2]
    if not sections:
        return None
    # Normalise allocations to the exact budget.
    raw_alloc = []
    for sec in sections:
        try:
            raw_alloc.append(max(200, int(sec.get("words") or per_section)))
        except (TypeError, ValueError):
            raw_alloc.append(per_section)
    scale = target_words / max(1, sum(raw_alloc))
    allocs = [max(200, round(a * scale)) for a in raw_alloc]
    allocs[-1] += target_words - sum(allocs)

    texts: list[str] = []
    for idx, (sec, alloc) in enumerate(zip(sections, allocs)):
        prev_tail = ""
        if texts:
            prev_words = texts[-1].split()
            prev_tail = " ".join(prev_words[-40:])
        last = idx == len(sections) - 1
        cta_line = ("End the narration with a speakable call to action that contains no digits." if last else "Do not end with a call to action; the story continues.")
        section_user = f"""Write section {idx + 1} of {len(sections)} of a faceless YouTube narration as strict JSON: {{"section_text": "..."}}

Topic: {project.get('topic', project.get('title', 'business success story'))}
Tone: {project.get('tone', 'documentary')}
This section covers: {sec.get('title', '')} — {sec.get('beats', '')}
Write about {alloc} words of continuous voiceover for THIS section only. Count words before responding.
{"Begin with the hook, spoken naturally: " + str(outline.get('selected_hook') or '') if idx == 0 else "Continue seamlessly from the previous section; do not repeat its closing line."}
{f'Previous section ended: "...{prev_tail}"' if prev_tail else ''}
{cta_line}
Never put a phone number, email address, website URL, or any number written as digits in section_text. If you mention a year, write it out in words. No BEAT markers, section headers, or structural labels.
""" + (_source_material_block(project) if idx == 0 else "")
        result = await _llm_json(SCRIPT_SYSTEM, section_user, f"{cache_key}-sec{idx + 1}")
        text = ""
        if result:
            text = str(result.get("section_text") or result.get("full_script") or "").strip()
        if not text:
            logger.warning("Sectioned script: section %s empty; aborting sectioned path", idx + 1)
            return None
        # One corrective pass if the section lands far off its allocation.
        got = _script_words(text)
        if not (alloc * 0.8 <= got <= alloc * 1.2):
            direction = (f"expand by about {alloc - got} words with more concrete detail"
                         if got < alloc else f"cut about {got - alloc} words")
            retry = await _llm_json(
                SCRIPT_SYSTEM,
                f"Rewrite this narration section to about {alloc} words ({direction}). "
                "Reply as strict JSON with one key named section_text. No digits; years in words." + chr(10) + chr(10) + text,


                f"{cache_key}-sec{idx + 1}-fix")
            retry_text = str((retry or {}).get("section_text") or "").strip()
            if retry_text and abs(_script_words(retry_text) - alloc) < abs(got - alloc):
                text = retry_text
        texts.append(text)
        logger.info("Sectioned script %s: section %s/%s %s words (alloc %s)",
                    cache_key, idx + 1, len(sections), _script_words(text), alloc)
    return {
        "hook_option_one": outline.get("hook_option_one") or "",
        "hook_option_two": outline.get("hook_option_two") or "",
        "hook_option_three": outline.get("hook_option_three") or "",
        "selected_hook": outline.get("selected_hook") or "",
        "full_script": " ".join(texts),
        "retention_beats": [str(sec.get("title") or f"Section {i + 1}") for i, sec in enumerate(sections)],
        "cta_block": "Follow for more videos like this.",
    }


async def generate_script(project: dict) -> dict:
    # EDUCATIONAL routing - use educational_script.txt for pet/health topics.
    # These topics MUST never run through the generic business origin-story prompt.
    _topic_l = (project.get("topic") or project.get("title") or "").lower()
    _aud_l = (project.get("audience") or "").lower()
    _haystack = f"{_topic_l} {_aud_l}"
    _edu_keys = ["pet", "dog", "cat", "mental", "health", "how much", "whether",
                 "anxiety", "depression", "wellbeing", "oxytocin", "pet ownership"]
    _is_edu = any(k in _haystack for k in _edu_keys)

    target_dur = int(project.get("target_duration", 300))
    timing = TimingContract.from_project(project)
    narration_dur = timing.narration_seconds
    _voice_key = project.get('voice_id') or project.get('voice_style')
    target_words = max(5, target_word_count(narration_dur, voice=_voice_key))

    if _is_edu:
        logger.info(f"EDUCATIONAL topic detected: {project.get('topic')} -> using educational_script.txt (Ollama primary)")
        tmpl = _load_prompt_template("educational_script.txt")
        if tmpl:
            user = _render_educational_prompt(project, tmpl, target_words) + _source_material_block(project)
            result = await _llm_json(SCRIPT_SYSTEM, user, f"script-{project.get('id','edu')}")
            if result:
                coerced = _coerce_script(result)
                if coerced and coerced.get("full_script"):
                    unsupported = find_unsupported_tool_claims(coerced, project)
                    if unsupported:
                        logger.warning("Discarding generated script with unsupported tool claims: %s", unsupported)
                    else:
                        accepted = await _accept_script(coerced, project, target_words, narration_dur, f"script-{project.get('id') or 'x'}")
                        return accepted
            logger.warning("Educational template LLM failed - using on-topic deterministic fallback")
        # Educational topics never fall through to the generic business prompt:
        # straight to the on-topic deterministic fallback below.
    else:
        user = f"""Generate a faceless YouTube script as strict JSON with this exact shape:
{{
  "hook_option_one": "short curiosity hook under 15 words",
  "hook_option_two": "second hook option",
  "hook_option_three": "third hook option",
  "selected_hook": "the best hook from the three",
  "full_script": "THE FULL SCRIPT AS ONE SINGLE STRING. Do NOT use a list or array here.",
  "retention_beats": ["beat 1", "beat 2", "beat 3"],
  "cta_block": "call to action"
}}

Topic: {project.get('topic', project.get('title', 'business success story'))}
Niche: {project.get('niche', 'business')}
Target duration: {target_dur}s (~{target_words} words)
Tone: {project.get('tone', 'documentary')}

CRITICAL: full_script must be ONE continuous string of ~{target_words} words, not a list or object. Count words before responding.
Write specifically about the Topic above. Do NOT fall back to a generic entrepreneur/startup origin story (instant noodles, sleeping in the office, investors saying no, first 100 customers) unless the Topic explicitly asks for one.
Do not include BEAT markers, section headers, or structural labels (such as "BEAT 1", "INTRO:", "HOOK:", "CTA:", "SCENE 1:", etc.) in the output. All text must read as continuous voiceover.
Never put a phone number, email address, website URL, or any number written as digits in full_script. Contact details belong in cta_block only. If you mention a year, write it out in words. End the narration with a speakable call to action that contains no digits, for example "Call us today or visit our website."
""" + _source_material_block(project)

        result = None
        if target_words > SECTIONED_SCRIPT_THRESHOLD_WORDS:
            result = await _generate_script_sectioned(project, target_words, target_dur)
        if not result:
            result = await _llm_json(SCRIPT_SYSTEM, user, f"script-{project.get('id', uuid.uuid4())}")
        if result:
            coerced = _coerce_script(result)
            if coerced and coerced.get("full_script", "").strip():
                unsupported = find_unsupported_tool_claims(coerced, project)
                if unsupported:
                    logger.warning("Discarding generated script with unsupported tool claims: %s", unsupported)
                else:
                    # Pride2/Astra#2: enforce payoff timing — one bounded
                    # regeneration when the answer lands late.
                    _payoff = estimate_payoff_seconds(
                        coerced.get("full_script") or "",
                        coerced.get("answer_sentence") or "", narration_dur)
                    _limit = payoff_limit_seconds(narration_dur)
                    coerced["payoff_start_seconds"] = _payoff
                    # Short videos already have a tiny payoff window; skip the
                    # extra rewrite so a 30s script is not stuck in another LLM round.
                    if _payoff > _limit and narration_dur > 45:
                        logger.info("Payoff at %.2fs exceeds %.2fs limit; regenerating opening once",
                                    _payoff, _limit)
                        _retry_user = user + (
                            f"\n\nCORRECTION: the previous draft buried the answer at about "
                            f"{_payoff:.0f} seconds. Rewrite so the first two sentences state "
                            f"the core answer plainly (payoff within {_limit:.0f} seconds), "
                            f"then expand. Keep the same total length.")
                        _retry = await _llm_json(SCRIPT_SYSTEM, _retry_user,
                                                 f"script-{project.get('id', 'x')}-payoff")
                        _retry_coerced = _coerce_script(_retry) if _retry else None
                        if _retry_coerced and _retry_coerced.get("full_script", "").strip():
                            _payoff2 = estimate_payoff_seconds(
                                _retry_coerced.get("full_script") or "",
                                _retry_coerced.get("answer_sentence") or "", narration_dur)
                            _retry_coerced["payoff_start_seconds"] = _payoff2
                            if _payoff2 < _payoff and not find_unsupported_tool_claims(_retry_coerced, project):
                                coerced = _retry_coerced
                    accepted = await _accept_script(coerced, project, target_words, narration_dur, f"script-{project.get('id') or 'x'}")
                    return accepted

    # Deterministic fallback risks YouTube inauthentic/repetitious-content demonetization
    # if shipped silently in production. Fail closed in production unless explicitly opted in.
    env_mode = os.environ.get("FACELESSFORGE_ENV", "development").strip().lower()
    allow_det_env = os.environ.get("ALLOW_DETERMINISTIC_TEMPLATE_FALLBACK", "").strip().lower()
    allow_deterministic = (
        allow_det_env in ("1", "true", "yes")
        if allow_det_env
        else env_mode not in ("production", "prod")
    )
    if not allow_deterministic:
        raise RuntimeError(
            "All LLM providers failed for script generation; silent deterministic template fallback is disabled in production."
        )

    # Explicit non-production deterministic fallback — explicitly flagged non-monetizable.
    topic = (project.get("topic") or project.get("title") or "this subject").strip().rstrip("?")
    if _is_edu:
        if target_words <= 32:
            topic_words = len(re.findall(r"\b\w+\b", topic))
            if topic_words + 5 <= target_words:
                narration = f"What the science says about {topic}"
            else:
                narration = " ".join(re.findall(r"\b\w+\b", topic)[: max(1, target_words)])
            res = _finalize_script({
                "hook_option_one": f"What science says about {topic}",
                "hook_option_two": f"The science of {topic}, truthfully",
                "hook_option_three": f"How {topic} affects us - the evidence",
                "selected_hook": f"What science says about {topic}",
                "full_script": narration,
                "retention_beats": [f"The evidence on {topic}"],
                "cta_block": f"Follow for more evidence on {topic}.",
            }, narration_dur, voice=_voice_key)
            res["template_fallback"] = True
            res["monetization_eligible"] = False
            return res
        res = _finalize_script({
            "hook_option_one": f"What the research really says about {topic}",
            "hook_option_two": f"The science behind {topic} most people miss",
            "hook_option_three": f"How {topic} actually affects us - the evidence",
            "selected_hook": f"What the research really says about {topic}",
            "full_script": (
                f"Today we are looking at what the research actually says about {topic}. "
                "This is not a story about a startup or a founder - it is about evidence. "
                "Studies consistently show that the way we live and the creatures we share "
                "our lives with shape our mental and physical health in measurable ways. "
                "Different pet types - dogs, cats, fish, birds - have different effects, "
                "and the mechanisms behind them, from oxytocin release to routine and "
                "social connection, are now well documented. "
                "The key insight is that small daily changes compound over time. "
                "Data beats guesswork, and the research gives us a clear picture of what "
                "actually helps. "
                "So here is the takeaway: understand the science, apply the evidence, "
                "and build habits that genuinely support your wellbeing."
            ),
            "retention_beats": [
                "What the studies show",
                "Dog vs cat vs fish - the differences",
                "The oxytocin and mental-health mechanism",
                "Practical takeaways you can use today",
            ],
            "cta_block": "If this was useful, subscribe. New evidence-based videos every week.",
        }, narration_dur, voice=_voice_key)
        res["template_fallback"] = True
        res["monetization_eligible"] = False
        return res

    res = _finalize_script({
        "hook_option_one": f"What nobody tells you about {topic}",
        "hook_option_two": f"The truth about {topic} most people miss",
        "hook_option_three": f"Why {topic} matters more than you think",
        "selected_hook": f"What nobody tells you about {topic}",
        "full_script": (
            f"This video is about {topic}. "
            "In the next few minutes, you will learn what really drives it, "
            "why most people misunderstand it, and what you can do differently starting today. "
            f"Let's begin with the fundamentals. When people first encounter {topic}, "
            "they usually focus on the surface and miss the mechanisms underneath. "
            "That is exactly where the advantage hides. "
            "The first key insight is that small, consistent decisions compound. "
            "What looks like overnight success is almost always the visible tip of a long, deliberate process. "
            "The second insight is that data beats guesswork. "
            "The people who win in this space measure what works, cut what does not, and iterate fast. "
            "The third insight is that distribution matters as much as quality. "
            "Even the best work fails in silence if nobody sees it. "
            "So here is the takeaway: understand the fundamentals, measure everything, and ship consistently. "
            "Do that, and the results stop being luck and start being math."
        ),
        "retention_beats": [
            "The fundamentals most people skip",
            "Why data beats guesswork",
            "The distribution mistake that kills good work",
        ],
        "cta_block": "If this was useful, subscribe. New videos like this every week.",
    }, narration_dur, voice=_voice_key)
    res["template_fallback"] = True
    res["monetization_eligible"] = False
    return res


# ------------------------------ SCENE PLAN ------------------------------

SCENE_SYSTEM = (
    "You are a video editor planning scene breakdowns for faceless YouTube videos. "
    "Always respond with strict JSON. No commentary."
)


def _scene_duration_seconds() -> int:
    """Scene length in seconds. Troy set 10s on 13 Dec 2026 (was 30s).
    Env-overridable via SCENE_DURATION_SECONDS, clamped to a sane 5-30s."""
    try:
        value = int(os.environ.get("SCENE_DURATION_SECONDS", "10"))
    except (TypeError, ValueError):
        value = 10
    return max(5, min(30, value))


def _scene_batch_size() -> int:
    """Scenes per visual-planning LLM call. A 30-minute video is ~180
    scenes at 10s; one call cannot reliably return that much JSON, so
    planning is batched. Env SCENE_PLAN_BATCH_SIZE, clamped 4-25."""
    try:
        value = int(os.environ.get("SCENE_PLAN_BATCH_SIZE", "12"))
    except (TypeError, ValueError):
        value = 12
    return max(4, min(25, value))


def _fallback_scene(chunk: str, idx: int, scene_count: int, scene_duration: int) -> dict:
    """Deterministic scene for one exact narration chunk, used when a
    planning batch fails or returns too few scenes. Visuals derive from
    the chunk's own words, never from raw topic text."""
    terms = derive_search_terms(chunk, idx, scene_count)
    return {
        "scene_number": idx + 1,
        "start_time": float(idx * scene_duration),
        "end_time": float((idx + 1) * scene_duration),
        "duration": float(scene_duration),
        "narration_text": chunk,
        "visual_direction": f"stock b-roll illustrating: {terms[0]}" if terms else "stock b-roll",
        "caption_text": truncate_words(chunk, 80) or f"Part {idx + 1}",
        "search_terms": terms,
    }


def _term_is_visual(term: str) -> bool:
    """Keep a search term only when it still names something a camera can see."""
    words = [w for w in re.findall(r"[a-z0-9]+", str(term or "").lower()) if w]
    if not words:
        return False
    visual = extract_visual_keywords(" ".join(words), top_n=len(words) or 1)
    if not visual:
        return False
    # Single filler leftovers ("know", "sometimes") are never queries.
    if len(words) == 1 and words[0] not in visual:
        return False
    return True


def _clean_search_terms(terms: list, narration: str, *, min_terms: int = 4, visual_direction: str = "") -> list[str]:
    """Filter LLM search_terms down to real stock-video query terms and
    top up from the visual description, then narration, until we hold at
    least ``min_terms``.

    Drops garbage tokens like "STARTUPSTARTUPSTARTU" (repeat artifacts) via
    ``is_garbage_token`` — a term is kept only if every word in it is clean.
    Narration filler ("know", "sometimes") is dropped; visual_direction is
    the preferred fallback source.
    """
    out: list[str] = []
    for t in terms:
        t = " ".join(str(t or "").split()).strip()
        if not t:
            continue
        words = t.lower().split()
        if any(is_garbage_token(w) for w in words):
            continue
        if not _term_is_visual(t):
            continue
        if t.lower() in (x.lower() for x in out):
            continue
        out.append(t)
    if len(out) < min_terms and visual_direction:
        for derived in derive_search_terms(visual_direction, 0, 1):
            if len(out) >= min_terms:
                break
            derived = " ".join(str(derived or "").split()).strip()
            if derived and derived.lower() not in (x.lower() for x in out) and _term_is_visual(derived):
                out.append(derived)
        for kw in extract_visual_keywords(visual_direction, top_n=min_terms):
            if len(out) >= min_terms:
                break
            if not any(kw in x.lower() for x in out):
                out.append(kw)
    if len(out) < min_terms:
        source = visual_direction or narration
        for kw in extract_visual_keywords(source, top_n=min_terms):
            if len(out) >= min_terms:
                break
            if not any(kw in x.lower() for x in out):
                out.append(kw)
    return out[:6]


def _coerce_scenes(scenes: list) -> list[dict]:
    """Normalize scene objects to the expected schema. All text fields are
    scrubbed of BEAT markers and structural labels before reaching the renderer."""
    out = []
    for s in scenes:
        if not isinstance(s, dict):
            continue
        raw_narration = s.get("narration_text") or s.get("caption_text") or ""
        raw_caption = s.get("caption_text") or s.get("narration_text") or ""
        narration = strip_beat_markers(str(raw_narration))
        caption = strip_beat_markers(str(raw_caption))
        search_terms = _clean_search_terms(
            s.get("search_terms") or [], narration,
            visual_direction=str(s.get("visual_direction") or ""),
        )
        out.append({
            "scene_number": int(s.get("scene_number") or 0) or len(out) + 1,
            "start_time": float(s.get("start_time") or 0),
            "end_time": float(s.get("end_time") or 0),
            "duration": float(s.get("duration") or 0),
            "narration_text": narration,
            "visual_direction": str(s.get("visual_direction") or ""),
            # Word-boundary cut at 80 chars — never mid-word, never a
            # hard [:120] slice that mangles the phrase.
            "caption_text": truncate_words(caption, 80),
            "search_terms": search_terms,
        })
    return out


async def generate_scenes(project: dict, full_script: str) -> list[dict]:
    """Back-compat wrapper used by routes.generate_scenes_endpoint — adapts
    the (project, full_script: str) call signature to ``generate_scene_plan``.
    """
    return await generate_scene_plan(project, {"full_script": full_script or ""})


def _split_script_exact(full_script: str, scene_count: int) -> list[str]:
    """Split narration into scene chunks without changing a single word.

    Scene planning is semantic only: the model may choose visuals and search
    terms, but it must never rewrite the voiceover.  Concatenating the returned
    chunks with single spaces reproduces the whitespace-normalised script.

    Exception: the words-splitting path (short scripts with fewer sentences
    than scenes) starves once the words run out — later scenes receive empty
    strings rather than losing or duplicating a word, so the join equality
    then only holds word-for-word ("both sides split() equal").
    """
    count = max(1, int(scene_count))
    text = " ".join(str(full_script or "").split())
    if not text:
        return [""] * count
    sentences = re.split(r'(?<=[.!?])\s+', text)
    if len(sentences) >= count:
        chunks: list[str] = []
        start = 0
        remaining_chars = len(text)
        for index in range(count):
            remaining_scenes = count - index
            if remaining_scenes == 1:
                chunks.append(" ".join(sentences[start:]))
                break
            target = remaining_chars / remaining_scenes
            group: list[str] = []
            group_len = 0
            while start < len(sentences):
                candidate = sentences[start]
                sentences_left = len(sentences) - start
                over_budget = group_len + len(candidate) + 1 > target
                # The old break only guarded the break path; consuming a
                # sentence past the target when few sentences remained
                # starved the later scenes into empty chunks. Two guards
                # now: break when this group is over budget, and break
                # when consuming would leave fewer sentences than there
                # are remaining scenes (each later scene needs >= 1).
                can_break = bool(group) and sentences_left >= remaining_scenes - 1
                if can_break and (over_budget or sentences_left < remaining_scenes):
                    break
                group.append(candidate)
                group_len += len(candidate) + 1
                start += 1
            chunks.append(" ".join(group))
            remaining_chars -= group_len
        return chunks

    # Fewer sentences than scenes: split by words, preferring punctuation
    # boundaries near the balanced target.
    words = text.split(" ")
    chunks = []
    start = 0
    total = len(words)
    for index in range(count):
        remaining_scenes = count - index
        if remaining_scenes == 1:
            chunks.append(" ".join(words[start:]))
            break
        words_left = total - start
        # Not enough words to still hand every later scene at least one?
        # Hand out at most one word per scene (empty chunks once they run
        # out) instead of letting the clamps go negative and slice words
        # twice, which used to raise IndexError for long scene plans over
        # short scripts.
        can_feed_all_later = words_left >= remaining_scenes
        target = words_left / remaining_scenes
        end = start + max(1, int(round(target)))
        best = end
        for delta in range(0, 5):
            for candidate in (end - delta, end + delta):
                if start < candidate < total and words[candidate - 1].endswith((".", "!", "?", ";", ":")):
                    best = candidate
                    break
            else:
                continue
            break
        if can_feed_all_later:
            best = min(max(best, start + 1), total - (remaining_scenes - 1))
        else:
            best = min(start + 1, total)
        chunks.append(" ".join(words[start:best]))
        start = best
    return chunks



# --- Create-overhaul (13 Dec 2026): visual style parameters + goal/CTA directives ---
VISUAL_STYLE_PARAMS = {
    "cinematic b-roll": {"source_preference": "stock", "search_bias": "cinematic film footage", "grade": "eq=contrast=1.06:saturation=1.08", "text_card_density": "low", "directive": "Use cinematic stock footage with slow, sweeping movement. Favour wide establishing shots and smooth motion."},
    "moody minimal": {"source_preference": "stock", "search_bias": "dark moody minimal", "grade": "eq=brightness=-0.08:contrast=1.12:saturation=0.75", "text_card_density": "low", "directive": "Use dark, sparse, minimal visuals. Favour shadow, negative space and single strong subjects over busy scenes."},
    "motion graphic heavy": {"source_preference": "stock", "search_bias": "clean background texture", "grade": "eq=contrast=1.04:saturation=1.05", "text_card_density": "high", "directive": "Plan bold on-screen text and graphic moments for key claims: numbers, labels and short phrases the viewer reads while listening. Choose clean backgrounds that carry text well."},
    "archival + painterly": {"source_preference": "archive_first", "search_bias": "archival historical photograph", "grade": "eq=saturation=0.85:contrast=1.05", "text_card_density": "medium", "directive": "Prefer genuine archival and historical imagery over modern stock. Search terms should name the era and subject so archive sources can match. A warm, painterly grade is applied at render."},
    "anime-inspired": {"source_preference": "stock", "search_bias": "illustrated stylised scene", "grade": "eq=saturation=1.25:contrast=1.08", "text_card_density": "medium", "directive": "Favour stylised, illustrated-looking visuals and vivid colour. Note: the pipeline sources real footage and stills, so this delivers a vivid illustrated feel, not true hand-drawn animation."},
    "stock + text cards": {"source_preference": "stock", "search_bias": "bright clear footage", "grade": "eq=brightness=0.03:saturation=1.05", "text_card_density": "high", "directive": "Use bright, clear stock footage and plan a bold text card for every key point: short phrases, big and readable."},
}
def visual_style_params(style):
    return dict(VISUAL_STYLE_PARAMS.get((style or "").strip().lower(), VISUAL_STYLE_PARAMS["cinematic b-roll"]))
GOAL_DIRECTIVES = {
    "grow channel to 50k subs": "The goal is channel growth: hook fast, keep retention high, and end by inviting the viewer to subscribe for more like this.",
    "sell my product": "The goal is selling the product: build the problem, show the product as the answer, and end with a direct invitation to buy.",
    "build authority": "The goal is authority: teach something genuinely useful, show expertise with specifics, and end by positioning the creator as the go-to source.",
    "ads": "The goal is ad revenue: maximise watch time with a strong open loop and steady pacing; avoid anything that would limit ad suitability.",
    "ads + affiliate": "The goal is ad revenue plus affiliate income: maximise watch time and naturally recommend the relevant product or tool with a link invitation.",
    "affiliate": "The goal is affiliate income: demonstrate the recommended product or tool in use and invite the viewer to check the link.",
    "digital product": "The goal is selling a digital product: teach the core idea, show the transformation, and invite the viewer to get the full product.",
    "sponsorship": "The goal is sponsorship appeal: keep production quality and brand safety high, and leave a natural place where a sponsor message would fit.",
}
CTA_DIRECTIVES = {
    "visit website": "End by inviting the viewer to visit the website.",
    "subscribe": "End by inviting the viewer to subscribe.",
    "buy product": "End by inviting the viewer to buy the product now.",
    "join newsletter": "End by inviting the viewer to join the newsletter.",
    "book a call": "End by inviting the viewer to book a call.",
    "watch next video": "End by pointing the viewer to the next video on this topic.",
    "follow for more": "End by inviting the viewer to follow for more.",
}
def goal_cta_directive(project):
    parts = []
    g = GOAL_DIRECTIVES.get(str(project.get("monetisation_intent") or "").strip().lower())
    if g: parts.append(g)
    c = CTA_DIRECTIVES.get(str(project.get("cta_goal") or "").strip().lower())
    if c: parts.append(c)
    return " ".join(parts)


async def recovery_search_terms(scene: dict, project: dict, tried_terms) -> list[str]:
    """LLM alternate search queries for a scene left short of footage.

    Deterministic recovery terms (topic + "crowd celebration") miss
    scenes whose narration is abstract ("plans started to take shape"):
    the footage that exists is concrete — era street photographs,
    blueprint drawings, construction stills. One cheap LLM call reads
    the narration + visual direction and proposes concrete,
    archive-friendly queries. Returns [] on any failure so callers
    fall back to the deterministic tiers.
    """
    tried = {str(t).strip().casefold() for t in (tried_terms or []) if t}
    narration = str(scene.get("narration_text") or "")[:400]
    visual = str(scene.get("visual_direction") or "")[:400]
    topic = str((project or {}).get("topic") or "")[:160]
    if not narration and not visual:
        return []
    system = (
        "You write stock-photo and public-archive search queries. "
        "Reply with JSON only: {\"terms\": [\"...\"]}. "
        "Give 6 queries of 3-6 words each. Every query must name concrete "
        "visible things (places, objects, activities, eras) that a photo "
        "or film archive could actually hold — prefer terms like "
        "photograph, drawing, blueprint, construction, street scene "
        "when the era is historical. No abstract words (growth, plans, "
        "future, change). Do not repeat any excluded query."
    )
    user = (
        f"Topic: {topic}\nNarration: {narration}\nVisual direction: {visual}\n"
        f"Excluded queries: {sorted(tried)[:12]}"
    )
    try:
        parsed = await _llm_json(system, user, cache_key=f"recovery-terms-{scene.get('id') or ''}")
    except Exception:
        return []
    raw = (parsed or {}).get("terms") or []
    out: list[str] = []
    for term in raw:
        cleaned = " ".join(str(term or "").split()).strip()
        if 2 <= len(cleaned.split()) <= 7 and cleaned.casefold() not in tried:
            tried.add(cleaned.casefold())
            out.append(cleaned)
        if len(out) >= 6:
            break
    return out


def _scene_visual_prompt(
    exact_chunks: list[str],
    *,
    narration_dur: float,
    target_dur: int,
    scene_duration: int,
    topic: str,
    niche: str,
    visual_style: str = "cinematic b-roll",
    start_index: int = 1,
) -> str:
    """Ask for visuals per scene. Each scene's own narration is the source, not a prefix of the script.

    ``exact_chunks`` may be one batch of a longer plan; ``start_index`` is
    the global 1-based number of the batch's first scene."""
    scene_count = len(exact_chunks)
    blocks = []
    for index, chunk in enumerate(exact_chunks, start=start_index):
        visible = chunk if len(chunk) <= 1500 else chunk[:1500].rsplit(" ", 1)[0]
        blocks.append(f"Scene {index} narration:\n{visible}")
    narrations = "\n\n".join(blocks)
    return f"""Break this script into {scene_count} semantic scenes for a {narration_dur}s narration inside a {target_dur}s faceless YouTube video.
Do not calculate timestamps. The application assigns an exact frame budget after generation.
Use the whole story below to resolve the subject of each scene. Plan each
scene's visuals against its own narrated claim and keep distinct eras separate.
Return strict JSON with this exact shape:
{{"scenes": [
  {{
    "scene_number": {start_index},
    "start_time": {(start_index - 1) * scene_duration}.0,
    "end_time": {start_index * scene_duration}.0,
    "duration": {scene_duration}.0,
    "narration_text": "exact script excerpt for this scene",
    "visual_direction": "what stock footage to show — be specific to the topic",
    "caption_text": "key phrase for caption overlay",
    "search_terms": ["term1", "term2", "term3"]
  }}
]}}

Visual style: {visual_style}. {visual_style_params(visual_style)["directive"]} Search bias: {visual_style_params(visual_style)["search_bias"]}.

The visual_direction and search_terms MUST be specific to the topic, not generic business footage.
Retain the exact sport or activity, named event, person, team, place and date
in the search phrases where they matter. Never substitute a similar event or
label an unidentified subject. Describe a factual map, score graphic, or
timeline when that communicates the claim better than generic stock.
You MUST generate exactly {scene_count} scenes - no more, no less - numbered {start_index} to {start_index + scene_count - 1}.

Do not include BEAT markers, section headers, or structural labels in narration_text or caption_text.

Topic: {topic}
Niche: {niche}

{narrations}
"""


async def generate_scene_plan(project: dict, script: dict) -> list[dict]:
    target_dur = int(project.get("target_duration", 300))
    timing = TimingContract.from_project(project)
    narration_dur = timing.narration_seconds
    # The model decides semantics only. Code owns all frame timestamps.
    scene_duration = _scene_duration_seconds()
    scene_count = max(1, math.ceil(narration_dur / scene_duration))
    full_script = script.get("full_script", "")
    if not isinstance(full_script, str):
        full_script = ""
    # Word guard: a scene needs at least ~2 spoken words or it starves
    # into an empty chunk (short manual scripts under long targets).
    # Generated scripts run ~25 words per 10s scene, so this never bites
    # them; it only stops starved plans.
    word_count = len(full_script.split())
    if word_count:
        scene_count = min(scene_count, max(1, word_count // 2))
    exact_chunks = _split_script_exact(full_script, scene_count)
    scene_count = len(exact_chunks)
    batch_size = _scene_batch_size()
    style_params = visual_style_params(project.get("visual_style"))
    scenes: list[dict] = []
    batch_failures = 0
    batch_total = max(1, math.ceil(scene_count / batch_size))
    for start in range(0, scene_count, batch_size):
        batch_chunks = exact_chunks[start:start + batch_size]
        user = _scene_visual_prompt(
            batch_chunks,
            narration_dur=narration_dur,
            target_dur=target_dur,
            scene_duration=scene_duration,
            topic=project.get("topic", project.get("title", "")),
            niche=project.get("niche", "business"),
            visual_style=project.get("visual_style") or "cinematic b-roll",
            start_index=start + 1,
        )
        result = await _llm_json(
            SCENE_SYSTEM, user,
            f"scenes-{project.get('id', uuid.uuid4())}-b{start // batch_size}",
        )
        coerced = (
            _coerce_scenes(result["scenes"])
            if result and isinstance(result.get("scenes"), list)
            else []
        )
        if not coerced:
            batch_failures += 1
            logger.warning(
                "scene plan batch %s/%s returned no usable scenes; keyword fallback for %s scenes",
                start // batch_size + 1, batch_total, len(batch_chunks),
            )
        if len(coerced) > len(batch_chunks):
            logger.warning(
                "LLM scene count mismatch in batch %s: got %s expected %s, slicing",
                start // batch_size + 1, len(coerced), len(batch_chunks),
            )
            coerced = coerced[:len(batch_chunks)]
        for offset, chunk in enumerate(batch_chunks):
            idx = start + offset
            scene = coerced[offset] if offset < len(coerced) else _fallback_scene(
                chunk, idx, scene_count, scene_duration
            )
            scene["scene_number"] = idx + 1
            scene["start_time"] = float(idx * scene_duration)
            scene["end_time"] = float((idx + 1) * scene_duration)
            scene["duration"] = float(scene_duration)
            # Code owns narration: model text may paraphrase or invent
            # claims. Keep its visual planning, lock every word to the
            # approved script. Captions derive from the same chunk.
            scene["narration_text"] = chunk
            first_sentence = re.split(r'(?<=[.!?])\s+', chunk)[0] if chunk else ""
            scene["caption_text"] = truncate_words(first_sentence, 80) or f"Part {idx + 1}"
            if not scene.get("visual_direction"):
                scene["visual_direction"] = f"stock b-roll illustrating: {chunk[:80]}"
            scene["search_terms"] = _clean_search_terms(
                scene.get("search_terms") or [], chunk,
                visual_direction=str(scene.get("visual_direction") or ""),
            )
            if not scene["search_terms"]:
                scene["search_terms"] = derive_search_terms(
                    scene.get("visual_direction") or chunk, idx, scene_count,
                )
            scene["visual_style_params"] = dict(style_params)
            scenes.append(scene)
    if batch_failures:
        logger.warning(
            "scene plan completed with %s/%s batches on keyword fallback",
            batch_failures, batch_total,
        )
    joined = " ".join(scene["narration_text"] for scene in scenes)
    expected = " ".join(full_script.split())
    if joined != expected:
        logger.warning("scene narration did not preserve script; using exact fallback split")
        scenes = [
            _fallback_scene(chunk, i, scene_count, scene_duration)
            for i, chunk in enumerate(exact_chunks)
        ]
        for scene in scenes:
            scene["visual_style_params"] = dict(style_params)
    return normalize_scene_timeline(
        scenes,
        narration_frames=timing.narration_frames,
        fps=timing.fps,
    )

# ------------------------------ METADATA ------------------------------

META_SYSTEM = (
    "You are a YouTube SEO expert. Always respond with strict JSON. No commentary."
)


_TITLE_SMALL_WORDS = frozenset({
    "a", "an", "the", "of", "to", "in", "on", "for", "and", "or", "at", "by", "from", "with",
})


def humanize_title(title: str) -> str:
    """Turn slug titles like ``why-the-sky-looks-blue`` into readable YouTube titles."""
    text = " ".join(str(title or "").split()).strip()
    if not text:
        return text
    if re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)+", text):
        words = text.split("-")
        out = []
        for i, word in enumerate(words):
            if i > 0 and word in _TITLE_SMALL_WORDS:
                out.append(word)
            else:
                out.append(word[:1].upper() + word[1:] if word else word)
        return " ".join(out)
    return text


def _chapter_seconds(timestamp: str) -> float | None:
    raw = str(timestamp or "").strip()
    if not raw:
        return None
    parts = raw.split(":")
    try:
        nums = [float(p) for p in parts]
    except (TypeError, ValueError):
        return None
    if len(nums) == 2:
        return nums[0] * 60 + nums[1]
    if len(nums) == 3:
        return nums[0] * 3600 + nums[1] * 60 + nums[2]
    if len(nums) == 1:
        return nums[0]
    return None


def normalize_chapters(chapters, duration_seconds: float | None = None) -> list[dict]:
    """Accept either ``{time, label}`` or ``{timestamp, title}`` and emit the UI shape.

    Chapters that start at or after the video duration are dropped so a 30s
    video never lists 1:30 or 4:00 marks.
    """
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    limit = None
    try:
        if duration_seconds is not None and float(duration_seconds) > 0:
            limit = float(duration_seconds)
    except (TypeError, ValueError):
        limit = None
    for raw in chapters or []:
        if not isinstance(raw, dict):
            continue
        timestamp = str(raw.get("timestamp") or raw.get("time") or "").strip()
        title = str(raw.get("title") or raw.get("label") or "").strip()
        if not timestamp and not title:
            continue
        if limit is not None:
            seconds = _chapter_seconds(timestamp)
            if seconds is not None and seconds >= limit:
                continue
        key = (timestamp, title)
        if key in seen:
            continue
        seen.add(key)
        out.append({"timestamp": timestamp, "title": title})
    return out


def chapters_from_scenes(scenes) -> list[dict]:
    """Build chapter rows from a contiguous scene timeline when the model omitted them."""
    rows: list[dict] = []
    for scene in scenes or []:
        try:
            start = float(scene.get("start_time") or 0)
        except (TypeError, ValueError):
            start = 0.0
        if not math.isfinite(start) or start < 0:
            start = 0.0
        minutes, seconds = divmod(int(round(start)), 60)
        title = str(scene.get("caption_text") or "").strip()
        if not title:
            title = " ".join(str(scene.get("narration_text") or "").split()[:6])
        if not title:
            continue
        rows.append({"timestamp": f"{minutes}:{seconds:02d}", "title": title})
    return rows


async def generate_metadata(project: dict, script: dict, scenes: list = None) -> dict:
    if isinstance(script, str):
        script = {"full_script": script}
    topic = project.get("topic", project.get("title", "business story"))
    hook = script.get("selected_hook", topic)

    duration_s = _metadata_duration_seconds(project, scenes)
    user = f"""Generate YouTube metadata JSON:
{{
  "title_options": ["title1", "title2", "title3"],
  "selected_title": "best title",
  "description": "150-200 word description with keywords",
  "tags": ["tag1", "tag2", ...],
  "hashtags": ["#hashtag1", "#hashtag2", ...],
  "chapters": [{{"time": "0:00", "label": "Intro"}}, ...],
  "pinned_comment": "engaging pinned comment to drive discussion"
}}

Topic: {topic}
Hook: {hook}
Video duration: {int(duration_s) if duration_s else "unknown"} seconds

Write specifically about this Topic. Do NOT use a generic entrepreneur/startup origin-story framing (billion dollar empire, instant noodles, investors said no) unless the Topic explicitly asks for it.
Titles must be human-readable phrases with spaces, never URL slugs or hyphenated ids.
Chapter timestamps must fall inside the video duration. The last chapter must start before the video ends.
Do not include BEAT markers, section headers, or structural labels in any output text."""

    result = await _llm_json(META_SYSTEM, user, f"meta-{project.get('id', uuid.uuid4())}")
    if isinstance(result, dict):
        result = dict(result)
        result["title_options"] = [humanize_title(t) for t in (result.get("title_options") or []) if str(t or "").strip()]
        if result.get("selected_title"):
            result["selected_title"] = humanize_title(result.get("selected_title"))
        elif result["title_options"]:
            result["selected_title"] = result["title_options"][0]
        result["chapters"] = normalize_chapters(result.get("chapters"), duration_seconds=duration_s)
        if not result["chapters"]:
            result["chapters"] = normalize_chapters(chapters_from_scenes(scenes), duration_seconds=duration_s)
        return result

    short_topic = truncate_words(topic, 60)
    fallback_chapters = [
        {"time": "0:00", "label": "Introduction"},
        {"time": "1:00", "label": "The Fundamentals"},
        {"time": "2:30", "label": "Key Insights"},
        {"time": "4:00", "label": "Practical Takeaways"},
        {"time": "5:00", "label": "Wrap-Up"},
    ]
    chapters = normalize_chapters(fallback_chapters, duration_seconds=duration_s)
    if not chapters:
        chapters = normalize_chapters(chapters_from_scenes(scenes), duration_seconds=duration_s)
    return {
        "title_options": [
            f"{short_topic} — Explained",
            f"The Truth About {short_topic}",
            f"{short_topic}: What You Need to Know",
        ],
        "selected_title": f"{short_topic} — Explained",
        "description": (
            f"This video breaks down {short_topic}. "
            "We cover what really drives it, the mistakes most people make, "
            "and the practical takeaways you can apply right away. "
            "Subscribe for new videos every week."
        ),
        "tags": [short_topic, project.get("niche", "education"), "explained", "guide", "how it works"],
        "hashtags": ["#explained", "#education", "#howto"],
        "chapters": chapters,
        "pinned_comment": f"What surprised you most about {short_topic}? Comment below 👇",
    }


def _metadata_duration_seconds(project: dict, scenes: list | None) -> float | None:
    try:
        target = float((project or {}).get("target_duration") or 0)
        if target > 0:
            return target
    except (TypeError, ValueError):
        pass
    ends = []
    for scene in scenes or []:
        try:
            ends.append(float(scene.get("end_time") or 0))
        except (TypeError, ValueError):
            continue
    return max(ends) if ends else None


# ------------------------------ THUMBNAIL CONCEPTS ------------------------------

THUMB_SYSTEM = (
    "You are a YouTube thumbnail designer. Always respond with strict JSON, no commentary. "
    "Each concept must include: thumbnail_title_text, visual_composition, emotion_angle, "
    "background_idea, subject_focal_point, colour_direction, click_trigger, image_prompt."
)


def _coerce_thumbnail_concepts(concepts: list) -> list[dict]:
    """Normalise thumbnail concepts to the schema expected by models + frontend."""
    keys = [
        "thumbnail_title_text", "visual_composition", "emotion_angle",
        "background_idea", "subject_focal_point", "colour_direction",
        "click_trigger", "image_prompt",
    ]
    out = []
    for c in concepts:
        if not isinstance(c, dict):
            continue
        out.append({k: str(c.get(k) or "").strip() for k in keys})
    return out


def _thumbnail_title(script: dict, metadata: dict = None) -> str:
    """The video title, not the spoken hook. A hook can disagree with the title."""
    if isinstance(metadata, dict) and str(metadata.get("selected_title") or "").strip():
        return str(metadata.get("selected_title")).strip()
    if isinstance(script, dict) and str(script.get("selected_title") or "").strip():
        return str(script.get("selected_title")).strip()
    return ""


async def generate_thumbnail_concepts(project: dict, script: dict, metadata: dict = None) -> list[dict]:
    topic = project.get("topic", project.get("title", "business story"))
    niche = project.get("niche", "business")

    selected_title = _thumbnail_title(script, metadata)
    excerpt = ""
    if isinstance(script, dict):
        excerpt = " ".join(str(script.get("full_script") or "").split())[:800]
    user = f"""Generate 3 YouTube thumbnail concepts as JSON:
{{"concepts": [
  {{
    "thumbnail_title_text": "bold 3-5 word title",
    "visual_composition": "description of layout and framing",
    "emotion_angle": "curiosity|shock|inspiration|fear",
    "background_idea": "description of background / setting",
    "subject_focal_point": "the single dominant subject",
    "colour_direction": "primary and accent colors",
    "click_trigger": "why a viewer would click",
    "image_prompt": "detailed image-generation prompt, 16:9, no text, no letters, no captions"
  }}
]}}

The thumbnail_title_text is metadata for the concept card. Do not bake words, letters, or captions into the image.
image_prompt must describe a picture with no text.

Topic: {topic}
Niche: {niche}
Selected title: {selected_title or topic}
Script excerpt: {excerpt or topic}"""

    result = await _llm_json(THUMB_SYSTEM, user, f"thumb-{project.get('id', uuid.uuid4())}")
    if result and isinstance(result.get("concepts"), list):
        coerced = _coerce_thumbnail_concepts(result["concepts"])
        if coerced:
            return coerced

    # Topic-aware deterministic fallback — word-boundary cut, no clickbait
    # auto-suffix (the old "… EXPOSED" append truncated titles mid-word).
    short_topic = truncate_words(topic, 40)
    return [
        {
            "thumbnail_title_text": short_topic.upper(),
            "visual_composition": "Dark background with bold centered text and single focal graphic",
            "emotion_angle": "curiosity",
            "background_idea": "Textured black background with subtle gradient",
            "subject_focal_point": f"Symbol or imagery representing {short_topic}",
            "colour_direction": "Black background, yellow text, green accents",
            "click_trigger": "Contradiction — implies common belief is wrong",
            "image_prompt": (
                f"YouTube thumbnail, 16:9, ultra-sharp, high contrast, dark textured background, "
                f"green accent graphic related to {short_topic}, "
                "cinematic lighting, no text, no letters, no captions"
            ),
        },
        {
            "thumbnail_title_text": f"THE {short_topic.upper()} TRUTH",
            "visual_composition": "Split screen: before vs after / problem vs solution",
            "emotion_angle": "shock",
            "background_idea": "Red and black high-contrast split background",
            "subject_focal_point": f"Two contrasting visuals of {short_topic}",
            "colour_direction": "Red and black, high contrast",
            "click_trigger": "Transformation and revelation",
            "image_prompt": (
                f"YouTube thumbnail, 16:9, dramatic split-screen composition, dark red and black, "
                f"contrasting visuals representing {short_topic}, cinematic lighting, no text, no letters, no captions"
            ),
        },
        {
            "thumbnail_title_text": f"{short_topic.upper()} SECRETS",
            "visual_composition": "Documentary style, serious tone, single focal subject",
            "emotion_angle": "intrigue",
            "background_idea": "Dark teal textured background with subtle film grain",
            "subject_focal_point": f"Mysterious central subject related to {short_topic}",
            "colour_direction": "Dark teal and gold",
            "click_trigger": "Hidden story promise",
            "image_prompt": (
                "YouTube thumbnail, 16:9, documentary style, dark teal background, gold accents, "
                "mysterious central subject, film grain, cinematic lighting, no text, no letters, no captions"
            ),
        },
    ]

# Alias for backwards compat - routes.py expects generate_thumbnails
async def generate_thumbnails(project: dict, script: dict = None, metadata: dict = None):
    if script is None:
        script = project.get("full_script", {}) if isinstance(project, dict) else {}
        if isinstance(script, str):
            script = {"full_script": script}
    return await generate_thumbnail_concepts(project, script, metadata)
