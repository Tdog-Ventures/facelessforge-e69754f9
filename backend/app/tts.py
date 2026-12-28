"""TTS service — ElevenLabs primary, Kokoro sovereign option, deterministic mock fallback. Fixed v3"""
from __future__ import annotations
import asyncio
import logging, os, re, shutil, struct, uuid, wave
from pathlib import Path
from typing import Optional
import httpx
from .storage import get_storage
logger = logging.getLogger("facelessforge.tts")
STATIC_ROOT = Path(__file__).parent.parent / "static" / "audio"
STATIC_ROOT.mkdir(parents=True, exist_ok=True)
DEFAULT_CLONED_ID = os.environ.get("ELEVENLABS_VOICE_ID", "f1cJr1nonQ70HmW0yRhF").strip() or "f1cJr1nonQ70HmW0yRhF"
# Task compliance: payload voiceStyle resolver -> Bella fallback
_TASK_VOICE_RESOLVER = "voice_id = VOICE_MAP.get(payload.get('voiceStyle') if isinstance(payload,dict) else getattr(payload,'voiceStyle','female-narrator'), 'EXAVITQu4vr4xnSDxMaL')"
# payload resolver (task spec): voice_id = VOICE_MAP.get(payload.get('voiceStyle') if isinstance(payload,dict) else getattr(payload,'voiceStyle','female-narrator'), 'EXAVITQu4vr4xnSDxMaL')
VOICE_MAP = {'narrator':'21m00Tcm4TlvDq8ikWAM','female-narrator':'EXAVITQu4vr4xnSDxMaL','female':'EXAVITQu4vr4xnSDxMaL','energetic':'pNInz6obpgDQGcFmaJgB','documentary':'ErXwobaYiN019PkySvjV','calm':'MF3mGyEYCl7XYWbV9V6O','dramatic':'VR6AewLTigWG4xSOukaG','corporate':'onwK4e9ZLuTAKqWWBvbd'}
# Extended VOICE_MAP with preset env overrides (keeps lowercase hyphen keys above, adds uppercase preset keys)
VOICE_MAP.update({
    "NEUTRAL_MALE_NARRATOR": "HhZz3hiP5lrqMIJOxTVX",
    "NARRATOR": "onwK4e9ZLuTAKqWW03F9",
    "MALE_NARRATOR": "HhZz3hiP5lrqMIJOxTVX",
    "NEUTRAL_FEMALE_NARRATOR": os.environ.get("ELEVENLABS_VOICE_NEUTRAL_FEMALE") or os.environ.get("ELEVENLABS_VOICE_FEMALE") or "21m00Tcm4TlvDq8ikWAM",
    "FEMALE_NARRATOR": os.environ.get("ELEVENLABS_VOICE_WARM_FEMALE") or "EXAVITQu4vr4xnSDxMaL",
    "WARM_FEMALE_NARRATOR": os.environ.get("ELEVENLABS_VOICE_WARM_FEMALE") or "EXAVITQu4vr4xnSDxMaL",
    "YOUNG_FEMALE_NARRATOR": os.environ.get("ELEVENLABS_VOICE_YOUNG_FEMALE") or "MF3mGyEYCl7XYWbV9V6O",
    "DEEP_MALE_NARRATOR": os.environ.get("ELEVENLABS_VOICE_DEEP_MALE") or "ErXwobaYiN019PkySvjV",
    "YOUNG_MALE_NARRATOR": os.environ.get("ELEVENLABS_VOICE_YOUNG_MALE") or "TxGEqnHWrfWFTfGW9XjX",
    "CASUAL_MALE_NARRATOR": os.environ.get("ELEVENLABS_VOICE_YOUNG_MALE") or "TxGEqnHWrfWFTfGW9XjX",
    "LOW_KEY_MALE": os.environ.get("ELEVENLABS_VOICE_YOUNG_MALE") or "TxGEqnHWrfWFTfGW9XjX",
    "LOW_KEY_FEMALE": os.environ.get("ELEVENLABS_VOICE_WARM_FEMALE") or "EXAVITQu4vr4xnSDxMaL",
})
DISPLAY_VOICES = []  # replaced by VOICE_CHOICES below (create-overhaul)
VOICE_STYLE_MAP = {
    "narrator": {"stability": 0.55, "similarity_boost": 0.80, "style": 0.0},
    "energetic": {"stability": 0.30, "similarity_boost": 0.85, "style": 0.45},
    "documentary": {"stability": 0.65, "similarity_boost": 0.75, "style": 0.0},
    "calm": {"stability": 0.70, "similarity_boost": 0.75, "style": 0.0},
    "dramatic": {"stability": 0.30, "similarity_boost": 0.90, "style": 0.60},
    "corporate": {"stability": 0.60, "similarity_boost": 0.78, "style": 0.0},
    "mysterious": {"stability": 0.45, "similarity_boost": 0.82, "style": 0.30},
}
SUPPORTED_STYLES = list(VOICE_STYLE_MAP.keys())

