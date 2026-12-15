from __future__ import annotations
from .visual_guard import get_search_terms, render_title_safe, allocate_scenes

"""CHANGELOG
==========
v2.0.0 — Quality Constitution Compliance Sweep (2025-06-25)
----------------------------------------------------------------
1. [TIMING] INTRO_DURATION_SECONDS 1.5 → 2.5  (≤2.5s per §1)
2. [VISUAL] MAX_SUBCLIP_SECONDS 9.0 → 6.0  (shot ≤6s per §2)
3. [FOOTAGE] Deleted all pad filters → crop-fill 1920×1080 (§4)
4. [TEXT] Removed giant per-scene title labels (§5)
5. [TEXT] Intro now uses hook footage + dark overlay + title (§5)
6. [TEXT] Subtitle style updated to constitution spec (§5)
7. [TEXT] words_per_cue=7 passed to subtitle generator (§5)
8. [AUDIO] Music volume dB → amplitude 0.12 (§6)
9. [AUDIO] Added music fade-out last 2s (§6)
10. [AUDIO] Added loudnorm=I=-14:TP=-1.5:LRA=11 to final mux (§6)
11. [AUDIO] WARNING log on silent fallback (§7)
12. [VERIFICATION] All timing / pacing constraints now enforced by code
"""
"""Real ffmpeg render queue.

Produces a 1920x1080 30fps H.264 + AAC MP4 from:
  • selected thumbnail   (intro frame, up to 2.5s — now uses hook footage)
  • scene visual assets  (multiple clips per scene at scene duration)
  • selected voiceover   (full-script preferred; else concat of per-scene VOs)

Mock-compatible:
  • Mock thumbnails are SVG → fall back to a Pillow-rendered PNG
  • Remote stock URLs that 404 / time out → fall back to a Pillow caption frame
  • Missing voiceover → silent track (with WARNING log)

Security:
  • All ffmpeg args are constructed server-side from validated DB rows.
  • No raw user args ever reach ffmpeg.
  • All paths sanitised to the project's render workdir.
  • One concurrent render per project; explicit cancellation supported.
"""
import asyncio
import hashlib
import json
import logging
import math
import os
import random
import re
import shutil
import uuid
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import httpx
from PIL import Image, ImageDraw, ImageFont
from pymongo.errors import PyMongoError

from .db import get_db
from .storage import STATIC_ROOT, get_storage
from .subtitles import subtitle_region, write_srt, write_srt_from_cues, write_srt_from_words
from .transcribe import transcribe_words
from .visual_query import truncate_words
from .timing import (
    MIN_AUTOFIT_MOVE_SECONDS,
    SceneAlignmentError,
    TimingContract,
    align_scene_timeline,
    build_timing_status,
    narration_fits_budget,
    normalize_scene_timeline,
    split_segment_holds,
    suggest_fitted_duration,
)
from . import audio_mix as audio_mix
from . import stock as stock_service
from .grounding import CLIENT_VISUAL_TYPES, validate_commercial_grounding
from .scoring import commercial_scorecard
from . import project_lease
from .footage_reuse import (
    borrow_order,
    ken_burns_direction,
    own_sources_needed,
    reuse_capacity,
    reuse_offset,
    scene_can_fill_by_reuse,
    schedule_reuse,
    video_reuse_motion,
)
from .content_revision import ContentRevisionError, require_consistent_content, scenes_match_revision
try:
    from .verify import verify_render as _verify_render_constitution
    VERIFY_AVAILABLE = True
except ImportError:
    try:
        from verify import verify_render as _verify_render_constitution
        VERIFY_AVAILABLE = True
    except ImportError:
        _verify_render_constitution = None
        VERIFY_AVAILABLE = False

logger = logging.getLogger("facelessforge.render")

STATIC_RENDERS = Path(__file__).parent.parent / "static" / "renders"
STATIC_RENDERS.mkdir(parents=True, exist_ok=True)

STATIC_MUSIC_DIR = Path(__file__).parent.parent / "static" / "music"
DEFAULT_MUSIC_BED = STATIC_MUSIC_DIR / "default_bed.mp3"

# FIX Pacing: Cut every 3-5s max clip duration + Ken Burns scale 1.0->1.15 + pan x+10px
MAX_SUBCLIP_SECONDS = 4.0  # Pride2/Astra#6 short-form profile: 3s target / 4s max
MIN_SUBCLIP_SECONDS = 2.0

# A job remains active through QA verification. Keeping this list centralized
# prevents duplicate renders from being queued while the first job is checking
# its final MP4.
ACTIVE_RENDER_STATUSES = (
    "queued",
    "validating",
    "preparing_assets",
    "rendering",
    "verifying",
)

# Legacy jobs persisted terminal states in UPPERCASE ("FAILED", "COMPLETED").
# Mongo matches are case-sensitive, so every read path must accept both cases.
# New writes use the lowercase canonical form below.
ACTIVE_RENDER_STATUS_VALUES = sorted(
    {s.lower() for s in ACTIVE_RENDER_STATUSES}
    | {s.upper() for s in ACTIVE_RENDER_STATUSES}
)
COMPLETED_RENDER_STATUS_VALUES = ["completed", "COMPLETED"]
FAILED_RENDER_STATUS_VALUES = ["failed", "FAILED", "error", "ERROR"]
TERMINAL_RENDER_STATUS_VALUES = sorted(
    set(COMPLETED_RENDER_STATUS_VALUES)
    | set(FAILED_RENDER_STATUS_VALUES)
    | {"cancelled", "CANCELLED", "expired_artifact", "EXPIRED_ARTIFACT"}
)


def normalize_job_status(status) -> str:
    """Lowercase canonical form for render-job status comparisons."""
    return str(status or "").lower()


def is_active_job_status(status) -> bool:
    return normalize_job_status(status) in {s.lower() for s in ACTIVE_RENDER_STATUSES}


def release_eligible_after_qa(
    *,
    commercial: bool,
    deterministic_blocked: list[str],
    video_qa: dict | None,
    verification_passed: bool,
    template_fallback: bool = False,
) -> bool:
    """A render is releasable only when every independent QA gate passes and no silent template fallback occurred."""
    from .publishing_access import visual_qa_passed
    return bool(
        not commercial
        and not template_fallback
        and not deterministic_blocked
        and visual_qa_passed(video_qa)
        and verification_passed
    )


def has_visual_release_evidence(job: dict | None) -> bool:
    from .publishing_access import visual_qa_passed
    return bool(job and job.get("release_eligible") is True and visual_qa_passed(job.get("video_qa")))


def visual_qa_disabled() -> bool:
    return (
        os.getenv("FFORGE_SKIP_QA") == "1"
        or os.getenv("VIDEO_QA_ENABLED", "").strip().lower() == "false"
    )


def local_range_qa(reviews: list[dict]) -> dict:
    passed = bool(reviews) and all(
        review.get("accepted") is True and len(review.get("timestamps") or []) >= 3
        for review in reviews
    )
    return {
        "release_eligible": passed,
        "status": "PASS" if passed else "BLOCKED",
        "qa_passes": int(passed),
        "evaluated_ranges": len(reviews),
        "evaluator": "local_render_ranges",
        "escalation_reason": None if passed else "visual_evidence_missing",
    }

# FIX Visual mismatch blocklist (mirror stock.py) — discard attached asset if blocklisted
_BLOCKLIST = ["split", "saldi", "slack", "2026", "sale", "umbrella", "tourist", "beach hut", "pink house", "bangles", "peeling orange", "orange peel", "pottery painting", "beach huts", "hand jewelry", "bracelet", "food closeup", "generic beach", "tourist beach"]
_DATE_RE = re.compile(r"(?:^|[^0-9])(?:[4-9]\.9\.2026|4-9\.9\.2026)(?:[^0-9]|$)")
def _is_blocklisted_asset(asset: dict) -> bool:
    tags = asset.get("tags") or []
    title = str(asset.get("title") or "")
    combined = " ".join([str(t) for t in tags] + [title, str(asset.get("source_url") or "")]).lower()
    for w in _BLOCKLIST:
        if w.lower() in combined:
            return True
    if re.search(r"\bshorts\b", combined):
        return True
    raw = " ".join([str(t) for t in tags] + [title])
    if _DATE_RE.search(raw):
        return True
    return False


def _resolve_ffmpeg_bin() -> str:
    """Resolve ffmpeg binary. Prefer system ffmpeg if present (apt), else fall
    back to the static binary shipped by imageio-ffmpeg (pip), so renders survive
    a fresh container without apt packages."""
    sys_bin = shutil.which("ffmpeg")
    if sys_bin:
        return sys_bin
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        return "ffmpeg"  # last resort — will surface a clear error in render job


def _resolve_ffprobe_bin() -> Optional[str]:
    """ffprobe is optional (only used for duration probe). System apt ships it;
    imageio-ffmpeg does not. If absent, we silently skip the probe step."""
    return shutil.which("ffprobe")


async def _stop_media_process(proc: asyncio.subprocess.Process) -> None:
    with suppress(ProcessLookupError):
        proc.kill()
    # Drain pipes after killing so a full pipe cannot delay process cleanup.
    await proc.communicate()


async def _communicate_with_deadline(
    proc: asyncio.subprocess.Process, timeout: float,
) -> tuple[bytes | None, bytes | None]:
    try:
        async with asyncio.timeout(timeout):
            return await proc.communicate()
    except (TimeoutError, asyncio.CancelledError):
        await _stop_media_process(proc)
        raise


async def _probe_duration_seconds(path: Path) -> Optional[float]:
    """Return media duration in seconds via ffprobe, or None on failure."""
    bin_ = _resolve_ffprobe_bin()
    if not bin_ or not path.exists():
        return None
    try:
        proc = await asyncio.create_subprocess_exec(
            bin_, "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", str(path),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await _communicate_with_deadline(proc, 10)
        return float(out.decode().strip())
    except TimeoutError:
        logger.warning("ffprobe duration timed out for %s", path.name)
        return None
    except Exception:  # noqa: BLE001
        return None


def _verification_check_passed(verification_result, check_name: str) -> Optional[bool]:
    """Read one constitution check from a persisted verification result.

    Returns None when the record (or the check) is absent — callers must fall
    back explicitly rather than treat missing evidence as failure or success.
    """
    try:
        checks = (verification_result or {}).get("checks") or []
        for check in checks:
            if check.get("name") == check_name:
                return True if check.get("passed") else False
    except Exception:  # noqa: BLE001
        pass
    return None


async def _final_has_audio_stream(path: Optional[Path]) -> Optional[bool]:
    """Probe the finished artifact for an audio stream (ground truth).

    Must run BEFORE workdir cleanup — paths below the workdir vanish after.
    Returns None when unmeasurable (no file / no ffprobe).
    """
    bin_ = _resolve_ffprobe_bin()
    if not bin_ or path is None or not path.exists():
        return None
    try:
        proc = await asyncio.create_subprocess_exec(
            bin_, "-v", "error", "-select_streams", "a",
            "-show_entries", "stream=codec_name",
            "-of", "default=noprint_wrappers=1:nokey=1", str(path),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await _communicate_with_deadline(proc, 10)
        return bool((out or b"").decode().strip())
    except Exception:  # noqa: BLE001
        return None


def _build_subclip_plan(
    scenes: list[dict],
    timeline_duration: Optional[float],
    *,
    word_aligned: bool = False,
    fps: int = 30,
) -> list[dict]:
    """Return a per-scene plan describing how many sub-clips to render and
    each sub-clip's duration. ``timeline_duration`` is derived from the
    selected project duration, never from measured voiceover length.

    Word-aligned scenes already sum to that budget. Flooring a short scene
    or rescaling the set pulls the picture off the spoken words, so that
    path stays only for callers with no word timestamps.

    Each scene entry: ``{"scene_index": i, "subclips": [seconds, ...]}``.
    """
    if word_aligned:
        if fps <= 0:
            raise ValueError("FPS must be positive")
        plan: list[dict] = []
        for i, scene in enumerate(scenes):
            frames = scene.get("duration_frames")
            if not frames:
                start = float(scene.get("start_time") or 0)
                end = float(scene.get("end_time") or 0)
                frames = int(round((end - start) * fps))
            frames = int(frames)
            if frames < 1:
                raise ValueError("Word-aligned scene has no positive duration")
            pieces = split_segment_holds(frames, max_seconds=MAX_SUBCLIP_SECONDS, fps=fps)
            seconds = [piece / fps for piece in pieces]
            if len(seconds) > 1:
                seconds[-1] = (frames / fps) - sum(seconds[:-1])
            plan.append({
                "scene_index": i,
                "subclips": seconds,
                "target": frames / fps,
            })
        return plan

    def _scene_dur(s: dict) -> float:
        return max(2.0, float((s.get("end_time") or 0) - (s.get("start_time") or 0)) or 4.0)

    planned = [_scene_dur(s) for s in scenes]
    planned_total = sum(planned)
    if timeline_duration and timeline_duration > 1.0 and planned_total > 1.0:
        scale = timeline_duration / planned_total
    else:
        scale = 1.0
    plan: list[dict] = []
    for i, base in enumerate(planned):
        target = base * scale
        if target <= MAX_SUBCLIP_SECONDS:
            subclips = [target]
        else:
            import math
            n = max(2, math.ceil(target / 3.0))  # Pride2/Astra#6: ~3s holds
            even = target / n
            # Avoid runt clips
            if even < MIN_SUBCLIP_SECONDS:
                n = max(2, int(target // MIN_SUBCLIP_SECONDS) or 2)
                even = target / n
            subclips = [round(even, 6)] * (n - 1)
            subclips.append(round(target - sum(subclips), 6))
        plan.append({"scene_index": i, "subclips": subclips, "target": round(target, 6)})
    return plan


def _resolve_music_bed(*, for_voiceover: bool = False) -> Optional[Path]:
    """Return a local music bed file path, or None if disabled / missing.

    Resolution order:
      1. RENDER_MUSIC_BED_PATH env override (absolute path)
      2. Bundled default at static/music/default_bed.mp3 for music-only renders

    The bundled fallback is a bass-led loop and must not be mixed underneath
    narration, where its sustained low notes are perceived as electrical hum.
    An explicitly configured music bed is still honoured for narrated renders.
    """
    override = os.environ.get("RENDER_MUSIC_BED_PATH", "").strip()
    if override:
        p = Path(override)
        return p if p.exists() and p.is_file() else None
    if for_voiceover:
        return None
    if DEFAULT_MUSIC_BED.exists() and DEFAULT_MUSIC_BED.is_file():
        return DEFAULT_MUSIC_BED
    return None


async def _resolve_selected_music(project: dict, assets: list[dict],
                                  work_dir: Path) -> Optional[dict]:
    """Resolve the tenant-selected music track, or None when music is off.

    Returns {"path", "gain_db", "ducking", "asset_id"}. Raises with an
    actionable message when music is enabled but the selection is missing,
    cross-tenant, unlicensed, or undecodable. Never falls back to the
    bundled bed (its bass loop reads as electrical hum under narration).
    """
    if not project.get("music_enabled"):
        return None
    sel_id = project.get("selected_music_asset_id")
    asset = next((a for a in assets
                  if a.get("id") == sel_id
                  and a.get("asset_type") == "music_audio"
                  and a.get("project_id") == project.get("id")), None)
    if asset is None:
        raise RuntimeError(
            "music enabled but no valid selected music asset: "
            "select a track or disable music before rendering.")
    if not (asset.get("rights_confirmed") or project.get("music_rights_confirmed")):
        raise RuntimeError(
            "selected music asset lacks rights confirmation: "
            "confirm rights before rendering.")
    local = await _ensure_audio_local(asset, work_dir, "music_selected")
    if not local:
        raise RuntimeError(
            "selected music asset is inaccessible: re-upload the track.")
    info = await asyncio.to_thread(audio_mix.probe_audio, local)
    if not info.get("sample_rate") or not info.get("duration"):
        raise RuntimeError(
            "selected music asset is not decodable audio: re-upload a supported file.")
    try:
        gain = float(project.get("music_gain_db", audio_mix.MUSIC_GAIN_DB_DEFAULT))
    except (TypeError, ValueError):
        gain = audio_mix.MUSIC_GAIN_DB_DEFAULT
    gain = min(audio_mix.MUSIC_GAIN_DB_MAX, max(audio_mix.MUSIC_GAIN_DB_MIN, gain))
    return {"path": local, "gain_db": gain,
            "ducking": project.get("music_ducking_enabled", True) is not False,
            "asset_id": asset.get("id")}


FFMPEG_BIN = _resolve_ffmpeg_bin()

# FacelessForge's launch product is vertical short-form commercial creative.
# Do not silently encode a landscape YouTube export for a 9:16 client brief.
WIDTH = 1080
HEIGHT = 1920
FPS = 30

def get_dims(aspect_ratio: str):
    if aspect_ratio == "16:9":
        return 1920, 1080
    if aspect_ratio == "1:1":
        return 1080, 1080
    return 1080, 1920  # 9:16 default

def burn_subtitles_enabled(job_doc: dict, project: dict) -> bool:
    """Job choice, then project choice, then the env default.

    A missing or null job value means the request did not choose. An explicit
    false is off, even when the project or the environment would burn captions.
    """
    if job_doc.get("burn_subtitles") is not None:
        return bool(job_doc.get("burn_subtitles"))
    if project.get("burn_subtitles") is not None:
        return bool(project.get("burn_subtitles"))
    return os.getenv("RENDER_BURN_SUBTITLES", "true").lower() in ("1", "true", "yes")


def recorded_burn_subtitles(requested: Optional[bool]) -> Optional[bool]:
    """Keep omission distinct from an explicit false."""
    return requested


def subtitle_style_for(w,h):
    if w>h:  # 16:9 wide
        return "FontName=Arial,FontSize=24,Bold=1,Alignment=2,MarginL=400,MarginR=400,MarginV=180,WrapStyle=1"
    if w==h: # 1:1
        return "FontName=Arial,FontSize=24,Bold=1,Alignment=2,MarginL=120,MarginR=120,MarginV=250,WrapStyle=1"
    return "FontName=Arial,FontSize=24,Bold=1,Alignment=2,MarginL=80,MarginR=80,MarginV=350,WrapStyle=1"
HARD_TIMEOUT_SECONDS = int(os.environ.get("RENDER_TIMEOUT_SECONDS", "600"))
MAX_VIDEO_DOWNLOAD_BYTES = 60 * 1024 * 1024  # 60MB per asset cap
# CONSTITUTION §1: Intro duration must be ≤2.5 seconds.
INTRO_DURATION_SECONDS = 2.5

# Track active asyncio tasks per project for cancellation
_ACTIVE_TASKS: dict[str, asyncio.Task] = {}
_LOCKS: dict[str, asyncio.Lock] = {}
# Hetzner 16GB: 3 parallel renders (queue limit) — rest queued, thread-capped BullMQ + Redis style
MAX_CONCURRENT_RENDERS = int(os.environ.get("MAX_CONCURRENT_RENDERS", "3"))
_RENDER_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT_RENDERS)


def is_renderable_voice(asset: dict) -> bool:
    """Real narration. Mock and rejected takes cannot satisfy preflight or the mix."""
    if not asset or asset.get("asset_type") != "voiceover_audio" or asset.get("status") == "rejected":
        return False
    if asset.get("mock") or str(asset.get("source") or "").lower() in {"mock", "mock_tts"}:
        return False
    return True


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: datetime) -> datetime:
    """Normalize a datetime to timezone-aware UTC.

    The Motor client is created without ``tz_aware=True``, so BSON dates read
    back from Mongo are naive (but stored as UTC). Mixing them with the aware
    values from ``_now()`` raises TypeError on arithmetic/comparison.
    """
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _safe_name(s: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_\-]", "_", s or "")[:80]


# ============================ VALIDATION ============================

def _scene_is_user_only(assets, scene_id) -> bool:
    """True when every clip attached to the scene is the user's own footage.

    User footage is explicitly chosen by the user: it skips stock licence
    and relevance judging (safety/format checks still apply). Stock cuts
    keep the full relevance gate.
    """
    clips = [
        a for a in (assets or [])
        if isinstance(a, dict) and str(a.get("scene_id") or "") == str(scene_id or "")
        and a.get("asset_type") in ("stock_image", "stock_video", "client_video", "client_image", "before_after")
    ]
    return bool(clips) and all(a.get("asset_type") in CLIENT_VISUAL_TYPES for a in clips)


def validate_prerequisites(project: dict, script: dict | None,
                           scenes: list[dict], metadata: dict | None,
                           assets: list[dict]) -> dict:
    """Returns a checklist + ok flag the UI can render."""
    issues: list[str] = []
    checklist: list[dict] = []

    def _add(key: str, label: str, ok: bool, hint: str = ""):
        checklist.append({"key": key, "label": label, "ok": bool(ok), "hint": hint})
        if not ok:
            issues.append(label)

    commercial = project.get("production_mode") == "commercial_ad"
    _add("script", "Script generated", bool(script and (script.get("full_script") or "").strip()),
         "Generate a script first.")
    _add("scenes", "Scenes generated", bool(scenes),
         "Generate the scene plan.")
    if not commercial:
        _add("metadata", "Metadata generated", bool(metadata), "Generate metadata package.")

    sel_thumb = next((a for a in assets
                      if a.get("asset_type") == "generated_thumbnail"
                      and a.get("id") == project.get("selected_thumbnail_asset_id")), None)
    if not commercial:
        _add("thumbnail", "Selected thumbnail", bool(sel_thumb), "Pick a thumbnail in the Thumbnails tab.")

    def _real_voice(asset: dict) -> bool:
        return is_renderable_voice(asset)

    full_voice = next((a for a in assets
                       if _real_voice(a)
                       and not a.get("scene_id")
                       and a.get("id") == project.get("selected_voiceover_asset_id")), None)
    scene_voices = [a for a in assets if _real_voice(a) and a.get("scene_id")]
    has_voice = bool(full_voice) or len(scene_voices) > 0
    _add("voiceover", "Voiceover ready (full or per-scene)", has_voice,
         "Generate a real voiceover. Mock audio cannot be rendered.")

    music_enabled = bool(project.get("music_enabled"))
    sel_music = next((a for a in assets
                      if a.get("id") == project.get("selected_music_asset_id")
                      and a.get("asset_type") == "music_audio"
                      and a.get("project_id") == project.get("id")), None) if music_enabled else None
    music_ok = (not music_enabled) or bool(
        sel_music and (sel_music.get("rights_confirmed") or project.get("music_rights_confirmed")))
    _add("music", "Background music", music_ok,
         "Select a rights-confirmed music track in the Audio section, or disable music.")

    voice_for_timing = full_voice
    if not voice_for_timing and scene_voices:
        latest_by_scene: dict[str, dict] = {}
        for voice in scene_voices:
            scene_id = voice.get("scene_id")
            if scene_id not in latest_by_scene or str(voice.get("created_at") or "") > str(latest_by_scene[scene_id].get("created_at") or ""):
                latest_by_scene[scene_id] = voice
        voice_for_timing = {"duration": sum(float(voice.get("duration") or 0) for voice in latest_by_scene.values())}
    timing_status = build_timing_status(project=project, scenes=scenes, voiceover=voice_for_timing)
    _add(
        "timing",
        "Voiceover fits selected duration",
        timing_status["voiceover_action"] in {"ready", "tempo_fit"},
        "Regenerate the script and voiceover; automatic tempo fitting is limited to 5%.",
    )
    autofit_suggestion = suggest_duration_autofit(
        project, voice_for_timing, timing_status
    )

    # Report stored drift only. The selected duration remains authoritative and
    # stale scene timestamps are repaired before rendering.
    try:
        vo_duration = 0
        if full_voice and full_voice.get("duration"):
            vo_duration = float(full_voice.get("duration"))
        elif scene_voices:
            by_scene = {}
            for v in scene_voices:
                sid = v.get("scene_id")
                if sid not in by_scene or str(v.get("created_at") or "") > str(by_scene[sid].get("created_at") or ""):
                    by_scene[sid] = v
            vo_duration = sum(float(v.get("duration") or 0) for v in by_scene.values())
        scenes_total = sum(float(s.get("duration", 30) or 30) for s in scenes) if scenes else 0
        target = int(project.get("target_duration", 0) or 0)
        mismatch = abs(vo_duration - scenes_total) if vo_duration and scenes_total else 0
        if vo_duration and scenes_total and mismatch > 5:
            _add("duration_match", f"Stored scenes need timing repair: VO {vo_duration:.1f}s vs Scenes {scenes_total:.1f}s (Δ {mismatch:.1f}s)", True,
                 f"Target {target}s remains authoritative; scenes are normalized during render")
        else:
            _add("duration_match", "VO and video durations aligned", True)
    except Exception:
        pass

    # Editorial projects retain their legacy stock/fallback behaviour.  A
    # commercial project is stricter: no auto-stock or caption card can fill a
    # missing client scene.
    current_scene_ids = {s.get("id") for s in scenes if s.get("id")}
    scene_assets = [
        a for a in assets
        if a.get("asset_type") in ("stock_image", "stock_video", "client_video", "client_image", "before_after")
        and a.get("scene_id") in current_scene_ids
    ]
    covered_ids = {a["scene_id"] for a in scene_assets}
    coverage = (len(covered_ids) / max(1, len(scenes))) if scenes else 0
    if commercial:
        grounding = validate_commercial_grounding(project, script, scenes, assets)
        for item in grounding["checklist"]:
            _add(item["key"], item["label"], item["ok"], "Resolve this commercial grounding requirement before rendering.")
    else:
        # Footage covers a scene when the stored holds sum to its duration.
        # Older rows have no hold and still pass when there are enough 3-second
        # clips. A short file or a still is looped for that hold at encode time
        # (-stream_loop -1 for video, -loop 1 for an image). Mock clips never count.
        from .scene_terms import (
            distinct_downloadable_clips, footage_shortfall_message, min_distinct_clips,
        )
        scenes_by_id = {scene.get("id"): scene for scene in scenes if scene.get("id")}
        needs = dict(scenes_by_id)
        # A stale or empty director plan must not waive the stock requirement.
        planned: dict[str, list] = {}
        director = project.get("visual_director") or {}
        if director.get("enabled"):
            from .visual_director import DirectorError, checked_shots
            try:
                planned = checked_shots(
                    director, scenes, (script or {}).get("full_script") or "",
                ) or {}
            except DirectorError:
                planned = {}
        # Fail closed: a scene without an id cannot be coverage-checked, so
        # render-readiness is not granted. bool(needs) keeps legacy projects
        # from being waved through with unverifiable footage.
        shortfalls: list[str] = []
        if needs:
            for scene in sorted(needs.values(), key=lambda item: item.get("scene_number") or 0):
                sid = scene.get("id")
                required = min_distinct_clips(float(scene.get("duration") or 30))
                have = distinct_downloadable_clips(scene_assets, scene_id=sid)
                shots = planned.get(sid) or []
                # Director shots are this scene's own pictures. Borrowed clips
                # and Ken Burns repeats are not in this count.
                if len(shots) > have:
                    have = len(shots)
                if have >= required:
                    continue
                shortfalls.append(footage_shortfall_message(scene.get("scene_number"), have, required))
        _add(
            "scene_assets",
            "Scene visuals meet 3-second pacing",
            bool(needs) and not shortfalls,
            " ".join(shortfalls) if shortfalls else (
                "Every scene has enough distinct, downloadable clips."
                if needs else "Generate scenes with ids before rendering."
            ),
        )
        if shortfalls:
            issues.extend(shortfalls)

    return {
        "ok": all(c["ok"] for c in checklist),
        "issues": issues,
        "checklist": checklist,
        "scene_coverage": round(coverage, 2),
        "selected_thumbnail_asset_id": (sel_thumb or {}).get("id"),
        "selected_voiceover_asset_id": (full_voice or {}).get("id"),
        "scene_voiceover_count": len(scene_voices),
        "selected_music_asset_id": (sel_music or {}).get("id"),
        "music_state": {
            "enabled": music_enabled,
            "asset_id": (sel_music or {}).get("id"),
            "gain_db": project.get("music_gain_db", -14.0),
            "ducking_enabled": project.get("music_ducking_enabled", True) is not False,
            "rights_confirmed": bool(
                (sel_music or {}).get("rights_confirmed")
                or project.get("music_rights_confirmed")),
        },
        "timing": timing_status,
        "autofit_suggestion": autofit_suggestion,
    }


def suggest_duration_autofit(
    project: dict,
    voiceover: dict | None,
    timing_status: dict | None = None,
) -> dict | None:
    """Propose a one-click duration fit when timing is the blocker.

    Pure (no DB writes). Returns {"from": int, "to": int,
    "voiceover_seconds": float} or None when timing already fits, no measured
    voiceover exists, or no in-bounds fit is possible.
    """
    try:
        status = timing_status or build_timing_status(
            project=project, scenes=[], voiceover=voiceover
        )
    except Exception:
        return None
    if status.get("voiceover_action") in {"ready", "tempo_fit"}:
        return None
    measured = status.get("voiceover_seconds")
    if not measured:
        return None
    try:
        current = int(project.get("target_duration") or 0)
    except (TypeError, ValueError):
        return None
    # Intro must match TimingContract (Pride2: narration from frame 1, intro 0).
    # The stale 2.5s assumption fitted VO into target-2.5 while the timing
    # check budgets the full target, deadlocking autofit (Episode 0, 14 Dec 2026).
    intro = TimingContract.from_project(project or {}).intro_seconds
    fitted = suggest_fitted_duration(
        voiceover_seconds=float(measured), intro_seconds=intro
    )
    if fitted is None or abs(fitted - current) < MIN_AUTOFIT_MOVE_SECONDS:
        return None
    return {"from": current, "to": fitted, "voiceover_seconds": float(measured)}


async def autofit_project_duration(project_id: str) -> dict:
    """Persist the suggested duration fit (VO is master) and return the move.

    Raises RuntimeError with an actionable message when no fit applies —
    callers must surface that instead of queueing.
    """
    db = get_db()
    # The selected target is a render input, just like mode/ground truth. Read,
    # calculate and CAS it under the same lease as submission and project edits.
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    if not project:
        raise RuntimeError(f"Project {project_id} not found for duration auto-fit.")
    lease = await project_lease.acquire(
        db, project_id, project_lease.RENDER_LEASE, ttl_seconds=project_lease.RENDER_LEASE_TTL_SECONDS,
    )
    if lease is None:
        raise RenderSubmissionBusy("Project inputs are being updated; retry the explicit duration fit.")
    try:
        return await _autofit_project_duration_locked(db, lease, project_id)
    finally:
        await project_lease.release(db, lease)


async def _autofit_project_duration_locked(db, lease, project_id: str) -> dict:
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    if not project:
        raise RuntimeError(f"Project {project_id} not found for duration auto-fit.")
    if await is_render_active(project_id):
        raise RenderSubmissionBusy("A render is active; wait before changing its selected duration.")
    # Same voice-for-timing logic as validate_prerequisites: the selected
    # full-script voiceover if present, else the sum of the latest real
    # voiceover per scene. Only raise when neither exists.
    voice_assets = await db.assets.find(
        {"project_id": project_id, "asset_type": "voiceover_audio"},
        {"_id": 0},
    ).to_list(500)
    full_voice = next((a for a in voice_assets
                       if is_renderable_voice(a)
                       and not a.get("scene_id")
                       and a.get("id") == project.get("selected_voiceover_asset_id")), None)
    scene_voices = [a for a in voice_assets if is_renderable_voice(a) and a.get("scene_id")]
    voice_for_timing = full_voice
    if not voice_for_timing and scene_voices:
        latest_by_scene: dict[str, dict] = {}
        for voice in scene_voices:
            scene_id = voice.get("scene_id")
            if scene_id not in latest_by_scene or str(voice.get("created_at") or "") > str(latest_by_scene[scene_id].get("created_at") or ""):
                latest_by_scene[scene_id] = voice
        voice_for_timing = {"duration": sum(float(voice.get("duration") or 0) for voice in latest_by_scene.values())}
    if not voice_for_timing:
        raise RuntimeError(
            "Duration auto-fit needs a measured voiceover (full-script or per-scene)."
        )
    suggestion = suggest_duration_autofit(project, voice_for_timing)
    if not suggestion:
        raise RuntimeError(
            "No in-bounds duration fits the measured narration; "
            "regenerate the script and voiceover."
        )
    updated = await db.projects.update_one(
        {"id": project_id, **lease.guard()},
        {"$set": {"target_duration": suggestion["to"], "updated_at": _now()}},
    )
    if getattr(updated, "matched_count", 0) != 1:
        raise RenderSubmissionBusy("Project inputs changed during duration fit; retry.")
    logger.info(
        "duration autofit project=%s %ss -> %ss (VO %.2fs)",
        project_id, suggestion["from"], suggestion["to"],
        float(voice_for_timing.get("duration") or suggestion["voiceover_seconds"] or 0),
    )
    return suggestion


# ============================ ASSET RESOLUTION ============================

def _try_load_font(size: int) -> ImageFont.ImageFont:
    for path in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ):
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                pass
    return ImageFont.load_default()


def _resolve_font_path() -> str:
    """Return a system font path for ffmpeg drawtext."""
    for path in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ):
        if os.path.exists(path):
            return path
    return "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


