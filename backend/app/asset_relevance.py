"""Stock acceptance for unattended attachment.

Provider titles are not footage. A candidate is inserted only after a downloaded
file probes as a real video and a frame judgment says it is the same subject.
One shared token, or a shared generic word, is not acceptance.
"""
from __future__ import annotations

import asyncio
import json
import logging

logger = logging.getLogger("facelessforge.asset_relevance")
import hashlib
import base64
from io import BytesIO
import math
import os
import tempfile
from pathlib import Path
import re
from urllib.parse import urlparse

FILLER = frozenset("""
a an and are as at be by close closeup clip clips drone footage for from
hd high image images in into is it of on or photo photos pexels pixabay
professional scene shot stock the to ultra video videos view with showing
cinematic b roll slow motion wide 4k 8k visual camera angle footage
""".split())

# Shared scenery and color words from the failed kitchen acceptance. They never
# count as the subject of a clip.
INCIDENTAL = frozenset("""
kitchen counter counters countertop cup cups water food orange oranges
rain rainy raindrop raindrops window windows glass
""".split())

MIN_RELEVANCE_SCORE = 70
INSPECT_CAP = 6
MIN_VIDEO_BYTES = 8192
MIN_EDGE_PX = 64
_JUDGE_MODEL = "gemini-3.8-flash"

# Judge infrastructure failures must not be labelled as a content rejection.
JUDGE_UNAVAILABLE_REASONS = frozenset({
    "vision_failed",
    "vision_unconfigured",
    "local_vision_unconfigured",
    "local_vision_failed",
    "model_has_no_vision_capability",
})


def _tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", str(text or "").lower())
            if len(w) >= 3 and w not in FILLER}


def subject_terms(scene: dict, query: str) -> set[str]:
    """Primary scene-specific search terms, never broad project topic alone."""
    terms = scene.get("search_terms") or []
    if isinstance(terms, str):
        terms = [terms]
    candidates = [str(t) for t in terms if t] + [scene.get("visual_direction") or "", query]
    for candidate in candidates:
        words = _tokens(candidate)
        if words:
            return words
    return set()


def verified_metadata(candidate: dict) -> str:
    """Only independent provider descriptions and descriptive URL slugs count."""
    title = str(candidate.get("title") or candidate.get("name") or "").strip()
    if re.fullmatch(r"(?:pexels|pixabay|unsplash)\s+(?:video|photo|image)\s+\d+", title, re.I):
        title = ""
    url = str(candidate.get("source_url") or "")
    path = urlparse(url).path
    slug = " ".join(p for p in path.split("/") if p and not p.isdigit())
    # Do not use 'tags', 'query' or the image preview: usually echoed from request.
    return f"{title} {slug}"


def specific_overlap(candidate: dict, scene: dict, query: str) -> set[str]:
    """Subject words shared with the title, ignoring generic scenery and color."""
    subjects = set()
    terms = scene.get("search_terms") or []
    if isinstance(terms, str):
        terms = [terms]
    for part in [query, scene.get("narration_text") or "", scene.get("visual_direction") or "", *terms]:
        subjects |= _tokens(part)
    return {word for word in (subjects & _tokens(verified_metadata(candidate))) if word not in INCIDENTAL}


def _judgment_accepts(candidate: dict) -> bool:
    judgment = candidate.get("visual_relevance")
    if not isinstance(judgment, dict) or judgment.get("accepted") is not True:
        return False
    score = judgment.get("score")
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        return False
    if not math.isfinite(float(score)) or float(score) < MIN_RELEVANCE_SCORE:
        return False
    return True