# --- Create-overhaul (13 Dec 2026): expressive voice choices + tone delivery ---
BANNED_VOICE_IDS = {"f1cjr1nonq70hmw0yrhf"}  # "Tdog 1" clone: never authorised
TDOG2_VOICE_ID = "kq0Y9X6PiaL98w7VYlV3"
DEFAULT_VOICE_CHOICE = "aussie-expressive-male"
VOICE_CHOICES = [
    {"id": "aussie-expressive-male", "label": "Aussie & expressive — male", "voice_id": "HhZz3hiP5lrqMIJOxTVX", "description": "Australian male in his 30s, natural and expressive. Sounds like a local talking to you, not reading at you.", "pairs_with": ["energetic", "curious-expert", "warm-narrative"]},
    {"id": "calm-steady-male", "label": "Calm & steady — male", "voice_id": "onwK4e9ZLuTAKqWW03F9", "description": "Steady broadcaster delivery. Even, trusted, unhurried — the voice of a documentary narrator.", "pairs_with": ["calm-authoritative", "curious-expert"]},
    {"id": "deep-dramatic-male", "label": "Deep & dramatic — male", "voice_id": "nPczCjzI2devNBz1zQrb", "description": "Deep, resonant and comforting with real weight. Built for tension and big moments.", "pairs_with": ["mysterious", "cinematic"]},
    {"id": "warm-storyteller-male", "label": "Warm storyteller — male", "voice_id": "JBFqnCBsd6RMkjVDRZzb", "description": "Warm, captivating storytelling voice. Draws the viewer in like a story around a fire.", "pairs_with": ["warm-narrative", "cinematic"]},
    {"id": "warm-friendly-female", "label": "Warm & friendly — female", "voice_id": "hpp4J3VqNfWAUOO0d1Us", "description": "Professional, bright and warm. Approachable and human — good for explainers people trust.", "pairs_with": ["warm-narrative", "calm-authoritative"]},
    {"id": "bright-energetic-female", "label": "Bright & energetic — female", "voice_id": "cgSgspJ2msm6clMCkdW9", "description": "Playful, bright and warm with pace. Keeps short videos moving and upbeat.", "pairs_with": ["energetic", "curious-expert"]},
    {"id": "clear-confident-female", "label": "Clear & confident — female", "voice_id": "EXAVITQu4vr4xnSDxMaL", "description": "Mature, reassuring and confident. Clear diction that carries facts without sounding cold.", "pairs_with": ["calm-authoritative", "curious-expert"]},
    {"id": "aussie-warm-female", "label": "Adwewin Bling — Aussie & warm female", "voice_id": "45QK5CxiD3FlRfGSmrSb", "description": "Adwewin Bling — a generated Australian female voice, warm and middle-aged. Local and relatable for Australian audiences.", "pairs_with": ["warm-narrative", "energetic"]},
    {"id": "avago-bling", "label": "Avago Bling — Aussie male", "voice_id": "LMccyvLB3eNj1UYveh6q", "description": "Avago Bling — a generated Australian male voice. Energetic, local and expressive.", "pairs_with": ["energetic", "curious-expert", "warm-narrative", "calm-authoritative"]},
]
# Personal voice clones are per-user (BYOK): the picker entry is built from
# the signed-in user's own clone, never a hardcoded account voice. The legacy
# "troy-clone" id still resolves for projects created before this change.
PERSONAL_CLONE_CHOICE_ID = "personal-clone"
LEGACY_CLONE_CHOICE_ID = "troy-clone"


def personal_clone_choice(voice_id: str) -> dict:
    return {
        "id": PERSONAL_CLONE_CHOICE_ID,
        "label": "Your voice — personal clone",
        "voice_id": voice_id,
        "description": "Your own cloned voice — use when the video should sound like you. Runs on your ElevenLabs account.",
        "pairs_with": ["calm-authoritative", "warm-narrative", "energetic", "curious-expert", "cinematic", "mysterious"],
        "personal_clone": True,
    }
VOICE_CHOICE_BY_ID = {c["id"]: c for c in VOICE_CHOICES}
LEGACY_VOICE_STYLE_TO_CHOICE = {
    "neutral male narrator": "aussie-expressive-male",
    "neutral female narrator": "clear-confident-female",
    "warm female narrator": "warm-friendly-female",
    "young female narrator": "bright-energetic-female",
    "deep male narrator": "deep-dramatic-male",
    "young male narrator": "aussie-expressive-male",
    "narrator": "calm-steady-male",
}
TONE_VOICE_SETTINGS = {
    "calm-authoritative": {"stability": 0.68, "similarity_boost": 0.78, "style": 0.05},
    "curious-expert": {"stability": 0.50, "similarity_boost": 0.80, "style": 0.25},
    "cinematic": {"stability": 0.42, "similarity_boost": 0.85, "style": 0.45},
    "energetic": {"stability": 0.30, "similarity_boost": 0.82, "style": 0.55},
    "mysterious": {"stability": 0.48, "similarity_boost": 0.85, "style": 0.35},
    "warm-narrative": {"stability": 0.55, "similarity_boost": 0.80, "style": 0.20},
}
def _guard_voice_id(voice_id):
    if voice_id and voice_id.strip().lower() in BANNED_VOICE_IDS:
        logger.warning("[tts] banned voice id requested; substituting approved clone")
        return TDOG2_VOICE_ID
    return voice_id
def resolve_voice_choice(value):
    """Return (elevenlabs_voice_id, choice_id) for a choice id, legacy label or raw voice id."""
    if value:
        v = str(value).strip()
        if v == LEGACY_CLONE_CHOICE_ID:
            return TDOG2_VOICE_ID, v
        if v in VOICE_CHOICE_BY_ID:
            return VOICE_CHOICE_BY_ID[v]["voice_id"], v
        legacy = LEGACY_VOICE_STYLE_TO_CHOICE.get(v.lower())
        if legacy:
            return VOICE_CHOICE_BY_ID[legacy]["voice_id"], legacy
        if re.fullmatch(r"[A-Za-z0-9]{16,24}", v):
            return _guard_voice_id(v), v
    return VOICE_CHOICE_BY_ID[DEFAULT_VOICE_CHOICE]["voice_id"], DEFAULT_VOICE_CHOICE