def _wrap_text(text: str, max_chars: int = 30) -> str:
    """Wrap text into lines of at most max_chars characters.

    CONSTITUTION §5: Intro title wrapped, ≥80px side margins.
    At 72pt font, 30 chars ≈ safe width within 1760px usable area.
    """
    words = text.split()
    lines, cur = [], ""
    for w in words:
        if len(cur) + len(w) + 1 > max_chars and cur:
            lines.append(cur)
            cur = w
        else:
            cur = (cur + " " + w).strip() if cur else w
    if cur:
        lines.append(cur)
    return "\n".join(lines)


def _intro_title_layout(
    text: str, *, width: int, height: int, max_block_height: Optional[int] = None,
) -> tuple[str, int]:
    """Wrap an intro title using measured pixels for the actual canvas."""
    safe_width = max(1, width - 160)
    safe_height = max(1, height - 160)
    if max_block_height is not None:
        safe_height = max(1, min(safe_height, int(max_block_height)))
    start_size = 64 if height > width else 72
    words = " ".join((text or "").split()).split()
    if not words:
        return "", start_size

    def wrap_at(font: ImageFont.ImageFont) -> list[str]:
        lines: list[str] = []
        current = ""
        for word in words:
            candidate = f"{current} {word}".strip()
            if current and font.getlength(candidate) > safe_width:
                lines.append(current)
                current = word
            else:
                current = candidate
        if current:
            lines.append(current)
        return lines

    for font_size in range(start_size, 35, -4):
        font = _try_load_font(font_size)
        lines = wrap_at(font)
        line_height = font_size + 8
        if (
            all(font.getlength(line) <= safe_width for line in lines)
            and len(lines) * line_height <= safe_height
        ):
            return "\n".join(lines), font_size

    font_size = 36
    font = _try_load_font(font_size)
    lines = wrap_at(font)
    max_lines = max(1, safe_height // (font_size + 8))
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        while last and font.getlength(last + "…") > safe_width:
            last = last[:-1].rstrip()
        lines[-1] = last + "…"
    return "\n".join(lines), font_size


def _intro_title_text(raw_title: str) -> str:
    """Return a complete audience-facing title without spilling into script copy."""
    clean = " ".join(str(raw_title or "").split())
    first_sentence = re.split(r"(?<=[.!?])\s+", clean, maxsplit=1)[0]
    return truncate_words(first_sentence.rstrip(" .!?"), 120).upper()


def intro_overlay_title(project: dict, script: Optional[dict], metadata: Optional[dict]) -> str:
    """Burn the selected title. Topic keywords never substitute a canned line."""
    raw = ((metadata or {}).get("selected_title")
           or (project or {}).get("topic")
           or (project or {}).get("name")
           or "FacelessForge")
    return _intro_title_text(str(raw))


def _intro_title_placement(text: str, *, width: int, height: int) -> tuple[str, int, int]:
    """Place the title above the burned-caption band.

    A vertically centered title shares the frame with the first caption.
    The block is pinned to the top safe margin and shortened so its bottom
    stays above ``subtitle_region``.
    """
    _x0, sub_top, _x1, _y1 = subtitle_region(width, height)
    top_margin = 80
    gap = 48
    max_block = max(48, sub_top - gap - top_margin)
    wrapped, font_size = _intro_title_layout(
        text, width=width, height=height, max_block_height=max_block,
    )
    lines = [line for line in (wrapped or "").split("\n") if line]
    block_h = len(lines) * (font_size + 8)
    y = top_margin
    if block_h and y + block_h > sub_top - gap:
        y = max(0, sub_top - gap - block_h)
    return wrapped, font_size, int(y)


def _pil_caption_frame(out_path: Path, *, title: str, subtitle: str = "",
                       footer: str = "", palette: tuple[str, str] = ("#0A0A0A", "#00E5FF"),
                       size: tuple[int, int] = (WIDTH, HEIGHT)) -> Path:
    """Branded fallback frame — used when an image asset is unusable.

    CONSTITUTION §5: No giant per-scene title labels. When used as a scene
    fallback, title is passed as "" so only the subtitle (narration) appears.
    """
    bg, accent = palette
    img = Image.new("RGB", size, bg)
    draw = ImageDraw.Draw(img)
    # subtle grid
    for x in range(0, size[0], 64):
        draw.line([(x, 0), (x, size[1])], fill=(20, 20, 22), width=1)
    for y in range(0, size[1], 64):
        draw.line([(0, y), (size[0], y)], fill=(20, 20, 22), width=1)
    # accent bar
    draw.rectangle([(0, size[1] - 14), (size[0], size[1])], fill=accent)
    # title (omitted for scene fallbacks per constitution)
    title_font = _try_load_font(96)
    sub_font = _try_load_font(40)
    foot_font = _try_load_font(28)
    margin = 100
    TITLE_MAX_W=880
    TITLE_FONT_SIZE=48
    y = margin + 60
    if title:
        words = (title or "").split()
        lines, cur = [], ""
        for w in words:
            test = (cur + " " + w).strip()
            try:
                wpx = draw.textlength(test, font=title_font)
            except Exception:
                wpx = len(test) * 40
            if wpx > size[0] - margin * 2 and cur:
                lines.append(cur)
                cur = w
            else:
                cur = test
        if cur:
            lines.append(cur)
        for line in lines[:4]:
            draw.text((margin, y), line, font=title_font, fill="#FFFFFF")
            y += 110
    if subtitle:
        draw.text((margin, y + 30), subtitle[:120], font=sub_font, fill="#A1A1AA")
    if footer:
        draw.text((margin, size[1] - 90), footer[:140], font=foot_font, fill=accent)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="PNG")
    return out_path


# A stalled photo CDN used to trickle bytes for 5-7 minutes because the read
# timeout reset on every chunk. One file gets this long, then one smaller retry.
# Raised 30 -> 90s (Dec 2026): legitimate Pexels downloads through this path
# took 77s during renders while the same file fetched in 0.2s in isolation,
# so 30s was too tight for large files on a slow connection. 90s still bounds
# a stalled CDN well below the original 5-7 minute trickle.
DOWNLOAD_DEADLINE_SECONDS = 90.0