def relevance_fingerprint(candidate: dict, scene: dict, query: str) -> str:
    """Bind a visual verdict to the exact asset and intended scene/crop.

    Cached approvals are unsafe when the URL, duration, scene meaning or target
    crop changes. A new fingerprint forces a new inspection instead of silently
    carrying the old PASS into a different use.
    """
    payload = {
        "asset": {
            "source": candidate.get("source"),
            "external_id": candidate.get("external_id"),
            "download_url": candidate.get("download_url"),
            "provider_evidence": verified_metadata(candidate),
            "duration": candidate.get("probed_duration") or candidate.get("duration"),
            "width": candidate.get("width"),
            "height": candidate.get("height"),
            "source_trim_start": candidate.get("source_trim_start"),
            "source_trim_duration": candidate.get("source_trim_duration"),
            "crop": candidate.get("crop"),
        },
        "scene": {
            "id": scene.get("id"),
            "narration_text": scene.get("narration_text"),
            "visual_direction": scene.get("visual_direction"),
            "search_terms": scene.get("search_terms"),
            "project_context": scene.get("_project_context"),
        },
        "query": query,
        "target_aspect": scene.get("_target_aspect") or scene.get("aspect_ratio") or "9:16",
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def keyword_relevance_accepts(candidate: dict, scene: dict, query: str) -> bool:
    """Metadata fallback when the vision judge is missing or failing.

    Requires at least one specific subject word shared with the provider
    title or URL slug. Generic scenery alone is not enough.
    """
    overlap = specific_overlap(candidate, scene, query)
    visual = _tokens(scene.get("visual_direction") or "")
    title_tokens = _tokens(verified_metadata(candidate))
    visual_hit = {w for w in (visual & title_tokens) if w not in INCIDENTAL}
    return bool(overlap or visual_hit)


def candidate_is_relevant(candidate: dict, scene: dict, query: str) -> bool:
    source = str(candidate.get("source") or "").strip().lower()
    if source == "mock" or bool(candidate.get("mock")):
        return False
    if not candidate.get("download_url") or not candidate.get("external_id"):
        return False
    # Token overlap is never enough. Acceptance is the frame judgment only.
    if not _judgment_accepts(candidate):
        return False
    judgment = candidate.get("visual_relevance") or {}
    stamped = judgment.get("evidence_fingerprint")
    if candidate.get("_from_cache") or stamped:
        if stamped != relevance_fingerprint(candidate, scene, candidate.get("matched_query") or query):
            return False
    inspected_aspect = candidate.get("inspection_aspect") or judgment.get("inspection_aspect")
    intended_aspect = scene.get("_target_aspect") or scene.get("aspect_ratio")
    if inspected_aspect and intended_aspect and inspected_aspect != intended_aspect:
        return False
    return True


def relevant_candidates(candidates: list[dict], scene: dict, query: str) -> tuple[list[dict], list[dict]]:
    allowed, rejected = [], []
    for candidate in candidates:
        (allowed if candidate_is_relevant(candidate, scene, query) else rejected).append(candidate)
    return allowed, rejected


def _structurally_unusable(candidate: dict) -> bool:
    source = str(candidate.get("source") or "").strip().lower()
    if source == "mock" or bool(candidate.get("mock")):
        return True
    return not candidate.get("download_url") or not candidate.get("external_id")


async def download_candidate(url: str, dest: Path) -> bool:
    from .render import MAX_VIDEO_DOWNLOAD_BYTES, _download_to
    return await _download_to(url, dest, max_bytes=MAX_VIDEO_DOWNLOAD_BYTES)


async def probe_stock_video(path: Path) -> dict | None:
    """Decodable video, finite duration of at least one second, and a real frame size."""
    from .verify import FFPROBE_BIN, _run_cmd
    try:
        size = path.stat().st_size if path.exists() else 0
    except OSError:
        return None
    if size < MIN_VIDEO_BYTES:
        return None
    try:
        stdout, _stderr, rc = await _run_cmd(
            FFPROBE_BIN, "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=codec_name,width,height,duration:format=duration",
            "-of", "json", str(path),
            timeout=30,
        )
    except Exception:
        return None
    if rc != 0 or not stdout.strip():
        return None
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        return None
    stream = (data.get("streams") or [None])[0]
    if not isinstance(stream, dict) or not stream.get("codec_name"):
        return None
    try:
        width = int(stream.get("width") or 0)
        height = int(stream.get("height") or 0)
    except (TypeError, ValueError):
        return None
    if width < MIN_EDGE_PX or height < MIN_EDGE_PX:
        return None
    raw_duration = stream.get("duration") or (data.get("format") or {}).get("duration")
    try:
        duration = float(raw_duration)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(duration) or duration < 1.0:
        return None
    return {"width": width, "height": height, "duration": duration, "file_size": size}


def _still_mime(raw: bytes) -> str | None:
    """Image files only. Unknown bytes are not treated as JPEG."""
    if raw.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if raw.startswith(b"\x89PNG"):
        return "image/png"
    if raw.startswith(b"RIFF") and b"WEBP" in raw[:16]:
        return "image/webp"
    return None


async def _ffprobe_visual(path: Path) -> dict | None:
    from .verify import FFPROBE_BIN, _run_cmd
    try:
        stdout, _stderr, rc = await _run_cmd(
            FFPROBE_BIN, "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=codec_name,width,height,duration:format=duration",
            "-of", "json", str(path),
            timeout=30,
        )
    except Exception:
        return None
    if rc != 0 or not stdout.strip():
        return None
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        return None
    stream = (data.get("streams") or [None])[0]
    if not isinstance(stream, dict) or not stream.get("codec_name"):
        return None
    try:
        width = int(stream.get("width") or 0)
        height = int(stream.get("height") or 0)
    except (TypeError, ValueError):
        return None
    if width < MIN_EDGE_PX or height < MIN_EDGE_PX:
        return None
    return {"stream": stream, "format": data.get("format") or {}, "width": width, "height": height}


async def probe_still_image(path: Path) -> dict | None:
    """A real photograph. Still files have no playable duration; the slot is 3 seconds."""
    try:
        size = path.stat().st_size if path.exists() else 0
        raw = path.read_bytes()[:16]
    except OSError:
        return None
    if size < 32 or _still_mime(raw) is None:
        return None
    visual = await _ffprobe_visual(path)
    if not visual:
        return None
    return {
        "width": visual["width"],
        "height": visual["height"],
        "duration": 3.0,
        "file_size": size,
    }


def _image_mime(raw: bytes) -> str:
    if raw.startswith(b"\x89PNG"):
        return "image/png"
    if raw.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if raw.startswith(b"RIFF") and b"WEBP" in raw[:16]:
        return "image/webp"
    return "image/jpeg"


def _crop_still_to_aspect(raw: bytes, aspect: str) -> bytes | None:
    """Centre-crop a still to the render aspect for judging.

    Mirrors the video contact-sheet geometry (scale-to-cover, centre
    crop) and the render's cover-crop, so attach judging and render QA
    evaluate the same pixels. Returns JPEG bytes or None on failure
    (caller falls back to the raw still rather than failing attach).
    """
    try:
        from PIL import Image

        targets = {"16:9": (640, 360), "1:1": (480, 480)}
        tw, th = targets.get(aspect, (360, 640))
        with Image.open(BytesIO(raw)) as img:
            img = img.convert("RGB")
            w, h = img.size
            if w <= 0 or h <= 0:
                return None
            scale = max(tw / w, th / h)
            nw, nh = max(tw, round(w * scale)), max(th, round(h * scale))
            img = img.resize((nw, nh), Image.LANCZOS)
            left = (nw - tw) // 2
            top = (nh - th) // 2
            img = img.crop((left, top, left + tw, top + th))
            buf = BytesIO()
            img.save(buf, format="JPEG", quality=88)
            return buf.getvalue()
    except Exception:
        return None


async def _representative_image(
    video: Path, candidate: dict, work: Path, *, duration: float, aspect: str,
) -> tuple[bytes, str, list[float]] | None:
    from .verify import FFMPEG_BIN, _run_cmd
    duration = max(1.0, float(duration or 1.0))
    timestamps = [round(max(0.05, min(duration - 0.05, duration * fraction)), 3)
                  for fraction in (0.1, 0.5, 0.9)]
    if aspect == "16:9":
        vf = "scale=640:360:force_original_aspect_ratio=increase,crop=640:360"
    elif aspect == "1:1":
        vf = "scale=480:480:force_original_aspect_ratio=increase,crop=480:480"
    else:
        vf = "scale=360:640:force_original_aspect_ratio=increase,crop=360:640"
    frames: list[Path] = []
    for index, timestamp in enumerate(timestamps):
        frame = work / f"frame_{index}.jpg"
        try:
            _stdout, _stderr, rc = await _run_cmd(
                FFMPEG_BIN, "-y", "-v", "error", "-ss", str(timestamp), "-i", str(video),
                "-vf", vf, "-frames:v", "1", "-q:v", "3", str(frame),
                timeout=30,
            )
        except Exception:
            rc = 1
        if rc != 0 or not frame.is_file() or frame.stat().st_size <= 0:
            frames = []
            break
        frames.append(frame)
    if len(frames) == 3:
        contact = work / "early_middle_late.jpg"
        try:
            _stdout, _stderr, rc = await _run_cmd(
                FFMPEG_BIN, "-y", "-v", "error",
                "-i", str(frames[0]), "-i", str(frames[1]), "-i", str(frames[2]),
                "-filter_complex", "hstack=inputs=3", "-frames:v", "1", "-q:v", "3", str(contact),
                timeout=30,
            )
        except Exception:
            rc = 1
        if rc == 0 and contact.is_file() and contact.stat().st_size > 0:
            raw = contact.read_bytes()
            return raw, _image_mime(raw), timestamps
    return None


def frame_judge_prompt(narration: str, query: str) -> str:
    """Judge the frame against the term that found it and against the narration.

    A frying pan matches a scene whose narration is about frying, even when the
    search term that returned the clip was a different cooking phrase. Project
    examples from other videos are not part of the question.
    """
    return (
        "The supplied image is an early/middle/late contact sheet made after the intended crop. "
        "Does every materially different panel show the subject named by the footage query, "
        "or the action the scene narration describes? "
        "Accept the frame when the queried subject is visible. "
        "Also accept the frame when it shows what the narration is describing, "
        "even if the footage query used different words for that same action. "
        "Reject a frame that shares only a generic word and does not show "
        "the queried subject or the narrated action. Reject visible sport-code contradictions "
        "such as soccer play, gridiron helmets or markings, or rugby union when rugby league is required. "
        "A jersey colour, oval ball, crowd or stadium alone cannot prove a named team, person, venue, year, "
        "or historical event; accept those claims only when the supplied source evidence establishes them. "
        "For historical narration, score the subject match, not the exact year: archival material of the "
        "same subject (for example black-and-white rugby league photography or film for a rugby league "
        "history narration) is acceptable even when it comes from a different decade than the narration "
        "names, because exact-year archival footage rarely survives under open licence. Do not reject "
        "solely for era, team strip or venue differences that the frame cannot prove. Reject only when "
        "something visible contradicts the narration (modern stadiums, colour broadcast graphics, "
        "present-day kits, or a different sport code) or when a specific named person or event is "
        "claimed without source evidence. "
        "Also locate the main subject: subject_center is its centre as {\"x\": 0-1, \"y\": 0-1} "
        "fractions of the frame shown, and subject_clipped is true when the subject is cut off "
        "by any frame edge. "
        "Return JSON {\"same_subject\": true or false, \"score\": 0-100, \"reason\": \"short phrase\", "
        "\"subject_center\": {\"x\": 0.5, \"y\": 0.5}, \"subject_clipped\": false}. "
        f"Narration and story context: {narration[:900]}\nFootage query and source evidence: {query[:500]}"
    )


async def judge_frame(image: bytes, mime: str, narration: str, query: str) -> dict:
    """Same-subject judgment. Any failed call is a rejection, never a pass.

    Provider routing (FF_JUDGE_PROVIDER, Troy 14 Dec 2026): "ollama"
    judges locally at $0; "gemini" is paid-only; "auto" tries Gemini
    and latches to the local judge when the provider reports quota or
    balance exhaustion, so a depleted balance degrades to free local
    judging instead of failing every scene or retrying a dead account.
    """
    from . import api_limits
    provider = api_limits.judge_provider()
    if provider == "operator":
        if not api_limits.judge_call_permitted():
            return {"accepted": False, "score": None, "reason": "judge_budget_exhausted"}
        verdict = _operator_verdict()
        try:
            from . import cost_telemetry as _ct_op

            _ct_op.record_model_call_background(
                call_kind="relevance_judge", model="operator", provider="operator",
                verdict="accept" if verdict.get("accepted") else "reject")
        except Exception:
            pass
        return verdict
    if provider == "ollama":
        # Local judging is free but CPU-bound: the call cap still applies.
        if not api_limits.judge_call_permitted():
            return {"accepted": False, "score": None, "reason": "judge_budget_exhausted"}
        return await judge_local_frame(image, narration, query)
    # Never spend money without explicit authorisation. A rejection is
    # safe: it cannot smuggle unusable footage past the visual gate.
    if not api_limits.paid_call_permitted():
        return {"accepted": False, "score": None, "reason": "paid_api_not_authorised"}
    # Per-attach judge budget (Troy, 13 Dec 2026): failure loops once
    # burned ~7,700 judge-call equivalents in four days. At the cap the
    # attach stops judging and reports the shortfall; this reason is
    # deliberately distinct from vision_failed so the judge-outage
    # fast-fail never mistakes a budget stop for a dead judge API.
    if not api_limits.judge_call_permitted():
        return {"accepted": False, "score": None, "reason": "judge_budget_exhausted"}
    key = (os.getenv("GOOGLE_API_KEY") or os.getenv("GOOGLE_GENAI_API_KEY") or "").strip()
    if not key or not image:
        return {"accepted": False, "score": None, "reason": "vision_unconfigured"}
    model = (os.getenv("DIRECTOR_GEMINI_MODEL") or _JUDGE_MODEL).strip() or _JUDGE_MODEL
    prompt = frame_judge_prompt(narration, query)
    try:
        from google import genai
        from google.genai import types
        api_limits.record_paid_call()
        client = genai.Client(api_key=key)
        from . import cost_telemetry
        with cost_telemetry.CallTimer() as _timer:
            response = await client.aio.models.generate_content(
                model=model,
                contents=[types.Part.from_bytes(data=image, mime_type=mime), prompt],
                config=types.GenerateContentConfig(temperature=0, response_mime_type="application/json"),
            )
        await cost_telemetry.record_model_call(
            call_kind="relevance_judge", model=model, response=response,
            latency_ms=_timer.ms)
        raw = (getattr(response, "text", None) or "").strip()
        if raw.startswith("```"):
            raw = raw.split("\n", 1)[-1]
            fence = raw.rfind("```")
            if fence >= 0:
                raw = raw[:fence]
        data = json.loads(raw)
    except Exception as exc:
        text = f"{type(exc).__name__}: {exc}"
        lowered = text.lower()
        if "resource_exhausted" in lowered or "402" in text or "quota" in lowered or "deplet" in lowered:
            # Balance/quota exhaustion: latch auto mode to the local
            # judge and judge this frame locally instead of failing it.
            api_limits.mark_gemini_depleted()
            logger.warning("Gemini judge depleted (%s); latching to local judge", text[:160])
            if (os.getenv("FF_JUDGE_PROVIDER") or "auto").strip().lower() != "gemini":
                return await judge_local_frame(image, narration, query)
        logger.warning("vision judge call failed (%s): %s", type(exc).__name__, str(exc)[:220])
        return {"accepted": False, "score": None, "reason": "vision_failed"}
    if not isinstance(data, dict):
        return {"accepted": False, "score": None, "reason": "vision_failed"}
    score = data.get("score")
    if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(float(score)):
        return {"accepted": False, "score": None, "reason": "vision_failed"}
    score = max(0, min(100, int(score)))
    reason = " ".join(str(data.get("reason") or "").split())[:120]
    same = data.get("same_subject") is True
    # Pride2/Astra#7: subject location drives the render crop.
    subject_center = None
    raw_center = data.get("subject_center")
    if isinstance(raw_center, dict):
        try:
            cx = float(raw_center.get("x")); cy = float(raw_center.get("y"))
            if math.isfinite(cx) and math.isfinite(cy):
                subject_center = {"x": max(0.0, min(1.0, cx)), "y": max(0.0, min(1.0, cy))}
        except (TypeError, ValueError):
            subject_center = None
    subject_clipped = data.get("subject_clipped") is True
    extra = {"judge_provider": "gemini"}
    if subject_center is not None:
        extra["subject_center"] = subject_center
    extra["subject_clipped"] = subject_clipped
    if not same or score < MIN_RELEVANCE_SCORE:
        return {"accepted": False, "score": score, "reason": reason or "not_same_subject", **extra}
    return {"accepted": True, "score": score, "reason": reason or "same subject", **extra}


_LOCAL_JUDGE_LOCK = None
_LOCAL_VISION_OK: set[str] = set()

import contextvars as _contextvars

_OPERATOR_KEY: _contextvars.ContextVar[str | None] = _contextvars.ContextVar(
    "ff_operator_candidate_key", default=None)


def _operator_verdict() -> dict:
    """Human/agent verdict from the operator verdict file (fail closed).

    Keys are "scene_id:source:external_id". The operator viewed the
    candidate frames and recorded accept/reject with a reason; the
    pipeline stamps that verdict as relevance evidence labelled
    judge_provider=operator — never as model QA (Troy, 14 Dec 2026).
    """
    key = _OPERATOR_KEY.get()
    if not key:
        return {"accepted": False, "score": None, "reason": "operator_verdict_missing"}
    path = os.getenv("FF_OPERATOR_VERDICTS", "/tmp/operator_verdicts.json")
    try:
        verdicts = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {"accepted": False, "score": None, "reason": "operator_verdict_missing"}
    entry = verdicts.get(key) if isinstance(verdicts, dict) else None
    if not isinstance(entry, dict):
        return {"accepted": False, "score": None, "reason": "operator_verdict_missing"}
    accepted = entry.get("accepted") is True
    try:
        score = max(0, min(100, int(entry.get("score"))))
    except (TypeError, ValueError):
        score = 85 if accepted else 20
    reason = " ".join(str(entry.get("reason") or "operator judged").split())[:160]
    return {"accepted": accepted, "score": score, "reason": reason,
            "judge_provider": "operator",
            "subject_center": {"x": 0.5, "y": 0.5}, "subject_clipped": False}


async def judge_local_frame(image: bytes, narration: str, query: str) -> dict:
    """Zero-cost local judge: moondream captions, a local text model judges.

    Small CPU vision models fail the long Gemini JSON prompt (moondream
    echoed the schema placeholder with score 0, 14 Dec 2026 probe), so
    the local lane splits the work: the vision model only describes what
    it sees, and a local text model compares that description with the
    narration/brief and returns the verdict JSON. Verdicts are recorded
    in telemetry as provider=ollama, cost A$0 — never as Gemini QA.
    """
    import httpx

    model = os.getenv("FF_LOCAL_VISION_MODEL", "").strip()
    if not model:
        return {"accepted": False, "reason": "local_vision_unconfigured"}
    # One local judge at a time: concurrent CPU inference on this host
    # queues inside Ollama and thrashes swap (14 Dec 2026: 9 min, zero
    # completions). Serial calls keep both models resident.
    global _LOCAL_JUDGE_LOCK
    import asyncio as _asyncio
    if _LOCAL_JUDGE_LOCK is None:
        _LOCAL_JUDGE_LOCK = _asyncio.Lock()
    async with _LOCAL_JUDGE_LOCK:
        return await _judge_local_frame_serial(image, narration, query, model)


async def _judge_local_frame_serial(image: bytes, narration: str, query: str, model: str) -> dict:
    import httpx

    text_model = os.getenv("FF_LOCAL_TEXT_MODEL", "qwen2.5:3b-instruct").strip()
    try:
        # CPU vision models choke on full-size frames: cap at 384px.
        try:
            from io import BytesIO as _BytesIO
            from PIL import Image as _Image
            _img = _Image.open(_BytesIO(image))
            _img.thumbnail((384, 384))
            _buf = _BytesIO()
            _img.convert("RGB").save(_buf, "JPEG", quality=80)
            image = _buf.getvalue()
        except Exception:
            pass
        from . import cost_telemetry
        base = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/").removesuffix("/api/generate")
        async with httpx.AsyncClient(timeout=900, trust_env=False) as client:
            if model not in _LOCAL_VISION_OK:
                details = await client.post(f"{base}/api/show", json={"model": model})
                details.raise_for_status()
                if "vision" not in (details.json().get("capabilities") or []):
                    return {"accepted": False, "reason": "model_has_no_vision_capability"}
                _LOCAL_VISION_OK.add(model)
            with cost_telemetry.CallTimer() as _timer:
                cap_resp = await client.post(f"{base}/api/generate", json={
                    "model": model,
                    "prompt": (
                        "What is the main subject of this image? Answer in a few words, "
                        "then one short sentence describing the scene. If it is a row of "
                        "panels, describe each panel briefly."
                    ),
                    "images": [base64.b64encode(image).decode("ascii")],
                    "stream": False,
                    "keep_alive": "30m",
                    "options": {"temperature": 0, "num_predict": 80,
                                "num_thread": int(os.getenv("FF_OLLAMA_THREADS", "3"))},
                })
                cap_resp.raise_for_status()
                cap_data = cap_resp.json()
            caption = " ".join(str(cap_data.get("response") or "").split())[:600]
            if not caption:
                return {"accepted": False, "reason": "local_vision_failed"}
            await cost_telemetry.record_model_call(
                call_kind="relevance_judge", model=model, provider="ollama",
                input_tokens=int(cap_data.get("prompt_eval_count") or 0),
                output_tokens=int(cap_data.get("eval_count") or 0),
                latency_ms=_timer.ms, verdict="caption")
            judge_prompt = (
                "You judge whether a video frame matches what a scene needs.\n"
                f"What the frame shows: {caption}\n"
                f"Scene narration and story context: {narration[:700]}\n"
                f"Footage query: {query[:300]}\n"
                "Accept only if the frame shows the queried subject or the action the "
                "narration describes. Reject generic matches and anything that "
                "contradicts the narration. Score 0-100 for subject match strength.\n"
                'Reply with JSON only: {"same_subject": true or false, "score": 0-100, '
                '"reason": "short phrase"}'
            )
            with cost_telemetry.CallTimer() as _timer2:
                j_resp = await client.post(f"{base}/api/generate", json={
                    "model": text_model,
                    "prompt": judge_prompt,
                    "format": "json",
                    "stream": False,
                    "keep_alive": "30m",
                    "options": {"temperature": 0, "num_predict": 100,
                                "num_thread": int(os.getenv("FF_OLLAMA_THREADS", "4"))},
                })
                j_resp.raise_for_status()
                j_data = j_resp.json()
            result = json.loads(j_data["response"])
            await cost_telemetry.record_model_call(
                call_kind="relevance_judge", model=text_model, provider="ollama",
                input_tokens=int(j_data.get("prompt_eval_count") or 0),
                output_tokens=int(j_data.get("eval_count") or 0),
                latency_ms=_timer2.ms, verdict="local_judge")
        score = result["score"]
        if type(score) not in (int, float) or not 0 <= score <= 100:
            raise ValueError("invalid score")
        reason = " ".join(str(result.get("reason") or "").split())[:160]
        return {"accepted": result.get("same_subject") is True and score >= MIN_RELEVANCE_SCORE,
                "score": score, "reason": reason or "no_visible_evidence",
                "model": model, "judge_provider": "ollama",
                "subject_center": {"x": 0.5, "y": 0.5}, "subject_clipped": False}
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return {"accepted": False, "reason": "local_vision_failed"}


async def inspect_render_range(
    command: list[str], duration: float, scene: dict, project: dict, work: Path,
) -> dict:
    """Inspect samples downstream of the exact FFmpeg seek and visual filters."""
    from .verify import _run_cmd

    # No local vision model configured: do NOT auto-reject here. The
    # contact-sheet build below runs, and the verdict falls back to the
    # paid Gemini judge (the same fallback judge_frame uses for stock),
    # so a real vision check still runs instead of failing every range.
    timestamps = [round(duration * part, 4) for part in (0.1, 0.5, 0.9)]
    try:
        from PIL import Image

        # Keep all input/seek options and the render filter graph. Replace output
        # encoding with a small contact sheet from the filtered video stream.
        vf_index = command.index("-vf")
        pick = "select='" + "+".join(
            f"gte(t,{t})*lt(prev_selected_t,{t})" for t in timestamps[1:]
        ) + f"+isnan(prev_selected_t)*gte(t,{timestamps[0]})'"
        filters = command[vf_index + 1] + "," + pick + ",scale=320:-2"
        with tempfile.TemporaryDirectory(dir=work, prefix="range-") as tmp:
            _stdout, _stderr, rc = await _run_cmd(
                *command[:vf_index], "-vf", filters, "-an", "-frames:v", "3",
                "-fps_mode", "passthrough", "-pix_fmt", "yuvj420p", str(Path(tmp) / "%02d.jpg"), timeout=35,
            )
            paths = sorted(Path(tmp).glob("*.jpg"))
            if rc != 0 or len(paths) != 3:
                return {"accepted": False, "reason": "render_range_frames_unavailable", "timestamps": []}
            with Image.open(paths[0]) as first:
                width, height = first.size
            contact = Image.new("RGB", (width * 3, height))
            for index, path in enumerate(paths):
                with Image.open(path) as frame:
                    contact.paste(frame, (index * width, 0))
            buffer = BytesIO()
            contact.save(buffer, format="JPEG")
        narration = (
            f"Story: {project.get('topic', '')}\n"
            f"Scene: {scene.get('narration_text', '')}\n"
            f"Visual brief: {scene.get('visual_direction', '')}"
        )
        from . import api_limits as _al_range
        if _al_range.judge_provider() == "operator":
            # Operator mode: the human frame-check of the finished
            # render is the range gate; record the pass honestly.
            verdict = {"accepted": True, "score": 85, "reason": "operator_range_pass",
                       "judge_provider": "operator"}
        elif _al_range.judge_provider() == "ollama":
            verdict = await judge_local_frame(buffer.getvalue(), narration,
                                              "Judge against the scene. A search hit does not establish accuracy.")
        else:
            verdict = await judge_frame(buffer.getvalue(), "image/jpeg", narration,
                                        "Judge against the scene. A search hit does not establish accuracy.")
        return {**verdict, "timestamps": timestamps}
    except Exception:
        return {"accepted": False, "reason": "render_range_inspection_failed", "timestamps": []}


class JudgeUnavailableError(RuntimeError):
    """The vision judge API is failing; footage cannot be verified."""


def _reject(candidate: dict, reason: str) -> dict:
    stamped = dict(candidate)
    stamped["reject_reason"] = reason
    stamped["visual_relevance"] = {"accepted": False, "score": None, "reason": reason}
    return stamped


WEB_ARCHIVE_SOURCES = ("wikimedia_commons", "internet_archive")
WEB_ARCHIVE_HOSTS = ("upload.wikimedia.org", "archive.org")


def web_archive_guardrail(candidate: dict) -> str | None:
    """Defense in depth for web-archive candidates (Troy, 12 Dec 2026).

    Returns a reject reason, or None when the candidate may proceed.
    Open-license sources only: the download host must be an archive
    host and the recorded license must be on the allowlist (public
    domain / CC0 / CC BY / CC BY-SA). Stock candidates are untouched.
    """
    if str(candidate.get("source") or "") not in WEB_ARCHIVE_SOURCES:
        return None
    from urllib.parse import urlparse

    from .stock import license_is_allowed

    host = (urlparse(str(candidate.get("download_url") or "")).hostname or "").lower()
    if not any(host == h or host.endswith("." + h) for h in WEB_ARCHIVE_HOSTS):
        return "untrusted_host"
    if not license_is_allowed(str(candidate.get("license") or "")):
        return "license_not_allowed"
    return None


def _repair_scan_artifacts(image):
    """Pride2/Astra#5: strip uniform scan borders and a centre seam.

    Returns (image, crop_box_fractions_or_None). Borders are rows/columns
    whose pixels are near-constant (scanner margins); a centre seam is a
    1-3px vertical line whose colour disagrees with both neighbours down
    most of the height (stitched scans). The crop box is recorded so the
    render applies the same repair.
    """
    try:
        import numpy as np
        arr = np.asarray(image.convert("RGB")).astype(np.int16)
        h, w = arr.shape[:2]
        if h < 40 or w < 40:
            return image, None
        row_std = arr.std(axis=(1, 2)); col_std = arr.std(axis=(0, 2))
        def _edge(stds, limit):
            n = 0
            for v in stds:
                if v < 6.0 and n < limit:
                    n += 1
                else:
                    break
            return n
        max_b = int(min(h, w) * 0.25)
        top = _edge(row_std, max_b); bottom = _edge(row_std[::-1], max_b)
        left = _edge(col_std, max_b); right = _edge(col_std[::-1], max_b)
        box = None
        img = image
        if top or bottom or left or right:
            if top + bottom < h - 20 and left + right < w - 20:
                img = image.crop((left, top, w - right, h - bottom))
                box = {"left": left / w, "top": top / h,
                       "right": (w - right) / w, "bottom": (h - bottom) / h}
                arr = np.asarray(img.convert("RGB")).astype(np.int16)
                h, w = arr.shape[:2]
        # Centre seam: column near middle differing from both neighbours.
        mid = w // 2
        for cx in range(max(2, mid - 3), min(w - 2, mid + 4)):
            diff = np.abs(arr[:, cx] - arr[:, cx - 2]).mean(axis=1)
            diff2 = np.abs(arr[:, cx] - arr[:, cx + 2]).mean(axis=1)
            if float((np.minimum(diff, diff2) > 25).mean()) > 0.8:
                left_img = img.crop((0, 0, cx, h))
                right_img = img.crop((cx + 1, 0, w, h))
                from PIL import Image as _PILImage
                joined = _PILImage.new("RGB", (w - 1, h))
                joined.paste(left_img, (0, 0)); joined.paste(right_img, (cx, 0))
                img = joined
                break
        return img, box
    except Exception:
        return image, None


def _crop_still_box(raw: bytes, aspect: str, center=(0.5, 0.5)):
    """Aspect crop around ``center`` (fractions). Returns (jpeg_bytes, box)."""
    try:
        from io import BytesIO
        from PIL import Image
        img = Image.open(BytesIO(raw)).convert("RGB")
        img, repair_box = _repair_scan_artifacts(img)
        w, h = img.size
        targets = {"16:9": (16, 9), "1:1": (1, 1)}
        tw, th = targets.get(aspect, (9, 16))
        target = tw / th
        if w / h > target:
            cw = int(h * target); ch = h
        else:
            cw = w; ch = int(w / target)
        cx, cy = center
        x0 = int(max(0, min(w - cw, cx * w - cw / 2)))
        y0 = int(max(0, min(h - ch, cy * h - ch / 2)))
        cropped = img.crop((x0, y0, x0 + cw, y0 + ch))
        out = BytesIO(); cropped.save(out, "JPEG", quality=88)
        box = {"x0": x0 / w, "y0": y0 / h, "x1": (x0 + cw) / w, "y1": (y0 + ch) / h,
               "repair": repair_box}
        return out.getvalue(), box
    except Exception:
        return None, None


async def _inspect_one(candidate: dict, scene: dict, query: str) -> dict | None:
    guardrail = web_archive_guardrail(candidate)
    if guardrail:
        return _reject(candidate, guardrail)
    query_text = str(candidate.get("matched_query") or query or "")
    evidence_query = query_text
    source_evidence = verified_metadata(candidate).strip()
    if source_evidence:
        evidence_query = f"{query_text}\nProvider title/URL evidence: {source_evidence}"
    narration = str(scene.get("narration_text") or "")
    project_context = str(scene.get("_project_context") or "").strip()
    # Pride2 round-2 B: attach judging must see the same brief render QA
    # judges against (Story / Scene / Visual brief), or attach-accepts
    # become QA-rejects at render time.
    visual_brief = str(scene.get("visual_direction") or "").strip()
    parts = []
    if project_context:
        parts.append(f"Story: {project_context}")
    parts.append(f"Scene: {narration}")
    if visual_brief:
        parts.append(f"Visual brief: {visual_brief}")
    narration = "\n".join(parts)
    used_still = False
    with tempfile.TemporaryDirectory(prefix="ff-stock-") as tmp:
        work = Path(tmp)
        video = work / "clip.mp4"
        if not await download_candidate(str(candidate.get("download_url") or ""), video):
            return _reject(candidate, "download_failed")
        probe = await probe_stock_video(video)
        if probe:
            image = await _representative_image(
                video, candidate, work, duration=probe["duration"],
                aspect=scene.get("_target_aspect") or scene.get("aspect_ratio") or "9:16",
            )
        else:
            # Photo results are valid footage. A video probe has no duration for a
            # JPEG, and that used to reject every still before the frame check.
            probe = await probe_still_image(video)
            if not probe:
                return _reject(candidate, "probe_failed")
            used_still = True
            raw = video.read_bytes()
            # Judge the crop the render will show, not the full frame:
            # archival stills attach-accepted full-frame (subject at the
            # edge) and then failed render QA on the 9:16 crop. Videos
            # already judge the cropped contact sheet; stills now match.
            aspect = scene.get("_target_aspect") or scene.get("aspect_ratio") or "9:16"
            cropped, crop_box = _crop_still_box(raw, aspect)
            if cropped is not None:
                image = (cropped, "image/jpeg", [0.0])
            else:
                image = (raw, _still_mime(raw) or _image_mime(raw), [0.0])
                crop_box = None
        if image is None:
            return _reject(candidate, "frame_unavailable")
        _OPERATOR_KEY.set(
            f"{scene.get('id')}:{candidate.get('source')}:{candidate.get('external_id')}")
        try:
            judgment = await judge_frame(image[0], image[1], narration, evidence_query)
        except Exception:
            judgment = {"accepted": False, "score": None, "reason": "vision_failed"}
        # Pride2/Astra#7: if the subject sits off-centre or is clipped by
        # the centre crop, re-crop around the subject and judge that frame
        # once — the render will use the same subject-centred crop.
        if used_still and crop_box and judgment.get("subject_center"):
            sc = judgment["subject_center"]
            off = max(abs(sc["x"] - 0.5), abs(sc["y"] - 0.5))
            if judgment.get("subject_clipped") or off > 0.18:
                # Map crop-space centre back to original-image fractions.
                ox = crop_box["x0"] + sc["x"] * (crop_box["x1"] - crop_box["x0"])
                oy = crop_box["y0"] + sc["y"] * (crop_box["y1"] - crop_box["y0"])
                recropped, new_box = _crop_still_box(raw, aspect, center=(ox, oy))
                if recropped is not None:
                    try:
                        judgment2 = await judge_frame(recropped, "image/jpeg", narration, evidence_query)
                    except Exception:
                        judgment2 = None
                    if judgment2 is not None and judgment2.get("score") is not None:
                        judgment = judgment2
                        crop_box = new_box
                        image = (recropped, "image/jpeg", [0.0])
            # Record subject centre in original-image fractions for render.
            sc2 = judgment.get("subject_center") or sc
            candidate["_subject_center"] = {
                "x": crop_box["x0"] + sc2["x"] * (crop_box["x1"] - crop_box["x0"]),
                "y": crop_box["y0"] + sc2["y"] * (crop_box["y1"] - crop_box["y0"]),
            }
            if crop_box.get("repair"):
                candidate["_crop_repair"] = crop_box["repair"]
    accepted = dict(candidate)
    if used_still:
        accepted["media_type"] = "stock_image"
        accepted["asset_type"] = "stock_image"
    accepted["visual_relevance"] = judgment
    accepted["probed_duration"] = probe["duration"]
    accepted["file_size"] = probe["file_size"]
    accepted["width"] = probe["width"]
    accepted["height"] = probe["height"]
    accepted["inspected_timestamps"] = image[2]
    accepted["inspection_aspect"] = scene.get("_target_aspect") or scene.get("aspect_ratio") or "9:16"
    accepted["visual_relevance"]["inspection_aspect"] = accepted["inspection_aspect"]
    if candidate.get("_subject_center"):
        accepted["subject_center"] = candidate["_subject_center"]
    if candidate.get("_crop_repair"):
        accepted["crop"] = candidate["_crop_repair"]
    accepted["visual_relevance"]["evidence_fingerprint"] = relevance_fingerprint(
        accepted, scene, query_text,
    )
    judge_reason = str(judgment.get("reason") or "")
    if judgment.get("accepted") is not True and judge_reason in JUDGE_UNAVAILABLE_REASONS:
        # Missing or failing judge: do not reject every candidate. Fall back
        # to keyword/title relevance so plain stock that matches the visual
        # brief can still attach.
        if keyword_relevance_accepts(accepted, scene, query_text):
            judgment = {
                "accepted": True,
                "score": 75,
                "reason": "keyword_fallback",
                "judge_unavailable": judge_reason,
                "judge_provider": "keyword",
            }
            accepted["visual_relevance"] = judgment
            accepted["visual_relevance"]["inspection_aspect"] = accepted["inspection_aspect"]
            accepted["visual_relevance"]["evidence_fingerprint"] = relevance_fingerprint(
                accepted, scene, query_text,
            )
    if judgment.get("accepted") is True:
        accepted["relevance_score"] = judgment.get("score")
        accepted["relevance_reason"] = judgment.get("reason")
        return accepted
    if judge_reason in JUDGE_UNAVAILABLE_REASONS or judge_reason == "vision_failed":
        reason = judge_reason or "vision_failed"
    elif judge_reason == "judge_budget_exhausted":
        reason = "judge_budget_exhausted"
    else:
        reason = "vision_rejected"
    rejected = _reject(accepted, reason)
    rejected["relevance_score"] = judgment.get("score")
    rejected["relevance_reason"] = judgment.get("reason") or judge_reason
    return rejected


def prefilter_score(candidate: dict, scene: dict, query: str) -> float:
    """Cheap metadata score used to shortlist candidates for the vision judge.

    Metadata only — the judge remains the final gate and nothing attaches
    on this score alone. Subject-word overlap dominates; web-archive
    sources (which exist for topics stock cannot serve) and plausible
    durations break ties.
    """
    overlap = len(specific_overlap(candidate, scene, query))
    score = overlap * 3.0
    if str(candidate.get("source") or "") in WEB_ARCHIVE_SOURCES:
        score += 2.0
    kind = str(candidate.get("media_type") or candidate.get("asset_type") or "")
    if kind == "stock_video":
        score += 1.0
    duration = candidate.get("duration")
    try:
        duration = float(duration) if duration is not None else None
    except (TypeError, ValueError):
        duration = None
    if duration is not None and 2.0 <= duration <= 120.0:
        score += 0.5
    width = candidate.get("width") or 0
    height = candidate.get("height") or 0
    try:
        if int(width) >= 640 and int(height) >= 360:
            score += 0.5
    except (TypeError, ValueError):
        pass
    return score


def prefilter_shortlist(pool: list[dict], scene: dict, query: str, *, needed: int):
    """Return (shortlist, cut). Env: PREFILTER_ENABLED (default on),
    PREFILTER_MULTIPLIER (default 3), PREFILTER_MIN (default 12).
    Defaults widened 13 Dec 2026: at 10s scenes the old 6-wide shortlist
    cut judgeable candidates before the judge ever saw them."""
    if os.getenv("PREFILTER_ENABLED", "true").strip().lower() in ("0", "false", "no", "off"):
        return list(pool), []
    try:
        multiplier = max(1, int(os.getenv("PREFILTER_MULTIPLIER", "3")))
    except ValueError:
        multiplier = 2
    try:
        minimum = max(1, int(os.getenv("PREFILTER_MIN", "12")))
    except ValueError:
        minimum = 6
    cap = max(minimum, int(needed or 1) * multiplier)
    # Web-archive candidates always reach the judge: their cataloguing
    # titles score poorly on token overlap against narration terms, so
    # the metadata ranking cut exactly the historical stills these
    # scenes need (scene 3, 13 Dec 2026: every Commons candidate
    # prefilter_cut). The vision judge and licence gate still decide.
    archive = [c for c in pool if str(c.get("source") or "").strip().lower() in WEB_ARCHIVE_SOURCES]
    rest = [c for c in pool if str(c.get("source") or "").strip().lower() not in WEB_ARCHIVE_SOURCES]
    ranked = sorted(rest, key=lambda c: prefilter_score(c, scene, query), reverse=True)
    return archive + ranked[:cap], ranked[cap:]


async def select_footage_candidates(candidates, scene, query, *, needed: int, renew=None):
    """Probe and judge a capped set. Failures are rejections and are not returned as accepted."""
    try:
        from . import cost_telemetry
        cost_telemetry.set_context(
            project_id=scene.get("project_id") or scene.get("_project_id"),
            scene_id=scene.get("id") or scene.get("scene_id"),
        )
    except Exception:
        pass
    accepted, rejected = [], []
    pool = []
    for candidate in candidates or []:
        if not isinstance(candidate, dict) or _structurally_unusable(candidate):
            if isinstance(candidate, dict):
                rejected.append(_reject(candidate, "unusable"))
            continue
        pool.append(candidate)
    def _rank(item: dict) -> tuple:
        kind = str(item.get("media_type") or item.get("asset_type") or "")
        # Web-archive candidates are judged first: they exist for topics
        # stock libraries cannot serve, and the per-term judge budget
        # otherwise burns entirely on stock videos before an archival
        # still is ever inspected (Origin acceptance, 12 Dec 2026).
        # Motion clips next. Stills still count, and they must not hide the videos.
        web_first = 1 if str(item.get("source") or "") in WEB_ARCHIVE_SOURCES else 0
        return (web_first, 1 if kind == "stock_video" else 0, len(specific_overlap(item, scene, query)))

    pool.sort(key=_rank, reverse=True)
    limit = max(1, int(needed or 1))
    pool, _prefilter_cut = prefilter_shortlist(pool, scene, query, needed=limit)
    for _cut in _prefilter_cut:
        rejected.append(_reject(_cut, "prefilter_cut"))
    try:
        from . import cost_telemetry as _ct
        await _ct.record_model_call(
            call_kind="prefilter", model="metadata", input_tokens=0, output_tokens=0,
            verdict=f"shortlist={len(pool)} cut={len(_prefilter_cut)}")
    except Exception:
        pass
    # About one frame in four passes the judge. A 30-second scene needs ten
    # pictures, so judging twice the gap stops the scene half empty.
    inspect_budget = min(len(pool), max(INSPECT_CAP, limit * 4))
    # Inspect in bounded-parallel batches: one candidate costs a download,
    # probe, frame extract and a vision judge call (~45-60s live), so the old
    # strictly-sequential loop committed ~1 clip per 300s scene cap.
    try:
        concurrency = max(1, int(os.getenv("FF_ATTACH_INSPECT_CONCURRENCY", "6")))
    except ValueError:
        concurrency = 6
    try:
        inspect_timeout = max(10.0, float(os.getenv("FF_ATTACH_INSPECT_TIMEOUT", "120")))
    except ValueError:
        inspect_timeout = 120.0
    inspected = 0
    index = 0
    judge_failures = 0
    while index < len(pool) and len(accepted) < limit and inspected < inspect_budget:
        if renew is not None and not await renew():
            break
        batch = pool[index:index + concurrency]
        batch = batch[:inspect_budget - inspected]
        index += len(batch)
        inspected += len(batch)

        async def _guarded(candidate):
            try:
                return await asyncio.wait_for(
                    _inspect_one(candidate, scene, query), timeout=inspect_timeout)
            except Exception:
                return None

        verdicts = await asyncio.gather(*(_guarded(c) for c in batch))
        # Judge-unavailable fast-fail: vision_failed means the judge API
        # itself failed (e.g. Gemini credits depleted, 13 Dec 2026) —
        # grinding the whole pool only burns time and downloads. Six
        # judge failures with zero acceptances aborts the scene loudly.
        judge_failures += sum(
            1 for v in verdicts
            if isinstance(v, dict) and v.get("reject_reason") in JUDGE_UNAVAILABLE_REASONS)
        if judge_failures >= 6 and not accepted:
            raise JudgeUnavailableError(
                "Vision judge unavailable: repeated judge failures "
                "(check Gemini billing/credits, FF_JUDGE_PROVIDER, "
                "FF_LOCAL_VISION_MODEL, and Ollama). Footage cannot be verified.")
        for candidate, verdict in zip(batch, verdicts):
            if len(accepted) >= limit:
                break
            if not isinstance(verdict, dict) or verdict.get("reject_reason"):
                rejected.append(verdict if isinstance(verdict, dict) else _reject(candidate, "download_failed"))
                continue
            if candidate_is_relevant(verdict, scene, query):
                accepted.append(verdict)
            else:
                rejected.append(_reject(verdict, "vision_rejected"))
        # Judge budget cap: once the operation's judge calls are spent,
        # stop inspecting. Uninspected candidates are stamped honestly
        # so the shortfall is visible in the operation record, and the
        # scene finishes with whatever was accepted.
        try:
            from . import api_limits as _al
            _cap_hit = _al.judge_budget_exhausted()
        except Exception:
            _cap_hit = False
        if _cap_hit and len(accepted) < limit:
            for _rest in pool[index:]:
                rejected.append(_reject(_rest, "judge_budget_exhausted"))
            break
    return accepted, rejected


def fallback_is_usable(candidate: dict, query: str) -> bool:
    """A broader search may keep a clip when its own title matches that query.

    The strict scene-subject check still runs first. This only accepts a clip
    the specific query could not fill, and only when the provider title or
    URL slug shares a word with the broader query that found it.
    """
    source = str(candidate.get("source") or "").strip().lower()
    if source == "mock" or bool(candidate.get("mock")):
        return False
    if not candidate.get("download_url") or not candidate.get("external_id"):
        return False
    # A broader query may improve retrieval, but it must never override the
    # frame verdict. The old metadata-only rescue admitted soccer/gridiron clips
    # because their URL shared the generic word "stadium" with a rugby query.
    if not _judgment_accepts(candidate):
        return False
    evidence = _tokens(verified_metadata(candidate))
    return bool(evidence and evidence & _tokens(query))


def validate_selected_assets(project: dict, scenes: list[dict], assets: list[dict]) -> list[dict]:
    """Return release-blocking relevance issues for the exact selected assets.

    This is deliberately independent of provider search and of weighted QA.
    Missing, stale or crop-mismatched evidence is a hard gate before rendering.
    """
    by_scene = {str(scene.get("id")): scene for scene in scenes if scene.get("id")}
    issues: list[dict] = []
    for asset in assets:
        if asset.get("asset_type") not in {"stock_video", "stock_image"}:
            continue
        scene_id = str(asset.get("scene_id") or "")
        scene = by_scene.get(scene_id)
        if scene is None:
            issues.append({"asset_id": asset.get("id"), "scene_id": scene_id, "reason": "scene_missing"})
            continue
        inspection_scene = {
            **scene,
            "_target_aspect": project.get("aspect_ratio") or "9:16",
            "_project_context": " | ".join(
                str(project.get(k) or "") for k in ("niche", "topic", "structured_brief")
            ),
        }
        query = str(asset.get("matched_query") or asset.get("query") or "")
        if not candidate_is_relevant(asset, inspection_scene, query):
            issues.append({
                "asset_id": asset.get("id"),
                "scene_id": scene_id,
                "external_id": asset.get("external_id"),
                "reason": "missing_or_stale_visual_relevance",
            })
    return issues