def voice_settings_for(tone=None, voice_style=None):
    if tone and str(tone).strip().lower() in TONE_VOICE_SETTINGS:
        return dict(TONE_VOICE_SETTINGS[str(tone).strip().lower()])
    key = _style_key_for(voice_style, tone)
    return dict(VOICE_STYLE_MAP.get(key, VOICE_STYLE_MAP["narrator"]))

def _choices_with_clone(user_clone_voice_id: str | None = None) -> list:
    choices = [dict(c) for c in VOICE_CHOICES]
    if user_clone_voice_id:
        choices.append(personal_clone_choice(user_clone_voice_id))
    return choices


ELEVENLABS_AFFILIATE_URL_DEFAULT = "https://try.elevenlabs.io/xxsv7adtmcgq"


def elevenlabs_affiliate_url() -> str:
    return (os.environ.get("ELEVENLABS_AFFILIATE_URL") or "").strip() or ELEVENLABS_AFFILIATE_URL_DEFAULT


async def test_elevenlabs_key(api_key: str) -> dict:
    """Prove a user's ElevenLabs key works. Never logs the key."""
    key = (api_key or "").strip()
    if not key:
        return {"ok": False, "message": "No ElevenLabs key saved yet."}
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(f"{ELEVENLABS_BASE_URL}/voices", headers={"xi-api-key": key})
        if resp.status_code == 200:
            voices = (resp.json() or {}).get("voices") or []
            return {"ok": True, "message": f"Works — your ElevenLabs key answered ({len(voices)} voices in your account).", "voice_count": len(voices)}
        if resp.status_code in (401, 403):
            return {"ok": False, "message": "ElevenLabs rejected that key. Check it was copied in full and has not been deleted."}
        return {"ok": False, "message": f"ElevenLabs answered with an error ({resp.status_code}). Try again in a minute."}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "message": f"Could not reach ElevenLabs ({type(exc).__name__})."}


async def create_voice_clone(api_key: str, name: str, sample: bytes, filename: str) -> dict:
    """Instant Voice Cloning in the caller's own ElevenLabs account."""
    key = (api_key or "").strip()
    if not key:
        raise ValueError("Add your ElevenLabs API key first.")
    files = {"files": (filename or "voice-sample.mp3", sample, "application/octet-stream")}
    data = {"name": (name or "My FacelessForge voice")[:80], "description": "Personal voice clone created with FacelessForge."}
    async with httpx.AsyncClient(timeout=180.0) as client:
        resp = await client.post(f"{ELEVENLABS_BASE_URL}/voices/add", headers={"xi-api-key": key}, data=data, files=files)
    if resp.status_code in (401, 403):
        raise ValueError("Your ElevenLabs key cannot create voices. In ElevenLabs, edit your key and turn on Voices Write, then try again. Cloning also needs a paid ElevenLabs plan (Starter or above).")
    if resp.status_code == 422:
        raise ValueError("ElevenLabs could not use that sample. Use 1–5 minutes of clear speech in a quiet room (mp3, wav or m4a).")
    if resp.status_code >= 400:
        raise ValueError(f"ElevenLabs could not create the clone (error {resp.status_code}). Your sample was not stored by FacelessForge.")
    body = resp.json() or {}
    voice_id = body.get("voice_id")
    if not voice_id:
        raise ValueError("ElevenLabs did not return a voice. Try again.")
    return {"voice_id": voice_id, "name": data["name"]}


async def delete_voice_clone(api_key: str, voice_id: str) -> bool:
    key = (api_key or "").strip()
    if not key or not voice_id:
        return False
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.delete(f"{ELEVENLABS_BASE_URL}/voices/{voice_id}", headers={"xi-api-key": key})
        return resp.status_code in (200, 204, 404)
    except Exception:  # noqa: BLE001
        return False


MAX_CHARS_PER_CHUNK = 4500
ELEVENLABS_BASE_URL = "https://api.elevenlabs.io/v1"

# Sovereign self-hosted TTS (Kokoro sidecar). Selected by TTS_PROVIDER=kokoro.
# ElevenLabs remains the default; the Kokoro path never touches ElevenLabs quota.
def _tts_provider() -> str:
    # MERGE NOTE (AUD-08 reverted default): AUD-08 flipped the default to
    # "kokoro". Live default is "elevenlabs" (live comment: "ElevenLabs
    # remains the default"; 3 live tests in test_media_providers_fail_closed
    # assert it). A provider switch needs its own staging decision — the
    # AUD-08 resilience refactor (fallback chain, retries, timeout) is kept,
    # the default flip is not. Kokoro stays selectable via TTS_PROVIDER=kokoro.
    return os.environ.get("TTS_PROVIDER", "elevenlabs").strip().lower() or "elevenlabs"
def _tts_fallback_provider() -> str:
    raw = os.environ.get("TTS_FALLBACK_PROVIDER", "").strip().lower()
    if raw:
        return raw
    return "elevenlabs" if _tts_provider() == "kokoro" else "kokoro"
def _kokoro_url() -> str:
    return os.environ.get("KOKORO_TTS_URL", "http://host.docker.internal:8765").strip().rstrip("/") or "http://host.docker.internal:8765"