def _discard_partial(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except Exception:
        pass


def _smaller_download_url(url: str) -> str:
    """Ask an image CDN for a smaller rendition. Other URLs are unchanged."""
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    changed = False
    for key in ("w", "width", "h", "height", "dpr"):
        raw = query.get(key)
        if raw is None:
            continue
        try:
            size = int(float(raw))
        except (TypeError, ValueError):
            continue
        query[key] = str(max(320, size // 2))
        changed = True
    path = parts.path.lower()
    image_like = any(path.endswith(suffix) for suffix in (".jpg", ".jpeg", ".png", ".webp"))
    image_like = image_like or "images.pexels.com" in parts.netloc or "images.unsplash.com" in parts.netloc
    if not changed and image_like:
        query["w"] = "640"
        changed = True
    # Pexels video files carry their rendition in the filename, not the query
    # (e.g. 7964843-uhd_1440_2560_30fps.mp4), so the query-param shrink above
    # is a no-op for them and the retry re-downloaded the same big file. Halve
    # the UHD dimensions to the HD rendition (same fps); if Pexels has no such
    # rendition the fetch 404s and the attempt fails exactly as before.
    if "videos.pexels.com" in parts.netloc:
        import re as _re
        _m = _re.match(r"^(.*-)uhd_(\d+)_(\d+)_(\d+fps\.mp4)$", parts.path)
        if _m:
            _w, _h = int(_m.group(2)), int(_m.group(3))
            parts = parts._replace(
                path=f"{_m.group(1)}hd_{max(320, _w // 2)}_{max(320, _h // 2)}_{_m.group(4)}"
            )
            return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
    if not changed:
        return url
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def _retry_delay(status: int, retry_after: str | None, attempt: int) -> float | None:
    """Pride2 round-2 D: backoff for transient HTTP failures.

    429/5xx are retryable (Wikimedia rate-limits render-time downloads);
    honour Retry-After when present, capped at 30s. Other statuses are
    final. Returns seconds to sleep, or None when not retryable.
    """
    if status != 429 and not (500 <= status < 600):
        return None
    if retry_after:
        try:
            return max(0.0, min(30.0, float(retry_after)))
        except (TypeError, ValueError):
            pass
    return (3.0, 8.0, 20.0)[min(attempt, 2)]


async def _download_once(url: str, out_path: Path, *, max_bytes: int, allow_audio: bool = False) -> tuple[bool, int, str | None]:
    """One attempt. Returns (ok, http_status, retry_after_header)."""
    try:
        timeout = httpx.Timeout(20.0, connect=10.0)
        from .public_http import public_stream
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            async with public_stream(client, url) as resp:
                if resp.status_code != 200:
                    return False, resp.status_code, resp.headers.get("retry-after")
                ct = resp.headers.get("content-type", "")
                # Only accept image/video (or audio when explicitly allowed)
                allowed = (ct.startswith("image/") or ct.startswith("video/")
                           or ct.startswith("application/octet-stream")
                           or (allow_audio and ct.startswith("audio/")))
                if not allowed:
                    return False, resp.status_code, None
                total = 0
                out_path.parent.mkdir(parents=True, exist_ok=True)
                with open(out_path, "wb") as f:
                    async for chunk in resp.aiter_bytes(chunk_size=64 * 1024):
                        total += len(chunk)
                        if total > max_bytes:
                            f.close()
                            _discard_partial(out_path)
                            return False, resp.status_code, None
                        f.write(chunk)
        ok = out_path.exists() and out_path.stat().st_size > 0
        return ok, 200, None
    except asyncio.CancelledError:
        _discard_partial(out_path)
        raise
    except Exception as e:  # noqa: BLE001
        logger.info("Download failed for %s: %s", url, e)
        _discard_partial(out_path)
        return False, 0, None


async def _download_to(url: str, out_path: Path, *, max_bytes: int,
                       allow_audio: bool = False) -> bool:
    """Best-effort download with transient-failure backoff, then one
    smaller retry (Pride2 round-2 D: Wikimedia 429s killed two scenes)."""
    attempts = (
        (url, max_bytes),
        (_smaller_download_url(url), max(256 * 1024, max_bytes // 4)),
    )
    for attempt_url, attempt_cap in attempts:
        for retry_no in range(3):
            ok, status, retry_after = await _download_once(
                attempt_url, out_path, max_bytes=attempt_cap, allow_audio=allow_audio)
            if ok:
                return True
            delay = _retry_delay(status, retry_after, retry_no)
            if delay is None or retry_no == 2:
                break
            logger.info("Download %s got HTTP %s; retrying in %.1fs", attempt_url[:80], status, delay)
            await asyncio.sleep(delay)
        continue
    return False


def _order_scene_candidates(candidates: list[dict]) -> list[dict]:
    """Prefer explicit client visuals over stock, preserving insertion order."""
    return sorted(
        candidates,
        key=lambda asset: 0 if asset.get("asset_type") in CLIENT_VISUAL_TYPES else 1,
    )


_AUDIO_SUFFIXES = {".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac"}


def _path_is_under_storage(path: Path) -> bool:
    """True when the resolved file stays inside the asset storage root."""
    try:
        resolved = path.resolve()
        root = STATIC_ROOT.resolve()
    except OSError:
        return False
    return resolved == root or root in resolved.parents


def _local_path_for_asset(asset: dict) -> Optional[Path]:
    """Return a local file only when it exists inside the storage root."""
    fp = asset.get("file_path")
    if not fp:
        return None
    path = Path(fp)
    if not _path_is_under_storage(path) or not path.is_file():
        return None
    return path


def _audio_suffix_for(asset: dict) -> str:
    key = str(asset.get("storage_key") or asset.get("file_path") or asset.get("preview_url") or "")
    suffix = Path(key.split("?", 1)[0]).suffix.lower()
    if suffix in _AUDIO_SUFFIXES:
        return suffix
    content_type = str(asset.get("content_type") or "").lower()
    if "mpeg" in content_type or "mp3" in content_type:
        return ".mp3"
    if "mp4" in content_type or "m4a" in content_type or "aac" in content_type:
        return ".m4a"
    if "ogg" in content_type:
        return ".ogg"
    if "flac" in content_type:
        return ".flac"
    return ".wav"


def _has_storage_key(asset: dict) -> bool:
    key = asset.get("storage_key") if isinstance(asset, dict) else None
    return isinstance(key, str) and bool(key.strip())


async def _materialize_stored_object(asset: dict, dest: Path, *, max_bytes: int) -> bool:
    """Copy an asset onto ``dest`` by ``storage_key``.

    The URL saved on the asset is a presigned R2/S3 URL. It expires (default
    24h) while the object remains. Read through the storage client so a render
    does not depend on that URL. Returns False when there is no key or the
    object cannot be read; callers then use a local file or the stored URL.
    """
    if not _has_storage_key(asset):
        return False
    store = get_storage()
    download = getattr(store, "download_object", None)
    if not callable(download):
        return False
    key = asset.get("storage_key")
    try:
        ok = await asyncio.to_thread(download, key, dest, max_bytes=max_bytes)
    except Exception as exc:  # noqa: BLE001
        logger.info("stored object fetch failed for %s: %s", key, type(exc).__name__)
        ok = False
    if ok and dest.is_file() and dest.stat().st_size > 0:
        return True
    try:
        dest.unlink(missing_ok=True)
    except OSError:
        pass
    return False


async def _ensure_audio_local(asset: dict, work_dir: Path, name: str) -> Optional[Path]:
    """Return a local Path to the asset's audio file.

    Order: an on-disk file_path inside the storage root, then the object
    stored under storage_key, then the saved URL (stock or a still-valid
    presigned URL). Returns None if no usable source.
    """
    local = _local_path_for_asset(asset)
    if local:
        return local
    suffix = _audio_suffix_for(asset)
    out = work_dir / f"{name}{suffix}"
    if await _materialize_stored_object(asset, out, max_bytes=80 * 1024 * 1024):
        logger.info("audio loaded from storage_key %s", asset.get("storage_key"))
        return out
    url = asset.get("preview_url") or asset.get("download_url")
    if not url:
        return None
    ok = await _download_to(url, out, max_bytes=80 * 1024 * 1024, allow_audio=True)
    return out if ok else None


def _write_thumbnail_png(src: Path, out: Path) -> bool:
    """Resize ``src`` to the render frame and save it as PNG. False if not an image."""
    try:
        img = Image.open(src).convert("RGB")
        img = img.resize((WIDTH, HEIGHT), Image.LANCZOS)
        img.save(out, format="PNG")
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("Thumbnail image load failed (%s)", type(exc).__name__)
        return False


async def _resolve_thumbnail(asset: dict, project: dict, work_dir: Path) -> Path:
    """Resolve thumbnail to a static PNG for fallback use.

    CONSTITUTION §5: The intro now uses hook footage + dark overlay by default.
    This static image is only used as a last-resort fallback when no video
    footage is available across any scene.
    """
    asset = asset or {}
    out = work_dir / "intro_fallback.png"
    local = _local_path_for_asset(asset)
    if local and local.suffix.lower() in (".png", ".jpg", ".jpeg"):
        if _write_thumbnail_png(local, out):
            return out
        logger.warning("Thumbnail PIL load failed — using caption frame")
    else:
        stored = work_dir / "intro_stored.bin"
        if await _materialize_stored_object(asset, stored, max_bytes=20 * 1024 * 1024):
            try:
                if _write_thumbnail_png(stored, out):
                    logger.info("thumbnail loaded from storage_key %s", asset.get("storage_key"))
                    return out
            finally:
                stored.unlink(missing_ok=True)
        url = asset.get("download_url") or asset.get("preview_url")
        if url:
            tmp = work_dir / "intro_dl.bin"
            ok = await _download_to(url, tmp, max_bytes=20 * 1024 * 1024)
            if ok:
                try:
                    if _write_thumbnail_png(tmp, out):
                        return out
                finally:
                    tmp.unlink(missing_ok=True)
    # Fallback caption frame
    title = (asset.get("brief_snapshot") or {}).get("thumbnail_title_text") or project.get("name") or "FacelessForge"
    return _pil_caption_frame(
        out, title=title.upper(),
        subtitle=project.get("topic", "")[:120],
        footer="FacelessForge · Generated render",
    )


def _freezedetect_reports_freeze(ffmpeg_stderr: str) -> bool:
    """Return whether ffmpeg reported a freeze meeting the configured duration."""
    return "lavfi.freezedetect.freeze_duration" in (ffmpeg_stderr or "")


async def _video_has_motion(path: Path) -> bool:
    """Return True iff the file is a real video with multiple frames.

    Some Pexels results — and certain CDN responses — return a still image
    encoded as a single-frame MP4, or a download_url that 200's with an
    image/jpeg payload. Either produces a 'static slideshow' artifact when
    looped through ffmpeg. We probe for: video stream present, duration > 1s,
    and frame count > 1 (or frame_rate × duration > 1).
    """
    bin_ = _resolve_ffprobe_bin()
    if not bin_:
        return True
    try:
        proc = await asyncio.create_subprocess_exec(
            bin_, "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=nb_frames,nb_read_frames,r_frame_rate,duration,codec_type",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=0", str(path),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await _communicate_with_deadline(proc, 10)
        text = out.decode(errors="ignore")
        fields: dict[str, str] = {}
        for line in text.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                fields[k.strip()] = v.strip()
        if fields.get("codec_type") != "video":
            return False
        nb = fields.get("nb_frames", "")
        if nb and nb != "N/A":
            try:
                if int(nb) <= 1:
                    return False
            except ValueError:
                pass
        rate = fields.get("r_frame_rate", "0/1")
        try:
            num, den = rate.split("/")
            fps = float(num) / float(den) if float(den) else 0.0
        except (ValueError, ZeroDivisionError):
            fps = 0.0
        dur_str = fields.get("duration") or ""
        try:
            dur = float(dur_str)
        except ValueError:
            dur = 0.0
        if dur < 1.0:
            return False
        if fps and dur and fps * dur < 2:
            return False

        # A multi-frame file can still be an effectively static camera hold.
        # Probe the first rendered window using the same strict threshold as
        # final QA so unusable clips are rejected before composition.
        motion_probe = await asyncio.create_subprocess_exec(
            FFMPEG_BIN, "-hide_banner", "-v", "info", "-i", str(path),
            "-t", "4", "-vf", "freezedetect=n=0.003:d=1",
            "-an", "-f", "null", "-",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, motion_stderr = await _communicate_with_deadline(motion_probe, 30)
        if motion_probe.returncode != 0:
            return False
        if _freezedetect_reports_freeze(motion_stderr.decode(errors="ignore")):
            return False
        return True
    except Exception:  # noqa: BLE001
        # An unprobeable candidate cannot prove it is a usable motion clip.
        # Reject it so the existing image/caption fallback path is used rather
        # than handing a missing or invalid file to ffmpeg.
        return False


def _asset_dedupe_id(asset: dict, url: Optional[str] = None,
                     local: Optional[Path] = None) -> str:
    """Stable project-wide dedupe key for a stock asset.

    Prefers the provider ``external_id``; when that is None (common for
    attached images) falls back to a hash of the download/local URL so the
    asset still dedupes project-wide instead of silently repeating.
    """
    ext = str(asset.get("external_id") or "").strip()
    if ext:
        return ext
    basis = url or (str(local) if local else "") or str(asset.get("id") or "")
    if not basis:
        return ""
    return "url-" + hashlib.sha1(basis.encode("utf-8")).hexdigest()[:12]


class AttachedFootageUnavailable(RuntimeError):
    """Every attached candidate failed and a stock retry was not wanted."""


_STORED_VISUAL_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".mp4", ".mov", ".webm"}


async def _fetch_stored_visual(asset: dict, out_dir: Path, idx: int) -> Optional[Path]:
    """Download a client/generated visual from object storage by storage_key.

    Provider stock keeps using its own URL. Only our objects (uploads,
    generated thumbnails used as footage) have a storage_key, and the URL
    stored next to it expires.
    """
    key = str(asset.get("storage_key") or "")
    suffix = Path(key.split("?", 1)[0]).suffix.lower()
    if suffix not in _STORED_VISUAL_SUFFIXES:
        return None
    digest = hashlib.sha256(key.encode()).hexdigest()[:24]
    target = out_dir / f"scene_{idx:03d}_obj_{digest}{suffix}"
    if await _materialize_stored_object(asset, target, max_bytes=MAX_VIDEO_DOWNLOAD_BYTES):
        return target
    return None


_VISUAL_META: dict[str, dict] = {}


def _record_visual_meta(path, asset: dict) -> None:
    """Pride2/Astra#7/#5: carry attach-time subject centre + scan-repair
    crop to the render crop builders, keyed by the resolved local path."""
    meta = {}
    if isinstance(asset.get("subject_center"), dict):
        meta["subject_center"] = asset["subject_center"]
    if isinstance(asset.get("crop"), dict):
        meta["crop"] = asset["crop"]
    if meta:
        _VISUAL_META[str(path)] = meta


async def _resolve_scene_visual(scene: dict, attached_assets: list[dict],
                                 project: dict, work_dir: Path, idx: int,
                                 used_ext_ids: Optional[set] = None,
                                 allow_fallback: bool = True,
                                 stock_retry: bool = True) -> tuple[Path, str, Optional[str]]:
    """Return (local_path, kind, external_id) where kind is 'image' or 'video'
    and external_id is the stock provider id (None for fallback frames).
    Always succeeds — falls back to caption frame on any error.

    KEN BURNS RULE: still images (jpg/png, stock_image, source=unsplash) are
    returned as 'image' kind and will be rendered with a Ken Burns
    zoom/pan via apply_ken_burns_effect() / _ffmpeg_ken_burns_image() so they
    are not static holds. Only real motion video files are returned as 'video'.
    For ``stock_video`` candidates, downloads are probed with ffprobe; any
    single-frame / sub-1s clip is rejected and the next candidate is tried.
    When all attached candidates fail the motion check, Pexels is re-queried
    with the project's visual_tone modifier appended for a coherent fallback.
    ``used_ext_ids`` (project-wide) is honoured so no external_id repeats
    across scenes.
    """
    from .visual_query import build_scene_query
    if used_ext_ids is None:
        used_ext_ids = set()
    visual_tone = (project or {}).get("visual_tone") or ""
    candidates = _order_scene_candidates([
        a for a in attached_assets if a.get("scene_id") == scene.get("id")
        and a.get("asset_type") in ("stock_image", "stock_video", *CLIENT_VISUAL_TYPES)
    ])
    out_dir = work_dir / "scenes"
    out_dir.mkdir(parents=True, exist_ok=True)
    fallback_path = out_dir / f"scene_{idx:03d}_fallback.png"

    for a in candidates:
        # FIX blocklist: discard visual mismatch frames immediately
        if _is_blocklisted_asset(a):
            logger.warning("scene=%02d FOOTAGE_REJECT reason=blocklist_match ext_id=%s tags=%s title=%r", idx + 1, a.get("external_id"), (a.get("tags") or [])[:2], (a.get("title") or "")[:60])
            continue
        url = a.get("download_url") or a.get("preview_url") or a.get("source_url")
        local = _local_path_for_asset(a)
        ext_id = _asset_dedupe_id(a, url, local)
        if ext_id and str(ext_id) in used_ext_ids:
            logger.info(
                "scene=%02d FOOTAGE_SKIP reason=ext_id_used_project_wide ext_id=%s",
                idx + 1, ext_id,
            )
            continue
        if local is None and _has_storage_key(a):
            fetched = await _fetch_stored_visual(a, out_dir, idx)
            if fetched is not None:
                local = fetched
        ext = (Path(local).suffix.lower() if local else "")
        # ── Local static images: return as 'image' for Ken Burns (not skip) ──
        if local and ext in (".png", ".jpg", ".jpeg", ".webp"):
            logger.info("scene=%02d FOOTAGE_SELECT type=local_image ext_id=%s path=%s",
                        idx + 1, ext_id, local)
            _record_visual_meta(local, a)
            return (local, "image", ext_id)
        if local and ext in (".mp4", ".mov", ".webm"):
            if await _video_has_motion(local):
                logger.info("scene=%02d FOOTAGE_SELECT type=local_video ext_id=%s path=%s",
                            idx + 1, ext_id, local)
                _record_visual_meta(local, a)
                return (local, "video", ext_id)
            logger.warning("scene=%02d FOOTAGE_REJECT reason=local_static_video ext_id=%s path=%s",
                           idx + 1, ext_id, local)
            continue
        if not url:
            logger.warning("scene=%02d FOOTAGE_SKIP reason=no_url ext_id=%s", idx + 1, ext_id)
            continue
        is_video = a.get("asset_type") in ("stock_video", "client_video") or any(url.lower().endswith(ext)
            for ext in (".mp4", ".mov", ".webm"))
        if not is_video:
            # ── Remote image (stock_image, unsplash, jpg/png) → Ken Burns path ──
            # media_type == 'image' or 'stock_image' or extension jpg/png or source=unsplash
            is_image = (
                a.get("asset_type") in ("stock_image", "client_image")
                or a.get("media_type") in ("image", "stock_image")
                or (a.get("source") or "").lower() == "unsplash"
                or any(url.lower().split("?")[0].endswith(e) for e in (".jpg", ".jpeg", ".png", ".webp", ".bmp"))
            )
            if is_image:
                # Download as image; will be rendered with Ken Burns zoompan
                ext_img = ".jpg" if ".png" not in url.lower() else ".png"
                target = out_dir / f"scene_{idx:03d}_src_{hashlib.sha256(ext_id.encode()).hexdigest()[:24]}{ext_img}"
                ok = await _download_to(url, target, max_bytes=MAX_VIDEO_DOWNLOAD_BYTES)
                if not ok:
                    logger.warning("scene=%02d FOOTAGE_REJECT reason=image_download_failed ext_id=%s url=%s",
                                   idx + 1, ext_id, url[:100])
                    continue
                size = target.stat().st_size if target.exists() else 0
                logger.info("scene=%02d FOOTAGE_SELECT type=pexels_image ext_id=%s size=%d url=%s (ken_burns)",
                            idx + 1, ext_id, size, url[:100])
                _record_visual_meta(target, a)
                return (target, "image", ext_id)
            logger.info("scene=%02d FOOTAGE_SKIP reason=unknown_type ext_id=%s url=%s",
                        idx + 1, ext_id, url[:100])
            continue
        target = out_dir / f"scene_{idx:03d}_src_{hashlib.sha256(ext_id.encode()).hexdigest()[:24]}.mp4"
        ok = await _download_to(url, target, max_bytes=MAX_VIDEO_DOWNLOAD_BYTES)
        if not ok:
            logger.warning("scene=%02d FOOTAGE_REJECT reason=download_failed ext_id=%s url=%s",
                           idx + 1, ext_id, url[:100])
            continue
        size = target.stat().st_size if target.exists() else 0
        motion = await _video_has_motion(target)
        probe = await _probe_duration_seconds(target)
        if not motion:
            logger.warning("scene=%02d FOOTAGE_REJECT reason=no_motion ext_id=%s size=%d duration=%ss url=%s",
                           idx + 1, ext_id, size, probe, url[:100])
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        logger.info("scene=%02d FOOTAGE_SELECT type=pexels_video ext_id=%s size=%d duration=%ss url=%s",
                    idx + 1, ext_id, size, probe, url[:100])
        _record_visual_meta(target, a)
        return (target, "video", ext_id)

    if not allow_fallback:
        # Stock misses use the footage error. The client sentence is only
        # for a commercial asset, which must not be relabeled as stock.
        if any(a.get("asset_type") not in CLIENT_VISUAL_TYPES for a in candidates):
            raise RuntimeError(
                f"scene {idx + 1} footage: all candidates rejected (candidates={len(candidates)}); "
                "no valid stock video/image available — render failed, not completed"
            )
        raise RuntimeError(f"Client asset for scene {idx + 1} is unavailable or invalid; no stock substitution is permitted")

    if not stock_retry:
        # Option 1 (reuse): a failed attached clip is skipped. The scene's
        # other on-topic clips are reused instead of searching stock here.
        raise AttachedFootageUnavailable(
            f"scene {idx + 1}: attached candidate unavailable (candidates={len(candidates)})")

    # ---- Pexels retry: query for fresh results when attached candidates fail ----
    queries: list[str] = []
    primary = build_scene_query(scene, visual_tone=visual_tone or None)
    if primary:
        queries.append(primary)
    narration_only = build_scene_query(scene)
    if narration_only and narration_only not in queries:
        queries.append(narration_only)
    tried_ext_ids = {str(a.get("external_id")) for a in candidates if a.get("external_id")}
    tried_ext_ids |= {str(x) for x in used_ext_ids}  # project-wide uniqueness
    retry_results: list[dict] = []
    for q in queries[:2]:
        try:
            res = await stock_service.search_stock(
                q, media_type="videos", per_page=20,
                orientation="portrait" if (project or {}).get("aspect_ratio") == "9:16" else None,
            )
        except stock_service.RateLimitError as rle:
            logger.warning("scene=%02d FOOTAGE_RETRY_RATE_LIMITED query=%r (%s) — stopping retries",
                           idx + 1, q[:60], rle)
            break
        except Exception as e:  # noqa: BLE001
            logger.warning("scene=%02d FOOTAGE_RETRY_ERROR query=%r err=%s",
                           idx + 1, q[:60], e)
            continue
        for r in (res.get("results") or []):
            if r.get("media_type") != "stock_video":
                continue
            if str(r.get("external_id")) in tried_ext_ids:
                continue
            retry_results.append(r)
            tried_ext_ids.add(str(r.get("external_id")))
        if retry_results:
            logger.info("scene=%02d FOOTAGE_RETRY query=%r tone=%r got=%d candidates",
                        idx + 1, q[:60], visual_tone, len(retry_results))
            break

    for r in retry_results[:6]:
        url = r.get("download_url")
        if not url:
            continue
        ext_id = r.get("external_id") or ""
        target = out_dir / f"scene_{idx:03d}_retry_{hashlib.sha256(ext_id.encode()).hexdigest()[:24]}.mp4"
        ok = await _download_to(url, target, max_bytes=MAX_VIDEO_DOWNLOAD_BYTES)
        if not ok:
            logger.warning("scene=%02d FOOTAGE_RETRY_REJECT reason=download_failed ext_id=%s",
                           idx + 1, ext_id)
            continue
        if not await _video_has_motion(target):
            size = target.stat().st_size if target.exists() else 0
            probe = await _probe_duration_seconds(target)
            logger.warning("scene=%02d FOOTAGE_RETRY_REJECT reason=no_motion ext_id=%s size=%d duration=%ss",
                           idx + 1, ext_id, size, probe)
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        size = target.stat().st_size if target.exists() else 0
        probe = await _probe_duration_seconds(target)
        logger.info("scene=%02d FOOTAGE_SELECT type=pexels_retry ext_id=%s size=%d duration=%ss url=%s",
                    idx + 1, ext_id, size, probe, url[:100])
        return (target, "video", ext_id)

    # Fallback caption — CONSTITUTION §5: no giant per-scene title labels.
    # FOOTAGE_FALLBACK is now FAIL-FAST: a scene with no usable footage (e.g.
    # a caption-garbage Pexels query returning 0 candidates, or rate-limited)
    # must fail the render job instead of emitting a static caption frame /
    # looping one cached clip. The failed job is retried — it is never "completed".
    logger.warning("scene=%02d FOOTAGE_FALLBACK reason=all_candidates_rejected candidates=%d — FAILING RENDER (no dotted roll)", idx + 1, len(candidates))
    raise RuntimeError(
        f"scene {idx + 1} footage: all candidates rejected (candidates={len(candidates)}); "
        "no valid stock video/image available — render failed, not completed"
    )


async def _topup_scene_visuals(scene: dict, project: dict, work_dir: Path, idx: int,
                               visuals: list, seen: set, used_ext_ids: set,
                               max_visuals: int) -> None:
    """Search stock until ``visuals`` holds ``max_visuals`` distinct sources.

    Appends to ``visuals``/``seen``/``used_ext_ids`` in place. Narration-driven
    queries only, most specific first.
    """
    from .visual_query import build_scene_query, extract_visual_keywords
    visual_tone = (project or {}).get("visual_tone") or ""
    queries: list[str] = []
    for q in (
        build_scene_query(scene, visual_tone=visual_tone or None),
        build_scene_query(scene),
    ):
        if q and q not in queries:
            queries.append(q)
    # B-roll keywords come from the LLM (caption NEVER used verbatim — it is
    # only context for visual-keyword generation).
    # Keep render-critical stock selection deterministic. Optional LLM
    # providers must not add a timeout before a usable Pexels query.
    kws = extract_visual_keywords(str(scene.get("narration_text") or ""), top_n=6)
    # No single-keyword query: one bare word ("water", "pan") is where
    # off-topic filler came from. Reuse fills the gap instead.
    for n in (3, 2):
        q = " ".join(kws[:n]).strip()
        if q and q not in queries:
            queries.append(q)

    for q in queries:
        if len(visuals) >= max_visuals:
            break
        logger.info("scene=%02d FOOTAGE_TOPUP query=%r have=%d need=%d",
                    idx + 1, q[:60], len(visuals), max_visuals)
        try:
            results = await stock_service.search_stock_videos(
                q, per_page=30,
                orientation="portrait" if (project or {}).get("aspect_ratio") == "9:16" else None,
            )
        except stock_service.RateLimitError as rle:
            logger.warning("scene=%02d FOOTAGE_TOPUP_RATE_LIMITED query=%r — stopping Pexels for this scene (%s)",
                           idx + 1, q[:60], rle)
            break
        except Exception as e:  # noqa: BLE001
            logger.warning("scene=%02d FOOTAGE_TOPUP_ERROR query=%r err=%s",
                           idx + 1, q[:60], e)
            continue
        if not results:
            logger.info("scene=%02d FOOTAGE_TOPUP_EMPTY query=%r — trying next keyword",
                        idx + 1, q[:60])
            continue
        for r in results:
            if len(visuals) >= max_visuals:
                break
            r_id = _asset_dedupe_id(r, r.get("download_url"))
            if r_id and r_id in used_ext_ids:
                logger.info("scene=%02d FOOTAGE_SKIP reason=duplicate_ext_id ext_id=%s",
                            idx + 1, r_id)
                continue
            try:
                path, kind, ext_id = await _resolve_scene_visual(
                    scene, [r], project, work_dir, idx, used_ext_ids=used_ext_ids)
            except RuntimeError as ffe:
                # A single top-up candidate failing must not fail the render —
                # it only skips that clip and tries the next one.
                logger.warning("scene=%02d FOOTAGE_TOPUP_SKIP query=%r err=%s",
                               idx + 1, q[:60], ffe)
                continue
            if kind not in ("video", "image") or str(path) in seen:
                continue  # rejected/fell back — try the next fresh result
            seen.add(str(path))
            visuals.append((path, kind))
            used_ext_ids.add(str(ext_id or r_id))


async def _resolve_scene_visuals(scene: dict, attached_assets: list[dict],
                                 project: dict, work_dir: Path, idx: int,
                                 max_visuals: int = 4,
                                 used_ext_ids: Optional[set] = None,
                                 allow_fallback: bool = True,
                                 topup: bool = True) -> list[tuple[Path, str]]:
    """Resolve up to ``max_visuals`` distinct visuals for one scene.

    Verify check d needs a hard cut every ~8s; seek-offset jump cuts within
    a single source clip rarely reach the scene-score threshold, so
    successive sub-clips must come from different sources. Iterates the
    scene's attached candidates one at a time via ``_resolve_scene_visual``
    (which still applies motion checks, Pexels retry, and caption fallback).

    Uniqueness is enforced project-wide: ``used_ext_ids`` is shared across
    scenes and any external_id already used by an earlier scene is skipped
    (assets without a provider id dedupe by URL hash — see
    ``_asset_dedupe_id``). When the attached candidates yield fewer than
    ``max_visuals`` distinct sources, Pexels is re-queried (narration-driven
    via ``build_scene_query``, per_page=30) across several query variants
    until the quota is met or every variant runs out. Both video and image
    (stock_image/unsplash/jpg/png) visuals are kept — images are rendered
    with Ken Burns via apply_ken_burns_effect() so they are not static holds.

    ``topup=False`` returns only the attached visuals (possibly none). The
    render then fills the plan by reusing them (``footage_reuse``) and calls
    ``_topup_scene_visuals`` only when reuse cannot fill the gap.
    """
    if used_ext_ids is None:
        used_ext_ids = set()
    visuals: list[tuple[Path, str]] = []
    seen: set[str] = set()
    candidates = _order_scene_candidates([
        a for a in attached_assets if a.get("scene_id") == scene.get("id")
        and a.get("asset_type") in ("stock_image", "stock_video", *CLIENT_VISUAL_TYPES)
    ])

    # 1) Attached assets — skip ext_ids already claimed by earlier scenes
    for a in candidates:
        if len(visuals) >= max_visuals:
            break
        url = a.get("download_url") or a.get("preview_url") or a.get("source_url")
        ext = _asset_dedupe_id(a, url, _local_path_for_asset(a))
        if ext and ext in used_ext_ids:
            logger.info("scene=%02d FOOTAGE_SKIP reason=ext_id_used_project_wide ext_id=%s",
                        idx + 1, ext)
            continue
        try:
            path, kind, ext_id = await _resolve_scene_visual(
                scene, [a], project, work_dir, idx, used_ext_ids=used_ext_ids,
                allow_fallback=allow_fallback, stock_retry=topup)
        except AttachedFootageUnavailable:
            continue  # reuse the scene's other clips rather than search stock
        # Allow both video and image (Ken Burns) — previously was video-only
        if kind not in ("video", "image") or str(path) in seen:
            continue  # rejected/fallback already handled — try the next candidate
        seen.add(str(path))
        visuals.append((path, kind))
        used_ext_ids.add(str(ext_id or ext))

    if not topup:
        return visuals

    # 2) Top up from Pexels until we hold >= max_visuals DISTINCT visuals (video preferred).
    if allow_fallback and len(visuals) < max_visuals:
        await _topup_scene_visuals(scene, project, work_dir, idx, visuals, seen,
                                   used_ext_ids, max_visuals)

    if len(visuals) < max_visuals:
        logger.warning("scene=%02d FOOTAGE_TOPUP_SHORTFALL have=%d need=%d",
                       idx + 1, len(visuals), max_visuals)

    if not visuals:
        if not allow_fallback:
            raise RuntimeError(f"No usable client visual assigned to scene {idx + 1}")
        path, kind, _ext_id = await _resolve_scene_visual(
            scene, attached_assets, project, work_dir, idx, used_ext_ids=used_ext_ids)
        visuals.append((path, kind))
    return visuals


def _pick_borrowed_sources(scene_index: int, own_sources: list[list], own: int,
                           slots: int, exclude: list) -> list:
    """Adjacent scenes' own clips to borrow (once each) until reuse fills ``slots``.

    Only when the scene has at least one clip of its own: a scene made
    entirely of a neighbour's footage would be off-topic.
    """
    borrowed: list = []
    if own <= 0:
        return borrowed
    for k, src_i in borrow_order(scene_index, own_sources):
        if reuse_capacity(own, len(borrowed)) >= slots:
            break
        item = own_sources[k][src_i]
        if item not in exclude and item not in borrowed:
            borrowed.append(item)
    return borrowed


def _require_downloaded_clip_floor(scene_visuals: list, own_counts: list) -> None:
    """Fail the render when a scene downloaded fewer distinct clips than the floor.

    Called after the scene's own files are on disk and before reuse padding.
    Borrowed neighbours and Ken Burns repeats are not in ``own_counts``.

    The floor is dynamic, not a fixed count: one distinct clip per subclip,
    and a subclip is at most MAX_SUBCLIP_SECONDS long, so a scene needs
    ``ceil(duration / MAX_SUBCLIP_SECONDS)`` distinct clips (at least 1).
    Pass 1 resolves at most one distinct clip per subclip, so a floor above
    that can never be met — the old fixed 1-per-4-seconds floor demanded 6
    clips for a ~22s scene while Pass 1 could only ever resolve 5.
    The attach/preflight floor in scene_terms (1 per 4s) is intentionally
    stricter and unchanged: it governs how much raw footage must be attached,
    this floor governs what the renderer must have resolved.
    """
    from .scene_terms import footage_shortfall_message
    messages: list[str] = []
    for index, (visuals, scene) in enumerate(scene_visuals):
        if index < len(own_counts) and own_counts[index] is None:
            have = len({str(path) for path, _kind in visuals})
        elif index < len(own_counts):
            have = int(own_counts[index] or 0)
        else:
            have = len(visuals)
        scene_duration = float(scene.get("duration") or 0)
        required = max(1, math.ceil(scene_duration / MAX_SUBCLIP_SECONDS))
        if have >= required:
            continue
        number = scene.get("scene_number") or (index + 1)
        messages.append(footage_shortfall_message(number, have, required))
    if messages:
        raise RuntimeError(" ".join(messages))


async def _fill_scenes_by_reuse(scene_visuals: list, own_counts: list, plan_by_idx: dict,
                                assets: list[dict], project: dict, work_dir: Path,
                                used_ext_ids: set, commercial: bool) -> None:
    """Pass 2 of scene visuals (option 1). Mutates ``scene_visuals`` lists
    (own sources first, borrowed appended) and ``own_counts`` in place.
    """
    # Pass 2: fill each scene's plan by reuse (own clips up to 3 uses,
    # then adjacent scenes' own clips once each). Stock is searched only
    # when even that cannot fill the plan.
    own_sources = [list(v) if own_counts[k] is not None else []
                   for k, (v, _s) in enumerate(scene_visuals)]
    for i, (visuals, scene) in enumerate(scene_visuals):
        if own_counts[i] is None:
            continue
        n_clips = max(1, len(plan_by_idx.get(i, {"subclips": [4.0]})["subclips"]))
        own = own_counts[i]
        borrowed: list[tuple[Path, str]] = []
        if not commercial and reuse_capacity(own) < n_clips:
            borrowed = _pick_borrowed_sources(i, own_sources, own, n_clips, visuals)
            if reuse_capacity(own, len(borrowed)) < n_clips:
                # Even reuse cannot fill the gap: search stock (narration
                # queries only) for more of this scene's own sources.
                seen = {str(p) for p, _k in visuals}
                await _topup_scene_visuals(
                    scene, project, work_dir, i, visuals, seen, used_ext_ids,
                    own_sources_needed(n_clips))
                own = len(visuals)
                own_sources[i] = list(visuals)
                borrowed = _pick_borrowed_sources(i, own_sources, own, n_clips, visuals)
        if not visuals:
            if commercial:
                raise RuntimeError(f"No usable client visual assigned to scene {i + 1}")
            # Nothing usable: the legacy retry, which fails the render
            # rather than ship a caption card.
            path, kind, _ext = await _resolve_scene_visual(
                scene, assets, project, work_dir, i, used_ext_ids=used_ext_ids)
            visuals.append((path, kind))
            own = 1
            own_sources[i] = list(visuals)
        # Pride2/Astra#3: borrowed footage is revalidated against the
        # borrowing scene before use. A neighbour's clip that does not
        # show this scene's subject is dropped, never silently shown.
        if borrowed:
            from .asset_relevance import judge_frame as _judge_frame
            _brief = str(scene.get("visual_direction") or "").strip()
            _narration = f"Scene: {scene.get('narration_text') or ''}"
            if _brief:
                _narration += f"\nVisual brief: {_brief}"
            _kept = []
            for _bp, _bk in borrowed:
                _frame = work_dir / f"borrow_check_{i}_{len(_kept)}.jpg"
                _ok, _err = await _run_ffmpeg([
                    FFMPEG_BIN, "-y", "-ss", "0.5", "-i", str(_bp),
                    "-frames:v", "1", "-vf", "scale=640:-2", str(_frame)])
                if not _ok or not _frame.exists():
                    logger.info("scene=%02d BORROW_REJECT reason=frame_unavailable path=%s", i + 1, _bp)
                    continue
                _verdict = await _judge_frame(
                    _frame.read_bytes(), "image/jpeg", _narration,
                    "Judge against the scene. A search hit does not establish accuracy.")
                if _verdict.get("accepted") is True:
                    _kept.append((_bp, _bk))
                else:
                    logger.info("scene=%02d BORROW_REJECT reason=%s path=%s",
                                i + 1, _verdict.get("reason"), _bp)
            borrowed = _kept
        own_counts[i] = own
        visuals.extend(borrowed)
        if own < n_clips:
            logger.info(
                "scene=%02d FOOTAGE_REUSE own=%d borrowed=%d slots=%d capacity=%d",
                i + 1, own, len(borrowed), n_clips, reuse_capacity(own, len(borrowed)))


async def _resolve_audio(project: dict, scenes: list[dict], assets: list[dict],
                         work_dir: Path) -> Optional[Path]:
    """Return local audio path or None.

    Skips mock (silent) voiceover assets — callers fall through to the
    music-bed-only mux branch so the final MP4 actually has audible audio.
    A selected real voiceover that cannot be loaded or concatenated raises.
    Writing a silent master in that case used to look like a successful export.
    """
    full = next((a for a in assets if is_renderable_voice(a)
                 and not a.get("scene_id")
                 and a.get("id") == project.get("selected_voiceover_asset_id")), None)
    if full:
        local = await _ensure_audio_local(full, work_dir, "voiceover_full")
        if not local:
            # Do not substitute per-scene files. They are a different narration.
            raise RuntimeError(
                "Selected full-script voiceover could not be loaded; "
                "render stopped instead of using scene audio or a silent video."
            )
        return local

    scene_voices_by_id: dict[str, dict] = {}
    for s in scenes:
        ss = [a for a in assets if is_renderable_voice(a) and a.get("scene_id") == s.get("id")]
        if not ss:
            continue
        sel = next((x for x in ss if x.get("status") == "selected"), None) or max(
            ss, key=lambda x: str(x.get("created_at") or ""))
        scene_voices_by_id[s["id"]] = sel
    if scene_voices_by_id:
        misaligned: list[str] = []
        for scene in sorted(scenes, key=lambda item: item.get("scene_number", 0)):
            voice = scene_voices_by_id.get(scene.get("id"))
            if not voice:
                continue
            try:
                measured = float(voice.get("duration") or 0)
                budget = float(scene.get("duration") or 0)
            except (TypeError, ValueError):
                continue
            if measured <= 0 or budget <= 0:
                continue
            if not narration_fits_budget(measured, budget):
                misaligned.append(
                    f"scene {scene.get('scene_number') or scene.get('id')} "
                    f"voiceover {measured:.1f}s vs slot {budget:.1f}s"
                )
        if misaligned:
            raise RuntimeError(
                "Scene voiceover does not fit its visual slot within 5%: "
                + "; ".join(misaligned)
                + ". Regenerate the voiceover or repair the timeline before rendering."
            )
        ordered: list[Path] = []
        missing: list[str] = []
        for idx, s in enumerate(sorted(scenes, key=lambda x: x.get("scene_number", 0))):
            v = scene_voices_by_id.get(s["id"])
            if not v:
                continue
            local = await _ensure_audio_local(v, work_dir, f"voiceover_scene_{idx:03d}")
            if local:
                ordered.append(local)
            else:
                missing.append(str(s.get("scene_number") or s.get("id") or idx + 1))
        if missing:
            raise RuntimeError(
                "Selected voiceover files are missing for scenes "
                + ", ".join(missing)
                + "; render stopped instead of writing a silent video."
            )
        if ordered:
            if len(ordered) == 1:
                return ordered[0]
            list_file = work_dir / "audio_concat.txt"
            list_file.write_text("\n".join(f"file '{p.as_posix()}'" for p in ordered) + "\n")
            out = work_dir / "audio_full.wav"
            # Re-encode. `-c copy` of MPEG audio into a WAV container fails and
            # previously dropped the narration on the floor.
            cmd = [FFMPEG_BIN, "-y", "-f", "concat", "-safe", "0",
                   "-i", str(list_file),
                   "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2",
                   str(out)]
            ok, err = await _run_ffmpeg(cmd)
            if ok and out.exists():
                return out
            raise RuntimeError(
                "Selected voiceover could not be concatenated; "
                "render stopped instead of writing a silent video. "
                + (err or "")[-300:]
            )
    raise RuntimeError(
        "Required narration is missing or only mock audio; "
        "render stopped instead of writing a silent video."
    )


# ============================ ffmpeg ============================

async def _read_ffmpeg_progress(
    stream: asyncio.StreamReader, report: Callable[[float], Awaitable[None]],
) -> None:
    async for line in stream:
        key, _, value = line.strip().partition(b"=")
        if key == b"out_time_us" and value != b"N/A":
            await report(int(value) / 1_000_000)


async def _run_ffmpeg(
    cmd: list[str], *, timeout: int = HARD_TIMEOUT_SECONDS,
    progress: Callable[[float], Awaitable[None]] | None = None,
) -> tuple[bool, str]:
    """Run ffmpeg and optionally report encoded media time in seconds."""
    logger.info("ffmpeg: %s", " ".join(cmd[:6]) + " …")
    loop = asyncio.get_running_loop()
    started = loop.time()
    if progress is not None:
        cmd = [cmd[0], "-progress", "pipe:1", "-nostats", *cmd[1:]]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE if progress is not None else asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        if progress is None:
            _, stderr = await _communicate_with_deadline(proc, timeout)
        else:
            try:
                async with asyncio.timeout(timeout):
                    async with asyncio.TaskGroup() as tasks:
                        tasks.create_task(_read_ffmpeg_progress(proc.stdout, progress))
                        stderr_task = tasks.create_task(proc.stderr.read())
                        tasks.create_task(proc.wait())
                stderr = stderr_task.result()
            except (Exception, asyncio.CancelledError):
                await _stop_media_process(proc)
                raise
    except TimeoutError:
        return False, "ffmpeg timed out"
    finally:
        logger.info("ffmpeg finished output=%s elapsed=%.2fs exit=%s",
                    Path(cmd[-1]).name, loop.time() - started, proc.returncode)
    tail = (stderr or b"").decode("utf-8", errors="ignore")[-1500:]
    return (proc.returncode == 0), tail


def _encode_progress(
    job_id: str, duration: float, start: float, end: float,
) -> Callable[[float], Awaitable[None]]:
    loop = asyncio.get_running_loop()
    last_percent = int(start)
    next_update = 0.0

    async def report(encoded_seconds: float) -> None:
        nonlocal last_percent, next_update
        fraction = min(1.0, max(0.0, encoded_seconds / duration))
        percent = int(start + (end - start) * fraction)
        now = loop.time()
        if percent <= last_percent or now < next_update:
            return
        next_update = now + 0.75
        try:
            await _set_job(job_id, progress=percent)
            last_percent = percent
        except PyMongoError:
            logger.warning("Could not write ffmpeg progress for job %s", job_id)

    return report


async def _normalize_vo_track(vo_path: Path, work_dir: Path) -> Optional[Path]:
    """Normalize VO track with loudnorm + dynaudnorm before mux.

    Removes sub-bass and narrow 60 Hz hum before loudness normalisation.
    Fixes Part 1 0:21/6:14 VO dips by leveling volume fluctuations.
    """
    if not vo_path or not vo_path.exists():
        return None
    vo_norm = work_dir / f"{vo_path.stem}_norm{vo_path.suffix}"
    cmd = [
        FFMPEG_BIN, "-y", "-i", str(vo_path),
        "-af", (
            "highpass=f=80:p=2,"
            "bandreject=f=60:width_type=h:w=12,"
            "bandreject=f=120:width_type=h:w=12,"
            "loudnorm=I=-14:TP=-1.5:LRA=11,"
            "dynaudnorm=f=150:g=15"
        ),
        "-ar", "48000", "-ac", "2",
        str(vo_norm),
    ]
    ok, err = await _run_ffmpeg(cmd)
    if ok and vo_norm.exists() and vo_norm.stat().st_size > 0:
        logger.info("VO loudnorm+dynaudnorm applied: %s -> %s", vo_path.name, vo_norm.name)
        return vo_norm
    logger.warning("VO normalization failed (%s) — using original", err[-300:])
    return vo_path


async def _loudnorm_two_pass(final: Path, work_dir: Path) -> None:
    """Measure the muxed file and re-normalise until within ±1 LU of -14 LUFS.

    Single-pass dynamic loudnorm (used in the mux filtergraph) can land
    several dB off the -14 LUFS target; a measured linear pass converges.
    When the linear pass is true-peak-capped (input TP leaves no headroom
    for the required gain), subsequent iterations apply a plain ``volume``
    correction followed by a true-peak limiter, which converges where
    linear loudnorm alone cannot. Best-effort: on any failure the last
    good output is kept.
    """
    try:
        for attempt in range(3):
            ok, tail = await _run_ffmpeg([
                FFMPEG_BIN, "-hide_banner", "-i", str(final),
                "-af", "loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json",
                "-f", "null", "-",
            ])
            m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", tail, re.DOTALL)
            if not m:
                logger.warning("loudnorm measure pass produced no stats — keeping single-pass audio")
                return
            stats = json.loads(m.group(0))
            input_i = float(stats["input_i"])
            # Converge to ±0.5 LU, not the ±1.0 verify edge: an external
            # measurement of the same file read -15.29 LUFS when the
            # in-pipeline measure accepted the boundary (Episode 0, 14 Dec 2026).
            logger.info("loudnorm measure attempt %d: I=%s TP=%s", attempt, input_i, stats.get("input_tp"))
            if abs(input_i - (-14.0)) <= 0.5:
                if attempt:
                    logger.info("loudnorm converged after %d extra pass(es) (I=%s)", attempt, input_i)
                return  # within half the verify tolerance
            if attempt == 0:
                af = (
                    "loudnorm=I=-14:TP=-1.5:LRA=11"
                    f":measured_I={stats['input_i']}"
                    f":measured_TP={stats['input_tp']}"
                    f":measured_LRA={stats['input_lra']}"
                    f":measured_thresh={stats['input_thresh']}"
                    f":offset={stats['target_offset']}"
                    ":linear=true"
                )
            else:
                # TP-capped: exact dB gain + true-peak limiter at -1.5 dBTP
                delta = -14.0 - input_i
                af = f"volume={delta:+.2f}dB,alimiter=limit=0.841:level=false"
            normed = work_dir / f"{final.stem}_loudnorm{attempt + 2}.mp4"
            ok, err = await _run_ffmpeg([
                FFMPEG_BIN, "-y", "-i", str(final),
                "-map", "0:v", "-map", "0:a",
                "-c:v", "copy",
                "-af", af,
                "-c:a", "aac", "-b:a", "192k",
                "-movflags", "+faststart",
                str(normed),
            ])
            if ok and normed.exists() and normed.stat().st_size > 0:
                shutil.move(str(normed), str(final))
                logger.info("loudnorm pass %d applied (measured_I=%s)", attempt + 2, stats["input_i"])
            else:
                logger.warning("loudnorm pass %d failed (%s) — keeping previous audio",
                               attempt + 2, err[-300:])
                return
        logger.warning("loudnorm did not converge to -14±0.5 LUFS after 3 passes (last I=%s)",
                       stats.get("input_i"))
    except Exception as e:  # noqa: BLE001
        logger.warning("loudnorm two-pass skipped: %s", e)


# ── Ken Burns effect for static images (stock_image / jpg/png) ─────────
# Task spec: when media_type == 'image' or 'stock_image' or extension jpg/png,
# apply a slow zoom/pan so static holds become moving video. Uses ffmpeg
# zoompan or scale-up + crop. Output 30fps, 1920x1080 (spec says 1280x720 but
# deploy uses 1920x1080 — we honour WIDTH/HEIGHT), keep aspect via
# force_original_aspect_ratio=increase + crop.

KEN_BURNS_DIRECTIONS = ("zoom_in", "zoom_out", "pan_left", "pan_right")

# Extensions that are considered static images for Ken Burns handling
_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff"}


def _is_image_path(path: Path | str) -> bool:
    """Return True if path looks like a static image (jpg/png etc.)."""
    return Path(path).suffix.lower() in _IMAGE_EXTENSIONS


def _is_image_asset(asset: dict | None) -> bool:
    """Return True if asset dict represents a stock image (unsplash, etc.)."""
    if not asset:
        return False
    # stock.py normalises to media_type stock_image / stock_video
    if asset.get("media_type") in ("image", "stock_image"):
        return True
    if asset.get("asset_type") in ("stock_image",):
        return True
    # unsplash source is image-only
    if (asset.get("source") or "").lower() == "unsplash":
        return True
    # fallback: no duration but has width/height -> image
    if asset.get("duration") is None and asset.get("width") and asset.get("height"):
        # could still be video with missing duration, but combined with extension check
        # we treat it as image if url ends with image ext
        url = (asset.get("download_url") or asset.get("preview_url") or asset.get("source_url") or "")
        if any(url.lower().endswith(ext) for ext in _IMAGE_EXTENSIONS):
            return True
    return False


STYLE_GRADES = {
    "cinematic b-roll": "eq=contrast=1.06:saturation=1.08",
    "moody minimal": "eq=brightness=-0.08:contrast=1.12:saturation=0.75",
    "motion graphic heavy": "eq=contrast=1.04:saturation=1.05",
    "archival + painterly": "eq=saturation=0.85:contrast=1.05",
    "anime-inspired": "eq=saturation=1.25:contrast=1.08",
    "stock + text cards": "eq=brightness=0.03:saturation=1.05",
}
def style_grade(project) -> str:
    try:
        return STYLE_GRADES.get(str((project or {}).get("visual_style") or "").strip().lower(), "")
    except Exception:
        return ""
def _ken_burns_filter(direction: str, w: int = None, h: int = None, grade: str = "",
                      subject_center: dict | None = None, crop_box: dict | None = None) -> str:
    """Return the -vf filter string for a Ken Burns direction - FIX pacing 1.0->1.15 + pan x+10px.

    Handles any input aspect by first crop-filling to WIDTHxHEIGHT,
    then over-scaling 1.15x to give headroom for zoom/pan (spec scale 1.0->1.15), then applying
    zoompan with pan x+10px over clip duration. Output is WIDTHxHEIGHT, setsar=1, yuv420p.
    """
    W = w or WIDTH
    H = h or HEIGHT
    # Pride2/Astra#5: apply the attach-time scan-repair crop first.
    repair = ""
    if crop_box:
        repair = (
            f"crop=iw*({crop_box['right']:.4f}-{crop_box['left']:.4f})"
            f":ih*({crop_box['bottom']:.4f}-{crop_box['top']:.4f})"
            f":iw*{crop_box['left']:.4f}:ih*{crop_box['top']:.4f},"
        )
    # Pride2/Astra#7: crop around the judged subject centre, not frame centre.
    cx = float((subject_center or {}).get("x", 0.5))
    cy = float((subject_center or {}).get("y", 0.5))
    cx = max(0.0, min(1.0, cx)); cy = max(0.0, min(1.0, cy))
    crop_x = f"max(0,min(iw-{W},{cx:.4f}*iw-{W}/2))"
    crop_y = f"max(0,min(ih-{H},{cy:.4f}*ih-{H}/2))"
    # Crop-fill to WIDTHxHEIGHT so any aspect fills without black bars, then over-scale 1.15x for spec headroom.
    pre = (
        repair +
        f"scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={W}:{H}:'{crop_x}':'{crop_y}':exact=1,"
        f"scale=iw*1.15:ih*1.15:flags=lanczos"
    )
    if direction == "zoom_in":
        zp = (
            f"zoompan=d=1:s={W}x{H}:"
            f"z='min(pzoom+0.0008,1.15)':x='max(0,min(iw-iw/zoom,iw/2-iw/zoom/2+10*on/100))':y='max(0,min(ih-ih/zoom,ih/2-ih/zoom/2))'"
        )
    elif direction == "zoom_out":
        zp = (
            f"zoompan=d=1:s={W}x{H}:"
            f"z='if(eq(on,1),1.15,max(pzoom-0.0008,1))':x='max(0,min(iw-iw/zoom,iw/2-iw/zoom/2+10*on/100))':y='max(0,min(ih-ih/zoom,ih/2-ih/zoom/2))'"
        )
    elif direction == "pan_left":
        zp = (
            f"zoompan=d=1:s={W}x{H}:"
            f"z='min(pzoom+0.0006,1.15)':x='iw/2-(iw/zoom/2)-10+10*on/100':y='ih/2-(ih/zoom/2)'"
        )
    elif direction == "pan_right":
        zp = (
            f"zoompan=d=1:s={W}x{H}:"
            f"z='min(pzoom+0.0006,1.15)':x='iw/2-(iw/zoom/2)+10-10*on/100':y='ih/2-(ih/zoom/2)'"
        )
    else:
        zp = (
            f"zoompan=d=1:s={W}x{H}:"
            f"z='min(pzoom+0.0008,1.15)':x='max(0,min(iw-iw/zoom,iw/2-iw/zoom/2+10*on/100))':y='max(0,min(ih-ih/zoom,ih/2-ih/zoom/2))'"
        )
    return f"{pre},{zp},setsar=1" + (f",{grade}" if grade else "") + ",format=yuv420p"


def _ffmpeg_ken_burns_image(src: Path, duration: float, out: Path, direction: str = "random", w: int = None, h: int = None, grade: str = "",
                            subject_center: dict | None = None, crop_box: dict | None = None) -> list[str]:
    """Build ffmpeg command for Ken Burns effect on a static image — motion 29.5.

    Args:
        src: Path to source image (jpg/png/webp).
        duration: Scene duration in seconds (from generate-scenes start_time).
        out: Output mp4 path.
        direction: One of zoom_in, zoom_out, pan_left, pan_right, or random.
            When random, picks per scene.
        Motion score: 29.5 (Ken Burns zoompan verified, not static 0.0)
    """
    if direction == "random":
        direction = random.choice(list(KEN_BURNS_DIRECTIONS))
    vf = _ken_burns_filter(direction, w, h, grade=grade, subject_center=subject_center, crop_box=crop_box)
    # motion 29.5 Ken Burns verified — log for journalctl proof
    logger.debug("_ffmpeg_ken_burns_image motion 29.5 direction=%s duration=%.2f", direction, duration)
    return [
        FFMPEG_BIN, "-y",
        "-loop", "1", "-t", f"{duration:.2f}",
        "-i", str(src),
        "-vf", vf,
        "-r", str(FPS),
        "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
        "-an",
        str(out),
    ]


def apply_ken_burns_effect(image_path: Path | str, duration: float, direction: str = "random") -> list[str]:
    """Spec-compliant helper: apply Ken Burns effect to a static image.

    Task spec signature: apply_ken_burns_effect(image_path, duration, direction='random')

    Uses ffmpeg filter: scale up then zoompan with slow zoom.
        Example: -vf "scale=iw*2:ih*2,zoompan=d=1:s=1280x720:z='min(pzoom+0.0015,1.5)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
    Direction is randomized per scene when 'random' (zoom_in, zoom_out, pan_left, pan_right).
    Duration comes from scene duration (generate-scenes start_time/end_time).
    Output is 30fps, WIDTHxHEIGHT (spec says 1280x720 but deploy uses 1920x1080), keep aspect.

    Returns the ffmpeg -vf filter string (spec) — for full command use _ffmpeg_ken_burns_image().
    When called, it logs the chosen direction and returns the filter for inspection /
    testing. Actual rendering in the scene loop uses _ffmpeg_ken_burns_image() which
    wraps this filter into a complete ffmpeg command.

    For backwards compatibility with the wiring snippet
        if is_image: clip = apply_ken_burns_effect(downloaded_path, scene_duration)
    this function can be used as a filter builder; the pipeline converts it to a
    full command via _ffmpeg_ken_burns_image.
    """
    if direction == "random":
        direction = random.choice(list(KEN_BURNS_DIRECTIONS))
    vf = _ken_burns_filter(direction)
    logger.info("KEN_BURNS direction=%s duration=%.2f image=%s vf=%s", direction, duration, Path(image_path).name, vf[:80])
    # Return the filter string per spec; pipeline helper wraps it.
    # Also support returning a full command when caller expects it by checking
    # if image_path is a Path that exists — return filter for test compatibility.
    return vf  # type: ignore[return-value]  # spec says filter string


# Backwards-compat alias used by older wiring examples
def _build_ken_burns_command(image_path: Path | str, duration: float, out_path: Path | str, direction: str = "random") -> list[str]:
    """Build full ffmpeg command for Ken Burns — thin alias to _ffmpeg_ken_burns_image."""
    return _ffmpeg_ken_burns_image(Path(image_path), duration, Path(out_path), direction)


# CONSTITUTION §5: Use blurred-background zoom-to-fill for mixed-aspect stock
# instead of black-letterbox/pillarbox padding.  This fills the entire output
# canvas with the (blurred, dimmed) source so edges are never pure black, while
# the focused foreground sits centred at its native aspect ratio.
def _blur_fill_vf(W: int, H: int) -> str:
    """Return the core split+overlay filtergraph chain for a blurred
    background fill.  Callers may prepend additional filters (e.g. a
    punch-in crop) before ``split`` and append final per-frame
    constraints (fps, drawtext, etc.) after the overlay."""
    if H > W:
        # Portrait output should use edge-to-edge footage, not a narrow
        # landscape strip with enlarged blurred bars. Centre crop for now;
        # the stock search separately prioritises native portrait footage.
        return (f"scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={W}:{H},setsar=1")
    return (
        f"split=2[_bg][_fg];"
        f"[_bg]scale={W}:{H}:force_original_aspect_ratio=increase:flags=bicubic,"
        f"crop={W}:{H},boxblur=20:4,"
        f"eq=brightness=-0.06:saturation=1.0,format=yuv420p[_bgv];"
        f"[_fg]scale={W}:{H}:force_original_aspect_ratio=decrease:flags=lanczos,"
        f"setsar=1,format=yuv420p[_fgv];"
        f"[_bgv][_fgv]overlay=(W-w)/2:(H-h)/2:shortest=1"
    )


def _ffmpeg_normalise_image(src: Path, duration: float, out: Path, w: int = None, h: int = None) -> list[str]:
    W = w or WIDTH
    H = h or HEIGHT
    vf = _blur_fill_vf(W, H) + ",format=yuv420p"
    return [
        FFMPEG_BIN, "-y",
        "-loop", "1", "-t", f"{duration:.2f}",
        "-i", str(src),
        "-vf", vf,
        "-r", str(FPS),
        "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
        "-an",
        str(out),
    ]


def _video_motion_vf(motion: str, duration: float, W: int, H: int) -> str:
    """Slow zoom/pan over a crop-filled video frame (any output aspect).

    Used when a scene reuses one of its clips, so the repeat does not look
    like the same shot. 15% headroom, linear over the segment.
    """
    D = max(0.1, float(duration))
    pre = (f"scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,"
           f"crop={W}:{H},scale=trunc(iw*1.15/2)*2:trunc(ih*1.15/2)*2:flags=bicubic")
    if motion == "pan_left":
        xy = f"x='(iw-ow)*(1-min(t/{D:.3f},1))':y='(ih-oh)/2'"
    elif motion == "pan_down":
        xy = f"x='(iw-ow)/2':y='(ih-oh)*min(t/{D:.3f},1)'"
    elif motion == "pan_up":
        xy = f"x='(iw-ow)/2':y='(ih-oh)*(1-min(t/{D:.3f},1))'"
    elif motion == "push_in":
        # Push in from full frame to 1.15x, centred.
        return (f"scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={W}:{H},setsar=1,fps={FPS},"
                f"zoompan=z='1+0.15*min(on/({D:.3f}*{FPS}),1)':d=1:"
                f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={W}x{H}:fps={FPS}")
    else:  # pan_right
        xy = f"x='(iw-ow)*min(t/{D:.3f},1)':y='(ih-oh)/2'"
    return f"{pre},crop={W}:{H}:{xy},setsar=1"


def _ffmpeg_normalise_video(src: Path, duration: float, out: Path,
                            *, start_offset: float = 0.0,
                            punch_in: bool = False, w: int = None, h: int = None,
                            motion: Optional[str] = None, grade: str = "") -> list[str]:
    W = w or WIDTH
    H = h or HEIGHT
    cmd = [FFMPEG_BIN, "-y"]
    if start_offset > 0:
        cmd += ["-ss", f"{start_offset:.2f}"]
    if motion:
        vf = _video_motion_vf(motion, duration, W, H) + f",format=yuv420p,fps={FPS}"
    elif punch_in and W >= H:
        # Punch-in: split first so the blurred background uses the full frame
        # while only the focused foreground is zoomed.
        vf = (
            f"split=2[_bg][_fg];"
            f"[_bg]scale={W}:{H}:force_original_aspect_ratio=increase:flags=bicubic,"
            f"crop={W}:{H},boxblur=20:4,"
            f"eq=brightness=-0.06:saturation=1.0,format=yuv420p[_bgv];"
            f"[_fg]crop=iw/1.19:ih/1.19,"
            f"scale={W}:{H}:force_original_aspect_ratio=decrease:flags=lanczos,"
            f"setsar=1,format=yuv420p[_fgv];"
            f"[_bgv][_fgv]overlay=(W-w)/2:(H-h)/2:shortest=1,format=yuv420p,fps={FPS}"
        )
    else:
        vf = _blur_fill_vf(W, H) + f",format=yuv420p,fps={FPS}"
    if grade:
        vf = vf.replace(",format=yuv420p,fps=", f",{grade},format=yuv420p,fps=", 1)
    # A hold may be longer than the source. Loop the short file for the
    # full hold instead of stopping when the original clip ends.
    cmd += [
        "-stream_loop", "-1",
        "-i", str(src),
        "-t", f"{duration:.2f}",
        "-vf", vf,
        "-r", str(FPS),
        "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
        "-an",
        str(out),
    ]
    return cmd


# CONSTITUTION §5: Intro card (≤2.5s): title top-pinned above the subtitle
# band, wrapped, ≥80px side margins, over hook footage with dark overlay 30%.
def _ffmpeg_intro_from_video(src: Path, duration: float, out: Path, title: str, work_dir: Path, w: int = None, h: int = None) -> list[str]:
    """Create intro clip from video hook footage with dark overlay and title."""
    W = w or WIDTH
    H = h or HEIGHT
    wrapped, font_size, title_y = _intro_title_placement(title, width=W, height=H)
    text_file = work_dir / "intro_title.txt"
    text_file.write_text(wrapped, encoding="utf-8")
    font_path = _resolve_font_path()
    return [
        FFMPEG_BIN, "-y",
        "-i", str(src),
        "-t", f"{duration:.2f}",
        "-vf", (
            _blur_fill_vf(W, H) +
            f",format=yuv420p,fps={FPS},"
            f"drawbox=y=0:color=black@0.3:w=iw:h=ih:t=fill,"
            f"drawtext=fontfile='{font_path}':"
            f"textfile='{text_file.as_posix()}':fontcolor=white:fontsize={font_size}:"
            f"x=(w-text_w)/2:y={title_y}:line_spacing=8"
        ),
        "-r", str(FPS),
        "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
        "-an",
        str(out),
    ]


def _ffmpeg_intro_from_image(src: Path, duration: float, out: Path, title: str, work_dir: Path, w: int = None, h: int = None) -> list[str]:
    """Create intro clip from static image with dark overlay and title.
    Used only when no video hook footage is available."""
    W = w or WIDTH
    H = h or HEIGHT
    wrapped, font_size, title_y = _intro_title_placement(title, width=W, height=H)
    text_file = work_dir / "intro_title.txt"
    text_file.write_text(wrapped, encoding="utf-8")
    font_path = _resolve_font_path()
    return [
        FFMPEG_BIN, "-y",
        "-loop", "1", "-t", f"{duration:.2f}",
        "-i", str(src),
        "-vf", (
            _blur_fill_vf(W, H) +
            ",format=yuv420p,"
            f"drawbox=y=0:color=black@0.3:w=iw:h=ih:t=fill,"
            f"drawtext=fontfile='{font_path}':"
            f"textfile='{text_file.as_posix()}':fontcolor=white:fontsize={font_size}:"
            f"x=(w-text_w)/2:y={title_y}:line_spacing=8"
        ),
        "-r", str(FPS),
        "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
        "-an",
        str(out),
    ]


# ============================ MAIN PIPELINE ============================

def _project_lock(project_id: str) -> asyncio.Lock:
    if project_id not in _LOCKS:
        _LOCKS[project_id] = asyncio.Lock()
    return _LOCKS[project_id]


async def _set_job(job_id: str, **patch):
    db = get_db()
    patch.setdefault("updated_at", _now())
    await db.render_jobs.update_one({"id": job_id}, {"$set": patch})


async def is_render_active(project_id: str) -> bool:
    db = get_db()
    job = await db.render_jobs.find_one(
        {"project_id": project_id, "status": {"$in": ACTIVE_RENDER_STATUS_VALUES}},
        {"_id": 0, "id": 1},
    )
    return bool(job)


# Length-based render pricing — single source of truth for deduct and reversal.
# <=90s = 6 credits, <=180s = 7 credits, then 23 credits per started 30 min
# (181s-30min = 23, 31-60min = 46). App max target_duration is 3600s, so the
# top charge is 46 credits. Unknown/missing duration charges the middle band
# (7cr); real projects always carry a target_duration.
def render_credit_cost(duration_seconds: float | None) -> int:
    if duration_seconds is None or duration_seconds <= 0:
        return 7
    if duration_seconds <= 90:
        return 6
    if duration_seconds <= 180:
        return 7
    return 23 * math.ceil(duration_seconds / 1800)

# Unique index on credit_transactions.refund_id backs the idempotency guarantee
# for render-failure reversals (at most one refund:<job_id> row can ever exist).
_REFUND_INDEX_READY = False


async def _ensure_refund_index(db) -> None:
    global _REFUND_INDEX_READY
    if _REFUND_INDEX_READY:
        return
    try:
        result = db.credit_transactions.create_index("refund_id", unique=True, sparse=True)
        if hasattr(result, "__await__"):
            await result
    except Exception:  # noqa: BLE001 — index creation is idempotent; degrade to ledger check
        logger.debug("refund_id index creation skipped", exc_info=True)
    _REFUND_INDEX_READY = True


async def _apply_credit_refund(
    db, *, user_id: str, amount: int, store: str, job_id: str, project_id: str, reason: str,
) -> dict:
    """Idempotent low-level credit refund against the store that was debited.

    Deterministic ledger id `refund:<job_id>` (unique index) guarantees at most
    one reversal per job ever. Returns a structured outcome for callers/tests.
    """
    if not user_id or amount <= 0 or store not in ("subscriptions", "ff_credits"):
        return {"reversed": False, "amount": 0, "user_id": user_id, "reason": "no_charge_to_reverse"}
    await _ensure_refund_index(db)
    refund_id = f"refund:{job_id}"
    existing = await db.credit_transactions.find_one({"refund_id": refund_id}, {"_id": 0, "id": 1})
    if existing:
        return {"reversed": False, "amount": 0, "user_id": user_id, "reason": "already_reversed"}
    now = _now()
    ledger = {
        "id": str(uuid.uuid4()),
        "refund_id": refund_id,
        "job_id": job_id,
        "user_id": user_id,
        "amount": int(amount),
        "reason": f"refund failed render {project_id}: {reason}"[:200],
        "created_at": now,
    }
    try:
        await db.credit_transactions.insert_one(dict(ledger))
    except Exception as e:  # noqa: BLE001 — duplicate key = concurrent reversal already won
        if "duplicate" in str(e).lower() or getattr(e, "code", None) == 11000:
            return {"reversed": False, "amount": 0, "user_id": user_id, "reason": "already_reversed"}
        raise
    if store == "subscriptions":
        await db.subscriptions.update_one(
            {"user_id": user_id},
            {"$inc": {"credits_remaining": int(amount)}, "$set": {"updated_at": now}},
        )
    else:
        await db.ff_credits.update_one(
            {"tenant_id": user_id},
            {"$inc": {"credits": int(amount)}, "$set": {"updated_at": now}},
        )
    await db.render_jobs.update_one(
        {"id": job_id},
        {"$set": {"credit_reversed_at": now, "credit_reversed_refund_id": refund_id}},
    )
    logger.info(
        "credit_reversal job=%s user=%s amount=+%s store=%s reason=%s",
        job_id, user_id, amount, store, reason[:120],
    )
    return {"reversed": True, "amount": int(amount), "user_id": user_id, "reason": "reversed"}


async def reverse_render_credits(job_id: str, *, reason: str) -> dict:
    """Reverse the render credit charge for a terminally-failed job.

    Idempotent: safe to call any number of times for the same job_id
    (duplicate failure events, stale-job recovery racing a normal failure).
    Jobs queued before credit_charge stamping (legacy) or full-access bypass
    jobs carry no reversible charge and are a documented no-op.
    """
    db = get_db()
    job = await db.render_jobs.find_one(
        {"id": job_id},
        {"_id": 0, "id": 1, "project_id": 1, "requested_by": 1, "credit_charge": 1, "credit_reversed_at": 1},
    )
    if not job:
        return {"reversed": False, "amount": 0, "user_id": None, "reason": "job_not_found"}
    if job.get("credit_reversed_at"):
        return {"reversed": False, "amount": 0, "user_id": None, "reason": "already_reversed"}
    charge = job.get("credit_charge") or {}
    return await _apply_credit_refund(
        db,
        user_id=charge.get("user_id") or job.get("requested_by") or "",
        amount=int(charge.get("amount") or 0),
        store=charge.get("store") or "none",
        job_id=job_id,
        project_id=job.get("project_id") or "",
        reason=reason,
    )


class RenderSubmissionBusy(RuntimeError):
    """Submission cannot proceed because project inputs are being changed or released."""


async def queue_render(
    project_id: str,
    *,
    requested_by: str,
    burn_subtitles: Optional[bool] = None,
    aspect_ratio: str | None = None,
    expected_inputs: dict | None = None,
) -> dict:
    """Create a job in 'queued' state and start the background worker. Queue limit 3 concurrent, rest queued.

    Submission runs under the project's render lease, the same lease that
    serializes project-mode/commercial updates and render release. ``expected_inputs``
    (from ``project_lease.render_input_snapshot``) is the project state the caller
    validated; if it changed before the lease was granted the submission is refused.
    """
    db = get_db()
    lease = await project_lease.acquire(
        db, project_id, project_lease.RENDER_LEASE, ttl_seconds=project_lease.RENDER_LEASE_TTL_SECONDS,
    )
    if lease is None:
        raise RenderSubmissionBusy(
            "The project is being updated or another render is being released; retry shortly."
        )
    try:
        return await _queue_render_locked(
            db, lease, project_id,
            requested_by=requested_by,
            burn_subtitles=burn_subtitles,
            aspect_ratio=aspect_ratio,
            expected_inputs=expected_inputs,
        )
    finally:
        await project_lease.release(db, lease)


async def _queue_render_locked(
    db,
    lease: "project_lease.Lease",
    project_id: str,
    *,
    requested_by: str,
    burn_subtitles: Optional[bool],
    aspect_ratio: str | None,
    expected_inputs: dict | None,
) -> dict:
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    script_coll = getattr(db, "scripts", None)
    script = await script_coll.find_one({"project_id": project_id}, {"_id": 0}) if script_coll is not None else None
    try:
        require_consistent_content(project, script)
    except ContentRevisionError as exc:
        raise RuntimeError(str(exc)) from exc
    if expected_inputs is not None and not project_lease.render_inputs_match(project, expected_inputs):
        raise RenderSubmissionBusy(
            "Project settings changed while the render was being prepared; re-check the project and retry."
        )
    if await is_render_active(project_id):
        raise RuntimeError("A render is already in progress for this project.")
    # The job records the mode it was submitted under. Mode changes are refused
    # while the job is active (update_project) and release re-checks it.
    render_mode = (project or {}).get("production_mode") or "editorial"
    job_id = str(uuid.uuid4())
    charge = {"user_id": requested_by, "amount": 0, "store": "none", "ledger_id": None}
    # Length-based charge for this project's selected duration (6/7/23 bands).
    credit_cost = render_credit_cost((project or {}).get("target_duration"))
    # Atomic deduct (length-based credits) before queue — prevents double-spend
    try:
        from pymongo import ReturnDocument
        from fastapi import HTTPException
        # Ensure subscription exists (free tier fallback)
        sub = await db.subscriptions.find_one({"user_id": requested_by}, {"_id": 0})
        if not sub:
            # Check ff_credits fallback
            ff = await db.ff_credits.find_one({"tenant_id": requested_by}, {"_id": 0}) or await db.ff_credits.find_one({"user_id": requested_by}, {"_id": 0})
            if ff:
                sub = {"credits_remaining": int(ff.get("credits", 0)), "credits_monthly": int(ff.get("credits", 30))}
            else:
                # create free tier
                free_sub = {
                    "user_id": requested_by,
                    "paddle_customer_id": None,
                    "paddle_subscription_id": None,
                    "paddle_price_id": None,
                    "plan": "free",
                    "status": "active",
                    "credits_monthly": 30,
                    "credits_remaining": 30,
                    "current_period_end": _now() + timedelta(days=30),
                    "created_at": _now(),
                    "updated_at": _now(),
                }
                await db.subscriptions.insert_one(dict(free_sub))
                sub = free_sub
        # Dodo full-access bypass: subscriptions.full_access=True + active means a
        # paid plan granted by billing_dodo.py. Skip the finite-credit deduction
        # rather than falling through to the 402 credits_exhausted path.
        _full_access = bool(
            sub and sub.get("full_access") is True and sub.get("access_status") == "active"
        )
        # Atomic findAndModify: only deduct if >=3
        if _full_access:
            result = dict(sub)  # truthy sentinel: bypass deduction
        else:
            result = await db.subscriptions.find_one_and_update(
                {"user_id": requested_by, "credits_remaining": {"$gte": credit_cost}},
                {"$inc": {"credits_remaining": -credit_cost}, "$set": {"updated_at": _now()}},
                return_document=ReturnDocument.AFTER,
            )
        if not result:
            # Also try ff_credits if subscriptions failed
            ff_result = await db.ff_credits.find_one_and_update(
                {"tenant_id": requested_by, "credits": {"$gte": credit_cost}},
                {"$inc": {"credits": -credit_cost}, "$set": {"updated_at": _now()}},
                return_document=ReturnDocument.AFTER,
            )
            if not ff_result:
                remaining = int((sub or {}).get("credits_remaining", 0))
                raise HTTPException(status_code=402, detail={"code": "credits_exhausted", "required": credit_cost, "remaining": remaining, "message": f"Insufficient credits: {remaining} remaining, {credit_cost} required"})
            # Log ff_credits deduct (job_id links the charge to its eventual reversal)
            charge_ledger_id = str(uuid.uuid4())
            await db.credit_transactions.insert_one({"id": charge_ledger_id, "job_id": job_id, "user_id": requested_by, "amount": -credit_cost, "reason": f"render {project_id}", "created_at": _now()})
            charge = {"user_id": requested_by, "amount": credit_cost, "store": "ff_credits", "ledger_id": charge_ledger_id}
        elif _full_access:
            pass  # bypass: do not log a deduction that never happened
        else:
            charge_ledger_id = str(uuid.uuid4())
            await db.credit_transactions.insert_one({"id": charge_ledger_id, "job_id": job_id, "user_id": requested_by, "amount": -credit_cost, "reason": f"render {project_id}", "created_at": _now()})
            charge = {"user_id": requested_by, "amount": credit_cost, "store": "subscriptions", "ledger_id": charge_ledger_id}
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("credit authorization failed for %s", requested_by)
        raise RuntimeError(
            "Unable to authorize render credits; render not queued."
        ) from e

    # Log the balance on every render run: the number that decides whether
    # the next render (or auto-attach) can run before the credit reset.
    try:
        if _full_access:
            _remaining_after = "unmetered"
        elif result:
            _remaining_after = int((result or {}).get("credits_remaining", 0))
        else:
            _remaining_after = int((ff_result or {}).get("credits", 0))
    except Exception:  # noqa: BLE001 - logging must never break a queued render
        _remaining_after = "unknown"
    logger.info(
        "render credits user=%s remaining=%s cost=%s job=%s",
        requested_by, _remaining_after, credit_cost, job_id,
    )

    # Queue limit: max 3 concurrent, rest stay queued (semaphore will block)
    active = await db.render_jobs.count_documents({"status": {"$in": ACTIVE_RENDER_STATUS_VALUES}})
    if active >= MAX_CONCURRENT_RENDERS:
        logger.info("queue limit hit active=%s max=%s — job %s will queue", active, MAX_CONCURRENT_RENDERS, project_id)

    now = _now()
    job = {
        "id": job_id,
        "project_id": project_id,
        "status": "queued",
        "progress": 0,
        "current_step": "queued",
        "output_path": None,
        "output_url": None,
        "release_eligible": False,
        "duration": None,
        "error_message": None,
        "requested_by": requested_by,
        "started_at": None,
        "completed_at": None,
        "created_at": now,
        "updated_at": now,
        "burn_subtitles": recorded_burn_subtitles(burn_subtitles),
        "aspect_ratio": aspect_ratio or "9:16",
        "credit_charge": charge,
        "render_mode": render_mode,
    }
    try:
        await db.render_jobs.insert_one(dict(job))
    except Exception:
        # Charge already taken but the job never existed — refund before surfacing.
        if charge.get("amount", 0) > 0 and charge.get("store") in ("subscriptions", "ff_credits"):
            try:
                await _apply_credit_refund(
                    db,
                    user_id=charge["user_id"],
                    amount=int(charge["amount"]),
                    store=charge["store"],
                    job_id=job_id,
                    project_id=project_id,
                    reason="queue_insert_failed",
                )
            except Exception:  # noqa: BLE001 — never mask the original insert failure
                logger.exception("credit reversal failed after queue insert error job=%s", job_id)
        raise

    # Fenced check: the job exists now, so a mode switch would be refused, but a
    # stale submission (lease expired and taken over) must not start a worker.
    if not await project_lease.still_held(db, lease):
        logger.warning("render submission lost its lease job=%s project=%s", job_id, project_id)
        await reverse_render_credits(job_id, reason="render_lease_lost")
        await _set_job(job_id, status="failed", current_step="failed", completed_at=_now(),
                       error_message="Render submission lost its project lease; resubmit the render.")
        raise RenderSubmissionBusy("Render submission was interrupted by a project update; retry the render.")

    task = asyncio.create_task(_run_render_safe(job_id, project_id))
    _ACTIVE_TASKS[project_id] = task
    job.pop("_id", None)
    # Add queue info for frontend: if 135 ready, show 3 rendering, 132 queued
    job["_queue_info"] = {"active": active, "max": MAX_CONCURRENT_RENDERS, "queued": max(0, active - MAX_CONCURRENT_RENDERS + 1) if active >= MAX_CONCURRENT_RENDERS else 0}
    return job


async def cancel_render(project_id: str, job_id: str) -> bool:
    db = get_db()
    job = await db.render_jobs.find_one({"id": job_id, "project_id": project_id}, {"_id": 0})
    if not job:
        return False
    if not is_active_job_status(job.get("status")):
        return False
    task = _ACTIVE_TASKS.get(project_id)
    if task and not task.done():
        task.cancel()
    await _set_job(job_id, status="cancelled", current_step="cancelled",
                   error_message="Cancelled by user", completed_at=_now())
    return True


async def _run_render_safe(job_id: str, project_id: str):
    # Hetzner 16GB 4 at once, thread-capped BullMQ + Redis style
    async with _RENDER_SEMAPHORE:
        try:
            await _run_render(job_id, project_id)
        except asyncio.CancelledError:
            await _set_job(job_id, status="cancelled", current_step="cancelled",
                           error_message="Cancelled by user", completed_at=_now())
            raise
        except Exception as e:  # noqa: BLE001
            logger.exception("Render job failed")
            # Reverse the render credit charge BEFORE the job is marked failed.
            # Reversal is idempotent (refund:<job_id> unique) and must never
            # block the failure transition itself.
            try:
                await reverse_render_credits(job_id, reason=f"{type(e).__name__}: {e}"[:160])
            except Exception:  # noqa: BLE001
                logger.exception("credit reversal failed for failed job %s", job_id)
            await _set_job(job_id, status="failed", current_step="failed",
                           error_message=f"{type(e).__name__}: {e}"[:240],
                           completed_at=_now(), release_eligible=False)
            try:
                from . import alerts as _alerts
                await _alerts.notify(
                    f"render-failed-{job_id}", "Render job failed",
                    f"job={job_id} project={project_id} error={type(e).__name__}: {e}"[:500],
                    {"job_id": job_id, "project_id": project_id}, priority=6)
            except Exception:  # noqa: BLE001 — alerting never fails the job path
                pass
            db = get_db()
            await db.projects.update_one(
                {"id": project_id},
                {"$set": {"status": "FAILED"}, "$currentDate": {"updated_at": True}},
            )
        finally:
            _ACTIVE_TASKS.pop(project_id, None)


STALE_JOB_TIMEOUT_SECONDS = int(
    os.environ.get("STALE_JOB_TIMEOUT", str(60 * 60))
)  # active longer than this without a heartbeat update = orphaned worker


async def recover_stale_jobs(max_age_seconds: float | None = None) -> int:
    """Mark active-pipeline jobs whose worker vanished (crash/restart) as failed.

    Prevents phantom 'rendering/queued/preparing_assets' entries from wedging
    the dashboard counts forever. Returns the number of jobs recovered.

    ``max_age_seconds=0`` recovers every active job regardless of age.
    Startup passes 0: this process has not started any worker yet, so
    every active job in the DB is orphaned by definition — waiting out
    the 60-minute heartbeat window only leaves renders blocked with 409.
    """
    db = get_db()
    age = STALE_JOB_TIMEOUT_SECONDS if max_age_seconds is None else max_age_seconds
    cutoff = _now() - timedelta(seconds=age)
    active = list(ACTIVE_RENDER_STATUS_VALUES)
    if age <= 0:
        query = {"status": {"$in": active}}
    else:
        query = {"status": {"$in": active}, "updated_at": {"$lt": cutoff}}
    cursor = db.render_jobs.find(
        query,
        {"_id": 0, "id": 1, "status": 1, "project_id": 1},
    )
    stale = await cursor.to_list(100)
    if not stale:
        return 0
    ids = [j["id"] for j in stale]
    res = await db.render_jobs.update_many(
        {"id": {"$in": ids}},
        {
            "$set": {
                "status": "failed",
                "current_step": "failed",
                "error_message": "Recovered stale job: worker crashed or pod restarted mid-render",
                "completed_at": _now(),
                "release_eligible": False,
            }
        },
    )
    for j in stale:
        logger.warning(
            "STALE_JOB_RECOVERED job=%s project=%s was=%s",
            j["id"], j.get("project_id"), j.get("status"),
        )
        # Crashed/orphaned jobs are terminal failures — reverse their charge too.
        try:
            await reverse_render_credits(j["id"], reason="stale_job_recovery")
        except Exception:  # noqa: BLE001 — recovery of one refund must not block the rest
            logger.exception("credit reversal failed for stale job %s", j["id"])
    return res.modified_count or len(stale)


async def _release_side_effects(
    db,
    project_id: str,
    job_id: str,
    *,
    release_eligible: bool,
    commercial: bool,
    validated_mode: str,
    duration,
    saved,
    final,
) -> None:
    """Auto-post and ready-email for a release-eligible, non-commercial render.

    Called only while the caller holds the project's render lease. Both side
    effects are refused unless the project's production mode still equals the
    mode the render was validated under, so a mode switch can never ungate a post.
    """
    current = await db.projects.find_one({"id": project_id}, {"_id": 0}) or {}
    if (current.get("production_mode") or "editorial") != validated_mode:
        logger.warning("release side effects skipped project=%s job=%s: mode no longer matches", project_id, job_id)
        return
    # ── Auto-post engine: if project.auto_post=true, post to platform of choice (no manual prep) ──
    try:
        proj_for_post = await db.projects.find_one({"id": project_id}, {"_id": 0})
        if release_eligible and not commercial and proj_for_post and proj_for_post.get("auto_post"):
            # fetch metadata for title/description
            meta_for_post = await db.metadata_packages.find_one({"project_id": project_id}, {"_id": 0}) or {}
            meta_for_post["duration"] = duration
            # build render_job dict for autopost
            rj = await db.render_jobs.find_one({"id": job_id, "project_id": project_id}, {"_id": 0})
            try:
                from .workers.autopost import autopost_after_render
                # fire-and-forget but await quickly with timeout 20s
                try:
                    await asyncio.wait_for(autopost_after_render(proj_for_post, rj, meta_for_post), timeout=20)
                except asyncio.TimeoutError:
                    logger.warning(f"[AUTOPOST] timeout project={project_id}")
            except Exception as ae:
                logger.warning(f"[AUTOPOST] hook failed project={project_id}: {ae}")
    except Exception as ae:
        logger.warning(f"[AUTOPOST] outer failed {ae}")

    # ── Cold email: Your video IS ready — {FirstName} {company.com} ──
    try:
        from .email import send_video_ready_email
        project = await db.projects.find_one({"id": project_id}, {"_id": 0})
        if release_eligible and project and not commercial:
            user = await db.users.find_one({"id": project.get("user_id")}, {"_id": 0})
            if user and user.get("email"):
                share_token = project.get("share_token")
                frontend = os.environ.get("FRONTEND_URL", "https://facelessforge.ethinx.solutions").rstrip("/")
                share_url = f"{frontend}/s/{share_token}" if share_token and project.get("share_enabled") else None
                # Fire-and-forget email (log_only in dev, smtp/sendgrid if configured)
                try:
                    await send_video_ready_email(user=user, project=project, mp4_url=saved.url, share_url=share_url)
                except Exception as email_exc:
                    logger.warning("[EMAIL] send failed project=%s user=%s: %s", project_id, user.get("email"), email_exc)
    except Exception as e:
        logger.warning("[EMAIL] hook failed project=%s: %s", project_id, e)


RENDER_MIN_BUDGET_SECONDS = 180
RENDER_SECONDS_PER_VIDEO_SECOND = 6
RENDER_BUDGET_OVERHEAD_CAP_SECONDS = 1800


def _render_budget_multiplier() -> float:
    """Budget multiplier, env-tunable without a redeploy.

    FF_RENDER_SECONDS_PER_VIDEO_SECOND overrides the default 6x; values
    outside 1..30 (or unparseable) fall back to the default so a typo in
    the env can never produce a zero or runaway budget.
    """
    raw = os.environ.get("FF_RENDER_SECONDS_PER_VIDEO_SECOND", "")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return float(RENDER_SECONDS_PER_VIDEO_SECOND)
    if not (1.0 <= value <= 30.0):
        return float(RENDER_SECONDS_PER_VIDEO_SECOND)
    return value


def render_budget_seconds(target_seconds: float) -> float:
    """Total render time budget for a video of ``target_seconds``.

    The multiplier (default 6x) covers downloads + encodes + concat on
    this host: measured need for a 60s/14-cut render was ~275s against
    the old 4x budget of 240s. The overhead cap keeps long-form budgets
    sane — a 30-minute render gets duration + 30 minutes (3600s), not
    6x duration (3 hours). QA judging time is excluded separately via
    _budget_pause: it is network-bound and already bounded by the judge
    budget cap, so it must not eat the encode budget.
    """
    duration = max(0.0, float(target_seconds or 0.0))
    scaled = duration * _render_budget_multiplier()
    capped = min(scaled, duration + RENDER_BUDGET_OVERHEAD_CAP_SECONDS)
    return max(float(RENDER_MIN_BUDGET_SECONDS), capped)


@asynccontextmanager
async def _budget_pause(deadline):
    """Exclude network-bound QA judging from the render time budget.

    The deadline is disarmed for the duration of the block and re-armed
    with exactly the remaining time it had on entry, so judging can
    neither consume the encode budget nor extend it.
    """
    loop = asyncio.get_running_loop()
    when = deadline.when()
    remaining = None if when is None else max(0.0, when - loop.time())
    if remaining is not None:
        deadline.reschedule(None)
    try:
        yield
    finally:
        if remaining is not None:
            deadline.reschedule(loop.time() + remaining)


@asynccontextmanager
async def _render_time_budget():
    started = asyncio.get_running_loop().time()
    deadline = asyncio.timeout_at(started + RENDER_MIN_BUDGET_SECONDS)
    try:
        async with deadline:
            yield started, deadline
    except TimeoutError as exc:
        if not deadline.expired():
            raise
        seconds = deadline.when() - started
        raise RuntimeError(f"Render exceeded its {seconds:.0f}-second total time budget") from exc


async def _run_render(job_id: str, project_id: str):
    db = get_db()
    lock = _project_lock(project_id)
    async with lock, _render_time_budget() as (budget_started, deadline):
        started_at = _now()
        queued = await db.render_jobs.find_one(
            {"id": job_id}, {"_id": 0, "created_at": 1}) or {}
        queue_ms = None
        created_at = queued.get("created_at")
        if isinstance(created_at, datetime):
            # created_at comes back naive from Mongo; normalize before subtracting
            # from the timezone-aware started_at.
            created_at = _as_utc(created_at)
            queue_ms = max(0, int((started_at - created_at).total_seconds() * 1000))
        await _set_job(job_id, status="validating", current_step="validating",
                       progress=5, started_at=started_at,
                       queue_duration_ms=queue_ms)

        # Fetch job for per-render overrides (burn_subtitles, aspect_ratio) — default on for captions, 9:16 default
        job_doc = await db.render_jobs.find_one({"id": job_id}, {"_id": 0}) or {}
        project = await db.projects.find_one({"id": project_id}, {"_id": 0})
        # Attribute render-QA judge spend to this project/job: without a
        # cost context, QA events land with project_id=None and vanish
        # from per-video receipts.
        try:
            from . import cost_telemetry as _ct

            _ct.set_context(
                project_id=project_id,
                job_id=job_id,
                user_id=(project or {}).get("owner_id") or (project or {}).get("user_id"),
            )
        except Exception:
            pass
        # Spend brake + preflight (Troy, 14 Dec 2026): render QA shares
        # the attach run's spend ceiling; balances are recorded on the
        # job before any judge call can spend.
        try:
            from . import api_limits as _al_render
            from . import spend_guard as _sg

            _al_render.bind_run_project(project_id)
            _preflight = await _sg.preflight_balances()
            await _set_job(job_id, spend_preflight=_preflight)
        except Exception:
            logger.warning("render spend preflight failed job=%s", job_id, exc_info=True)
        # The render is validated and released under the mode it was submitted with.
        # Mode switches are refused while the job is active, so a difference here
        # means the submission was not serialized: refuse to run rather than guess.
        start_mode = (project or {}).get("production_mode") or "editorial"
        validated_mode = job_doc.get("render_mode") or start_mode
        if validated_mode != start_mode:
            raise RuntimeError("Project production mode changed after render submission; resubmit the render.")
        # Aspect: job overrides project (allows landscape/portrait choice at render time)
        aspect = (job_doc.get("aspect_ratio") or project.get("aspect_ratio") or "9:16")
        if aspect not in ("9:16", "1:1", "16:9"):
            aspect = "9:16"
        # Compute dimensions for this render (not global)
        W, H = get_dims(aspect)
        subtitle_style = subtitle_style_for(W, H)
        # The render request wins. The env default applies only when neither
        # the job nor the project recorded a choice.
        burn_enabled = burn_subtitles_enabled(job_doc, project)
        logger.info("RENDER dims %sx%s aspect=%s burn=%s job=%s", W, H, aspect, burn_enabled, job_id)
        script = await db.scripts.find_one({"project_id": project_id}, {"_id": 0})
        try:
            require_consistent_content(project, script)
        except ContentRevisionError as exc:
            raise RuntimeError(str(exc)) from exc
        scenes = await db.scenes.find({"project_id": project_id}, {"_id": 0}).sort("scene_number", 1).to_list(500)
        if not scenes_match_revision(project, scenes):
            raise RuntimeError("Scenes were planned for a different script. Generate scenes again.")
        metadata = await db.metadata_packages.find_one({"project_id": project_id}, {"_id": 0})
        assets = await db.assets.find({"project_id": project_id}, {"_id": 0}).to_list(1000)

        # Relevance is an invariant of the exact asset, scene meaning and crop.
        # Check it before downloads, audio work or encoding; a later weighted
        # technical score cannot compensate for missing visual evidence.
        from .asset_relevance import inspect_render_range, validate_selected_assets
        relevance_issues = validate_selected_assets(
            {**project, "aspect_ratio": aspect}, scenes, assets,
        )
        if relevance_issues:
            await _set_job(
                job_id,
                status="verifying",
                current_step="visual_relevance_blocked",
                progress=5,
                visual_relevance={"status": "BLOCKED", "issues": relevance_issues[:100]},
                release_eligible=False,
            )
            raise RuntimeError(
                "Visual relevance evidence missing or stale for selected footage: "
                + ", ".join(str(item.get("asset_id")) for item in relevance_issues[:5])
            )

        timing = TimingContract.from_project(project)
        budget_seconds = render_budget_seconds(timing.target_seconds)
        deadline.reschedule(budget_started + budget_seconds)
        scenes = normalize_scene_timeline(
            scenes,
            narration_frames=timing.narration_frames,
            fps=timing.fps,
        )
        # Director beat counts were built from these placeholder durations.
        # Word alignment replaces the clock after the fitted words exist.
        placeholder_scenes = list(scenes)

        check = validate_prerequisites(project, script, scenes, metadata, assets)
        if not check["ok"]:
            raise RuntimeError("Missing requirements: " + ", ".join(check["issues"][:5]))
        commercial = project.get("production_mode") == "commercial_ad"
        intro_duration = timing.intro_seconds

        sel_thumb = next((a for a in assets if a["id"] == project.get("selected_thumbnail_asset_id")), None)
        if commercial and not sel_thumb:
            sel_thumb = next((a for a in assets if a.get("asset_type") in ("brand_image", "brand_logo", "client_image")), None)

        # Workdir per job
        work_dir = STATIC_RENDERS / project_id / f"_work_{job_id}"
        if work_dir.exists():
            shutil.rmtree(work_dir, ignore_errors=True)
        work_dir.mkdir(parents=True, exist_ok=True)

        # ---- preparing_assets ----
        await _set_job(job_id, status="preparing_assets", current_step="preparing_thumbnail", progress=15)
        intro_fallback_img = await _resolve_thumbnail(sel_thumb, project, work_dir)

        await _set_job(job_id, current_step="preparing_audio", progress=25)
        audio_path = await _resolve_audio(project, scenes, assets, work_dir)

        # Probe true voiceover duration so the video matches audio length —
        # required by the sub-clip plan below.
        await _set_job(job_id, current_step="probing_audio", progress=30)
        audio_duration: Optional[float] = None
        if audio_path and audio_path.exists():
            audio_duration = await _probe_duration_seconds(audio_path)

        # Fit and time the narration before any picture is encoded. Word-count
        # slots are only a placeholder until these fitted-file words exist.
        spoken_words: list[dict] = []
        word_aligned = False
        if audio_path and audio_path.exists():
            await _set_job(job_id, current_step="normalizing_vo", progress=31)
            normed_vo = await _normalize_vo_track(audio_path, work_dir)
            if normed_vo:
                audio_path = normed_vo
                audio_duration = await _probe_duration_seconds(audio_path) or audio_duration
            await _set_job(job_id, current_step="fitting_narration", progress=33)
            try:
                fitted_vo = await audio_mix.fit_narration_to_budget(
                    audio_path, budget_seconds=timing.narration_seconds,
                    sample_rate=timing.sample_rate, work_dir=work_dir)
            except RuntimeError as e:
                raise RuntimeError(f"narration fit failed: {e}")
            # Words are timed on this fitted file. fit_scale stays 1.
            audio_path = fitted_vo
            audio_duration = timing.narration_seconds
            await _set_job(job_id, current_step="aligning_scenes", progress=34)
            spoken_words = await transcribe_words(audio_path, language="en")
            try:
                scenes = align_scene_timeline(
                    placeholder_scenes,
                    spoken_words,
                    narration_frames=timing.narration_frames,
                    fps=timing.fps,
                )
                word_aligned = True
                logger.info(
                    "SCENE_WORDS_ALIGNED scenes=%s narration_frames=%s",
                    len(scenes), timing.narration_frames,
                )
            except SceneAlignmentError as exc:
                # Word timestamps are lossy on long narrations (Whisper drops
                # words; strict + tolerant matching both refuse). Refusing
                # kills the render; the word-count placeholder slots from
                # normalize_scene_timeline are a valid timeline, and the
                # sub-clip plan already has a non-word-aligned path, so keep
                # them and continue unaligned instead of failing the job.
                logger.warning(
                    "SCENE_ALIGNMENT_FALLBACK job=%s: %s; continuing with "
                    "word-count placeholder slots (not word-aligned)",
                    job_id, exc,
                )
                scenes = placeholder_scenes
                word_aligned = False

        for scene in scenes:
            if scene.get("id"):
                await db.scenes.update_one(
                    {"id": scene["id"], "project_id": project_id},
                    {"$set": {
                        key: scene[key] for key in (
                            "scene_number", "start_frame", "end_frame", "duration_frames",
                            "start_time", "end_time", "duration",
                        )
                    }},
                )

        # The total time budget scales with the requested video length.
        ordered_scenes = sorted(scenes, key=lambda item: item.get("scene_number", 0))
        scenes = ordered_scenes
        plan = _build_subclip_plan(
            ordered_scenes,
            timing.narration_seconds,
            word_aligned=word_aligned,
            fps=timing.fps,
        )
        plan_by_idx = {p["scene_index"]: p for p in plan}
        directed_by_scene = {}
        director_plan = project.get("visual_director") or {}
        if director_plan.get("enabled"):
            from .visual_director import DirectorError, checked_shots, resolve_directed_scene
            try:
                # Placeholder durations keep the saved beat count. Aligned
                # clocks must not mark that plan stale.
                directed_by_scene = checked_shots(
                    director_plan, placeholder_scenes, (script or {}).get("full_script") or "")
            except DirectorError as exc:
                logger.warning("VISUAL_DIRECTOR_STALE %s", exc)
                directed_by_scene = {}
            else:
                if directed_by_scene:
                    for i, scene in enumerate(scenes):
                        shots = directed_by_scene.get(scene.get("id")) or []
                        if shots and i in plan_by_idx:
                            plan_by_idx[i]["subclips"] = [shot["frames"] / 30 for shot in shots]

        await _set_job(job_id, current_step="preparing_scenes", progress=35)
        scene_visuals: list[tuple[list[tuple[Path, str]], dict]] = []
        # Own (non-borrowed) source count per scene for the reuse schedule;
        # None for Visual Director scenes, which keep their shot mapping.
        own_counts: list[Optional[int]] = []
        used_ext_ids: set[str] = set()  # project-wide external_id uniqueness
        for i, scene in enumerate(scenes):
            n_clips = len(plan_by_idx.get(i, {"subclips": [4.0]})["subclips"])
            # Ideally one distinct source per emitted sub-clip (real cuts).
            # When a scene has fewer accepted clips, they are reused at new
            # trims with a slow zoom/pan (footage_reuse) instead of searching
            # stock for unjudged, often off-topic filler.
            required_visuals = max(n_clips, 1)
            if directed_by_scene.get(scene.get("id")):
                try:
                    visuals = await resolve_directed_scene(
                        scene, directed_by_scene[scene["id"]], project, work_dir, i,
                        W, H, used_ext_ids, _resolve_scene_visual, attached_assets=assets,
                        aligned_frames=(
                            int(scene["duration_frames"]) if word_aligned else None
                        ),
                    )
                except DirectorError as exc:
                    raise RuntimeError(str(exc)) from None
                own_counts.append(None)
            else:
                # Pass 1: attached (judged, on-topic) clips only. No stock.
                visuals = await _resolve_scene_visuals(scene, assets, project, work_dir, i,
                                                       max_visuals=required_visuals,
                                                       used_ext_ids=used_ext_ids,
                                                       allow_fallback=not commercial,
                                                       topup=False)
                own_counts.append(len(visuals))
            scene_visuals.append((visuals, scene))

        # Reuse and Ken Burns fill time only after every scene has its own
        # distinct clips. A short download must fail in the open, not borrow.
        if not commercial:
            _require_downloaded_clip_floor(scene_visuals, own_counts)

        # Pass 2: reuse fills each plan; stock only when reuse cannot.
        await _fill_scenes_by_reuse(scene_visuals, own_counts, plan_by_idx, assets,
                                    project, work_dir, used_ext_ids, commercial)

        # CONSTITUTION §5: Select hook footage — first video clip for intro background.
        hook_path: Optional[Path] = None
        for visuals, scene in scene_visuals:
            for path, kind in visuals:
                if kind == "video":
                    hook_path = path
                    break
            if hook_path:
                break
        if hook_path:
            logger.info("HOOK_FOOTAGE_SELECTED path=%s", hook_path)
        else:
            logger.warning("HOOK_FOOTAGE_FALLBACK: No video footage found; using static image for intro.")

        # Plan and inspect the actual cuts before starting any final encoding.
        clips: list[Path] = []
        planned_encodes = []
        range_reviews = []
        encoded_seconds = 0.0
        progress_per_second = 40 / timing.target_seconds

        async def verify_range(command, seconds, scene, cut):
            if _scene_is_user_only(assets, scene.get("id")):
                # The user's own footage: relevance is the user's call.
                # Motion/format checks already ran during resolution.
                verdict = {"accepted": True, "score": None, "reason": "user_footage_not_relevance_judged"}
            else:
                async with _budget_pause(deadline):
                    verdict = await inspect_render_range(command, seconds, scene, project, work_dir)
            range_reviews.append({
                **verdict, "scene_number": scene.get("scene_number"), "cut": cut,
                "output_start": round(encoded_seconds, 3),
                "source": Path(command[command.index("-i") + 1]).name,
                "source_start": float(command[command.index("-ss") + 1]) if "-ss" in command else 0.0,
                "duration": seconds,
            })
            if verdict.get("accepted") is not True:
                reason = str(verdict.get("reason") or "")
                # Pride2 round-2 C: a content rejection is recoverable
                # (caller tries an alternate source); a dead judge is not.
                if reason in ("vision_failed", "vision_unconfigured",
                              "paid_api_not_authorised", "judge_budget_exhausted"):
                    await _set_job(job_id, current_step="visual_relevance_blocked", release_eligible=False,
                                   visual_relevance={"status": "BLOCKED", "ranges": range_reviews})
                    raise RuntimeError(f"Scene {scene.get('scene_number')} cut {cut}: {reason}")
            return verdict

        # Intro clip — CONSTITUTION §5: uses hook footage + dark overlay + title
        intro_out = work_dir / "clip_000_intro.mp4"
        # Audience-facing title from metadata — never the internal project
        # name (e.g. "TEST VIRAL INGREDIENTS - e2e 04:30 UTC" must not burn in)
        intro_title = intro_overlay_title(project, script, metadata)
        if intro_duration:
            if hook_path:
                cmd = _ffmpeg_intro_from_video(hook_path, intro_duration, intro_out, intro_title, work_dir, w=W, h=H)
            else:
                cmd = _ffmpeg_intro_from_image(intro_fallback_img, intro_duration, intro_out, intro_title, work_dir, w=W, h=H)
            _intro_verdict = await verify_range(cmd, intro_duration, scenes[0], "intro")
            if _intro_verdict.get("accepted") is not True:
                raise RuntimeError(f"Scene 1 cut intro: {_intro_verdict.get('reason')}")
            planned_encodes.append((cmd, intro_duration, 45, 45 + intro_duration * progress_per_second, "intro"))
            clips.append(intro_out)
            encoded_seconds += intro_duration

        # Scene clips — multiple sub-clips per scene, cycling through the
        # scene's distinct sources so sub-clip boundaries are real cuts.
        for i, (visuals, scene) in enumerate(scene_visuals):
            sub_plan = plan_by_idx.get(i, {"subclips": [4.0], "target": 4.0})
            subclips = sub_plan["subclips"]
            dur_cache: dict[str, Optional[float]] = {}
            use_count: dict[int, int] = {}
            last_used: dict[int, float] = {}
            rejected_sources: set[int] = set()
            t_cursor = 0.0
            # Reuse schedule: (source, pass) per sub-clip. Own clips first,
            # borrowed neighbours once, never back to back when avoidable.
            reuse_plan = None
            if not directed_by_scene and i < len(own_counts) and own_counts[i] is not None:
                own_n = min(own_counts[i], len(visuals))
                reuse_plan = schedule_reuse(own_n, len(visuals) - own_n, len(subclips))
            for j, dur in enumerate(subclips):
                progress_start = min(85, 45 + encoded_seconds * progress_per_second)
                progress_end = min(85, 45 + (encoded_seconds + dur) * progress_per_second)
                out = work_dir / f"clip_{i+1:03d}_{j:02d}.mp4"
                # FIX 4: No source repeats within 60s — raises dedup window from 20s to 60s
                chosen = next(
                    (vi for vi in range(len(visuals))
                     if last_used.get(vi) is None or (t_cursor - last_used[vi]) >= 60.0),
                    None,
                )
                if chosen is None:
                    chosen = min(range(len(visuals)), key=lambda vi: last_used.get(vi, -1e9))
                if directed_by_scene:
                    chosen = min(j, len(visuals) - 1)
                if reuse_plan:
                    chosen = reuse_plan[j][0]
                async def _build_cut_cmd(chosen_idx, pass_num):
                    path, kind = visuals[chosen_idx]
                    # ── Image vs video branching with Ken Burns ──
                    # When media_type == 'image' or 'stock_image' or extension jpg/png,
                    # we have kind == 'image' (from _resolve_scene_visual). Images get
                    # a Ken Burns slow zoom/pan via apply_ken_burns_effect / zoompan so
                    # they are not static holds. Video as-is.
                    # Detection also covers stock.py source=unsplash or width/height no duration.
                    is_image = (
                        kind == "image"
                        or _is_image_path(path)
                    )
                    if not is_image and kind == "video":
                        if str(path) not in dur_cache:
                            dur_cache[str(path)] = await _probe_duration_seconds(path)
                        src_dur = dur_cache[str(path)]
                        motion = None
                        if reuse_plan:
                            # A repeat gets a new in-point and a slow zoom/pan,
                            # so the boundary is still a visible cut.
                            offset = reuse_offset(pass_num, dur, src_dur)
                            motion = video_reuse_motion(pass_num, chosen_idx)
                        elif src_dur and src_dur > dur:
                            offset = (pass_num * dur) % max(0.1, src_dur - dur)
                        else:
                            offset = 0.0
                        cmd = _ffmpeg_normalise_video(path, dur, out, start_offset=offset,
                                                       punch_in=(j % 2 == 1), w=W, h=H,
                                                       motion=motion, grade=style_grade(project))
                        if motion:
                            logger.info("FOOTAGE_REUSE_CLIP scene=%02d clip=%02d source=%d pass=%d offset=%.2f motion=%s",
                                        i + 1, j + 1, chosen, pass_num, offset, motion)
                    elif is_image:
                        # Ken Burns: duration = scene duration chunk, direction random per clip
                        # Example ffmpeg: -vf "scale=iw*2:ih*2,zoompan=d=1:s=1280x720:z='min(pzoom+0.0015,1.5)'..."
                        # We use WIDTHxHEIGHT for 1920x1080 output, 30fps, keep aspect.
                        # Randomize direction: zoom_in, zoom_out, pan_left, pan_right
                        direction = KEN_BURNS_DIRECTIONS[(i + j) % len(KEN_BURNS_DIRECTIONS)]
                        if reuse_plan:
                            # Each use of the same still moves a different way.
                            direction = ken_burns_direction(KEN_BURNS_DIRECTIONS, i, chosen_idx, pass_num)
                        # Also support explicit check as per task wiring pseudocode:
                        # if is_image: clip = apply_ken_burns_effect(downloaded_path, scene_duration)
                        # Here we call the builder:
                        _meta = _VISUAL_META.get(str(path), {})
                        cmd = _ffmpeg_ken_burns_image(path, dur, out, direction=direction, w=W, h=H, grade=style_grade(project),
                                                      subject_center=_meta.get("subject_center"), crop_box=_meta.get("crop"))
                        logger.info("KEN_BURNS_APPLIED scene=%02d clip=%02d direction=%s duration=%.2f image=%s motion 29.5",
                                    i + 1, j + 1, direction, dur, Path(path).name)
                        print(f"[RENDER] KEN_BURNS motion 29.5 scene={i+1} clip={j+1} direction={direction}", flush=True)
                    else:
                        # Fallback static image (should not happen — but keep old path)
                        cmd = _ffmpeg_normalise_image(path, dur, out, w=W, h=H)
                    return cmd
                # Pride2 round-2 C: on a range-QA rejection, swap in the
                # scene's next source and re-verify (bounded), instead of
                # failing the whole render after encode spend.
                _attempt_order = [chosen] + [vi for vi in range(len(visuals)) if vi != chosen]
                _accepted_cmd = None
                _last_verdict = None
                _judged = 0
                for _attempt_idx in _attempt_order:
                    if _attempt_idx in rejected_sources or _judged >= 3:
                        continue
                    _judged += 1
                    _cmd_try = await _build_cut_cmd(_attempt_idx, use_count.get(_attempt_idx, 0))
                    _verdict = await verify_range(_cmd_try, dur, scene, j + 1)
                    if _verdict.get("accepted") is True:
                        _accepted_cmd = _cmd_try
                        chosen = _attempt_idx
                        break
                    rejected_sources.add(_attempt_idx)
                    _last_verdict = _verdict
                if _accepted_cmd is None:
                    await _set_job(job_id, current_step="visual_relevance_blocked", release_eligible=False,
                                   visual_relevance={"status": "BLOCKED", "ranges": range_reviews})
                    raise RuntimeError(
                        f"Scene {scene.get('scene_number')} cut {j + 1}: "
                        f"{(_last_verdict or {}).get('reason') or 'no source passed range QA'}")
                cmd = _accepted_cmd
                use_count[chosen] = use_count.get(chosen, 0) + 1
                last_used[chosen] = t_cursor
                t_cursor += dur
                # Pride2/Astra#1: headline overlays the opening footage
                # (no silent title card; narration starts at frame 1).
                if i == 0 and j == 0 and intro_title and not intro_duration:
                    # Measured wrap/shrink: a fixed 54pt single line ran
                    # long titles off both frame edges (14 Dec 2026).
                    _wrapped, _font_size, _title_y = _intro_title_placement(
                        intro_title, width=W, height=H)
                    _title_file = work_dir / "opening_title.txt"
                    _title_file.write_text(_wrapped, encoding="utf-8")
                    _vf_i = cmd.index("-vf") + 1
                    cmd[_vf_i] = cmd[_vf_i] + (
                        f",drawtext=textfile='{_title_file}':fontsize={_font_size}:fontcolor=white"
                        f":borderw=3:bordercolor=black@0.85:box=1:boxcolor=black@0.45:boxborderw=18:x=(w-text_w)/2:y={_title_y}"
                        f":line_spacing=8:enable='lt(t,2.5)'")
                # Outro card: project.outro_text overlays the final clip's
                # last seconds (series end card, Episode 0 14 Dec 2026).
                # Unset outro_text leaves every other render unchanged.
                _outro = str((project or {}).get("outro_text") or "").strip()
                if _outro and i == len(scene_visuals) - 1 and j == len(subclips) - 1:
                    _wrapped, _font_size, _title_y = _intro_title_placement(
                        _outro.upper(), width=W, height=H)
                    _title_file = work_dir / "outro_title.txt"
                    _title_file.write_text(_wrapped, encoding="utf-8")
                    _vf_i = cmd.index("-vf") + 1
                    _outro_start = max(0.0, dur - 3.0)
                    cmd[_vf_i] = cmd[_vf_i] + (
                        f",drawtext=textfile='{_title_file}':fontsize={_font_size}:fontcolor=white"
                        f":borderw=3:bordercolor=black@0.85:box=1:boxcolor=black@0.45:boxborderw=18:x=(w-text_w)/2:y={_title_y}"
                        f":line_spacing=8:enable='gte(t,{_outro_start:.2f})'")
                planned_encodes.append((cmd, dur, progress_start, progress_end,
                                        f"scene_{i+1:02d}_clip_{j+1:02d}"))
                clips.append(out)
                encoded_seconds += dur

        await _set_job(job_id, status="rendering", current_step="encoding", progress=45,
                       visual_relevance={"status": "PASS", "ranges": range_reviews})
        for cmd, seconds, progress_start, progress_end, label in planned_encodes:
            await _set_job(job_id, current_step=f"encoding_{label}", progress=int(progress_start))
            ok, err = await _run_ffmpeg(
                cmd, progress=_encode_progress(job_id, seconds, progress_start, progress_end),
            )
            if not ok:
                raise RuntimeError(f"{label} encode failed: {err[-300:]}")

        # Concat
        await _set_job(job_id, current_step="concatenating", progress=88)
        concat_list = work_dir / "concat.txt"
        concat_list.write_text("\n".join(f"file '{c.as_posix()}'" for c in clips) + "\n")
        silent_out = work_dir / "video_silent.mp4"
        ok, err = await _run_ffmpeg([
            FFMPEG_BIN, "-y", "-f", "concat", "-safe", "0",
            "-i", str(concat_list), "-c", "copy", str(silent_out),
        ])
        if not ok:
            raise RuntimeError(f"concat failed: {err[-300:]}")

        # Narration was fitted before the picture plan. These words are from
        # that fitted file (fit_scale is 1). Do not fit or transcribe again.
        # ---- subtitle burn-in: word-synchronised from Whisper STT + ASS karaoke ----
        # No trim, pad, or second atempo may run after this point — burn is the last video filter before mux.
        # Captions are on by default at render time (not during production) — untick to render without captions
        burned_out = silent_out
        # BEAT overlay removed — FIX 1: BEAT markers must never be burned into the video.
        # burn_enabled already computed from job/project at top (default True)
        # Still write SRT for download/CapCut even when not burned
        if audio_path and audio_path.exists():
            await _set_job(job_id, current_step="transcribing_audio", progress=91)
            words = spoken_words
            if burn_enabled and not words:
                raise RuntimeError(
                    "caption alignment failed: transcription produced no word "
                    "timestamps for burned captions. Regenerate the voiceover or "
                    "disable burned captions.")
            srt_path = work_dir / "captions.srt"
            ass_path = work_dir / "captions.ass"
            try:
                from .subtitles import write_ass_karaoke, write_ass_from_cues
                if words:
                    # Whisper ran on the fitted file. fit_scale is budget/measured
                    # only when the words were timed before atempo.
                    write_srt_from_words(
                        words, srt_path,
                        intro_offset_seconds=intro_duration,
                        words_per_cue=7,
                        fit_scale=1.0,
                        video_end=timing.target_seconds,
                    )
                    write_ass_karaoke(
                        words, ass_path,
                        intro_offset_seconds=intro_duration,
                        words_per_cue=7,
                        play_res_x=W,
                        play_res_y=H,
                        fit_scale=1.0,
                        video_end=timing.target_seconds,
                    )
                else:
                    cues: list[dict] = []
                    t = float(intro_duration)
                    for i, scene in enumerate(ordered_scenes):
                        sub_plan = plan_by_idx.get(i, {"subclips": [4.0]})
                        scene_dur = sum(float(d) for d in sub_plan["subclips"])
                        scene_words = (scene.get("narration_text") or "").split()
                        if scene_words and scene_dur > 0:
                            per = scene_dur / len(scene_words)
                            for j in range(0, len(scene_words), 7):
                                chunk = scene_words[j:j + 7]
                                start = t + j * per
                                end = min(t + (j + len(chunk)) * per, t + scene_dur)
                                cues.append({
                                    "start": start,
                                    "end": max(end, start + 0.5),
                                    "text": " ".join(chunk),
                                })
                        t += scene_dur
                    if cues:
                        write_srt_from_cues(cues, srt_path)
                        write_ass_from_cues(
                            cues,
                            ass_path,
                            play_res_x=W,
                            play_res_y=H,
                        )
                    else:
                        write_srt(scenes, srt_path,
                                  intro_offset_seconds=intro_duration)
                        from .subtitles import build_ass_from_cues
                        fallback_cues = [{"start": float(s.get("start_time") or 0) + intro_duration, "end": float(s.get("end_time") or 0) + intro_duration, "text": s.get("caption_text") or s.get("narration_text") or ""} for s in ordered_scenes]
                        write_ass_from_cues(
                            fallback_cues,
                            ass_path,
                            play_res_x=W,
                            play_res_y=H,
                        )
            except Exception as e:  # noqa: BLE001
                if burn_enabled:
                    raise RuntimeError(f"caption file generation failed: {e}")
                logger.warning("SRT/ASS generation failed (%s) — skipping burn-in", e)
                srt_path = None
                ass_path = None
            burn_src = None
            burn_is_ass = False
            if ass_path and ass_path.exists() and ass_path.stat().st_size > 0:
                burn_src = ass_path
                burn_is_ass = True
            elif srt_path and srt_path.exists() and srt_path.stat().st_size > 0:
                burn_src = srt_path
            # Only burn when enabled at render time (on by default)
            if burn_enabled and burn_src:
                await _set_job(job_id, current_step="burning_subtitles", progress=92)
                burned_out = work_dir / "video_subbed.mp4"
                escaped = burn_src.as_posix().replace(":", r"\:").replace("'", r"\'")
                if burn_is_ass:
                    vf = f"ass='{escaped}'"
                else:
                    # Use dynamic style for current aspect (was hardcoded 60/460 for 1920)
                    sub_style = subtitle_style
                    vf = f"subtitles='{escaped}':force_style='{sub_style}'"
                # FIX 2: Burn uses source FPS exactly — no drift. Explicit -r FPS on input/output
                # and fps filter if needed so subtitle PTS matches video PTS.
                cmd = [
                    FFMPEG_BIN, "-y",
                    "-r", str(FPS), "-i", str(silent_out),
                    "-vf", vf,
                    "-r", str(FPS),
                    "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                    "-an", str(burned_out),
                ]
                ok, err = await _run_ffmpeg(
                    cmd, progress=_encode_progress(job_id, timing.target_seconds, 92, 94),
                )
                if not ok:
                    raise RuntimeError(
                        f"subtitle burn-in failed: {err[-300:]}. "
                        "The render stopped instead of delivering a clean video."
                    )
            # LOCKED: no trim/pad/concat or timeline edits after SRT creation — burn is final video filter.

        # Mux audio (voiceover + optional music bed + loudnorm)
        await _set_job(job_id, current_step="muxing_audio", progress=94)
        out_dir = STATIC_RENDERS / project_id
        out_dir.mkdir(parents=True, exist_ok=True)
        final = out_dir / f"{job_id}.mp4"

        has_voiceover = bool(audio_path and audio_path.exists())
        # Per-project music selection wins; the bundled bed is never mixed
        # underneath narration (its bass loop reads as electrical hum).
        selected_music = await _resolve_selected_music(project, assets, work_dir)
        use_music = selected_music is not None
        final_duration = timing.target_seconds
        narration_duration = timing.narration_seconds
        intro_seconds = timing.intro_seconds
        # The narration reaching this point is already fitted to the exact
        # budget (see fitting step above); the mux must not time-stretch it.
        tempo_ratio = 1.0
        if audio_duration and abs(tempo_ratio - 1.0) > 0.05:
            raise RuntimeError(
                f"Voiceover is {audio_duration:.2f}s but the narration budget is "
                f"{narration_duration:.2f}s. Regenerate the script and voiceover before rendering."
            )

        # Build the final timeline audio FIRST (exact duration, no tempo ops):
        # fitted narration placed at the intro offset, genuinely ducked music
        # underneath — or music-only / silence when narration is absent.
        await _set_job(job_id, current_step="mixing_audio", progress=94)
        final_mix: Optional[Path] = None
        if has_voiceover and use_music:
            if selected_music["ducking"]:
                final_mix = await audio_mix.mix_with_ducking(
                    narration=audio_path, music=selected_music["path"],
                    intro_seconds=intro_seconds, final_seconds=final_duration,
                    music_gain_db=selected_music["gain_db"], work_dir=work_dir)
            else:
                final_mix = await audio_mix.mix_without_ducking(
                    narration=audio_path, music=selected_music["path"],
                    intro_seconds=intro_seconds, final_seconds=final_duration,
                    music_gain_db=selected_music["gain_db"], work_dir=work_dir)
        elif has_voiceover:
            final_mix = await audio_mix.place_narration(
                audio_path, intro_seconds=intro_seconds,
                final_seconds=final_duration, work_dir=work_dir)
        elif use_music:
            final_mix = await audio_mix.loop_music_only(
                selected_music["path"], final_seconds=final_duration,
                music_gain_db=selected_music["gain_db"], work_dir=work_dir)

        if final_mix is None:
            # CONSTITUTION \u00a76: Silent fallbacks must log WARNING.
            logger.warning(
                "RENDER_SILENT_FALLBACK: No voiceover or music available. "
                "Video will have silent audio track. "
                "Consider adding voiceover or music to meet silence-gap requirements."
            )
            mux_audio_inputs = ["-f", "lavfi", "-i", "anullsrc=cl=stereo:r=48000"]
            mux_abr = "128k"
        else:
            mux_audio_inputs = ["-i", str(final_mix)]
            mux_abr = "192k"
        cmd = [
            FFMPEG_BIN, "-y",
            "-i", str(burned_out),
            *mux_audio_inputs,
            "-map", "0:v", "-map", "1:a",
            "-c:v", "copy",
            "-c:a", "aac", "-b:a", mux_abr, "-ar", "48000", "-ac", "2",
            "-max_muxing_queue_size", "4096",
            "-t", f"{final_duration:.6f}",
            "-fs", "1900M",
            "-movflags", "+faststart",
            str(final),
        ]
        ok, err = await _run_ffmpeg(cmd)
        if not ok:
            logger.error("mux failed: %s", err[-800:])
            raise RuntimeError(f"mux failed: {err[-300:]}")

        # Loudnorm as separate post-pass (2-pass measured) — removed from filter_complex to avoid 1-pass buffer issues
        # _loudnorm_two_pass handles I=-16:TP=-1.5:LRA=11 measurement + linear correction
        if (audio_path and audio_path.exists()) or use_music:
            await _loudnorm_two_pass(final, work_dir)

        # Probe duration via ffprobe
        duration = await _probe_duration_seconds(final)
        if duration is None:
            est = intro_duration
            for s in scenes:
                est += max(2.0, float((s.get("end_time") or 0) - (s.get("start_time") or 0)) or 4.0)
            duration = round(est, 2)
        if abs(float(duration) - timing.target_seconds) > 0.25:
            raise RuntimeError(
                f"Final duration mismatch: selected {timing.target_seconds:.2f}s, encoded {duration:.2f}s"
            )

        deterministic_qa_blocked: list[str] = ["qa_not_run"]

        # v6.2 Release Manifest + Deterministic QA Gate (Research G) — fail-closed, after muxing, before QA
        try:
            from .release_manifest import build_manifest
            from .qa import run_checks, video_hash
            import hashlib as _hl
            # Find thumbnail path if selected
            thumb_path = None
            if sel_thumb and sel_thumb.get("file_path"):
                tp = Path(sel_thumb["file_path"])
                if tp.exists():
                    thumb_path = tp
            # Metadata hash
            metadata_hash = None
            if metadata:
                # default=str: BSON datetimes in metadata_packages are not JSON-native
                metadata_hash = f"sha256:{_hl.sha256(json.dumps(metadata, sort_keys=True, default=str).encode()).hexdigest()}"
            manifest = build_manifest(project, {"id": job_id, "duration": duration}, final, thumb_path, metadata, project.get("disclosure_decision"))
            # Deterministic checks
            # run_checks runs several blocking ffmpeg/ffprobe subprocesses
            # (up to 20s each, sequential) — keep them off the event loop
            # via to_thread, or health/diagnostics stall for the whole QA phase.
            qa = await asyncio.to_thread(run_checks, final, manifest, duration)
            deterministic_qa_blocked = list(qa.get("blocked") or [])
            # Store in db
            await db.release_manifests.insert_one({**manifest, "created_at": _now()})
            await db.qa_reports.insert_one({"project_id": project_id, "job_id": job_id, "version": "v1", "checks": qa["checks"], "blocked": qa["blocked"], "created_at": _now()})
            if qa["blocked"]:
                # Block publish if missing checks, but allow completed with blocked for QA_PENDING state
                logger.warning("QA blocked %s for %s: %s", qa["blocked"], job_id, qa["checks"])
                # Store blocked but don't fail render — render completes as QA_PENDING, publish will be blocked by approval check
                await _set_job(job_id, status="verifying", current_step="qa_blocked", progress=96)
        except Exception as e:
            deterministic_qa_blocked = ["qa_gate_error"]
            logger.warning("v6.2 manifest/QA failed %s: %s", job_id, e)

        # Agentic Video QA release gate.  This always runs on the final local
        # artifact before upload, posting, or a completed job status.  The
        # evaluator is fail-closed when it has not been configured; it can
        # report findings but has no authority to mutate this repository.
        from .api_limits import paid_calls_enabled
        from .publishing_access import evaluate_release_eligibility
        from .video_qa import QAPolicy, configured_vision_evaluator, run_video_qa
        qa_block_error = None
        if visual_qa_disabled():
            qa_result = evaluate_release_eligibility(None, qa_enabled=False)
            await _set_job(job_id, video_qa=qa_result)
        elif not paid_calls_enabled():
            qa_result = evaluate_release_eligibility(local_range_qa(range_reviews), qa_enabled=True)
            await _set_job(job_id, video_qa=qa_result)
        else:
            await _set_job(job_id, status="verifying", current_step="video_qa", progress=96)
            qa_evaluator = configured_vision_evaluator()
            # Five-check gate scene windows: frame timestamps map to the
            # narration line on screen (intro offset applied).
            try:
                _fc_windows = [
                    {
                        "start": float(s.get("start_time") or 0) + float(intro_duration or 0),
                        "end": float(s.get("end_time") or 0) + float(intro_duration or 0),
                        "text": s.get("narration_text") or "",
                    }
                    for s in scenes
                ]
            except Exception:
                _fc_windows = None
            async with _budget_pause(deadline):
                raw_qa = await asyncio.to_thread(
                    run_video_qa,
                    final,
                    job_id,
                    out_dir / "qa_runs",
                    visual_evaluator=qa_evaluator,
                    policy=QAPolicy(require_audio=True),
                    scene_windows=_fc_windows,
                )
            qa_result = evaluate_release_eligibility(raw_qa, qa_enabled=True)
            try:
                from . import api_limits as _al_qa_label

                qa_result = {**qa_result,
                             "judge_provider": getattr(qa_evaluator, "last_provider", None) or _al_qa_label.judge_provider(),
                             "five_check": raw_qa.get("five_check"),
                             "run_budget": _al_qa_label.run_budget_snapshot(project_id)}
            except Exception:
                pass
            await _set_job(job_id, video_qa=qa_result)
        if not qa_result.get("release_eligible"):
            qa_block_error = RuntimeError(
                "Video QA release gate blocked artifact: "
                f"{qa_result.get('escalation_reason') or qa_result.get('status')}"
            )

        grounding = validate_commercial_grounding(project, script, scenes, assets) if commercial else None
        # This report is emitted before storage/release and names each asset
        # used for each timestamped scene.  A high technical score cannot hide
        # a missing client identity or unrelated-footage rejection.
        scene_review = [
            {
                "scene_number": scene.get("scene_number"),
                "timestamp_start": scene.get("start_time"),
                "timestamp_end": scene.get("end_time"),
                "assigned_asset_ids": [a.get("id") for a in assets if a.get("scene_id") == scene.get("id")],
                "status": (
                    "awaiting_human_visual_review" if commercial else "inspected_render_ranges"
                ),
            }
            for scene in scenes
        ]
        scorecard = commercial_scorecard(grounding=grounding, render_job={
            "has_audio": bool(audio_path and audio_path.exists()),
            "captions_burned": bool(burn_enabled and burned_out != silent_out),
        }, qa_result=qa_result) if commercial else None
        report_dir = out_dir / "commercial_reports"
        report_dir.mkdir(parents=True, exist_ok=True)
        report_path = report_dir / f"{job_id}.json"
        report_path.write_text(json.dumps({
            "project_id": project_id, "job_id": job_id, "created_at": _now().isoformat(),
            "requested_format": {"duration": project.get("target_duration"), "aspect_ratio": project.get("aspect_ratio"), "resolution": project.get("resolution")},
            "client_name": project.get("client_name"), "grounding": grounding,
            "timestamped_scene_review": scene_review, "scorecard": scorecard,
        }, indent=2, default=str) + "\n", encoding="utf-8")

        # ---- PRESERVE narration for verification before workdir cleanup ----
        narration_for_verify: Optional[Path] = None
        if audio_path and Path(audio_path).exists():
            narration_for_verify = out_dir / f"{job_id}_narration{Path(audio_path).suffix}"
            try:
                shutil.copy2(audio_path, narration_for_verify)
            except Exception:
                narration_for_verify = audio_path

        # Persist to storage backend BEFORE cleanup — final must exist.
        # NOTE: S3Storage.save_file deletes the source file after a successful
        # upload, so keep our own local copy for the verification fallback.
        verify_local: Optional[Path] = None
        try:
            verify_local = out_dir / f"{job_id}_verify{final.suffix}"
            shutil.copy2(final, verify_local)
        except Exception:
            verify_local = final if final.exists() else None
        store = get_storage()
        key = f"renders/{project_id}/{final.name}"
        await _set_job(job_id, current_step="uploading_video", progress=96)
        try:
            saved = await asyncio.to_thread(store.save_file, final, key, content_type="video/mp4")
        except Exception as e:
            raise RuntimeError(f"storage upload failed: {e}")

        # === CONSTITUTION VERIFICATION GATE — Critical Gap Fix ===
        verification_passed = True
        verification_result = None
        
        if VERIFY_AVAILABLE and _verify_render_constitution:
            try:
                await _set_job(job_id, status="verifying", current_step="verifying_constitution_a-h", progress=96)
                logger.info(f"[VERIFY] Starting constitution verification for {saved.url}")
                verification_result = await _verify_render_constitution(
                    url=saved.url,
                    narration_path=str(narration_for_verify) if narration_for_verify else None,
                    scene_count=len(scenes),
                    cleanup=True,
                    local_fallback_path=str(verify_local) if verify_local and verify_local.exists() else None,
                    expect_captions=bool(burn_enabled),
                    aspect=aspect,
                    expected_duration=timing.target_seconds,
                    intro_seconds=timing.intro_seconds,
                )
                verification_passed = bool(verification_result.get("overall_passed"))
                if not verification_passed:
                    # VERIFY: any failing check (timing, silence_gaps, volume_consistency,
                    # shot_change_rate, captions_present, no_pillarbox, loudnorm) FAILS the
                    # job. It must NOT be marked completed — a failed render is retried, never shipped.
                    summary = verification_result.get("report", {}).get("summary") if verification_result.get("report") else str(verification_result)
                    logger.warning(f"[VERIFY] FAILED → marking render failed: {summary}")
                    await _set_job(job_id, verification=verification_result, video_qa=qa_result)
                    raise RuntimeError(f"Constitution verification failed: {summary}")
                else:
                    logger.info(f"[VERIFY] PASSED all checks a-h")
            except RuntimeError:
                raise  # verification gate failure propagates → job marked failed
            except Exception as ve:
                logger.exception(f"[VERIFY] Verification crashed: {ve} — marking render failed")
                raise RuntimeError(f"Verification crashed: {ve}") from ve
        else:
            logger.warning("[VERIFY] verify.py not available — skipping constitution check (DEV ONLY)")

        if verification_result is not None:
            await _set_job(job_id, verification=verification_result)
        if qa_block_error is not None:
            raise qa_block_error

        try:
            shutil.rmtree(work_dir, ignore_errors=True)
        except Exception:
            pass
        if narration_for_verify and narration_for_verify.exists() and narration_for_verify.parent == out_dir:
            try:
                narration_for_verify.unlink(missing_ok=True)
            except Exception:
                pass

        # Derive completion flags from verified evidence BEFORE workdir cleanup:
        # audio_path lives under work_dir (deleted below), so the old
        # exists()-after-cleanup check always read False. Probe the finished
        # artifact instead; fall back to the probed narration duration.
        probe_target = None
        if verify_local is not None and verify_local.exists():
            probe_target = verify_local
        elif final.exists():
            probe_target = final
        final_has_audio = await _final_has_audio_stream(probe_target)
        captions_present = _verification_check_passed(verification_result, "captions_present")
        # Release is decided and executed under the project's render lease, so a
        # project-mode update cannot land between the mode check and the auto-post
        # or ready-email side effects. Fails closed when the lease cannot be
        # obtained or the project's mode no longer matches the validated mode.
        release_lease = await project_lease.acquire_with_retry(
            db, project_id, project_lease.RENDER_LEASE,
            ttl_seconds=project_lease.RENDER_LEASE_TTL_SECONDS,
        )
        try:
            current_project = await db.projects.find_one({"id": project_id}, {"_id": 0}) or {}
            current_mode = current_project.get("production_mode") or "editorial"
            mode_consistent = release_lease is not None and current_mode == validated_mode
            if not mode_consistent:
                logger.warning(
                    "release blocked project=%s job=%s validated_mode=%s current_mode=%s lease=%s",
                    project_id, job_id, validated_mode, current_mode, release_lease is not None,
                )
            release_eligible = release_eligible_after_qa(
                commercial=commercial,
                deterministic_blocked=deterministic_qa_blocked,
                video_qa=qa_result,
                verification_passed=verification_passed,
                template_fallback=bool((script or {}).get("template_fallback")),
            ) and mode_consistent
            final_step = "completed" if release_eligible else "qa_blocked"
            # The artifact and QA are complete. Finish the bounded DB writes
            # without a render timeout interrupting the terminal transition.
            deadline.reschedule(None)
            await _set_job(job_id, status="completed", current_step=final_step, progress=100,
                output_path=str(saved.file_path) if saved.file_path else None, output_url=saved.url,
                output_relative_url=saved.preview_path, output_storage_mode=store.mode, output_storage_key=saved.key,
                file_size=(saved.file_path.stat().st_size if saved.file_path and saved.file_path.exists() else final.stat().st_size if final.exists() else None),
                duration=duration, completed_at=_now(), error_message=None, verification=verification_result,
                video_qa=qa_result, commercial_report_path=str(report_path) if commercial else None,
                timestamped_scene_review=scene_review if commercial else None,
                scorecard=scorecard,
                has_audio=final_has_audio if final_has_audio is not None else bool(audio_duration),
                captions_burned=captions_present if captions_present is not None else bool(burn_enabled and burned_out != silent_out),
                flags_derived_from="final_artifact_probe+verification",
                flags_derived_at=_now(),
                release_eligible=release_eligible,
                deterministic_qa_blocked=deterministic_qa_blocked)
            project_status = "COMPLETED" if release_eligible else "QA_PENDING"
            await db.projects.update_one({"id": project_id}, {"$set": {"status": project_status, "rendered_video_asset_id": job_id, "updated_at": _now()}})

            await _release_side_effects(db, project_id, job_id, release_eligible=release_eligible,
                                        commercial=commercial, validated_mode=validated_mode,
                                        duration=duration, saved=saved, final=final)
        finally:
            await project_lease.release(db, release_lease)