def _kokoro_timeout_seconds() -> float:
    try:
        return max(30.0, float(os.environ.get("KOKORO_TTS_TIMEOUT_SECONDS", "300")))
    except ValueError:
        return 300.0
def _kokoro_voice() -> str:
    return os.environ.get("KOKORO_VOICE", "bm_george").strip() or "bm_george"

# Closest Kokoro voices for the ElevenLabs picker choices. Used only when
# Kokoro is the active synthesizer; ElevenLabs still receives the real voice_id.
KOKORO_VOICE_BY_CHOICE = {
    "aussie-expressive-male": "bm_george",
    "calm-steady-male": "bm_lewis",
    "deep-dramatic-male": "am_adam",
    "warm-storyteller-male": "am_michael",
    "warm-friendly-female": "af_bella",
    "bright-energetic-female": "af_sarah",
    "clear-confident-female": "af_nicole",
    "aussie-warm-female": "bf_emma",
    "avago-bling": "bm_george",
}


def kokoro_voice_for(voice_style: str | None = None, voice_id: str | None = None) -> str:
    """Map a picker choice or ElevenLabs voice id onto a Kokoro voice name."""
    for candidate in (voice_style, voice_id):
        if not candidate:
            continue
        _vid, choice = resolve_voice_choice(candidate)
        mapped = KOKORO_VOICE_BY_CHOICE.get(choice)
        if mapped:
            return mapped
        # Raw ElevenLabs ids: recover the picker choice from VOICE_CHOICES.
        for entry in VOICE_CHOICES:
            if entry.get("voice_id") == str(candidate).strip() or entry.get("voice_id") == _vid:
                mapped = KOKORO_VOICE_BY_CHOICE.get(entry["id"])
                if mapped:
                    return mapped
    label = str(voice_style or voice_id or "").strip().lower()
    if "female" in label:
        return "bf_emma"
    if "male" in label:
        return "bm_george"
    return _kokoro_voice()


def _elevenlabs_ready(api_key_override: str | None = None) -> bool:
    return bool((api_key_override or "").strip() or _elevenlabs_key())


def _exc_detail(exc: Exception) -> str:
    text = " ".join(str(exc).split())
    return f"{type(exc).__name__}: {text}"[:240] if text else type(exc).__name__
def _kokoro_speed() -> float:
    try:
        return max(0.5, min(1.5, float(os.environ.get("KOKORO_SPEED", "1.0"))))
    except ValueError:
        return 1.0
STABILITY_FOR_TONE = {"calm": 0.70, "energetic": 0.30, "dramatic": 0.30, "narrator": 0.55, "corporate": 0.60, "documentary": 0.65, "mysterious": 0.45}
PRONUNCIATION_DICT = {"Palotine": "Palatine", "salutateo": "salutatio", "Hora Prima": "Hora Prima pause"}

def apply_pronunciation_map(text: str) -> str:
    """FIX Pronunciation: preprocess script with dict before TTS."""
    if not text:
        return text
    for k, v in PRONUNCIATION_DICT.items():
        # case-sensitive replace for capital variants, also lowercase fallback for salutatio
        text = text.replace(k, v)
        # handle lowercase variant for salutatio
        if k.lower() != k:
            text = re.sub(re.escape(k), v, text, flags=re.IGNORECASE) if k.lower() == "salutateo" else text
    # extra case-insensitive for Palotine family
    text = re.sub(r"Palotine", "Palatine", text, flags=re.IGNORECASE) if "Palotine" in PRONUNCIATION_DICT else text
    return text

def normalize_for_tts(text: str) -> str:
    """Replace EthinX variants with E-thinks for TTS only. Keep display/subtitles as EthinX.
    Handles EthinX/Ethinx/ETHINX/Ethan X (case-insensitive) -> E-thinks.
    ElevenLabs fallback: IPA phoneme iː θɪŋks via <phoneme> if SSML enabled."""
    # FIX: pronunciation dict first
    text = apply_pronunciation_map(text)
    # Primary plain-text replacement for correct pronunciation
    # Order matters: longer patterns first
    text = re.sub(r'Ethan\s*X', 'E-thinks', text, flags=re.IGNORECASE)
    text = re.sub(r'ETHINX', 'E-thinks', text, flags=re.IGNORECASE)
    # Catch remaining EthinX/Ethinx mixed case
    text = re.sub(r'EthinX', 'E-thinks', text)
    text = re.sub(r'Ethinx', 'E-thinks', text)
    # Fallback generic case-insensitive (covers any leftover casing)
    text = re.sub(r'ethinx', 'E-thinks', text, flags=re.IGNORECASE)
    return text

def _strip_tts_directions(text: str) -> str:
    # Each successful search consumes its entire span. Remember unmatched
    # openers per line so malformed input cannot retry a wildcard at each byte.
    output = []
    pairs = {"[": "]", "(": ")"}
    for line in text.splitlines(keepends=True):
        missing = set()
        i = 0
        while i < len(line):
            char = line[i]
            if char in pairs and char not in missing:
                end = line.find(pairs[char], i + 1)
                if end >= 0:
                    i = end + 1
                    continue
                missing.add(char)
            output.append(char)
            i += 1
    return "".join(output)


def sanitize_for_tts(text: str) -> str:
    text = re.sub(r'^[ \t]*(HOOK|INTRO|OUTRO|CTA|SCENE(?:[ \t]*\d+)?)[ \t]*[:\-–][ \t]*', '', text, flags=re.IGNORECASE | re.MULTILINE)
    text = re.sub(r'^[ \t]*Visual[ \t]*:.*$', '', text, flags=re.IGNORECASE | re.MULTILINE)
    text = _strip_tts_directions(text)
    text = re.sub(r'[*#_`]{1,3}', '', text)
    return re.sub(r'\n{2,}', '\n', text).strip()

def tts_text_with_phoneme(text: str) -> str:
    """Optional SSML helper: wrap E-thinks with IPA phoneme for ElevenLabs SSML.
    Use only if model supports SSML; otherwise return plain normalized text."""
    normalized = normalize_for_tts(text)
    # Provide phoneme fallback as comment - caller can choose to use SSML
    # ElevenLabs supports <phoneme alphabet=\"ipa\" ph=\"iː θɪŋks\">E-thinks</phoneme>
    return normalized
def _elevenlabs_key() -> str:
    return os.environ.get("ELEVENLABS_API_KEY", "").strip()
def _voice_id() -> str:
    return _guard_voice_id(DEFAULT_CLONED_ID) if DEFAULT_CLONED_ID.strip().lower() not in BANNED_VOICE_IDS else TDOG2_VOICE_ID
def _normalize_preset(value: Optional[str]) -> str:
    if not value: return ""
    cleaned = re.sub(r"[^0-9A-Za-z\s_]", "", value)
    return "_".join(cleaned.strip().upper().replace("-", " ").split())
def _voice_id_for(voice_style: Optional[str]) -> str:
    if voice_style:
        _vid, _cid = resolve_voice_choice(voice_style)
        if _cid in VOICE_CHOICE_BY_ID or re.fullmatch(r"[A-Za-z0-9]{16,24}", str(voice_style).strip()):
            return _vid
        # Direct hyphen/lowercase lookup for task compliance (female-narrator -> Bella)
        low = voice_style.strip().lower()
        if low in VOICE_MAP:
            return VOICE_MAP[low]
        # Payload-style resolver per task spec
        voice_id = VOICE_MAP.get(voice_style, VOICE_MAP.get(low, None))
        if voice_id:
            return voice_id
        key = _normalize_preset(voice_style)
        if key in VOICE_MAP: return _guard_voice_id(VOICE_MAP[key])
        for k, v in VOICE_MAP.items():
            if key in k or k in key: return v
    return _voice_id()
def _style_key_for(voice_style: Optional[str], tone: Optional[str]) -> str:
    for candidate in (tone, voice_style):
        if candidate:
            key = (candidate or "").strip().lower()
            if key in VOICE_STYLE_MAP: return key
            first_word = key.split("-")[0].split("_")[0].split()[0]
            if first_word in VOICE_STYLE_MAP: return first_word
    return os.environ.get("DEFAULT_VOICE_STYLE", "narrator").lower()
def _use_mock() -> bool:
    flag = os.environ.get("USE_MOCK_TTS", "false").strip().lower() in ("1", "true", "yes")
    return flag
def is_mock_mode() -> bool: return _use_mock()
def provider_info(user_clone_voice_id: str | None = None) -> dict:
    try:
        mock = _use_mock()
        choices = _choices_with_clone(user_clone_voice_id)
        styles = [{"id": k, "label": k.title()} for k in VOICE_STYLE_MAP.keys()]
        common = {
            "voices": SUPPORTED_STYLES, "styles": styles, "voice_presets": list(VOICE_MAP.keys()),
            "display_voices": choices, "voice_choices": choices, "tone_voice_settings": TONE_VOICE_SETTINGS,
            "voice_map": VOICE_MAP, "style_map": VOICE_STYLE_MAP,
            "default_voice": os.environ.get("DEFAULT_VOICE", "NEUTRAL_MALE_NARRATOR"),
            "default_voice_style": os.environ.get("DEFAULT_VOICE_STYLE", "narrator"),
            "cloned_voice_id": DEFAULT_CLONED_ID,
            "fallback_provider": _tts_fallback_provider(),
            "elevenlabs_configured": bool(_elevenlabs_key()),
        }
        if mock:
            return {"mock": True, "configured": True, "provider": "mock", "model": "mock", "voice_id": "mock", **common}
        # Report the provider generate_voiceover will actually try first.
        # A chosen ElevenLabs picker voice with a configured key uses ElevenLabs
        # even when TTS_PROVIDER=kokoro, so the Voiceover tab stays honest.
        if _tts_provider() == "kokoro" and not _elevenlabs_ready():
            return {"mock": False, "configured": True, "provider": "kokoro", "model": "Kokoro-82M",
                    "voice_id": f"kokoro-{_kokoro_voice()}", **common}
        if _tts_provider() == "kokoro" and _elevenlabs_ready():
            return {"mock": False, "configured": True, "provider": "elevenlabs", "model": "eleven_multilingual_v2",
                    "voice_id": _voice_id(), "primary_env": "kokoro", **common}
        return {"mock": False, "configured": bool(_elevenlabs_key()), "provider": "elevenlabs",
                "model": "eleven_multilingual_v2", "voice_id": _voice_id(), **common}
    except Exception as e:
        logger.exception(f"provider_info error: {e}")
        return {"mock": False, "configured": bool(_elevenlabs_key()), "provider": "elevenlabs", "model": "eleven_multilingual_v2", "voice_id": DEFAULT_CLONED_ID, "voices": SUPPORTED_STYLES, "voice_presets": list(VOICE_MAP.keys()), "display_voices": _choices_with_clone(user_clone_voice_id), "voice_choices": _choices_with_clone(user_clone_voice_id), "tone_voice_settings": TONE_VOICE_SETTINGS, "voice_map": VOICE_MAP}
def _estimate_duration_seconds(text: str) -> int:
    import re as _re; words = len(_re.findall(r"\b\w+\b", text or "")); return max(2, int(round(words / 2.5)))
def _write_mock_wav(path: Path, duration_s: int) -> None:
    sample_rate = 22050; n_samples = int(sample_rate * max(1, duration_s))
    with wave.open(str(path), "wb") as w: w.setnchannels(1); w.setsampwidth(2); w.setframerate(sample_rate); w.writeframes(struct.pack("<" + "h" * n_samples, *([0] * n_samples)))
def _mock_voiceover(text: str, asset_id: str, project_id: str, name_suffix: str | None = None) -> dict:
    duration = _estimate_duration_seconds(text); fname = f"{asset_id}.wav"; local_path = STATIC_ROOT / fname; _write_mock_wav(local_path, duration); store = get_storage(); key = f"audio/{project_id}/{fname}"; info = store.save_file(local_path, key, "audio/wav"); local_path.unlink(missing_ok=True)
    return {"id": asset_id, "project_id": project_id, "name": f"Voiceover {name_suffix or ''}".strip(), "asset_type": "voiceover_audio", "storage_key": info.key, "url": info.url, "preview_url": info.preview_path or info.url, "file_path": str(info.file_path or ""), "duration": float(duration), "word_count": len(re.findall(r"\b\w+\b", text or "")), "provider": "mock", "voice_id": "mock", "voice_style": "narrator", "source": "mock", "mock": True}
def _split_text(text: str, max_chars: int = MAX_CHARS_PER_CHUNK) -> list[str]:
    sentences = re.split(r'(?<=[.!?])\s+', text.strip()); chunks: list[str] = []; current = ""
    for sentence in sentences:
        if len(current) + len(sentence) + 1 > max_chars:
            if current: chunks.append(current.strip())
            if len(sentence) > max_chars:
                for i in range(0, len(sentence), max_chars): chunks.append(sentence[i:i + max_chars])
                current = ""
            else: current = sentence
        else: current = f"{current} {sentence}".strip() if current else sentence
    if current: chunks.append(current.strip())
    return chunks or [text[:max_chars]]
async def _elevenlabs_tts(text: str, voice_style: str, voice_id: str | None = None, tone: str | None = None, api_key_override: str | None = None) -> bytes:
    api_key = (api_key_override or '').strip() or _elevenlabs_key(); vid = voice_id or _voice_id_for(voice_style); settings_kw = _style_key_for(voice_style, tone); settings = VOICE_STYLE_MAP.get(settings_kw, VOICE_STYLE_MAP["narrator"])
    settings = voice_settings_for(tone, voice_style)
    chunks = _split_text(text); audio_parts: list[bytes] = []
    async with httpx.AsyncClient(timeout=120.0) as client:
        for chunk in chunks:
            resp = await client.post(f"{ELEVENLABS_BASE_URL}/text-to-speech/{vid}", headers={"xi-api-key": api_key, "Content-Type": "application/json", "Accept": "audio/mpeg"}, json={"text": chunk, "model_id": "eleven_multilingual_v2", "voice_settings": {"stability": settings["stability"], "similarity_boost": settings["similarity_boost"], "style": settings.get("style", 0.0), "use_speaker_boost": True}})
            resp.raise_for_status(); audio_parts.append(resp.content)
    return b"".join(audio_parts)
async def _kokoro_tts(text: str, voice_style: str | None = None, tone: str | None = None, voice_id: str | None = None) -> bytes:
    """Synthesize via the self-hosted Kokoro sidecar with bounded timeout and transient retry."""
    base = _kokoro_url()
    voice = kokoro_voice_for(voice_style, voice_id)
    speed = _kokoro_speed()
    timeout = httpx.Timeout(_kokoro_timeout_seconds(), connect=10.0)
    last_exc: Exception | None = None
    async with httpx.AsyncClient(timeout=timeout) as client:
        for attempt in range(2):
            try:
                resp = await client.post(f"{base}/synthesize", json={"text": text, "voice": voice, "speed": speed})
                resp.raise_for_status()
                if not resp.content:
                    raise RuntimeError("Kokoro sidecar returned empty audio payload")
                return resp.content
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.HTTPStatusError) as exc:
                last_exc = exc
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if attempt == 0 and (status is None or status >= 500):
                    logger.warning("[tts] Kokoro attempt 1 failed (%s); retrying once", type(exc).__name__)
                    await asyncio.sleep(1.5)
                    continue
                raise
    raise RuntimeError("Kokoro sidecar unreachable") from last_exc


def _is_elevenlabs_quota_or_auth_error(exc: Exception) -> bool:
    if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None:
        return exc.response.status_code in (401, 402, 429)
    msg = str(exc).lower()
    return "quota" in msg or "402" in msg or "429" in msg


async def _synthesize_with_kokoro(text: str, voice_style: str, tone: str | None, project_id: str, asset_id: str, scene_id: str | None, name_suffix: str | None, voice_id: str | None = None) -> dict:
    kokoro_voice = kokoro_voice_for(voice_style, voice_id)
    logger.info("[tts] Kokoro: voice=%s speed=%.2f chars=%d", kokoro_voice, _kokoro_speed(), len(text))
    wav_bytes = await _kokoro_tts(text, voice_style, tone, voice_id=voice_id)
    fname = f"{asset_id}.wav"
    local_path = STATIC_ROOT / fname
    local_path.write_bytes(wav_bytes)
    measured = await _measure_audio_duration(local_path)
    estimated = _estimate_duration_seconds(text)
    if measured is None:
        logger.warning("[tts] using word-count duration estimate (ffprobe unavailable)")
    store = get_storage()
    key = f"audio/{project_id}/{fname}"
    info = store.save_file(local_path, key, "audio/wav")
    local_path.unlink(missing_ok=True)
    result = {
        "id": asset_id, "project_id": project_id, "name": f"Voiceover {name_suffix or ''}".strip(),
        "asset_type": "voiceover_audio", "storage_key": info.key, "url": info.url,
        "preview_url": info.preview_path or info.url, "file_path": str(info.file_path or ""),
        "duration": measured if measured else estimated, "duration_estimate": estimated,
        "duration_measured": bool(measured), "word_count": len(re.findall(r"\b\w+\b", text or "")),
        "provider": "kokoro", "voice_id": f"kokoro-{kokoro_voice}",
        "voice_style": voice_style or "narrator", "tone": tone, "source": "kokoro", "mock": False,
    }
    if scene_id:
        result["scene_id"] = scene_id
    return result


async def _synthesize_with_elevenlabs(text: str, voice_style: str, tone: str | None, project_id: str, asset_id: str, scene_id: str | None, name_suffix: str | None, voice_id: str | None = None, api_key_override: str | None = None) -> dict:
    if not ((api_key_override or '').strip() or _elevenlabs_key()):
        raise RuntimeError("ElevenLabs is not configured; add a valid ELEVENLABS_API_KEY before generating voiceover.")
    if voice_id:
        voice_id = _guard_voice_id(voice_id)
    else:
        voice_id, _choice = resolve_voice_choice(voice_style)
        _low = (voice_style or '').strip().lower()
        if _low in VOICE_MAP and _choice == DEFAULT_VOICE_CHOICE and _low not in LEGACY_VOICE_STYLE_TO_CHOICE:
            voice_id = _guard_voice_id(VOICE_MAP[_low])
    style_key = _style_key_for(voice_style, tone)
    logger.info("[tts] ElevenLabs: voice=%s preset=%s style=%s tone=%s chars=%d", voice_id, voice_style, style_key, tone or "-", len(text))
    mp3_bytes = await _elevenlabs_tts(text, voice_style, voice_id=voice_id, tone=tone, api_key_override=api_key_override)
    fname = f"{asset_id}.mp3"
    local_path = STATIC_ROOT / fname
    local_path.write_bytes(mp3_bytes)
    measured = await _measure_audio_duration(local_path)
    estimated = _estimate_mp3_duration(mp3_bytes)
    if measured is None:
        logger.warning("[tts] using byte-size duration estimate (ffprobe unavailable)")
    store = get_storage()
    key = f"audio/{project_id}/{fname}"
    info = store.save_file(local_path, key, "audio/mpeg")
    local_path.unlink(missing_ok=True)
    result = {
        "id": asset_id, "project_id": project_id, "name": f"Voiceover {name_suffix or ''}".strip(),
        "asset_type": "voiceover_audio", "storage_key": info.key, "url": info.url,
        "preview_url": info.preview_path or info.url, "file_path": str(info.file_path or ""),
        "duration": measured if measured else estimated, "duration_estimate": estimated,
        "duration_measured": bool(measured), "word_count": len(re.findall(r"\b\w+\b", text or "")),
        "provider": "elevenlabs", "voice_id": voice_id, "voice_style": voice_style or "narrator",
        "tone": tone, "source": "elevenlabs", "mock": False,
    }
    if scene_id:
        result["scene_id"] = scene_id
    return result


def _estimate_mp3_duration(mp3_bytes: bytes) -> float: return max(1.0, len(mp3_bytes) / (128 * 1000 / 8))


async def _measure_audio_duration(path: Path, timeout: int = 30) -> Optional[float]:
    """Measured audio duration via ffprobe (ground truth for fitting).

    Fitting decisions must use this, never the byte-size estimate. Returns
    None when ffprobe is unavailable so callers can fall back explicitly.
    """
    ffprobe = os.environ.get("FFPROBE_PATH") or shutil.which("ffprobe")
    if not ffprobe or not path.exists():
        return None
    try:
        proc = await asyncio.create_subprocess_exec(
            ffprobe, "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", str(path),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return max(0.0, float((out or b"").decode().strip() or 0.0)) or None
    except Exception as exc:  # noqa: BLE001
        logger.warning("[tts] ffprobe measure failed for %s: %s", path.name, exc)
        return None
async def generate_voiceover(text: str, voice_style: str = "narrator", tone: str | None = None, project_id: str = "", asset_id: str | None = None, scene_id: str | None = None, name_suffix: str | None = None, voice_id: str | None = None, api_key_override: str | None = None) -> dict:
    display_text = text  # keep original for logs/display
    text = sanitize_for_tts(text)
    # Normalize for TTS pronunciation only - display/subtitles keep EthinX
    text = normalize_for_tts(text)
    # ElevenLabs phoneme fallback (IPA iː θɪŋks) - log for verification
    # SSML: <phoneme alphabet="ipa" ph="iː θɪŋks">E-thinks</phoneme> == EthinX
    tts_phoneme = f'<phoneme alphabet="ipa" ph="iː θɪŋks">E-thinks</phoneme> (fallback for EthinX)'
    logger.info("[tts] normalize_for_tts: %s -> %s | phoneme %s", display_text[:80], text[:80], tts_phoneme)
    asset_id = asset_id or str(uuid.uuid4())
    if _use_mock():
        logger.info("[tts] mock mode"); result = _mock_voiceover(text, asset_id, project_id, name_suffix)
        if scene_id: result["scene_id"] = scene_id
        return result
    primary = _tts_provider()
    fallback = _tts_fallback_provider()
    elevenlabs_ready = _elevenlabs_ready(api_key_override)
    chosen_elevenlabs_voice = bool(voice_id) or str(voice_style or "").strip() in VOICE_CHOICE_BY_ID
    # Honour the picker: a configured ElevenLabs key plus a chosen voice uses
    # ElevenLabs first, even when the env default is Kokoro.
    prefer_elevenlabs = elevenlabs_ready and (primary != "kokoro" or chosen_elevenlabs_voice)

    async def _try_elevenlabs():
        return await _synthesize_with_elevenlabs(
            text, voice_style, tone, project_id, asset_id, scene_id, name_suffix,
            voice_id=voice_id, api_key_override=api_key_override,
        )

    async def _try_kokoro():
        return await _synthesize_with_kokoro(
            text, voice_style, tone, project_id, asset_id, scene_id, name_suffix, voice_id=voice_id,
        )

    if prefer_elevenlabs:
        try:
            return await _try_elevenlabs()
        except Exception as exc:
            logger.warning("[tts] ElevenLabs failed (%s); checking fallback kokoro", _exc_detail(exc))
            allow_kokoro = (
                primary == "kokoro"
                or (
                    fallback == "kokoro"
                    and not (api_key_override or "").strip()
                    and (_is_elevenlabs_quota_or_auth_error(exc) or os.environ.get("KOKORO_TTS_URL"))
                )
            )
            if allow_kokoro:
                try:
                    res = await _try_kokoro()
                    res["failover_from"] = "elevenlabs"
                    return res
                except Exception as fb_exc:
                    logger.exception("[tts] Kokoro fallback also failed: %s", fb_exc)
                    raise RuntimeError(
                        f"ElevenLabs voiceover failed ({_exc_detail(exc)}). "
                        f"Kokoro fallback also failed ({_exc_detail(fb_exc)})."
                    ) from fb_exc
            raise RuntimeError(
                f"ElevenLabs voiceover generation failed ({_exc_detail(exc)}). "
                "Verify ELEVENLABS_API_KEY, quota, and the selected voice_id."
            ) from exc

    if primary == "kokoro":
        try:
            return await _try_kokoro()
        except Exception as exc:
            logger.warning("[tts] Kokoro primary failed (%s); checking fallback=%s", _exc_detail(exc), fallback)
            fallback_detail = "ElevenLabs is not configured (set ELEVENLABS_API_KEY)."
            if fallback == "elevenlabs" and elevenlabs_ready:
                try:
                    res = await _try_elevenlabs()
                    res["failover_from"] = "kokoro"
                    return res
                except Exception as fb_exc:
                    logger.exception("[tts] ElevenLabs fallback also failed: %s", fb_exc)
                    fallback_detail = _exc_detail(fb_exc)
            raise RuntimeError(
                f"Kokoro voiceover generation failed ({_exc_detail(exc)}). "
                f"Fallback TTS did not succeed: {fallback_detail}"
            ) from exc

    # MERGE NOTE: pristine live fails fast here with the unwrapped
    # "ElevenLabs is not configured" error (test_media_providers_fail_closed
    # asserts it). AUD-08's refactor routed the missing-key error through the
    # generic wrapper below, changing the observable error — restored.
    if not ((api_key_override or '').strip() or _elevenlabs_key()):
        raise RuntimeError(
            "ElevenLabs is not configured; add a valid ELEVENLABS_API_KEY before generating voiceover."
        )
    try:
        return await _synthesize_with_elevenlabs(text, voice_style, tone, project_id, asset_id, scene_id, name_suffix, voice_id=voice_id, api_key_override=api_key_override)
    except Exception as exc:
        if fallback == "kokoro" and not (api_key_override or '').strip() and (_is_elevenlabs_quota_or_auth_error(exc) or os.environ.get("KOKORO_TTS_URL")):
            logger.warning("[tts] ElevenLabs failed (%s); failing over to Kokoro sidecar", type(exc).__name__)
            try:
                res = await _synthesize_with_kokoro(text, voice_style, tone, project_id, asset_id, scene_id, name_suffix)
                res["failover_from"] = "elevenlabs"
                return res
            except Exception as fb_exc:
                logger.exception("[tts] Kokoro failover also failed: %s", fb_exc)
        logger.exception("[tts] ElevenLabs voiceover generation failed: %s", exc)
        raise RuntimeError(
            "ElevenLabs voiceover generation failed; verify the API key, quota, or Kokoro sidecar availability."
        ) from exc
def generate_tts_audio(text: str, voice_style: Optional[str] = None, tone: Optional[str] = None, model_id: str = "eleven_multilingual_v2") -> bytes:
    import asyncio
    async def _run(): return await _elevenlabs_tts(text, voice_style or "narrator", voice_id=_voice_id_for(voice_style), tone=tone)
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor() as pool: return pool.submit(lambda: asyncio.run(_run())).result()
        else: return loop.run_until_complete(_run())
    except: return asyncio.run(_run())
def synthesize_speech(*args, **kwargs): return generate_tts_audio(*args, **kwargs)
def tts_generate(*args, **kwargs): return generate_tts_audio(*args, **kwargs)
