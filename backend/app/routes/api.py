"""Routers: auth, projects, generation, exports, analytics, settings."""
from __future__ import annotations

import asyncio
import io
import json
import logging
import math
import re
import os
import shutil
import time
import uuid
import zipfile
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response, Body, UploadFile, File, Form, BackgroundTasks
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse, PlainTextResponse

from ..auth import (
    hash_password, verify_password,
    create_access_token, create_refresh_token,
    set_auth_cookies, clear_auth_cookies, get_current_user, require_roles,
    verify_refresh_token, verify_refresh_payload,
)
from ..db import get_db
from ..publishing_access import ensure_operator, require_publishable_render
from pydantic import BaseModel, Field

from ..models import (
    RegisterRequest, LoginRequest, ProjectCreate, ProjectUpdate,
    ScriptUpdate, MetadataUpdate, ProviderSettingsUpdate, AssetCreate,
    ShareUpdate, ForgotPasswordRequest, ResetPasswordRequest,
    StockAttachRequest, FindAssetsRequest, AssetStatusUpdate,
    AutoAttachRequest, GenerateThumbnailImagesRequest, MusicSelectRequest,
)
try:
    from ..billing import check_credits
except Exception:
    check_credits = None  # fallback if billing not yet patched
from ..scoring import quality_score, quality_label, compute_project_status, scenes_to_csv
from ..grounding import CLIENT_VISUAL_TYPES
from ..timing import build_timing_status, narration_fits_budget, suggest_fitted_duration
from ..grounding import commercial_project_errors
from ..storage import resolve_asset_url, resolve_delivery_url
logger = logging.getLogger("facelessforge.routes")
from .. import generation as gen
from .. import stock as stock_service
from .. import thumbnail_images as thumb_images
from ..asset_dedupe import filter_distinct_titles
from ..asset_relevance import relevant_candidates, select_footage_candidates
from ..scene_terms import (
    PER_TERM_JUDGE_BUDGET, broaden_stock_queries, clips_to_find, compact_stock_query, recovery_query_tiers,
    distinct_downloadable_clips, holds_cover, min_distinct_clips, plan_hold_durations,
    scene_judge_cap, stock_query_tiers,
)
from .. import api_limits, asset_commit, project_lease
from ..content_revision import revisions_match


router = APIRouter(prefix="/api")


def _now():
    return datetime.now(timezone.utc)


CINEMATIC_SUFFIX = "4k slow motion b-roll cinematic"
_SCENE_LEAK_STOP = {"might","obsolete","coming","year","years","small","businesses","drowning","imagine","software","shift","machine","impact","simulate","will","shall","could","should","would","may","might","about","hear","story","cover","converts","alter","the","and","a","an","of","to","in","on","for","with","about","is","are","was","were","be","as","it","its","this","that","what","you","about","to","hear","story","will","cover","how","it","converts","alter","will"}

def _clean_visual_full(visual: str) -> str:
    """Preserve full Visual including commas, normalize whitespace only. No split on comma, no truncation."""
    if not visual:
        return ""
    return " ".join((visual or "").strip().split())

def _extract_core_query(scene: dict) -> str:
    """Extract 3-4 word core for Pixabay/Unsplash fallback, e.g. crystal ball forecast.
    Prefers search_terms multi-word, else visual keywords, filters leak words.
    """
    terms = scene.get("search_terms") or []
    if terms:
        for t in terms:
            clean = " ".join(str(t or "").split()).strip()
            if not clean:
                continue
            words = clean.split()
            if len(words) == 1 and words[0].lower() in _SCENE_LEAK_STOP:
                continue
            if len(words) == 1 and len(words[0]) < 4:
                continue
            if len(words) >= 2:
                filtered = [w for w in words if w.lower() not in _SCENE_LEAK_STOP and len(w) >= 3]
                if len(filtered) >= 2:
                    return " ".join(filtered[:4])
                return " ".join(words[:4])
    visual = (scene.get("visual_direction") or "").strip()
    if visual:
        import re
        words = re.findall(r"[a-z]{3,}", visual.lower())
        kw = [w for w in words if w not in _SCENE_LEAK_STOP]
        kw = [w for w in kw if 3 <= len(w) <= 20]
        seen=set()
        out=[]
        for w in kw:
            if w not in seen:
                seen.add(w)
                out.append(w)
            if len(out)>=4:
                break
        if len(out)>=2:
            return " ".join(out[:4])
        if out:
            return " ".join(out)
    return "nature cinematic"

def _build_scene_stock_query(scene: dict, project: dict, override: str | None = None) -> str:
    """Use visible stock-footage subjects, not complete cinematic instructions.

    A manually entered query remains untouched. Generated search terms are
    alternatives, NOT three phrases to concatenate into an impossible match.
    """
    if override and override.strip():
        return override.strip()
    terms = scene.get("search_terms") or []
    if isinstance(terms, str):
        terms = [terms]
    for term in terms:
        concise = compact_stock_query(term)
        if len(concise.split()) >= 2:
            return concise
    for candidate in (
        scene.get("visual_direction"),
        scene.get("visual"),
        project.get("topic"),
        project.get("niche"),
    ):
        concise = compact_stock_query(candidate)
        if concise:
            return concise
    return "nature landscape"


def _build_ordered_stock_queries(scene: dict, project: dict) -> list[dict]:
    """Generate exactly 3 ordered query objects per scene: pexels_video (cinematic full), pixabay_video (shorter core), unsplash_image (shortest).
    Preference order video first. Used by auto-attach fallback chain.
    """
    visual = _clean_visual_full(scene.get("visual_direction") or "")
    if not visual:
        terms = scene.get("search_terms") or []
        if terms and isinstance(terms, list):
            for t in terms:
                if t and len(str(t).split()) >= 2:
                    visual = str(t)
                    break
            if not visual:
                visual = str(terms[0]) if terms else ""
        elif isinstance(terms, str):
            visual = terms
        else:
            visual = (project.get("topic") if project and project.get("topic") else "") or "nature cinematic"
        visual = _clean_visual_full(visual) or "nature cinematic"
    pexels_q = f"{visual} {CINEMATIC_SUFFIX}".strip()
    core = _extract_core_query(scene)
    pixabay_q = core if core else "nature cinematic"
    if len(pixabay_q.split()) < 2:
        pixabay_q = "nature cinematic b-roll"
    unsplash_q = " ".join(core.split()[:3]).strip() if core else "nature cinematic"
    if len(unsplash_q.split()) < 2:
        unsplash_q = "nature cinematic"
    return [
        {"source": "pexels", "type": "video", "media_type": "videos", "query": pexels_q},
        {"source": "pixabay", "type": "video", "media_type": "videos", "query": pixabay_q},
        {"source": "unsplash", "type": "image", "media_type": "photos", "query": unsplash_q},
    ]


def _ser(doc: dict) -> dict:
    """Drop _id and serialise datetimes for JSON."""
    if not doc:
        return doc
    doc = {k: v for k, v in doc.items() if k != "_id"}
    for k, v in list(doc.items()):
        if isinstance(v, datetime):
            doc[k] = v.isoformat()
    return doc


def _asset_payload(asset: dict | None) -> dict | None:
    """Serialize an asset with a preview URL that works right now.

    Voiceovers, thumbnails, music and client uploads stored in R2 keep a
    presigned URL on the document. That URL expires. Replace it in the
    response from ``storage_key`` and leave the stored document alone.
    """
    if not asset:
        return asset
    payload = _ser(asset)
    fresh = resolve_asset_url(asset)
    if fresh:
        payload["preview_url"] = fresh
        if payload.get("url"):
            payload["url"] = fresh
    return payload


def _render_job_payload(job: dict | None) -> dict | None:
    """Serialize a render job with a URL that is usable right now.

    Object-storage URLs saved at render completion expire. API consumers must
    receive a newly signed URL rather than the stale value persisted in Mongo.
    """
    if not job:
        return None
    payload = _ser(job)
    payload["ready_for_delivery"] = render_service.has_visual_release_evidence(job)
    delivery_url = resolve_delivery_url(job)
    if delivery_url:
        payload["output_url"] = delivery_url
    return payload


def _output_frame(project: dict | None, job: dict | None) -> dict:
    """Pixel size for a finished render. The job's aspect wins, then the project's.

    Missing both stays 16:9 so older landscape exports keep their recorded size.
    """
    aspect = (job or {}).get("aspect_ratio") or (project or {}).get("aspect_ratio")
    if aspect not in ("9:16", "1:1", "16:9"):
        aspect = "16:9"
    width, height = render_service.get_dims(aspect)
    return {"aspect_ratio": aspect, "width": width, "height": height}


def _download_filename(project: dict | None) -> str:
    """Build a friendly, header-safe MP4 filename from the project name."""
    raw = (project or {}).get("name") or "facelessforge"
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("._-")[:80]
    return f"{stem or 'facelessforge'}.mp4"


def _ensure_project_access(project: dict, user: dict, *, write: bool = False):
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    role = user.get("role")
    if role == "admin":
        return
    if project["user_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="Not your project")
    if write and role == "viewer":
        raise HTTPException(status_code=403, detail="Viewer cannot modify projects")


# ============================ AUTH ============================

# ---- Auth rate limiting (secfix2) ----
LOGIN_FAIL_LIMIT_IP_EMAIL = 5      # failed logins per IP+email
LOGIN_FAIL_LIMIT_EMAIL = 10        # failed logins per email across IPs
LOGIN_WINDOW_SECONDS = 900         # per 15 minutes
REGISTER_LIMIT_IP = 10             # registrations per IP
REGISTER_WINDOW_SECONDS = 3600     # per hour
# Precomputed dummy hash so unknown-email logins cost the same bcrypt work
# as real ones (no timing side-channel for account enumeration).
_DUMMY_PASSWORD_HASH = hash_password("dummy-" + uuid.uuid4().hex)


def _client_ip(request: Request) -> str:
    # CF-Connecting-IP is the true client IP and is trustworthy here: the
    # origin firewall only accepts Cloudflare ranges (C2 fix), so the header
    # cannot be spoofed by a direct-to-origin request. XFF first-hop varies
    # through proxies and made per-IP counting flaky.
    cf_ip = request.headers.get("cf-connecting-ip", "").strip()
    if cf_ip:
        raw = cf_ip
    else:
        fwd = request.headers.get("x-forwarded-for", "")
        raw = (fwd.split(",")[0].strip() if fwd else "") or (request.client.host if request.client else "unknown")
    # IPv6 clients rotate addresses inside their /64 (privacy extensions,
    # rotating egress) — key rate limits on the /64, per OWASP guidance.
    try:
        import ipaddress
        addr = ipaddress.ip_address(raw)
        if isinstance(addr, ipaddress.IPv6Address):
            return str(ipaddress.ip_network(f"{raw}/64", strict=False).network_address)
    except ValueError:
        pass
    return raw


async def _login_rate_limited(db, ip: str, email: str) -> bool:
    window_start = _now() - timedelta(seconds=LOGIN_WINDOW_SECONDS)
    ip_email_fails = await db.login_attempts.count_documents({
        "identifier": f"{ip}:{email}", "kind": "login", "success": False,
        "created_at": {"$gte": window_start},
    })
    if ip_email_fails >= LOGIN_FAIL_LIMIT_IP_EMAIL:
        return True
    email_fails = await db.login_attempts.count_documents({
        "email": email, "kind": "login", "success": False,
        "created_at": {"$gte": window_start},
    })
    return email_fails >= LOGIN_FAIL_LIMIT_EMAIL


async def _record_login_attempt(db, ip: str, email: str, success: bool) -> None:
    identifier = f"{ip}:{email}"
    if success:
        await db.login_attempts.delete_many({"identifier": identifier, "kind": "login", "success": False})
    await db.login_attempts.insert_one({
        "identifier": identifier, "email": email, "ip": ip,
        "kind": "login", "success": success, "created_at": _now(),
    })


async def _register_rate_limited(db, ip: str) -> bool:
    window_start = _now() - timedelta(seconds=REGISTER_WINDOW_SECONDS)
    count = await db.login_attempts.count_documents({
        "ip": ip, "kind": "register", "created_at": {"$gte": window_start},
    })
    return count >= REGISTER_LIMIT_IP


def _too_many_attempts() -> HTTPException:
    return HTTPException(
        status_code=429,
        detail="Too many attempts. Wait a few minutes and try again.",
        headers={"Retry-After": str(LOGIN_WINDOW_SECONDS)},
    )


@router.post("/auth/register")
async def register(body: RegisterRequest, response: Response, request: Request):
    db = get_db()
    email = body.email.lower()
    ip = _client_ip(request)
    if await _register_rate_limited(db, ip):
        raise _too_many_attempts()
    await db.login_attempts.insert_one({
        "identifier": f"{ip}:{email}", "email": email, "ip": ip,
        "kind": "register", "success": True, "created_at": _now(),
    })
    existing = await db.users.find_one({"email": email})
    if existing:
        # Uniform response (secfix2): never reveal that the email is taken.
        # Hash anyway so timing matches the create path; no cookies, no write.
        hash_password(body.password)
        return _ser({
            "id": str(uuid.uuid4()), "name": body.name, "email": email,
            "role": body.role, "created_at": _now(), "updated_at": _now(),
            "password_hash": None,
        })
    user_id = str(uuid.uuid4())
    user_doc = {
        "id": user_id,
        "name": body.name,
        "email": email,
        "role": body.role,
        "password_hash": hash_password(body.password),
        "token_version": 0,
        "created_at": _now(),
        "updated_at": _now(),
    }
    await db.users.insert_one(user_doc)
    access = create_access_token(user_id, email, body.role, 0)
    refresh = create_refresh_token(user_id, 0)
    set_auth_cookies(response, access, refresh, request)
    return _ser({**user_doc, "password_hash": None})


@router.post("/auth/login")
async def login(body: LoginRequest, response: Response, request: Request):
    db = get_db()
    email = body.email.lower()
    ip = _client_ip(request)
    if await _login_rate_limited(db, ip, email):
        raise _too_many_attempts()
    user = await db.users.find_one({"email": email})
    if not user:
        verify_password(body.password, _DUMMY_PASSWORD_HASH)  # timing equalisation
        await _record_login_attempt(db, ip, email, False)
        raise HTTPException(status_code=401, detail="Invalid email or password")
    if not verify_password(body.password, user.get("password_hash", "")):
        await _record_login_attempt(db, ip, email, False)
        raise HTTPException(status_code=401, detail="Invalid email or password")
    await _record_login_attempt(db, ip, email, True)
    tv = int(user.get("token_version", 0) or 0)
    access = create_access_token(user["id"], email, user["role"], tv)
    refresh = create_refresh_token(user["id"], tv)
    set_auth_cookies(response, access, refresh, request)
    out = dict(user); out.pop("password_hash", None)
    return _ser(out)


@router.post("/auth/refresh")
async def refresh_session(response: Response, request: Request):
    """Exchange the 7-day refresh cookie for fresh auth cookies.

    Access tokens live 24h; without this, a long session (e.g. waiting on
    auto-attach) died mid-work with 401 and no recovery short of re-login.
    """
    payload = verify_refresh_payload(request.cookies.get("refresh_token"))
    if not payload:
        raise HTTPException(status_code=401, detail="Session expired. Sign in again.")
    db = get_db()
    jti = payload.get("jti")
    if jti and await db.revoked_refresh_tokens.find_one({"jti": jti}):
        raise HTTPException(status_code=401, detail="Session expired. Sign in again.")
    user = await db.users.find_one({"id": payload["sub"]})
    if not user:
        raise HTTPException(status_code=401, detail="Session expired. Sign in again.")
    tv = int(user.get("token_version", 0) or 0)
    if int(payload.get("tv", 0) or 0) != tv:
        raise HTTPException(status_code=401, detail="Session expired. Sign in again.")
    # Rotate: the presented refresh token is single-use from now on.
    if jti:
        await db.revoked_refresh_tokens.insert_one({
            "jti": jti, "user_id": user["id"],
            "expires_at": datetime.fromtimestamp(payload["exp"], tz=timezone.utc),
            "created_at": _now(),
        })
    access = create_access_token(user["id"], user["email"], user["role"], tv)
    refresh = create_refresh_token(user["id"], tv)
    set_auth_cookies(response, access, refresh, request)
    out = dict(user); out.pop("password_hash", None)
    return _ser(out)


@router.post("/auth/logout")
async def logout(response: Response, request: Request, _user=Depends(get_current_user)):
    # Revoke the presented refresh token so a stolen copy dies with logout.
    payload = verify_refresh_payload(request.cookies.get("refresh_token"))
    if payload and payload.get("jti"):
        db = get_db()
        await db.revoked_refresh_tokens.update_one(
            {"jti": payload["jti"]},
            {"$setOnInsert": {
                "jti": payload["jti"], "user_id": _user["id"],
                "expires_at": datetime.fromtimestamp(payload["exp"], tz=timezone.utc),
                "created_at": _now(),
            }},
            upsert=True,
        )
    clear_auth_cookies(response)
    return {"ok": True}


@router.post("/auth/sign-out-everywhere")
async def sign_out_everywhere(response: Response, user=Depends(get_current_user)):
    """Revoke every session for this account (bumps token_version)."""
    db = get_db()
    await db.users.update_one({"id": user["id"]}, {"$inc": {"token_version": 1}})
    clear_auth_cookies(response)
    return {"ok": True, "message": "Signed out on all devices. Sign in again to continue."}


@router.get("/auth/me")
async def me(user=Depends(get_current_user)):
    return _ser(user)


@router.get("/users/me")
async def users_me(user=Depends(get_current_user)):
    """Alias used by some frontend builds — returns the current authenticated user."""
    return _ser(user)


# ---- Forgot / Reset password ----

RESET_RATE_LIMIT = 5              # max requests
RESET_RATE_WINDOW_SECONDS = 900   # per 15 minutes


def _dev_mode() -> bool:
    return os.environ.get("DEV_MODE", "false").lower() in ("1", "true", "yes")


@router.post("/auth/forgot-password")
async def forgot_password(body: ForgotPasswordRequest, request: Request):
    """Always returns 200 — never reveals whether the email exists.
    Rate-limited per-IP+email to 5 requests per 15 minutes.
    In DEV_MODE, returns the reset token + reset_url in the response and logs it.
    """
    import secrets
    import logging
    logger = logging.getLogger("facelessforge.auth")

    db = get_db()
    email = body.email.lower()
    # Trust X-Forwarded-For first-hop (set by k8s ingress / proxy) for rate limiting.
    fwd = request.headers.get("x-forwarded-for", "")
    ip = (fwd.split(",")[0].strip() if fwd else "") or (request.client.host if request.client else "unknown")
    identifier = f"{ip}:{email}"
    now = _now()

    # Rate limit check
    window_start = now - timedelta(seconds=RESET_RATE_WINDOW_SECONDS)
    recent_count = await db.password_reset_attempts.count_documents({
        "identifier": identifier,
        "created_at": {"$gte": window_start},
    })
    if recent_count >= RESET_RATE_LIMIT:
        # Still return success to avoid enumeration; just skip token creation.
        return {"ok": True, "message": "If that email exists, a reset link has been issued."}

    await db.password_reset_attempts.insert_one({
        "identifier": identifier, "email": email, "ip": ip, "created_at": now,
    })

    user = await db.users.find_one({"email": email})
    response_payload = {"ok": True, "message": "If that email exists, a reset link has been issued."}

    if user:
        # Invalidate any existing un-used tokens for this user
        await db.password_reset_tokens.update_many(
            {"user_id": user["id"], "used_at": None},
            {"$set": {"used_at": now}},
        )
        ttl_minutes = int(os.environ.get("PASSWORD_RESET_TTL_MINUTES", "60"))
        token = secrets.token_urlsafe(32)
        expires_at = now + timedelta(minutes=ttl_minutes)
        await db.password_reset_tokens.insert_one({
            "id": str(uuid.uuid4()),
            "user_id": user["id"],
            "email": email,
            "token": token,
            "created_at": now,
            "expires_at": expires_at,
            "used_at": None,
        })
        # Build reset link (frontend route)
        frontend = os.environ.get("FRONTEND_URL") or request.headers.get("origin") or ""
        reset_url = f"{frontend}/reset-password?token={token}" if frontend else f"/reset-password?token={token}"
        if _dev_mode():
            logger.warning("[DEV reset] %s -> %s", email, reset_url)
            response_payload["dev_reset_token"] = token
            response_payload["dev_reset_url"] = reset_url
            response_payload["dev_expires_in_minutes"] = ttl_minutes

    return response_payload


@router.post("/auth/reset-password")
async def reset_password(body: ResetPasswordRequest):
    db = get_db()
    now = _now()
    record = await db.password_reset_tokens.find_one({"token": body.token})
    if not record:
        raise HTTPException(status_code=400, detail="This reset link is invalid or has already been used.")
    if record.get("used_at") is not None:
        raise HTTPException(status_code=400, detail="This reset link has already been used.")
    expires_at = record.get("expires_at")
    if isinstance(expires_at, datetime):
        # Motor returns naive UTC datetimes; normalise before comparison.
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at < now:
            raise HTTPException(status_code=400, detail="This reset link has expired. Please request a new one.")

    user = await db.users.find_one({"id": record["user_id"]})
    if not user:
        raise HTTPException(status_code=400, detail="This reset link is invalid or has already been used.")

    new_hash = hash_password(body.new_password)
    await db.users.update_one(
        {"id": user["id"]},
        {"$set": {"password_hash": new_hash, "updated_at": now},
         "$inc": {"token_version": 1}},
    )
    await db.password_reset_tokens.update_one(
        {"token": body.token},
        {"$set": {"used_at": now}},
    )
    # Invalidate any other outstanding tokens for this user
    await db.password_reset_tokens.update_many(
        {"user_id": user["id"], "used_at": None},
        {"$set": {"used_at": now}},
    )
    return {"ok": True, "message": "Password updated. You can now sign in."}


# ============================ PROJECTS ============================

async def _attach_project_view(db, project: dict) -> dict:
    project = project_lease.strip_lease_fields(project)
    script = await db.scripts.find_one({"project_id": project["id"]}, {"_id": 0})
    scenes = await db.scenes.find({"project_id": project["id"]}, {"_id": 0}).to_list(1000)
    metadata = await db.metadata_packages.find_one({"project_id": project["id"]}, {"_id": 0})
    assets = await db.assets.find({"project_id": project["id"]}, {"_id": 0}).to_list(1000)
    render_job = await db.render_jobs.find_one(
        {"project_id": project["id"]},
        {"_id": 0},
        sort=[("created_at", -1)],
    )
    score = quality_score(project=project, script=script, scenes=scenes, metadata=metadata, render_job=render_job)
    status = compute_project_status(
        has_script=bool(script), has_scenes=bool(scenes), has_metadata=bool(metadata),
        has_assets=bool(assets), render_status=(render_job or {}).get("status"),
    )
    if status == "COMPLETED" and (
        render_job.get("release_eligible") is False
        or (render_job.get("video_qa") or {}).get("qa_passes") == 0
    ):
        status = "QA_PENDING"
    if status != project.get("status"):
        await db.projects.update_one({"id": project["id"]}, {"$set": {"status": status, "updated_at": _now()}})
        project["status"] = status
    if score != project.get("quality_score"):
        await db.projects.update_one({"id": project["id"]}, {"$set": {"quality_score": score, "updated_at": _now()}})
        project["quality_score"] = score
    selected_voiceover = next((
        asset for asset in assets
        if asset.get("id") == project.get("selected_voiceover_asset_id")
        and asset.get("asset_type") == "voiceover_audio"
    ), None)
    selected_music = next((
        asset for asset in assets
        if asset.get("id") == project.get("selected_music_asset_id")
        and asset.get("asset_type") == "music_audio"
    ), None)
    timing = build_timing_status(
        project=project,
        scenes=scenes,
        voiceover=selected_voiceover,
    )
    return {
        # target_duration is the TOTAL video length the user picked; the
        # narration budget (total minus the intro) travels alongside it so
        # the UI can show both instead of a mysterious 180 -> 178 shave.
        "project": _ser(project) | {
            "cta_goal": {"visit website": "Visit website", "subscribe": "Subscribe", "buy product": "Buy product", "join newsletter": "Join newsletter", "book call": "Book a call", "book a call": "Book a call", "watch next video": "Watch next video", "follow for more": "Follow for more"}.get(str(project.get("cta_goal") or "").strip().lower(), project.get("cta_goal")),
            "monetisation_intent": {"grow channel to 50k subs": "Grow channel to 50k subs", "sell my product": "Sell my product", "build authority": "Build authority", "ads": "Ads", "ads + affiliate": "Ads + affiliate", "affiliate": "Affiliate", "digital product": "Digital product", "sponsorship": "Sponsorship"}.get(str(project.get("monetisation_intent") or "").strip().lower(), project.get("monetisation_intent")),
            "quality_label": quality_label(score),
            "narration_seconds": timing.get("narration_seconds"),
            "intro_seconds": timing.get("intro_seconds"),
        },
        "script": _ser(script) if script else None,
        "scenes": sorted([_ser(s) for s in scenes], key=lambda s: s.get("scene_number", 0)),
        "metadata": _ser(metadata) if metadata else None,
        "assets": [_asset_payload(a) for a in assets],
        "render_job": _render_job_payload(render_job),
        "music_asset": _asset_payload(selected_music) if selected_music else None,
        "share": _share_payload(project),
        "timing": timing,
    }


@router.post("/projects")
async def create_project(body: ProjectCreate, user=Depends(get_current_user)):
    if user["role"] == "viewer":
        raise HTTPException(status_code=403, detail="Viewers cannot create projects")
    db = get_db()
    # Website-link projects: re-read the page server-side at create time so
    # the stored source text is the full extraction (never client-supplied),
    # and script generation can ground itself in the page.
    source_url = (body.source_url or "").strip() or None
    source_title = None
    source_text = None
    source_excerpt = (body.source_excerpt or "").strip() or None
    if source_url:
        page = await _read_project_link(db, user["id"], source_url)
        source_url = page["url"]
        source_title = page["title"] or None
        source_text = page["text"]
        source_excerpt = page["text"][:1200]
    # Create-overhaul: resolve expressive voice choice to a real ElevenLabs
    # voice id, normalise goal/CTA casing, stamp visual-style parameters.
    from ..tts import resolve_voice_choice as _resolve_voice, _guard_voice_id as _guard_vid
    _voice_id, _voice_choice = _resolve_voice(body.voice_style)
    if (body.voice_style or "").strip() == "personal-clone":
        _s = await _settings_for(db, user["id"])
        _clone = _s.get("voice_clone") or {}
        if _clone.get("status") == "ready" and _clone.get("voice_id"):
            _voice_id, _voice_choice = _clone["voice_id"], "personal-clone"
        else:
            raise HTTPException(status_code=422, detail="Clone your voice first in Settings → Voices, then pick Your voice — personal clone.")
    if body.voice_id:
        _voice_id = _guard_vid(body.voice_id.strip())
    _CTA_CANON = {"visit website": "Visit website", "subscribe": "Subscribe", "buy product": "Buy product", "join newsletter": "Join newsletter", "book call": "Book a call", "book a call": "Book a call", "watch next video": "Watch next video", "follow for more": "Follow for more"}
    _GOAL_CANON = {"grow channel to 50k subs": "Grow channel to 50k subs", "sell my product": "Sell my product", "build authority": "Build authority", "ads": "Ads", "ads + affiliate": "Ads + affiliate", "affiliate": "Affiliate", "digital product": "Digital product", "sponsorship": "Sponsorship"}
    _cta = _CTA_CANON.get(str(body.cta_goal or "").strip().lower(), body.cta_goal or "Subscribe")
    _goal = _GOAL_CANON.get(str(body.monetisation_intent or "").strip().lower(), body.monetisation_intent or "Ads + affiliate")
    _script_text = (body.script_text or "").replace("\x00", "").strip() or None
    _script_words = 0
    if _script_text:
        import re as _re2
        _script_words = len(_re2.findall(r"\b\w+\b", _script_text))
        if _script_words < 20:
            raise HTTPException(status_code=422, detail="Your script needs at least 20 words — paste the full voiceover script.")
    proj = {
        "id": str(uuid.uuid4()),
        "user_id": user["id"],
        "name": body.name.strip() or (source_title or "Video from link")[:160],
        "niche": body.niche.strip() or "general",
        "topic": body.topic.strip() or (source_title or "The subject of the linked page")[:1000],
        "audience": body.audience.strip() or "general audience",
        "tone": body.tone,
        "target_duration": body.target_duration,
        "voice_style": _voice_choice,
        "voice_id": _voice_id,
        "visual_style": body.visual_style or "cinematic b-roll",
        "visual_style_params": gen.visual_style_params(body.visual_style),
        "monetisation_intent": _goal,
        "cta_goal": _cta,
        "auto_post": body.auto_post if body.auto_post is not None else False,
        "platforms": body.platforms or [],
        "production_mode": body.production_mode,
        "client_name": body.client_name,
        "structured_brief": body.structured_brief.model_dump() if body.structured_brief else None,
        "verified_cta": body.verified_cta.model_dump() if body.verified_cta else None,
        "brand_assets_supplied": bool(body.brand_assets_supplied),
        "aspect_ratio": body.aspect_ratio or "9:16",
        "resolution": body.resolution or "1080x1920",
        "source_url": source_url,
        "source_title": source_title,
        "source_text": source_text,
        "source_excerpt": source_excerpt,
        "status": "DRAFT",
        "quality_score": 0,
        "estimated_cost": 0.0,
        "created_at": _now(),
        "updated_at": _now(),
    }
    if body.production_mode == "editorial":
        proj.update({
            "client_name": None,
            "structured_brief": None,
            "verified_cta": None,
            "brand_assets_supplied": False,
        })
    errors = commercial_project_errors(proj)
    if errors:
        raise HTTPException(
            status_code=422,
            detail="Commercial project requires: " + ", ".join(errors),
        )
    await db.projects.insert_one(proj)
    if _script_text:
        # Paste-your-own-script: save verbatim as the project script (manual
        # path, no AI call), mirroring PATCH /script manual-save fields.
        _est = int(_script_words / 2.5)
        try:
            _budget = gen.target_word_count(max(float(proj["target_duration"]) - 2.5, 1.0))
        except Exception:
            _budget = None
        await db.scripts.insert_one({
            "id": str(uuid.uuid4()), "project_id": proj["id"],
            "full_script": _script_text, "word_count": _script_words,
            "estimated_duration": _est, "word_budget": _budget,
            "budget_coverage": round(_script_words / _budget, 3) if _budget else None,
            "source": "manual", "created_at": _now(), "updated_at": _now(),
        })
        proj["script_word_count"] = _script_words
        proj["script_estimated_duration"] = _est
    return _ser(proj)


LINK_READ_LIMIT_PER_HOUR = 20


async def _check_link_read_limit(db, user_id: str) -> None:
    window_start = _now() - timedelta(hours=1)
    recent = await db.link_read_attempts.count_documents({
        "user_id": user_id,
        "created_at": {"$gte": window_start},
    })
    if recent >= LINK_READ_LIMIT_PER_HOUR:
        raise HTTPException(
            status_code=429,
            detail="Too many link reads in the last hour — wait a bit, then try again.",
        )
    await db.link_read_attempts.insert_one({"user_id": user_id, "created_at": _now()})


async def _read_project_link(db, user_id: str, source_url: str) -> dict:
    """Read a website link via the guarded link reader; explicit errors only."""
    from ..link_reader import LinkReadError, read_link

    await _check_link_read_limit(db, user_id)
    try:
        return await read_link(source_url)
    except LinkReadError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


class FromUrlPreviewRequest(BaseModel):
    url: str = Field(min_length=4, max_length=2048)


def _derive_from_url_fields(data: dict, url: str) -> dict:
    """Turn a scrape_website result into reviewable create-form suggestions."""
    title = (data.get("title") or "").strip()
    text = (data.get("text") or "").strip()
    keywords = [k for k in (data.get("keywords") or []) if isinstance(k, str) and k.strip()]
    products = [p for p in (data.get("products") or []) if isinstance(p, str) and p.strip()]
    host = url.split("://", 1)[-1].split("/", 1)[0]
    name = (title or f"Video from {host}")[:120]
    niche = " ".join(keywords[:3]).strip() or "general knowledge"
    if len(niche) < 3:
        niche = "general knowledge"
    topic_parts = []
    if title:
        topic_parts.append(title)
    if text:
        topic_parts.append(text[:480])
    topic = " — ".join(topic_parts).strip()[:600]
    if len(topic) < 10:
        topic = f"Explain what {host} is about and why it matters."
    tone = data.get("brand_tone") or "calm-authoritative"
    if tone not in ("calm-authoritative", "curious-expert", "cinematic", "energetic", "mysterious", "warm-narrative"):
        tone = "calm-authoritative"
    return {
        "source_url": url,
        "title": title,
        "suggested_name": name,
        "suggested_niche": niche[:120],
        "suggested_topic": topic,
        "suggested_audience": "general viewers interested in this topic",
        "suggested_tone": tone,
        "keywords": keywords[:8],
        "products": products[:6],
        "excerpt": text[:1200],
    }


@router.post("/projects/from-url/preview")
async def preview_project_from_url(body: FromUrlPreviewRequest, user=Depends(get_current_user)):
    """Read a website link and suggest create-form fields. Creates nothing:
    the user reviews and edits the suggestions, then creates normally."""
    if user["role"] == "viewer":
        raise HTTPException(status_code=403, detail="Viewers cannot create projects")
    db = get_db()
    data = await _read_project_link(db, user["id"], body.url.strip())
    return _derive_from_url_fields(data, data["url"])


@router.get("/projects")
async def list_projects(user=Depends(get_current_user)):
    db = get_db()
    is_admin = user["role"] == "admin"
    if is_admin:
        q = {"is_demo": {"$ne": True}, "is_template": {"$ne": True}}
        # Admin sees all non-demo across all users, with badge
    else:
        q = {"user_id": user["id"], "is_demo": {"$ne": True}, "is_template": {"$ne": True}}
    projs = await db.projects.find(q, {"_id": 0}).sort("created_at", -1).to_list(5000)
    # Attach derived score labels without recomputing too expensively:
    result = [_ser(project_lease.strip_lease_fields(p)) | {"quality_label": quality_label(int(p.get("quality_score", 0)))} for p in projs]
    # For admin, add flag so frontend can show badge
    if is_admin:
        for r in result:
            r["_is_admin_view"] = True
    return result


# ── BATCH RENDERING — must be BEFORE /projects/{project_id} routes to avoid Starlette capturing "batch" as project_id ──
class BatchRenderRequest(BaseModel):
    project_ids: List[str] = Field(default_factory=list, max_length=20)
    urls: Optional[List[str]] = Field(default=None, max_length=20)
    force: Optional[bool] = False

async def _batch_render_impl(body: BatchRenderRequest, user: dict):
    import logging
    logger = logging.getLogger("facelessforge.batch")
    logger.info("batch_render called user=%s body=%s", user.get("id"), body.model_dump())
    db = get_db()
    from .. import render as render_service
    results = []
    errors = []
    if body.project_ids:
        for pid in body.project_ids[:20]:
            try:
                logger.info("batch pid=%s lookup", pid)
                project = await db.projects.find_one({"id": pid}, {"_id": 0})
                logger.info("batch pid=%s found=%s", pid, bool(project))
                _ensure_project_access(project, user, write=True)
                script = await db.scripts.find_one({"project_id": pid}, {"_id": 0})
                scenes = await db.scenes.find({"project_id": pid}, {"_id": 0}).to_list(100)
                metadata = await db.metadata_packages.find_one({"project_id": pid}, {"_id": 0})
                assets = await db.assets.find({"project_id": pid}, {"_id": 0}).to_list(500)
                check = render_service.validate_prerequisites(project, script, scenes, metadata, assets)
                if not check.get("ok") and not body.force:
                    errors.append({"project_id": pid, "error": "preflight_failed", "details": check})
                    continue
                job = await render_service.queue_render(
                    pid, requested_by=user["id"],
                    expected_inputs=project_lease.render_input_snapshot(project),
                )
                results.append({"project_id": pid, "job_id": job.get("id"), "status": job.get("status")})
            except Exception as e:
                logger.exception("batch pid=%s error %s", pid, e)
                errors.append({"project_id": pid, "error": str(e)})
        return {"queued": len(results), "jobs": results, "errors": errors}
    if body.urls:
        for idx, url in enumerate(body.urls[:5]):
            try:
                topic = f"Video from {url}"
                try:
                    from ..scraper import scrape_website
                    data = await scrape_website(url)
                    topic = (data.get("text") or topic)[:600] if data else topic
                    title = data.get("title") or f"Batch {idx+1}"
                except Exception:
                    title = f"Batch {idx+1} - {url}"
                pid = str(uuid.uuid4())
                doc = {
                    "id": pid, "user_id": user["id"], "name": title[:120], "niche": "general",
                    "topic": topic, "audience": "general", "tone": "informative", "target_duration": 60,
                    "voice_style": "neutral male narrator", "visual_style": "cinematic b-roll",
                    "monetisation_intent": "batch", "cta_goal": "subscribe", "status": "DRAFT",
                    "quality_score": 0, "estimated_cost": 0.0, "source_url": url,
                    "created_at": _now(), "updated_at": _now(),
                }
                await db.projects.insert_one(doc)
                if body.force:
                    job = await render_service.queue_render(pid, requested_by=user["id"])
                    results.append({"project_id": pid, "job_id": job.get("id"), "status": job.get("status"), "source_url": url})
                else:
                    results.append({"project_id": pid, "status": "created", "source_url": url, "next": "generate-script -> generate-scenes -> render/start"})
            except Exception as e:
                errors.append({"url": url, "error": str(e)})
        return {"queued": len(results), "jobs": results, "errors": errors}
    raise HTTPException(status_code=400, detail="provide project_ids (up to 20) or urls (up to 5)")

# Alias that won't collide with /projects/{project_id}/render — primary batch endpoint
@router.post("/batch/render")
async def batch_render_alias(body: BatchRenderRequest, user=Depends(get_current_user)):
    return await _batch_render_impl(body, user)

# Also keep the original path for spec compliance, but Starlette needs it before param routes
# We register it here (before param routes) so it takes precedence over /projects/{project_id}/render
@router.post("/projects/batch/render")
async def batch_render(body: BatchRenderRequest, user=Depends(get_current_user)):
    return await _batch_render_impl(body, user)


@router.get("/projects/{project_id}")
async def get_project(project_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user)
    return await _attach_project_view(db, project)


@router.patch("/projects/{project_id}")
async def update_project(project_id: str, body: ProjectUpdate, user=Depends(get_current_user)):
    """Partial project update.

    Writes to render-input fields (production mode, commercial ground truth,
    target duration) run under the project's render lease. The same lease
    serializes render submission and render release, so validation, the
    active-render check and the write are one atomic contract across workers.
    The write itself is fenced on the lease holder and fence.
    """
    from .. import render as render_service

    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    patch = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    if "target_duration" in patch:
        _td = int(patch["target_duration"])
        if _td > 1800:
            raise HTTPException(status_code=422, detail="Videos are capped at 30 minutes for now")
        if _td < 30:
            raise HTTPException(status_code=422, detail="Videos need to be at least 30 seconds")
    commercial_fields = {"production_mode", "client_name", "structured_brief", "verified_cta"}

    def _mode_lock_conflict() -> HTTPException:
        return HTTPException(
            status_code=409,
            detail=(
                "Cannot change production_mode while a render is active; "
                "wait for the render to finish or cancel it first."
            ),
        )

    if not patch:
        return await _attach_project_view(db, project)

    if not (set(patch) & set(project_lease.RENDER_INPUT_FIELDS)):
        # Non-render-input edits (e.g. auto_post) keep their previous behaviour.
        patch["updated_at"] = _now()
        await db.projects.update_one({"id": project_id}, {"$set": patch})
        return await _attach_project_view(db, await db.projects.find_one({"id": project_id}, {"_id": 0}))

    lease = await project_lease.acquire(
        db, project_id, project_lease.RENDER_LEASE, ttl_seconds=project_lease.RENDER_LEASE_TTL_SECONDS,
    )
    if lease is None:
        raise HTTPException(
            status_code=409,
            detail="The project is being updated or a render is being submitted or released; retry shortly.",
        )
    try:
        # Re-read under the lease: validation must see the state the write will replace.
        current = await db.projects.find_one({"id": project_id}, {"_id": 0})
        if current is None:
            raise HTTPException(status_code=404, detail="Project not found")
        mode_switching = "production_mode" in patch and patch["production_mode"] != current.get("production_mode")
        if mode_switching:
            # The render worker snapshots production_mode when the job starts and
            # gates release/auto-post with it. A mode switch while a render is
            # active could ungate an editorial auto-post or record commercial
            # metadata the new mode never validated. Refuse while active.
            if await render_service.is_render_active(project_id):
                raise _mode_lock_conflict()
        if commercial_fields.intersection(patch):
            merged = {**current, **patch}
            # Creation parity: an editorial project must not carry commercial
            # ground truth, so a later commercial switch validates against fresh
            # client data instead of inheriting stale values.
            if merged.get("production_mode") == "editorial":
                patch.update({
                    "client_name": None,
                    "structured_brief": None,
                    "verified_cta": None,
                    "brand_assets_supplied": False,
                })
            errors = commercial_project_errors({**current, **patch})
            if errors:
                raise HTTPException(
                    status_code=422,
                    detail="Commercial project requires: " + ", ".join(errors),
                )
        patch["updated_at"] = _now()
        result = await db.projects.update_one({"id": project_id, **lease.guard()}, {"$set": patch})
        if getattr(result, "matched_count", 0) != 1:
            # Fenced: the lease expired and was taken over. Nothing was written.
            raise HTTPException(
                status_code=409,
                detail="The project lease was lost during the update; nothing was changed. Retry.",
            )
    finally:
        await project_lease.release(db, lease)
    return await _attach_project_view(db, await db.projects.find_one({"id": project_id}, {"_id": 0}))


@router.delete("/projects/{project_id}")
async def delete_project(project_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    await db.projects.delete_one({"id": project_id})
    await db.scripts.delete_many({"project_id": project_id})
    await db.scenes.delete_many({"project_id": project_id})
    await db.metadata_packages.delete_many({"project_id": project_id})
    await db.assets.delete_many({"project_id": project_id})
    await db.render_jobs.delete_many({"project_id": project_id})
    return {"ok": True}


# ============================ GENERATION ============================

def _log_cost(db, project_id: str, operation: str, tokens: int, cost: float, provider: str = None, model: str = None):
    return db.cost_logs.insert_one({
        "id": str(uuid.uuid4()),
        "project_id": project_id,
        "provider": provider or "unknown",
        "model": model,
        "operation": operation,
        "tokens_used": tokens,
        "characters_used": 0,
        "estimated_cost": cost,
        "created_at": _now(),
    })


def _real_spend():
    from ..cost_telemetry import pop_spend
    return pop_spend()


@router.post("/projects/{project_id}/generate-script")
async def generate_script_endpoint(project_id: str, user=Depends(get_current_user)):
    if check_credits:
        await check_credits(user, required=1)
    db = get_db()
    await _enforce_cost_limit(db, user)
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    expected_revision = int(project.get("content_revision") or 0)
    data = await gen.generate_script(project)
    existing_script = await db.scripts.find_one({"project_id": project_id}, {"_id": 0})
    old_text = " ".join(str((existing_script or {}).get("full_script") or "").split())
    new_text = " ".join(str((data or {}).get("full_script") or "").split())
    invalidated: dict = {}
    doc = {
        "id": (existing_script or {}).get("id") or str(uuid.uuid4()),
        "project_id": project_id,
        **data,
        "source": "ai_generated",
        "created_at": (existing_script or {}).get("created_at") or _now(),
        "updated_at": _now(),
    }
    if existing_script and old_text != new_text:
        invalidated = await _publish_script_change(
            db, project, project_id, document=doc, expected_revision=expected_revision,
        )
    else:
        if existing_script and "content_revision" in existing_script:
            doc["content_revision"] = int(existing_script.get("content_revision") or 0)
        else:
            doc["content_revision"] = expected_revision
        await _replace_script_if_current(db, project_id, doc, expected_revision=expected_revision)
    _spend = _real_spend()
    await _log_cost(db, project_id, "script", tokens=_spend["input_tokens"] + _spend["output_tokens"], cost=_spend["usd"], provider=_spend["provider"], model=_spend["model"])
    await db.projects.update_one({"id": project_id}, {"$set": {"estimated_cost": float(project.get("estimated_cost", 0)) + _spend["usd"], "updated_at": _now()}})
    view = await _attach_project_view(db, await db.projects.find_one({"id": project_id}, {"_id": 0}))
    return _script_invalidation_view(view, invalidated)


@router.post("/projects/{project_id}/generate-scenes")
async def generate_scenes_endpoint(project_id: str, request: Request, user=Depends(get_current_user)):
    if check_credits:
        await check_credits(user, required=1)
    db = get_db()
    await _enforce_cost_limit(db, user)
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    script = await db.scripts.find_one({"project_id": project_id}, {"_id": 0})
    if not script:
        raise HTTPException(status_code=400, detail="Generate a script before scenes")
    if not revisions_match(project, script):
        raise HTTPException(status_code=409, detail="Script and derived scenes are not one revision. Retry after the script change finishes.")
    expected_revision = int(script.get("content_revision") if "content_revision" in script else project.get("content_revision") or 0)
    # preserveSceneCount is accepted and ignored. Scene count follows the
    # selected narration budget; telling the client the old count was kept was a lie.
    try:
        body = await request.json()
    except Exception:
        body = {}
    if isinstance(body, dict) and body.get("preserveSceneCount"):
        __import__("logging").getLogger("facelessforge.routes").info(
            "preserveSceneCount ignored; scene count follows target duration project=%s target=%s",
            project_id, project.get("target_duration"),
        )
    try:
        scenes = await gen.generate_scene_plan(project, script)
    except Exception as e:  # noqa: BLE001
        logger = __import__("logging").getLogger("facelessforge.routes")
        logger.warning("generate_scene_plan failed project=%s: %s — using fallback", project_id, e)
        scenes = await gen.generate_scene_plan(project, {"full_script": script.get("full_script", "") or project.get("topic") or "test"})
    for sc in scenes:
        sc["id"] = str(uuid.uuid4())
        sc["project_id"] = project_id
        sc["content_revision"] = expected_revision
        sc["created_at"] = _now()
        sc["updated_at"] = _now()
    await _commit_scene_plan(db, project_id, scenes, expected_revision)
    _spend = _real_spend()
    await _log_cost(db, project_id, "scenes", tokens=_spend["input_tokens"] + _spend["output_tokens"], cost=_spend["usd"], provider=_spend["provider"], model=_spend["model"])
    await db.projects.update_one({"id": project_id}, {"$set": {"estimated_cost": float(project.get("estimated_cost", 0)) + _spend["usd"], "updated_at": _now()}})
    return await _attach_project_view(db, await db.projects.find_one({"id": project_id}, {"_id": 0}))


@router.post("/projects/{project_id}/scenes/repair-timeline")
async def repair_scene_timeline(project_id: str, user=Depends(get_current_user)):
    """Make stored scene ranges contiguous from their durations.

    Does not change the selected target duration, narration text, or call a provider.
    """
    from .. import render as render_service
    from ..timing import contiguous_timeline_from_durations

    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    if user["role"] == "viewer":
        raise HTTPException(status_code=403, detail="Viewer cannot repair scene timing")
    if await render_service.is_render_active(project_id):
        raise HTTPException(status_code=409, detail="A render is in progress for this project.")
    scenes = await db.scenes.find({"project_id": project_id}, {"_id": 0}).sort("scene_number", 1).to_list(500)
    repaired = contiguous_timeline_from_durations(scenes)
    now = _now()
    for scene in repaired:
        if not scene.get("id"):
            continue
        await db.scenes.update_one(
            {"id": scene["id"], "project_id": project_id},
            {"$set": {
                "start_time": scene["start_time"],
                "end_time": scene["end_time"],
                "duration": scene["duration"],
                "start_frame": scene["start_frame"],
                "end_frame": scene["end_frame"],
                "duration_frames": scene["duration_frames"],
                "updated_at": now,
            }},
        )
    return await _attach_project_view(db, await db.projects.find_one({"id": project_id}, {"_id": 0}))


@router.post("/projects/generate-scenes")
async def generate_scenes_shim(request: Request):
    """Shim for POST /api/projects/generate-scenes — accepts JSON {project_id, script, topic, niche, target_duration}.

    Public (no auth) so health checks and external callers can test auto-gen without a full project lifecycle.
    Never 500: falls back to deterministic generation if LLM times out or keys missing.
    Returns {"scenes": [...]} where scenes is always an array.
    """
    try:
        body = await request.json()
    except Exception:
        body = {}
    project_id = (body.get("project_id") or "test").strip() or "test"
    script_text = body.get("script") or body.get("full_script") or body.get("topic") or "test 450 word flow"
    if isinstance(script_text, dict):
        script_text = script_text.get("full_script") or str(script_text)
    topic = body.get("topic") or (script_text[:60] if isinstance(script_text, str) else "test")
    niche = body.get("niche") or "general"
    target_duration = int(body.get("target_duration") or body.get("duration") or 300)
    # Build minimal project/script dicts for generation
    project = {
        "id": project_id,
        "topic": topic,
        "niche": niche,
        "target_duration": target_duration,
        "tone": body.get("tone") or "documentary",
        "title": topic,
    }
    script = {"full_script": script_text if isinstance(script_text, str) else str(script_text)}
    try:
        # Use timeout to avoid hanging on LLM — Ollama 20s + DeepSeek fallback fits within 60s
        scenes = await asyncio.wait_for(gen.generate_scene_plan(project, script), timeout=60.0)
    except asyncio.TimeoutError:
        logger = __import__("logging").getLogger("facelessforge.routes")
        logger.warning("generate-scenes shim timeout project=%s — fallback", project_id)
        scenes = await gen.generate_scene_plan(project, {"full_script": script_text[:2000] or "fallback script"})
    except Exception as e:  # noqa: BLE001
        logger = __import__("logging").getLogger("facelessforge.routes")
        logger.warning("generate-scenes shim failed project=%s: %s — fallback", project_id, e)
        # Deterministic fallback: sync call
        try:
            scenes = await gen.generate_scene_plan(project, {"full_script": script_text[:2000] or "fallback script"})
        except Exception as e2:  # noqa: BLE001
            logger.error("fallback also failed: %s", e2)
            scenes = [
                {
                    "scene_number": 1,
                    "start_time": 0.0,
                    "end_time": float(target_duration),
                    "duration": float(target_duration),
                    "narration_text": script_text[:500] or "Test scene narration",
                    "visual_direction": "forest nature b-roll",
                    "caption_text": "Test scene",
                    "search_terms": ["forest", "nature", "trees"],
                    "id": str(uuid.uuid4()),
                    "project_id": project_id,
                }
            ]
    # Ensure scenes is list
    if not isinstance(scenes, list):
        scenes = []
    # Attach ids if missing
    for sc in scenes:
        sc.setdefault("id", str(uuid.uuid4()))
        sc.setdefault("project_id", project_id)
    return {"scenes": scenes, "project_id": project_id, "count": len(scenes)}


@router.post("/projects/{project_id}/generate-metadata")
async def generate_metadata_endpoint(project_id: str, user=Depends(get_current_user)):
    if check_credits:
        await check_credits(user, required=1)
    db = get_db()
    await _enforce_cost_limit(db, user)
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    script = await db.scripts.find_one({"project_id": project_id}, {"_id": 0})
    scenes = await db.scenes.find({"project_id": project_id}).sort("scene_number", 1).to_list(500)
    if not script:
        raise HTTPException(status_code=400, detail="Generate a script before metadata")
    data = await gen.generate_metadata(project, script, scenes)
    duration_s = None
    try:
        duration_s = float(project.get("target_duration") or 0) or None
    except (TypeError, ValueError):
        duration_s = None
    data["chapters"] = gen.normalize_chapters(data.get("chapters"), duration_seconds=duration_s)
    if not data["chapters"]:
        data["chapters"] = gen.normalize_chapters(gen.chapters_from_scenes(scenes), duration_seconds=duration_s)
    if data.get("selected_title"):
        data["selected_title"] = gen.humanize_title(data.get("selected_title"))
    if data.get("title_options"):
        data["title_options"] = [gen.humanize_title(t) for t in data.get("title_options") or []]
    doc = {
        "id": str(uuid.uuid4()),
        "project_id": project_id,
        **data,
        "created_at": _now(),
        "updated_at": _now(),
    }
    await db.metadata_packages.replace_one({"project_id": project_id}, doc, upsert=True)
    _spend = _real_spend()
    await _log_cost(db, project_id, "metadata", tokens=_spend["input_tokens"] + _spend["output_tokens"], cost=_spend["usd"], provider=_spend["provider"], model=_spend["model"])
    await db.projects.update_one({"id": project_id}, {"$set": {"estimated_cost": float(project.get("estimated_cost", 0)) + _spend["usd"], "updated_at": _now()}})

    # Auto-create thumbnail briefs
    try:
        concepts = await gen.generate_thumbnail_concepts(project, script, data)
        await db.assets.delete_many({"project_id": project_id, "asset_type": "thumbnail_concept"})
        for concept in concepts:
            await db.assets.insert_one({
                "id": __import__("uuid").uuid4().hex,
                "project_id": project_id,
                "asset_type": "thumbnail_concept",
                "brief": concept,
                "status": "pending",
                "created_at": _now(),
                "updated_at": _now(),
            })
    except Exception:
        logging.getLogger("facelessforge.routes").exception(
            "thumbnail concept generation failed after metadata project=%s", project_id,
        )

    return await _attach_project_view(db, await db.projects.find_one({"id": project_id}, {"_id": 0}))


@router.post("/projects/{project_id}/generate-thumbnails")
async def generate_thumbnails_endpoint(project_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    script = await db.scripts.find_one({"project_id": project_id}, {"_id": 0}) or {}
    metadata = await db.metadata_packages.find_one({"project_id": project_id}, {"_id": 0})
    concepts = await gen.generate_thumbnail_concepts(project, script, metadata)
    # Upsert as assets (type=thumbnail_concept)
    await db.assets.delete_many({"project_id": project_id, "asset_type": "thumbnail_concept"})
    for i, c in enumerate(concepts, start=1):
        await db.assets.insert_one({
            "id": str(uuid.uuid4()),
            "project_id": project_id,
            "name": f"Thumbnail Concept #{i}",
            "asset_type": "thumbnail_concept",
            "file_path": None,
            "source": "llm" if os.environ.get("EMERGENT_LLM_KEY") else "fallback",
            "tags": ["thumbnail", "concept"],
            "status": "ready",
            "brief": c,
            "created_at": _now(),
            "updated_at": _now(),
        })
    _spend = _real_spend()
    await _log_cost(db, project_id, "thumbnails", tokens=_spend["input_tokens"] + _spend["output_tokens"], cost=_spend["usd"], provider=_spend["provider"], model=_spend["model"])
    await db.projects.update_one({"id": project_id}, {"$set": {"estimated_cost": float(project.get("estimated_cost", 0)) + _spend["usd"], "updated_at": _now()}})
    return await _attach_project_view(db, await db.projects.find_one({"id": project_id}, {"_id": 0}))


@router.post("/projects/{project_id}/render/validate")
@router.post("/projects/{project_id}/render")
async def prepare_render(project_id: str, user=Depends(get_current_user)):
    """Validate render prerequisites only — this endpoint never renders.

    Canonical path is /render/validate; /render is kept as a legacy alias.
    The validation record it writes is NOT a render job: it carries no
    output_path and is never marked COMPLETED. Real renders go through
    POST /projects/{project_id}/render/start (or /render/full).
    """
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)

    script = await db.scripts.find_one({"project_id": project_id}, {"_id": 0})
    scenes = await db.scenes.find({"project_id": project_id}, {"_id": 0}).to_list(500)
    metadata = await db.metadata_packages.find_one({"project_id": project_id}, {"_id": 0})
    assets = await db.assets.find({"project_id": project_id}, {"_id": 0}).to_list(500)

    missing = []
    if not script: missing.append("script")
    if not scenes: missing.append("scenes")
    if not metadata: missing.append("metadata")

    job_id = str(uuid.uuid4())
    if missing:
        job = {
            "id": job_id,
            "project_id": project_id,
            "status": "FAILED",
            "progress": 0,
            "current_step": "validation",
            "output_path": None,
            "error_message": f"Missing: {', '.join(missing)}",
            "started_at": _now(),
            "completed_at": _now(),
            "created_at": _now(),
            "updated_at": _now(),
        }
        await db.render_jobs.insert_one(job)
        return await _attach_project_view(db, await db.projects.find_one({"id": project_id}, {"_id": 0}))

    job = {
        "id": job_id,
        "project_id": project_id,
        "kind": "validation",
        "status": "READY_TO_RENDER",
        "progress": 80,
        "current_step": "ready_to_render",
        "output_path": None,
        "error_message": None,
        "started_at": _now(),
        "completed_at": _now(),
        "created_at": _now(),
        "updated_at": _now(),
    }
    await db.render_jobs.insert_one(job)
    return await _attach_project_view(db, await db.projects.find_one({"id": project_id}, {"_id": 0}))


# ============================ SCRIPT / METADATA EDIT ============================

@router.patch("/projects/{project_id}/script")
async def update_script(project_id: str, body: ScriptUpdate, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    if user["role"] == "viewer":
        raise HTTPException(status_code=403, detail="Viewer cannot edit")
    patch = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    patch.pop("source", None)
    source = (body.source or "").strip().lower() or None
    if source not in (None, "manual", "ai_generated"):
        raise HTTPException(status_code=422, detail="source must be 'manual' or 'ai_generated'")
    if "full_script" in patch:
        import re as _re
        cleaned = (patch["full_script"] or "").replace("\x00", "").strip()
        if len(cleaned) > 60000:
            raise HTTPException(status_code=422, detail="Script exceeds 60000 characters")
        words = len(_re.findall(r"\b\w+\b", cleaned))
        existing = await db.scripts.find_one({"project_id": project_id}, {"_id": 0})
        if not existing:
            # Manual-save path: creating the project's first script without any LLM call.
            if words < 20:
                raise HTTPException(status_code=422, detail="Script needs at least 20 words")
            if source is None:
                source = "manual"
        elif not cleaned:
            raise HTTPException(status_code=422, detail="Script cannot be empty")
        patch["full_script"] = cleaned
        patch["word_count"] = words
        patch["estimated_duration"] = int(words / 2.5)
        try:
            narration = float(project.get("target_duration") or 30) - (
                0.0 if project.get("production_mode") == "commercial_ad" else 2.5
            )
            budget = gen.target_word_count(max(narration, 1.0))
        except Exception:
            budget = None
        patch["word_budget"] = budget
        patch["budget_coverage"] = round(words / budget, 3) if budget else None
    if source is not None:
        patch["source"] = source
    patch["updated_at"] = _now()
    invalidated: dict = {}
    script_changed = False
    previous_script = None
    if "full_script" in patch:
        previous_script = await db.scripts.find_one({"project_id": project_id}, {"_id": 0})
        previous_text = " ".join(str((previous_script or {}).get("full_script") or "").split())
        new_text = " ".join(str(patch["full_script"] or "").split())
        script_changed = bool(previous_script) and previous_text != new_text
        if script_changed:
            # Dependent drafts quote the old script. Clear hook fields in the
            # same write; delete those drafts only after the write succeeds.
            patch.setdefault("selected_hook", "")
            patch.setdefault("cta_block", "")
            patch.setdefault("retention_beats", [])
    if "full_script" not in patch:
        previous_script = await db.scripts.find_one({"project_id": project_id}, {"_id": 0})
    expected_revision = int(project.get("content_revision") or 0)
    if script_changed:
        invalidated = await _publish_script_change(
            db, project, project_id, patch=patch, expected_revision=expected_revision,
        )
    elif previous_script is not None and not revisions_match(project, previous_script):
        await _finish_open_revision(db, project, project_id)
        await db.scripts.update_one(
            {"project_id": project_id},
            {"$set": patch},
        )
    else:
        await db.scripts.update_one(
            {"project_id": project_id},
            {"$set": patch, "$setOnInsert": {"id": str(uuid.uuid4()), "project_id": project_id, "created_at": _now()}},
            upsert=True,
        )
    view = await _attach_project_view(db, project)
    return _script_invalidation_view(view, invalidated)


async def _content_leases(db, project_id: str):
    """Hold render and asset leases for the whole script publish.

    Render submission and stock attachment take these same leases, so they
    cannot read a new script beside old scenes.
    """
    render_lease = await project_lease.acquire(
        db, project_id, project_lease.RENDER_LEASE, ttl_seconds=project_lease.RENDER_LEASE_TTL_SECONDS,
    )
    if render_lease is None:
        raise HTTPException(status_code=409, detail="A render is being submitted; retry the script change.")
    asset_lease = await project_lease.acquire(
        db, project_id, project_lease.ASSET_LEASE, ttl_seconds=project_lease.ASSET_LEASE_TTL_SECONDS,
    )
    if asset_lease is None:
        await project_lease.release(db, render_lease)
        raise HTTPException(
            status_code=409,
            detail="Assets are being attached; retry the script change before replacing dependent drafts.",
        )
    return render_lease, asset_lease


async def _clear_script_derivatives(db, project: dict, project_id: str) -> dict:
    """Unassign client uploads and delete generated drafts. Caller holds the leases."""
    client_types = sorted(CLIENT_VISUAL_TYPES | {"brand_logo"})
    await db.assets.update_many(
        {"project_id": project_id, "asset_type": {"$in": client_types}},
        {"$set": {"scene_id": None, "updated_at": _now()}},
    )
    scenes_res = await db.scenes.delete_many({"project_id": project_id})
    meta_res = await db.metadata_packages.delete_many({"project_id": project_id})
    assets_res = await db.assets.delete_many({
        "project_id": project_id,
        "asset_type": {"$in": [
            "stock_video", "stock_image", "thumbnail_concept",
            "voiceover_audio", "generated_thumbnail",
        ]},
    })
    return {
        "scenes": getattr(scenes_res, "deleted_count", 0),
        "metadata": getattr(meta_res, "deleted_count", 0),
        "assets": getattr(assets_res, "deleted_count", 0),
    }


_STALE_SCRIPT = "The script changed while this was being prepared. The newer script was kept."


def _seen_revision(doc: Optional[dict]) -> int:
    return int((doc or {}).get("content_revision") or 0)


def _script_revision(script: Optional[dict], fallback: int) -> int:
    if script and "content_revision" in script:
        return int(script.get("content_revision") or 0)
    return fallback


def _lease_guard(render_lease, asset_lease) -> dict:
    return {**render_lease.guard(), **asset_lease.guard()}


async def _replace_script_if_current(db, project_id: str, document: dict, *, expected_revision: int) -> None:
    """Write a script that does not change narration, without dropping its revision.

    Refuses when the published revision moved. A newer edit is left in place.
    """
    render_lease, asset_lease = await _content_leases(db, project_id)
    try:
        async def mutate(fenced):
            fresh = await fenced.projects.find_one({"id": project_id}, {"_id": 0})
            script = await fenced.scripts.find_one({"project_id": project_id}, {"_id": 0})
            if fresh is None or _seen_revision(fresh) != int(expected_revision):
                raise HTTPException(status_code=409, detail=_STALE_SCRIPT)
            if script and "content_revision" in script and _script_revision(script, expected_revision) != int(expected_revision):
                raise HTTPException(status_code=409, detail=_STALE_SCRIPT)
            stored = dict(document)
            stored["content_revision"] = _script_revision(script, expected_revision)
            await fenced.scripts.replace_one({"project_id": project_id}, stored, upsert=True)

        await asset_commit.run(db, asset_lease, mutate)
    finally:
        await project_lease.release(db, asset_lease)
        await project_lease.release(db, render_lease)


async def _commit_scene_plan(db, project_id: str, scenes: list, expected_revision: int) -> None:
    """Store a scene plan only while it still belongs to the script it was built from."""
    render_lease, asset_lease = await _content_leases(db, project_id)
    try:
        async def mutate(fenced):
            fresh = await fenced.projects.find_one({"id": project_id}, {"_id": 0})
            script = await fenced.scripts.find_one({"project_id": project_id}, {"_id": 0})
            if fresh is None or _seen_revision(fresh) != int(expected_revision) or not revisions_match(fresh, script):
                raise HTTPException(
                    status_code=409,
                    detail="The script changed while scenes were being planned. The newer script was kept.",
                )
            if _script_revision(script, expected_revision) != int(expected_revision):
                raise HTTPException(
                    status_code=409,
                    detail="The script changed while scenes were being planned. The newer script was kept.",
                )
            await fenced.scenes.delete_many({"project_id": project_id})
            if scenes:
                await fenced.scenes.insert_many([dict(scene) for scene in scenes])
            owned = await fenced.projects.update_one(
                {"id": project_id, **_lease_guard(render_lease, asset_lease)},
                {"$set": {"scene_plan_revision": int(expected_revision), "updated_at": _now()}},
            )
            if getattr(owned, "matched_count", 0) != 1:
                raise HTTPException(status_code=409, detail="Scene planning lost its lease. Generate scenes again.")

        await asset_commit.run(db, asset_lease, mutate)
    finally:
        await project_lease.release(db, asset_lease)
        await project_lease.release(db, render_lease)


async def _finish_open_revision(db, project: dict, project_id: str) -> None:
    """Close a publish that stored the script and then stopped.

    The script document already on disk stays. If the only problem is a missing
    revision stamp, that stamp is restored and drafts are kept. A real interrupted
    publish clears derived drafts, then the project revision catches up.
    """
    render_lease, asset_lease = await _content_leases(db, project_id)
    try:
        async def mutate(fenced):
            fresh = await fenced.projects.find_one({"id": project_id}, {"_id": 0}) or {}
            script = await fenced.scripts.find_one({"project_id": project_id}, {"_id": 0})
            if revisions_match(fresh, script):
                return
            project_rev = _seen_revision(fresh)
            derivatives = fresh.get("derivatives_revision")
            derivatives_match = derivatives is None or int(derivatives) == project_rev
            if script and "content_revision" not in script and fresh.get("content_consistent") is not False and derivatives_match:
                await fenced.scripts.update_one(
                    {"project_id": project_id},
                    {"$set": {"content_revision": project_rev}},
                )
                project["content_revision"] = project_rev
                project["content_consistent"] = True
                return
            if script and "content_revision" in script:
                revision = int(script.get("content_revision") or 0)
            else:
                revision = project_rev
                if script is not None:
                    await fenced.scripts.update_one(
                        {"project_id": project_id},
                        {"$set": {"content_revision": revision}},
                    )
            await _clear_script_derivatives(fenced, project, project_id)
            owned = await fenced.projects.update_one(
                {"id": project_id, **_lease_guard(render_lease, asset_lease)},
                {"$set": {
                    "content_revision": revision,
                    "derivatives_revision": revision,
                    "content_consistent": True,
                    "selected_voiceover_asset_id": None,
                    "selected_thumbnail_asset_id": None,
                    "updated_at": _now(),
                }, "$unset": {"voice_fit": ""}},
            )
            if getattr(owned, "matched_count", 0) != 1:
                raise HTTPException(status_code=409, detail="Script recovery lost its lease. Save the script again.")
            project["content_revision"] = revision
            project["derivatives_revision"] = revision
            project["content_consistent"] = True
            project["selected_voiceover_asset_id"] = None
            project["selected_thumbnail_asset_id"] = None
            project.pop("voice_fit", None)

        await asset_commit.run(db, asset_lease, mutate)
    finally:
        await project_lease.release(db, asset_lease)
        await project_lease.release(db, render_lease)


async def _publish_script_change(
    db, project: dict, project_id: str, *, document: dict = None, patch: dict = None, expected_revision: int,
) -> dict:
    """Store a new script and drop old drafts before either is visible together.

    The caller passes the revision it read before any slow work. Under the
    asset-commit barrier that revision is compared again. A newer script is
    kept and this result is refused. Lease expiry cannot let another publisher
    in until the barrier is released, and every project write also requires
    the lease tokens captured for this attempt.
    """
    from .. import render as render_service

    render_lease, asset_lease = await _content_leases(db, project_id)
    try:
        active_render = await db.render_jobs.find_one(
            {"project_id": project_id, "status": {"$in": list(render_service.ACTIVE_RENDER_STATUS_VALUES)}},
            {"_id": 0, "id": 1},
        )
        if active_render:
            raise HTTPException(status_code=409, detail="A render is in progress; the script change was not kept.")

        async def mutate(fenced):
            fresh = await fenced.projects.find_one({"id": project_id}, {"_id": 0})
            script = await fenced.scripts.find_one({"project_id": project_id}, {"_id": 0})
            if fresh is None or _seen_revision(fresh) != int(expected_revision):
                raise HTTPException(status_code=409, detail=_STALE_SCRIPT)
            if script and "content_revision" in script and _script_revision(script, expected_revision) != int(expected_revision):
                raise HTTPException(status_code=409, detail=_STALE_SCRIPT)
            new_rev = int(expected_revision) + 1
            if document is not None:
                stored = dict(document)
                stored["content_revision"] = new_rev
                await fenced.scripts.replace_one({"project_id": project_id}, stored, upsert=True)
            else:
                stored_patch = dict(patch or {})
                stored_patch["content_revision"] = new_rev
                await fenced.scripts.update_one(
                    {"project_id": project_id},
                    {"$set": stored_patch, "$setOnInsert": {"id": str(uuid.uuid4()), "project_id": project_id, "created_at": _now()}},
                    upsert=True,
                )
            owned = await fenced.projects.update_one(
                {"id": project_id, **_lease_guard(render_lease, asset_lease)},
                {"$set": {"content_consistent": False, "updated_at": _now()}},
            )
            if getattr(owned, "matched_count", 0) != 1:
                raise HTTPException(status_code=409, detail="Script publish lost its lease. Save the script again to finish.")
            invalidated = await _clear_script_derivatives(fenced, project, project_id)
            published = await fenced.projects.update_one(
                {"id": project_id, **_lease_guard(render_lease, asset_lease)},
                {"$set": {
                    "content_revision": new_rev,
                    "derivatives_revision": new_rev,
                    "content_consistent": True,
                    "selected_voiceover_asset_id": None,
                    "selected_thumbnail_asset_id": None,
                    "updated_at": _now(),
                }, "$unset": {"voice_fit": ""}},
            )
            if getattr(published, "matched_count", 0) != 1:
                raise HTTPException(status_code=409, detail="Script publish lost its lease. Save the script again to finish.")
            project["content_revision"] = new_rev
            project["derivatives_revision"] = new_rev
            project["content_consistent"] = True
            project["selected_voiceover_asset_id"] = None
            project["selected_thumbnail_asset_id"] = None
            project.pop("voice_fit", None)
            return invalidated

        return await asset_commit.run(db, asset_lease, mutate)
    finally:
        await project_lease.release(db, asset_lease)
        await project_lease.release(db, render_lease)


def _script_invalidation_view(view: dict, invalidated: dict) -> dict:
    if invalidated and any(invalidated.values()):
        view["script_invalidated"] = invalidated
        view["script_notice"] = (
            "Script updated — regenerate scenes, metadata, and voiceover. "
            "Completed videos were kept."
        )
    return view


@router.patch("/projects/{project_id}/metadata")
async def update_metadata(project_id: str, body: MetadataUpdate, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    patch = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    if "chapters" in patch:
        from ..generation import normalize_chapters
        duration_s = None
        try:
            duration_s = float(project.get("target_duration") or 0) or None
        except (TypeError, ValueError):
            duration_s = None
        patch["chapters"] = normalize_chapters(patch.get("chapters"), duration_seconds=duration_s)
    patch["updated_at"] = _now()
    await db.metadata_packages.update_one({"project_id": project_id}, {"$set": patch})
    return await _attach_project_view(db, project)


# ============================ ASSETS ============================

CLIENT_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
CLIENT_VIDEO_EXTS = {".mp4", ".mov", ".webm"}
CLIENT_AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".ogg", ".flac"}
CLIENT_UPLOAD_TYPES = {
    "client_image", "client_video", "before_after",
    "brand_image", "brand_logo", "voiceover_audio",
}
BRAND_UPLOAD_TYPES = {"brand_image", "brand_logo"}
CLIENT_IMAGE_MAX_BYTES = 15 * 1024 * 1024
CLIENT_VIDEO_MAX_BYTES = 60 * 1024 * 1024
CLIENT_AUDIO_MAX_BYTES = 20 * 1024 * 1024
CLIENT_VIDEO_MAX_SECONDS = 600.0
CLIENT_IMAGE_MAX_PIXELS = 50_000_000


def _inspect_client_image(raw: bytes) -> tuple[int, int]:
    """Validate image bytes and return (width, height)."""
    from PIL import Image
    try:
        with Image.open(io.BytesIO(raw)) as image:
            width, height = image.size
            image.verify()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail="File is not a decodable image") from exc
    if width <= 0 or height <= 0:
        raise HTTPException(status_code=422, detail="Image has no usable dimensions")
    if width * height > CLIENT_IMAGE_MAX_PIXELS:
        raise HTTPException(status_code=422, detail="Image dimensions are too large")
    return width, height


async def _inspect_client_video(path: Path) -> tuple[int, int, float]:
    """Validate video bytes with ffprobe and return (width, height, duration)."""
    from ..verify import ffprobe_video_duration, ffprobe_video_stream
    try:
        stream = await ffprobe_video_stream(str(path))
        duration = await ffprobe_video_duration(str(path))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail="File is not a decodable video") from exc
    width, height = int(stream.get("width") or 0), int(stream.get("height") or 0)
    if width <= 0 or height <= 0 or duration <= 0:
        raise HTTPException(status_code=422, detail="Video has no usable stream")
    if duration > CLIENT_VIDEO_MAX_SECONDS:
        raise HTTPException(status_code=422, detail="Client video exceeds 600 seconds")
    return width, height, duration


def _inspect_client_audio(path: Path) -> float:
    """Validate audio bytes and return duration in seconds."""
    # probe_audio shells out to ffprobe; a missing/broken binary must degrade
    # to the same 422 the video path raises instead of a bare 500.
    try:
        info = audio_mix_service.probe_audio(path)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail="File is not decodable audio") from exc
    info = info or {}
    duration = float(info.get("duration") or 0)
    if not info.get("sample_rate") or duration <= 0:
        raise HTTPException(status_code=422, detail="File is not decodable audio")
    return duration


def _client_upload_kind(asset_type: str, ext: str, content_type: str) -> str:
    """Resolve and validate the requested client asset kind."""
    requested = (asset_type or "").strip().lower()
    ctype = (content_type or "").lower()
    if not requested:
        if ctype.startswith("image/") or ext in CLIENT_IMAGE_EXTS:
            requested = "client_image"
        elif ctype.startswith("video/") or ext in CLIENT_VIDEO_EXTS:
            requested = "client_video"
        elif ctype.startswith("audio/") or ext in CLIENT_AUDIO_EXTS:
            requested = "voiceover_audio"
        else:
            raise HTTPException(status_code=422, detail="Could not determine upload type")
    if requested not in CLIENT_UPLOAD_TYPES:
        raise HTTPException(status_code=422, detail=f"Unsupported asset type {requested}")
    if requested in {"client_image", "brand_image", "brand_logo"} and ext not in CLIENT_IMAGE_EXTS:
        raise HTTPException(status_code=422, detail=f"Unsupported image type {ext or 'unknown'}")
    if requested == "client_video" and ext not in CLIENT_VIDEO_EXTS:
        raise HTTPException(status_code=422, detail=f"Unsupported video type {ext or 'unknown'}")
    if requested == "before_after" and ext not in (CLIENT_IMAGE_EXTS | CLIENT_VIDEO_EXTS):
        raise HTTPException(status_code=422, detail=f"Unsupported before/after type {ext or 'unknown'}")
    if requested == "voiceover_audio" and ext not in CLIENT_AUDIO_EXTS:
        raise HTTPException(status_code=422, detail=f"Unsupported audio type {ext or 'unknown'}")
    return requested


@router.post("/projects/{project_id}/assets/upload")
async def upload_client_asset(
    project_id: str,
    file: UploadFile = File(...),
    scene_id: str = Form(""),
    asset_type: str = Form(""),
    user=Depends(get_current_user),
):
    """Upload a client image/video/brand asset or narration audio.

    Client visuals are scene-bound. Brand assets may be project-level. A
    project-level narration upload becomes the selected full voiceover only
    when no full voiceover is already selected.
    """
    import hashlib
    import mimetypes
    import tempfile

    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    if user["role"] == "viewer":
        raise HTTPException(status_code=403, detail="Viewer cannot upload assets")

    ext = (Path(file.filename or "").suffix or "").lower()
    kind = _client_upload_kind(asset_type, ext, file.content_type or "")
    limit = (
        CLIENT_IMAGE_MAX_BYTES if kind in {"client_image", "brand_image", "brand_logo"}
        else CLIENT_VIDEO_MAX_BYTES if kind in {"client_video", "before_after"}
        else CLIENT_AUDIO_MAX_BYTES
    )
    if kind == "before_after" and ext in CLIENT_IMAGE_EXTS:
        # The half is validated as an image below; hold it to the image budget.
        limit = CLIENT_IMAGE_MAX_BYTES
    # Reject oversized uploads before reading the body into memory.
    if file.size is not None and file.size > limit:
        raise HTTPException(status_code=413, detail=f"File exceeds {limit // (1024 * 1024)} MB")
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=422, detail="Uploaded file is empty")
    if len(raw) > limit:
        raise HTTPException(status_code=413, detail=f"File exceeds {limit // (1024 * 1024)} MB")

    scene = None
    scene_id = (scene_id or "").strip()
    # No scene_id = the project's footage pool: the clip is stored unassigned
    # (and long videos are sliced into 10-second chunks) so it can be assigned
    # to scenes later or picked up by auto-attach, which prefers user footage.
    if scene_id:
        scene = await db.scenes.find_one({"id": scene_id, "project_id": project_id}, {"_id": 0})
        if not scene:
            raise HTTPException(status_code=404, detail="Scene not found for this project")

    width = height = None
    duration = None
    if kind in {"client_image", "brand_image", "brand_logo"}:
        width, height = _inspect_client_image(raw)
    elif kind == "client_video":
        tmp = Path(tempfile.gettempdir()) / f"client-video-{uuid.uuid4().hex}{ext}"
        try:
            tmp.write_bytes(raw)
            width, height, duration = await _inspect_client_video(tmp)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:  # noqa: BLE001
                pass
    elif kind == "before_after":
        if ext in CLIENT_VIDEO_EXTS:
            tmp = Path(tempfile.gettempdir()) / f"client-before-after-{uuid.uuid4().hex}{ext}"
            try:
                tmp.write_bytes(raw)
                width, height, duration = await _inspect_client_video(tmp)
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:  # noqa: BLE001
                    pass
        else:
            width, height = _inspect_client_image(raw)
    else:
        tmp = Path(tempfile.gettempdir()) / f"client-audio-{uuid.uuid4().hex}{ext}"
        try:
            tmp.write_bytes(raw)
            duration = _inspect_client_audio(tmp)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:  # noqa: BLE001
                pass

    from ..storage import get_storage as _gs
    asset_id = str(uuid.uuid4())
    key = f"assets/{project_id}/{asset_id}{ext}"
    mime = mimetypes.guess_type(file.filename or "")[0] or file.content_type or "application/octet-stream"
    staged = _stage_upload_copy(raw, key, ext, prefix="client-asset")
    try:
        saved = _gs().save_file(staged, key, mime)
    except Exception:
        # A storage outage must not orphan the staged copy (up to 60 MB
        # would otherwise leak into $TMPDIR).
        try:
            staged.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass
        raise

    is_full_voice = kind == "voiceover_audio" and not scene_id
    order = None
    start_offset = None
    scene_duration = None
    if scene:
        existing_count = await db.assets.count_documents({
            "project_id": project_id,
            "scene_id": scene_id,
            "asset_type": {"$in": ["stock_video", "stock_image", *CLIENT_VISUAL_TYPES]},
        })
        order = int(existing_count or 0)
        start_offset = order * 3
        scene_duration = _get_scene_duration(scene)

    doc = {
        "id": asset_id,
        "project_id": project_id,
        "scene_id": scene_id or None,
        "name": (file.filename or f"Client {kind}")[:200],
        "asset_type": kind,
        "file_path": str(saved.file_path) if saved.file_path else None,
        "storage_key": saved.key,
        "preview_url": saved.preview_path or saved.url,
        "source": "client_upload",
        "provenance": "user_upload",
        "owner_user_id": user["id"],
        "mime_type": mime,
        "size_bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "width": width,
        "height": height,
        "duration": duration,
        "tags": [],
        "status": "selected" if is_full_voice else ("attached" if scene else "ready"),
        "order": order,
        "start_offset": start_offset,
        "scene_duration": scene_duration,
        "uploaded_at": _now(),
        "created_at": _now(),
        "updated_at": _now(),
    }
    await db.assets.insert_one(dict(doc))
    chunks: list = []
    if kind == "client_video" and (duration or 0) > 12:
        try:
            chunks = await _slice_user_video(db, project_id=project_id, parent=doc, raw=raw, ext=ext, user=user)
        except Exception:  # noqa: BLE001 - slicing must not lose the upload itself
            logging.getLogger("facelessforge.routes").warning("user video slicing failed asset=%s", asset_id, exc_info=True)
            chunks = []
    project_patch = {"updated_at": _now()}
    if kind in BRAND_UPLOAD_TYPES:
        project_patch["brand_assets_supplied"] = True
    if is_full_voice and not project.get("selected_voiceover_asset_id"):
        project_patch["selected_voiceover_asset_id"] = asset_id
    if len(project_patch) > 1:
        await db.projects.update_one({"id": project_id}, {"$set": project_patch})
    out = _ser(doc)
    out["chunks"] = chunks
    return out


@router.post("/projects/{project_id}/assets")
async def create_asset(project_id: str, body: AssetCreate, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    doc = {
        "id": str(uuid.uuid4()),
        "project_id": project_id,
        "name": body.name,
        "asset_type": body.asset_type,
        "file_path": body.file_path,
        "source": body.source,
        "tags": body.tags,
        "status": "ready",
        "created_at": _now(),
        "updated_at": _now(),
    }
    await db.assets.insert_one(doc)
    return _ser(doc)


@router.delete("/projects/{project_id}/assets/{asset_id}")
async def delete_asset(project_id: str, asset_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    await db.assets.delete_one({"id": asset_id, "project_id": project_id})
    return {"ok": True}


@router.patch("/projects/{project_id}/assets/{asset_id}")
async def update_asset_status(project_id: str, asset_id: str, body: AssetStatusUpdate, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    result = await db.assets.update_one(
        {"id": asset_id, "project_id": project_id},
        {"$set": {"status": body.status, "updated_at": _now()}},
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Asset not found")
    asset = await db.assets.find_one({"id": asset_id, "project_id": project_id}, {"_id": 0})
    return _asset_payload(asset)


# ============================ STOCK / PEXELS ============================

@router.get("/stock/meta")
async def stock_meta(user=Depends(get_current_user)):
    """Lightweight endpoint so the UI can show 'mock mode' badge without triggering a search."""
    # Use aggregated mock check — true only if all keys missing or flag set
    if hasattr(stock_service, "is_mock_mode_aggregated"):
        return {"mock": stock_service.is_mock_mode_aggregated()}
    return {"mock": stock_service.is_mock_mode()}


@router.get("/stock/search")
async def stock_search(
    q: str = "",
    source: str = "pexels",
    type: str = "both",
    per_page: int = 12,
):
    """Public stock search for scene picker — GET /api/stock/search?q=&source=pexels|pixabay|unsplash&type=video|image

    Calls Pexels Video API (preferred), Pixabay Video API, or Unsplash API
    depending on source param. Falls back to deterministic mock if provider
    key missing or rate-limited. No auth required so scene picker can query
    quickly; still respects mock mode when keys absent.

    Query params:
      q: search keywords
      source: pexels|pixabay|unsplash (default pexels)
      type: video|image|both (maps to videos/photos/both)
      per_page: 1..40
    """
    query = (q or "").strip()
    source = (source or "pexels").strip().lower()
    if source not in ("pexels", "pixabay", "unsplash"):
        source = "pexels"
    # Map type param to internal MediaType
    t = (type or "both").strip().lower()
    if t in ("video", "videos"):
        media_type = "videos"
    elif t in ("image", "images", "photo", "photos"):
        media_type = "photos"
    else:
        media_type = "both"
    per_page = max(1, min(int(per_page), 40))
    if not query:
        query = "forest"
    # Unsplash only supports images; force photos
    if source == "unsplash" and media_type == "videos":
        media_type = "photos"
    try:
        result = await stock_service.search_stock_with_source(query, source, media_type, per_page)
        return result
    except Exception as e:  # noqa: BLE001
        logger = __import__("logging").getLogger("facelessforge.routes")
        logger.warning("stock/search failed q=%r source=%s type=%s: %s", query[:60], source, media_type, e)
        # Fallback to mock never fails
        from ..stock import _mock_results
        return {"source": "mock", "results": _mock_results(query, media_type, per_page), "mock": True, "query": query, "warning": str(e)}


@router.post("/projects/{project_id}/stock-search")
async def project_stock_search(project_id: str, body: FindAssetsRequest, user=Depends(get_current_user)):
    """Ad-hoc stock search scoped to a project (no scene context). Aggregated Pexels+Pixabay+Unsplash."""
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user)
    query = (body.query or project.get("topic") or project.get("niche") or "").strip()
    if not query:
        raise HTTPException(status_code=400, detail="Provide a query or ensure project has a topic.")
    # Aggregated multi-source — do NOT truncate query server-side, use full body.query
    if hasattr(stock_service, "search_stock_aggregated"):
        return await stock_service.search_stock_aggregated(query, body.media_type, body.per_page)
    return await stock_service.search_stock(query, body.media_type, body.per_page)


@router.post("/projects/{project_id}/scenes/{scene_id}/find-assets")
async def find_scene_assets(project_id: str, scene_id: str, body: FindAssetsRequest, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user)
    scene = await db.scenes.find_one({"id": scene_id, "project_id": project_id}, {"_id": 0})
    if not scene:
        raise HTTPException(status_code=404, detail="Scene not found")

    query = _build_scene_stock_query(scene, project, body.query)
    # Aggregated multi-source — merges Pexels + Pixabay + Unsplash, preserves source field per item
    if hasattr(stock_service, "search_stock_aggregated"):
        return await stock_service.search_stock_aggregated(
            query, body.media_type, body.per_page,
            orientation="portrait" if project.get("aspect_ratio") == "9:16" else None,
        )
    return await stock_service.search_stock(query, body.media_type, body.per_page)


async def _asset_update_busy_detail(db, project_id: str) -> str:
    """409 detail for a busy asset lease that names the running operation,
    so a long auto-attach is distinguishable from a stuck lock."""
    base = "Another asset update is running for this project; retry shortly."
    try:
        op = await db.asset_operations.find_one(
            {"_id": {"$regex": f"^{project_id}:"}, "status": "running"},
            {"_id": 1},
        )
        if op:
            return f"{base} (running operation {op.get('_id')})"
    except Exception:  # noqa: BLE001 - never break the 409 path
        pass
    return base


@router.post("/projects/{project_id}/scenes/{scene_id}/attach-asset")
async def attach_scene_asset(project_id: str, scene_id: str, body: StockAttachRequest, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    if user["role"] == "viewer":
        raise HTTPException(status_code=403, detail="Viewer cannot attach assets")
    if str(body.source or "").lower() == "mock":
        raise HTTPException(status_code=422, detail="Mock footage cannot be attached to a production video.")
    scene = await db.scenes.find_one({"id": scene_id, "project_id": project_id}, {"_id": 0})
    if not scene:
        raise HTTPException(status_code=404, detail="Scene not found")

    # This endpoint is used by the normal UI after find-assets. Provider search
    # results are candidates, not relevance evidence: inspect the actual media
    # before it can enter a renderable scene. This closes the manual/UI bypass
    # that accepted client-supplied query tags for unrelated footage.
    candidate = {
        "source": body.source,
        "external_id": body.external_id,
        "title": body.title,
        "name": body.title,
        "media_type": body.media_type,
        "asset_type": body.media_type,
        "preview_url": body.preview_url,
        "source_url": body.source_url,
        "download_url": body.download_url,
        "attribution_name": body.attribution_name,
        "attribution_url": body.attribution_url,
        "width": body.width,
        "height": body.height,
        "duration": body.duration,
        "tags": body.tags or [],
        "query": body.query,
        "license": body.license,
        "license_url": body.license_url,
    }
    # Archive licences are re-verified against the source API: a client
    # value is a claim, not evidence. The guardrail in select_footage_
    # candidates still rejects anything not on the allowlist.
    if str(body.source or "") in ("wikimedia_commons", "internet_archive"):
        from ..stock import resolve_archive_license

        resolved = await resolve_archive_license(str(body.source), str(body.external_id))
        if resolved:
            candidate["license"], candidate["license_url"] = resolved
    inspection_scene = {
        **scene,
        "_target_aspect": project.get("aspect_ratio") or "9:16",
        "_project_context": " | ".join(str(project.get(k) or "") for k in ("niche", "topic", "structured_brief")),
            "_project_id": project.get("id"),
    }
    scene_query = _build_scene_stock_query(scene, project)
    accepted, rejected = await select_footage_candidates([candidate], inspection_scene, scene_query, needed=1)
    if not accepted:
        reason = "irrelevant_or_unverified"
        if rejected and isinstance(rejected[0], dict):
            reason = str(rejected[0].get("relevance_reason") or rejected[0].get("reject_reason") or reason)
        raise HTTPException(status_code=422, detail=f"Footage relevance check failed: {reason[:120]}")
    verified_candidate = accepted[0]

    lease = await project_lease.acquire(
        db, project_id, project_lease.ASSET_LEASE, ttl_seconds=project_lease.ASSET_LEASE_TTL_SECONDS,
    )
    if lease is None:
        raise HTTPException(status_code=409, detail=await _asset_update_busy_detail(db, project_id))
    async def commit(db):
        # Idempotency: reject duplicates by (project_id, scene_id, external_id, source)
        existing = await db.assets.find_one({
            "project_id": project_id,
            "scene_id": scene_id,
            "external_id": body.external_id,
            "source": body.source,
        }, {"_id": 0})
        if existing:
            raise HTTPException(status_code=409, detail="This asset is already attached to the scene.")

        doc = {
            "id": str(uuid.uuid4()),
            "project_id": project_id,
            "scene_id": scene_id,
            "name": body.title,
            "asset_type": body.media_type,  # stock_video | stock_image
            "file_path": None,
            "source": body.source,
            "external_id": body.external_id,
            "preview_url": body.preview_url,
            "source_url": body.source_url,
            "download_url": body.download_url,
            "attribution_name": body.attribution_name,
            "attribution_url": body.attribution_url,
            "width": verified_candidate.get("width"),
            "height": verified_candidate.get("height"),
            "duration": body.duration,
            "probed_duration": verified_candidate.get("probed_duration"),
            # The evidence fingerprint binds the crop repair and the
            # render centres Ken Burns on subject_center: dropping them
            # here made manual attaches fail the render gate as stale.
            "crop": verified_candidate.get("crop"),
            "subject_center": verified_candidate.get("subject_center"),
            "file_size": verified_candidate.get("file_size"),
            "visual_relevance": verified_candidate.get("visual_relevance"),
            "relevance_score": verified_candidate.get("relevance_score"),
            "relevance_reason": verified_candidate.get("relevance_reason"),
            "inspection_aspect": inspection_scene["_target_aspect"],
            "matched_query": scene_query,
            "inspected_timestamps": verified_candidate.get("inspected_timestamps"),
            "tags": body.tags or [],
            "query": body.query,
            "license": verified_candidate.get("license") or body.license,
            "license_url": verified_candidate.get("license_url") or body.license_url,
            "status": "attached",
            "created_at": _now(),
            "updated_at": _now(),
        }
        await asset_commit.set_intent(db, {
            "kind": "manual_attach", "scene_id": scene_id, "candidates": [doc],
            "previous_scene": scene,
        })
        try:
            await db.assets.insert_one(doc)
        except Exception as exc:  # noqa: BLE001
            if _is_duplicate_key_error(exc):
                raise HTTPException(status_code=409, detail="This asset is already attached to the scene.") from exc
            import logging as _logging
            _logging.getLogger("facelessforge.routes").error("manual attach insert failed project=%s scene=%s", project_id, scene_id, exc_info=True)
            raise HTTPException(status_code=503, detail="Asset storage is unavailable; the attachment was not saved. Retry.") from exc
        scene_update = await db.scenes.update_one(
            {"id": scene_id, "project_id": project_id},
            {"$set": {"status": "assets_attached", "updated_at": _now()}},
        )
        if getattr(scene_update, "matched_count", 0) != 1:
            # Regeneration can remove this scene ID while attachment is in flight.
            # The insert was acknowledged; compensate only our row under the pin.
            await db.assets.delete_one({"project_id": project_id, "id": doc["id"]})
            raise HTTPException(status_code=409, detail="Scene changed during attachment; refresh the scene plan and retry.")
        return doc

    try:
        doc = await asset_commit.run(db, lease, commit)
    except asset_commit.LeaseLost as exc:
        raise HTTPException(status_code=409, detail="Asset ownership changed; retry the attachment.") from exc
    except asset_commit.CommitUncertain as exc:
        raise HTTPException(status_code=503, detail="Asset commit requires reconciliation; retry after recovery.") from exc
    finally:
        await project_lease.release(db, lease)
    # Archive licence at acquisition (Agent 3 spec: rights_registry + filesystem)
    try:
        await _record_stock_rights(
            db, project_id=project_id, scene_id=scene_id, doc=doc, user_id=user["id"],
        )
        # filesystem archive
        import pathlib as _pl
        lic_dir = _pl.Path("/opt/facelessforge/licenses") / project_id
        lic_dir.mkdir(parents=True, exist_ok=True)
        (lic_dir / f"{doc['id']}.json").write_text(__import__("json").dumps({
            "asset_id": doc["id"], "external_id": body.external_id, "source": body.source,
            "source_url": body.source_url, "license": "pexels" if body.source == "pexels" else body.source,
            "attribution_name": body.attribution_name, "attribution_url": body.attribution_url,
            "archive_license": True, "acquired_at": _now().isoformat()
        }, indent=2))
    except Exception:
        pass
    return _ser(doc)


def _stock_licence(doc: dict) -> str:
    source = str(doc.get("source") or "").strip()
    explicit = str(doc.get("license") or doc.get("licence") or "").strip()
    if explicit:
        return explicit
    if source == "pexels":
        return "pexels"
    return source or "stock"


async def _record_stock_rights(db, *, project_id: str, scene_id: str, doc: dict, user_id: str) -> None:
    """Record acquisition rights. A ledger failure must not roll back the attachment."""
    licence = _stock_licence(doc)
    record = {
        "id": str(uuid.uuid4()),
        "project_id": project_id,
        "scene_id": scene_id,
        "asset_id": doc.get("id"),
        "external_id": doc.get("external_id"),
        "source": doc.get("source"),
        "source_url": doc.get("source_url"),
        "download_url": doc.get("download_url"),
        "license": licence,
        "licence": licence,
        "attribution_name": doc.get("attribution_name"),
        "attribution_url": doc.get("attribution_url"),
        "archive_license": True,
        "acquired_at": _now().isoformat(),
        "acquired_by": user_id,
    }
    try:
        await db.rights_registry.insert_one(record)
    except Exception:
        __import__("logging").getLogger("facelessforge.routes").warning(
            "rights registry insert failed project=%s asset=%s", project_id, doc.get("id"), exc_info=True,
        )


# ---- Auto-attach 3-second rule: 10 assets per 30s scene ----

def _parse_time_to_seconds(t: str) -> float:
    """Parse 0:00, 0:30, 1:30, 00:01:30 to seconds."""
    t = (t or "").strip()
    if not t:
        return 0.0
    parts = t.strip().split(":")
    try:
        parts = [float(p.strip()) for p in parts if p.strip() != ""]
        if len(parts) == 3:
            return parts[0] * 3600 + parts[1] * 60 + parts[2]
        if len(parts) == 2:
            return parts[0] * 60 + parts[1]
        if len(parts) == 1:
            return float(parts[0])
    except Exception:
        return 0.0
    return 0.0

def _get_scene_duration(scene: dict) -> float:
    """Parse duration from scene.duration or start_time/end_time or scene.time '0:00 -> 0:30'."""
    try:
        if scene.get("duration") is not None:
            d = float(scene.get("duration") or 0)
            if d > 0:
                return d
        if scene.get("end_time") is not None and scene.get("start_time") is not None:
            try:
                end = float(scene.get("end_time") or 0)
                start = float(scene.get("start_time") or 0)
                if end > start:
                    return end - start
            except Exception:
                pass
        t = scene.get("time") or scene.get("timestamp") or ""
        if isinstance(t, str) and "->" in t:
            left, right = t.split("->", 1)
            s = _parse_time_to_seconds(left.strip())
            e = _parse_time_to_seconds(right.strip())
            if e > s:
                return e - s
            if e > 0:
                return e
        # fallback to string duration like "30s"
        for k in ("duration", "length", "time"):
            v = scene.get(k)
            if isinstance(v, (int, float)) and v > 0:
                return float(v)
    except Exception:
        pass
    return 30.0

def _dedup_by_preview(results: list[dict]) -> list[dict]:
    seen = set()
    out = []
    for r in results:
        k = r.get("preview_url") or r.get("external_id") or r.get("id")
        if not k or k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out

STOCK_ASSET_TYPES = ["stock_video", "stock_image"]


def _is_duplicate_key_error(exc: BaseException) -> bool:
    """True only for a unique-index conflict (Mongo 11000), never for a storage failure."""
    return getattr(exc, "code", None) == 11000 or type(exc).__name__ == "DuplicateKeyError"


class _CreditsExhausted(Exception):
    """A scene's committed attachments could not be debited; the scene is rolled back."""


def _stock_scene_query(project_id: str, scene_id: str) -> dict:
    return {"project_id": project_id, "scene_id": scene_id, "asset_type": {"$in": STOCK_ASSET_TYPES}}


SCENE_CLIP_TYPES = [*STOCK_ASSET_TYPES, "client_video", "client_image", "before_after"]


def _scene_clip_query(project_id: str, scene_id: str) -> dict:
    """Every clip that counts toward a scene's pacing floor, stock or the
    user's own footage. Replacement/deletion still uses the stock-only query
    so a stock re-run can never delete the user's uploads."""
    return {"project_id": project_id, "scene_id": scene_id, "asset_type": {"$in": SCENE_CLIP_TYPES}}


async def _rollback_scene_assets(db, project_id: str, committed: list, restore: list) -> None:
    """Undo a scene's partial commit: remove rows this run inserted, restore removed originals."""
    import logging
    logger = logging.getLogger("facelessforge.routes")
    ids = [doc["id"] for doc in committed]
    if ids:
        try:
            await db.assets.delete_many({"project_id": project_id, "id": {"$in": ids}})
        except Exception:  # noqa: BLE001
            asset_commit.require_recovery(db)
            logger.critical("auto-attach rollback could not remove new rows project=%s ids=%s", project_id, ids, exc_info=True)
    if not restore:
        return
    wanted = [doc["id"] for doc in restore]
    try:
        present = {
            d["id"] for d in await db.assets.find(
                {"project_id": project_id, "id": {"$in": wanted}}, {"_id": 0, "id": 1},
            ).to_list(len(wanted) + 1)
        }
    except Exception:  # noqa: BLE001
        asset_commit.require_recovery(db)
        logger.critical("auto-attach rollback could not inspect originals project=%s", project_id, exc_info=True)
        return
    for doc in restore:
        if doc["id"] in present:
            continue
        try:
            await db.assets.insert_one(dict(doc))
        except Exception:  # noqa: BLE001
            asset_commit.require_recovery(db)
            logger.critical("auto-attach rollback could not restore original project=%s asset=%s", project_id, doc.get("id"), exc_info=True)


async def _debit_committed_attachments(
    db, *, collection: str, balance_filter: dict, field: str, user_id: str, asset_ids: list, reason: str,
) -> int:
    """Debit one credit per committed attachment, exactly once per attachment.

    The debit and the record of which attachment it paid for are one single-document
    update on the account, so a retried or resumed operation cannot debit the same
    attachment twice, and a crash cannot debit without recording it. The balance
    update is conditional on sufficient credits. Returns how many attachments this
    call newly debited. On any failure, debits made by this call are reversed.
    """
    import logging
    logger = logging.getLogger("facelessforge.routes")
    target = getattr(db, collection)
    newly: list[str] = []
    try:
        for asset_id in asset_ids:
            res = await target.update_one(
                {**balance_filter, "charged_attach_ids": {"$ne": asset_id}, field: {"$gte": 1}},
                {
                    "$inc": {field: -1},
                    "$set": {"updated_at": _now()},
                    "$addToSet": {"charged_attach_ids": asset_id},
                },
            )
            if getattr(res, "matched_count", 0) != 1:
                already = await target.find_one({**balance_filter, "charged_attach_ids": asset_id}, {"_id": 0})
                if already:
                    continue  # charged by an earlier attempt of this operation
                raise _CreditsExhausted()
            newly.append(asset_id)
            try:
                await db.credit_transactions.insert_one({
                    "_id": f"attach:{asset_id}",
                    "id": str(uuid.uuid4()),
                    "user_id": user_id,
                    "asset_id": asset_id,
                    "amount": -1,
                    "reason": reason,
                    "created_at": _now(),
                })
            except Exception:  # noqa: BLE001 - the balance is authoritative; the ledger row is an audit copy
                logger.warning("auto-attach ledger row not written asset=%s", asset_id, exc_info=True)
    except BaseException:
        for asset_id in newly:
            try:
                await target.update_one(
                    {**balance_filter, "charged_attach_ids": asset_id},
                    {"$inc": {field: 1}, "$pull": {"charged_attach_ids": asset_id}},
                )
                await db.credit_transactions.delete_one({"_id": f"attach:{asset_id}"})
            except Exception:  # noqa: BLE001
                asset_commit.require_recovery(db)
                logger.critical("auto-attach could not reverse debit asset=%s", asset_id, exc_info=True)
        raise
    return len(newly)


async def _debit_scene(db, *, store: dict, user_id: str, asset_ids: list, reason: str) -> int:
    """Debit the primary balance, then the legacy ff_credits mirror (best effort)."""
    if store.get("operator_unmetered") is True:
        return 0  # verified administrator entitlement; no customer balance mutated
    charged = await _debit_committed_attachments(
        db, collection=store["collection"], balance_filter=store["filter"], field=store["field"],
        user_id=user_id, asset_ids=asset_ids, reason=reason,
    )
    if store["collection"] == "subscriptions" and charged:
        try:
            await _debit_committed_attachments(
                db, collection="ff_credits", balance_filter={"tenant_id": user_id}, field="credits",
                user_id=user_id, asset_ids=asset_ids, reason=reason,
            )
        except Exception:  # noqa: BLE001 - legacy mirror never blocks an attachment
            import logging
            logging.getLogger("facelessforge.routes").warning("auto-attach legacy ff_credits mirror skipped", exc_info=True)
    return charged


def _auto_stock_query(project: dict, scene: dict, override: str | None = None) -> str:
    return _build_scene_stock_query(scene, project, override=override)


# Reasons whose clips must not be downloaded or judged again on a resume.
_STOCK_SKIP_AGAIN = frozenset({
    "vision_rejected", "vision_failed", "probe_failed", "download_failed",
    "frame_unavailable", "unusable", "irrelevant_or_unverified", "near_duplicate",
    "rejected", "no_relevant_stock",
})
# Page / fetch / judge / paid-call ceilings now come from
# backend/app/api_limits.py (FF_MAX_* env vars) and are enforced by the
# per-operation OperationBudget bound in auto_attach_assets().


def _remember_stock(known: set[str], item: dict, *, title: bool = False) -> None:
    for field in ("external_id", "preview_url"):
        value = item.get(field)
        if value:
            known.add(str(value))
    if title:
        label = str(item.get("title") or item.get("name") or "").strip().casefold()
        if label:
            known.add("title:" + label)


def _stock_already_seen(item: dict, known: set[str]) -> bool:
    external_id = str(item.get("external_id") or "")
    preview = str(item.get("preview_url") or "")
    label = str(item.get("title") or item.get("name") or "").strip().casefold()
    if external_id and external_id in known:
        return True
    if preview and preview in known:
        return True
    return bool(label) and ("title:" + label) in known


# --- Persistent stock clip cache -------------------------------------------
# Every clip auto-attach fetches is cached once (source + external_id) and
# reused first on later attaches, so the same footage is never searched or
# paid for twice. A cached clip committed to a project is free: it was
# already paid for when first fetched. Until the credit reset, auto-attach
# serves from the cache only when the balance cannot cover a live search.
STOCK_CLIP_CACHE_COLLECTION = "stock_clip_cache"

_MEDIA_TYPE_ALIASES = {
    "videos": {"video", "stock_video"},
    "images": {"image", "photo", "stock_image", "stock_photo"},
    "both": {"video", "stock_video", "image", "photo", "stock_image", "stock_photo"},
}


def _clip_media_matches(stored: object, wanted: str) -> bool:
    """A cached clip matches the requested media type (videos/images/both)."""
    if not stored:
        return True
    allowed = _MEDIA_TYPE_ALIASES.get(str(wanted or "both").lower())
    if allowed is None:
        return True
    return str(stored).lower() in allowed


def _chargeable_asset_ids(committed: list[dict]) -> list[str]:
    """Asset ids that cost a credit: cached clips were already paid for once."""
    return [str(d["id"]) for d in committed if d.get("id") and not d.get("cached")]


async def _cache_stock_clip(db, item: dict, query: str | None, project_id: str | None = None) -> None:
    """Record one fetched clip in the persistent cache. Never fails the caller."""
    source = str(item.get("source") or "pexels")
    external_id = str(item.get("external_id") or "")
    if not external_id:
        return
    now = _now()
    update: dict = {
        "$setOnInsert": {
            "source": source,
            "external_id": external_id,
            "preview_url": item.get("preview_url"),
            "source_url": item.get("source_url"),
            "download_url": item.get("download_url"),
            "title": item.get("title") or item.get("name"),
            "name": item.get("title") or item.get("name"),
            "media_type": item.get("media_type") or item.get("asset_type"),
            "width": item.get("width"),
            "height": item.get("height"),
            "duration": item.get("duration") if isinstance(item.get("duration"), (int, float)) and not isinstance(item.get("duration"), bool) else None,
            "tags": list(item.get("tags") or []),
            "visual_relevance": item.get("visual_relevance"),
            "inspection_aspect": item.get("inspection_aspect"),
            "relevance_score": item.get("relevance_score"),
            "relevance_reason": item.get("relevance_reason"),
            "probed_duration": item.get("probed_duration"),
            "file_size": item.get("file_size"),
            "licence": item.get("licence") or item.get("license") or item.get("license_name") or item.get("license_url"),
            "attribution": item.get("attribution_name") or item.get("photographer") or item.get("author"),
            # NOTE: `queries` is NOT in $setOnInsert: it is grown by the
            # $addToSet below, and Mongo rejects updating one path with two
            # operators in a single update.
            "first_seen_at": now,
        },
        "$set": {"last_used_at": now},
    }
    add_to_set = {}
    if query:
        add_to_set["queries"] = str(query)
    if project_id:
        add_to_set["projects_used"] = str(project_id)
    if add_to_set:
        update["$addToSet"] = add_to_set
    try:
        await db.stock_clip_cache.update_one(
            {"source": source, "external_id": external_id}, update, upsert=True,
        )
    except Exception:  # noqa: BLE001 - the cache must never break an attach
        logging.getLogger("facelessforge.routes").warning(
            "stock clip cache write failed source=%s external_id=%s", source, external_id, exc_info=True,
        )


async def _cached_clips_for_terms(db, terms: list[str], exclude: set[str], limit: int, media_type: str = "both") -> list[dict]:
    """Cached clips found under any of `terms`, most recently used first.

    Matches on the stored `queries` array with plain equality, which Mongo
    (and the in-memory test fake) evaluate as array-contains. Cached clips
    were judged on first fetch, so they carry `_from_cache` and skip the
    judge; the commit-time relevance filter still applies to them.
    """
    clean_terms = [str(t).strip() for t in (terms or []) if str(t or "").strip()]
    if not clean_terms or limit <= 0:
        return []
    query: dict = {"$or": [{"queries": term} for term in clean_terms]}
    exclude_ids = {str(e) for e in (exclude or set()) if e}
    if exclude_ids:
        query["external_id"] = {"$nin": sorted(exclude_ids)}
    try:
        docs = await db.stock_clip_cache.find(query, {"_id": 0}).sort("last_used_at", -1).to_list(limit * 4)
    except Exception:  # noqa: BLE001 - a cache read failure degrades to live search
        logging.getLogger("facelessforge.routes").warning("stock clip cache read failed", exc_info=True)
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for doc in docs:
        external_id = str(doc.get("external_id") or "")
        if not external_id or external_id in seen or external_id in exclude_ids:
            continue
        if not _clip_media_matches(doc.get("media_type"), media_type):
            continue
        seen.add(external_id)
        matched = next((t for t in clean_terms if t in (doc.get("queries") or [])), clean_terms[0])
        out.append({
            **{k: v for k, v in doc.items() if k not in ("queries", "first_seen_at", "last_used_at")},
            "matched_query": matched,
            "_found_query": matched,
            "_from_cache": True,
        })
        if len(out) >= limit:
            break
    return out


async def _cache_covers_scene(db, *, scene: dict, project: dict, needed: int, have: int, exclude: set[str]) -> bool:
    """True when the clip cache alone can cover a scene's remaining shortfall."""
    shortfall = max(0, int(needed) - int(have))
    if shortfall <= 0:
        return True
    query = _auto_stock_query(project, scene)
    tiers = stock_query_tiers(scene, project, query)
    terms = [t for tier in tiers for t in tier] or [query]
    found = await _cached_clips_for_terms(db, terms, exclude, shortfall)
    return len(found) >= shortfall


async def _cache_covers_all_scenes(db, *, project: dict, scenes: list, resumed: dict, body) -> bool:
    """True when the clip cache alone can cover every unfinished scene's shortfall."""
    for scene in scenes:
        scene_id = str(scene.get("id") or scene.get("_id"))
        if (resumed.get(scene_id) or {}).get("status") in ("attached", "skipped", "partial"):
            continue
        duration = _get_scene_duration(scene)
        needed = clips_to_find(duration)
        count = await db.assets.count_documents(_scene_clip_query(project["id"], scene_id))
        if not body.replace_existing and count >= needed:
            continue
        have = 0 if body.replace_existing else count
        if not await _cache_covers_scene(db, scene=scene, project=project, needed=needed, have=have, exclude=set()):
            return False
    return True


async def _asset_write(db, lease, collection, method, *args, **kwargs):
    async def write(fenced_db):
        return await getattr(getattr(fenced_db, collection), method)(*args, **kwargs)
    return await asset_commit.run(db, lease, write)


def _coverage_status(count: int, ideal: int) -> str:
    """Covered footage is success. Fewer cuts than the 3-second ideal is partial."""
    if count <= 0:
        return "failed"
    if count >= ideal:
        return "attached"
    return "partial"


async def _retile_scene_holds(db, project_id: str, clips: list, duration: float) -> list:
    """Give the clips we have holds that sum to the scene, never a fixed 3 seconds."""
    ordered = sorted(clips, key=lambda clip: (clip.get("order") if clip.get("order") is not None else 0, str(clip.get("id") or "")))
    holds = plan_hold_durations(duration, len(ordered))
    cursor = 0.0
    for clip, hold in zip(ordered, holds):
        offset = round(cursor, 3)
        clip["duration"] = hold
        clip["start_offset"] = offset
        clip["scene_duration"] = duration
        await db.assets.update_one(
            {"id": clip["id"], "project_id": project_id},
            {"$set": {
                "duration": hold, "start_offset": offset, "scene_duration": duration, "updated_at": _now(),
            }},
        )
        cursor += hold
    return ordered


async def _attach_scene_stock(db, *, lease, project, scene, replace_existing, user, store,
                              visual_titles, media_type, op_id=None, query_override: str | None = None,
                              used_external_ids=None, cache_only: bool = False):
    """Slow lookup is revocable; the entire mutation/compensation phase is pinned."""
    originals = await db.assets.find(
        _stock_scene_query(project["id"], str(scene.get("id") or scene.get("_id"))), {"_id": 0},
    ).to_list(500)
    user_clips = await db.assets.find(
        {**_scene_clip_query(project["id"], str(scene.get("id") or scene.get("_id"))),
         "asset_type": {"$in": ["client_video", "client_image", "before_after"]}}, {"_id": 0},
    ).to_list(500)
    carried = [o for o in originals if op_id and o.get("attach_op") == op_id]
    duration = _get_scene_duration(scene)
    floor = min_distinct_clips(duration)
    # One distinct shot about every 3 seconds, and never under the floor.
    needed = max(floor, math.ceil(duration / 3))
    have = distinct_downloadable_clips(originals) + len(user_clips)
    blocked = {str(item) for item in (used_external_ids or set()) if item}
    for original in originals:
        if original.get("external_id"):
            blocked.add(str(original.get("external_id")))
    carried_done = (
        replace_existing and carried and len(carried) == len(originals)
        and distinct_downloadable_clips(carried) >= floor and len(carried) >= len(originals)
    )
    needs_search = not (carried_done or (not replace_existing and have >= needed))
    # A long hold, a Ken Burns repeat, or a borrowed neighbour never satisfies the floor.
    if holds_cover(duration, originals) and have < floor:
        needs_search = True
    result, search_error = None, None
    if needs_search:
        limits = api_limits.current_limits()
        # Request volume is capped per scene; paid-call and spend caps are
        # enforced by the shared operation budget bound in auto_attach_assets.
        scene_budget = api_limits.OperationBudget(limits)
        remaining = needed if replace_existing else max(1, needed - have)
        query = _auto_stock_query(project, scene, override=query_override)
        # One provider page is not a scene. Keep the clips already paid for,
        # skip frames this operation already rejected, and ask for the next page
        # until the distinct-clip floor is met or every query tier is exhausted.
        known: set[str] = set()
        carried_rejections: list[dict] = []
        for asset in originals:
            _remember_stock(known, asset)
        # PR #33: a clip already attached elsewhere in the project is never
        # re-judged or re-attached to this scene.
        for external_id in blocked:
            known.add(str(external_id))
        scene_key = str(scene.get("id") or scene.get("_id"))
        if op_id:
            prior = await db.asset_operations.find_one({"_id": op_id}, {"_id": 0, "scene_results": 1})
            previous = ((prior or {}).get("scene_results") or {}).get(scene_key) or {}
            for detail in previous.get("details") or []:
                if not isinstance(detail, dict):
                    continue
                if str(detail.get("reason") or "") not in _STOCK_SKIP_AGAIN:
                    continue
                carried_rejections.append(dict(detail))
                _remember_stock(known, detail, title=True)
        # PR #33 broadens from the specific query to shorter nouns, the topic
        # and a generic fallback. Director/override queries enter via `query`
        # and scene.search_terms, so both feature sets keep their queries.
        # Round-robin every scene term (about 8 judged frames each) before
        # escalating through broaden_stock_queries: narration, topic, generic.
        tiers = stock_query_tiers(scene, project, query)
        if not tiers:
            flat = broaden_stock_queries(scene, project, query)
            tiers = [flat] if flat else []
        orientation = "portrait" if project.get("aspect_ratio") == "9:16" else None
        inspect_cap = scene_judge_cap(duration, configured_cap=limits.max_judged_candidates)
        accepted_all: list[dict] = []
        rejected_all: list[dict] = []
        # Cache first: clips already fetched for these terms are reused before
        # any live search, so a re-attach never re-searches or re-pays for the
        # same footage. Cached clips were judged on first fetch; the
        # commit-time relevance filter still applies to them.
        cached = await _cached_clips_for_terms(
            db, [t for tier in tiers for t in tier], known, min(remaining, inspect_cap), media_type or "both",
        )
        spent = 0
        fetches = 0
        fetches_ok = 0
        rate_limited = False
        attach_deadline = time.monotonic() + project_lease.AUTO_ATTACH_MAX_WALL_SECONDS

        async def _renew_attach_lease() -> bool:
            if time.monotonic() >= attach_deadline:
                logger.warning(
                    "Auto-attach wall-clock cap (%ss) reached for project=%s; stopping lease renewal",
                    project_lease.AUTO_ATTACH_MAX_WALL_SECONDS,
                    project.get("id"),
                )
                return False
            return await project_lease.renew(
                db, lease, ttl_seconds=project_lease.ASSET_LEASE_TTL_SECONDS,
            )

        inspection_scene = {
            **scene,
            "_target_aspect": project.get("aspect_ratio") or "9:16",
            "_project_context": " | ".join(str(project.get(k) or "") for k in ("niche", "topic", "structured_brief")),
            "_project_id": project.get("id"),
        }
        if cached:
            accepted_all, rejected_all = await select_footage_candidates(
                cached, inspection_scene, query, needed=remaining, renew=_renew_attach_lease,
            )
            spent = len(accepted_all) + len(rejected_all)
            for item in [*accepted_all, *rejected_all]:
                _remember_stock(known, item, title=True)

        def _judged_identity(item: dict) -> str:
            return str(item.get("external_id") or item.get("preview_url") or item.get("title") or "")

        async def _fetch_page(cursor: dict) -> bool:
            nonlocal fetches, fetches_ok, search_error, rate_limited
            if time.monotonic() >= attach_deadline:
                cursor["done"] = True
                return False
            if cursor["done"] or cursor["page"] > limits.max_pages_per_query:
                cursor["done"] = True
                return False
            if not scene_budget.take_request():
                cursor["done"] = True
                return False
            if not await _renew_attach_lease():
                cursor["done"] = True
                return False
            term = cursor["term"]
            page = cursor["page"]
            try:
                if hasattr(stock_service, "search_stock_aggregated"):
                    found = await stock_service.search_stock_aggregated(
                        query=term, media_type=media_type or "both", per_page=40,
                        orientation=orientation, page=page,
                    )
                elif page > 1:
                    found = {"results": []}
                else:
                    found = await stock_service.search_stock(term, "both", 40)
                fetches += 1
                fetches_ok += 1
            except Exception as exc:  # noqa: BLE001
                search_error = exc
                fetches += 1
                if "rate" in str(exc).lower():
                    rate_limited = True
                    cursor["done"] = True
                else:
                    cursor["page"] += 1
                    if cursor["page"] > limits.max_pages_per_query:
                        cursor["done"] = True
                return False
            raw = [item for item in ((found or {}).get("results") or []) if isinstance(item, dict)]
            if (found or {}).get("mock"):
                raw = []
            cursor["page"] += 1
            if not raw:
                cursor["done"] = True
                return False
            fresh = []
            for item in raw:
                if _stock_already_seen(item, known):
                    continue
                _remember_stock(known, item)
                fresh.append({**item, "matched_query": term, "_found_query": term})
            # Web-archive candidates first in the pending queue: the
            # per-term judge budget slices pending in order, and merged
            # results put stock videos first, so archival stills at
            # position 40+ were never inspected (Origin, 12 Dec 2026).
            fresh.sort(key=lambda it: 0 if str(it.get("source") or "") in ("wikimedia_commons", "internet_archive") else 1)
            if not fresh:
                if cursor["page"] > limits.max_pages_per_query:
                    cursor["done"] = True
                return False
            cursor["pending"].extend(fresh)
            return True

        if cache_only:
            # Cache-only run (credits cannot cover a live search until the
            # reset): the cache seed above is the whole result; never hit
            # live stock.
            tiers = []
        async def _run_tiers(tier_list, cap: int) -> None:
            nonlocal spent
            # Must iterate the tiers passed in: the recovery call passes
            # alternate search angles, and iterating the outer 
            # here re-ground the exhausted original terms forever
            # (scene 3, 13 Dec 2026: 200+ judge calls, no recovery).
            for tier in tier_list:
                if len(accepted_all) >= remaining or spent >= cap or rate_limited or api_limits.judge_budget_exhausted():
                    break
                cursors = [
                    {"term": term, "page": 1, "pending": [], "judged_pass": 0, "done": False}
                    for term in tier
                ]
                while len(accepted_all) < remaining and spent < cap and not rate_limited and not api_limits.judge_budget_exhausted():
                    if not any(not cursor["done"] for cursor in cursors):
                        break
                    moved = False
                    advanced = False
                    for cursor in cursors:
                        if cursor["done"] or len(accepted_all) >= remaining or spent >= cap or rate_limited:
                            continue
                        if cursor["judged_pass"] >= PER_TERM_JUDGE_BUDGET:
                            continue
                        if not cursor["pending"]:
                            page_before = cursor["page"]
                            await _fetch_page(cursor)
                            if cursor["page"] != page_before:
                                advanced = True
                            if not cursor["pending"]:
                                continue
                        room = min(
                            PER_TERM_JUDGE_BUDGET - cursor["judged_pass"],
                            cap - spent,
                            len(cursor["pending"]),
                        )
                        if room <= 0:
                            continue
                        batch = cursor["pending"][:room]
                        cursor["pending"] = cursor["pending"][room:]
                        still = remaining - len(accepted_all)
                        accepted, rejected = await select_footage_candidates(
                            batch, inspection_scene, cursor["term"], needed=still, renew=_renew_attach_lease,
                        )
                        judged_ids = {
                            _judged_identity(item) for item in [*accepted, *rejected] if isinstance(item, dict)
                        }
                        unjudged = [
                            item for item in batch
                            if _judged_identity(item) not in judged_ids
                        ]
                        if not accepted and not rejected:
                            # Nothing was classified. Drop the batch so a judge that
                            # returns no rows cannot spin on the same frames.
                            unjudged = []
                        cursor["pending"] = unjudged + cursor["pending"]
                        judged = 0
                        for item in accepted:
                            judged += 1
                            if isinstance(item, dict):
                                _remember_stock(known, item, title=True)
                        for item in rejected:
                            if not isinstance(item, dict):
                                continue
                            _remember_stock(known, item, title=True)
                            if item.get("reject_reason") != "unusable":
                                judged += 1
                        if judged == 0 and batch and not unjudged:
                            judged = len(batch)
                        cursor["judged_pass"] += judged
                        spent += judged
                        accepted_all.extend(accepted)
                        rejected_all.extend(rejected)
                        moved = True
                    if moved or advanced:
                        continue
                    reopened = False
                    for cursor in cursors:
                        if cursor["done"] or cursor["judged_pass"] < PER_TERM_JUDGE_BUDGET:
                            continue
                        if cursor["pending"] or cursor["page"] <= limits.max_pages_per_query:
                            cursor["judged_pass"] = 0
                            reopened = True
                        else:
                            cursor["done"] = True
                    if not reopened:
                        break

        await _run_tiers(tiers, inspect_cap)
        # Scene recovery: a scene the main tiers left short gets alternate
        # search angles derived from its own narration (named people,
        # places, years + topic). Same judge, same licence checks — only
        # the queries change. Env: SCENE_RECOVERY_ENABLED (default on).
        if (
            len(accepted_all) < remaining and not rate_limited and not cache_only
            and not api_limits.judge_budget_exhausted()
            and os.getenv("SCENE_RECOVERY_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off")
        ):
            tried_terms = [t for tier in tiers for t in tier]
            recovery_tiers = recovery_query_tiers(scene, project, tried_terms)
            try:
                from ..generation import recovery_search_terms as _llm_recovery_terms
                _llm_terms = await _llm_recovery_terms(scene, project, tried_terms)
            except Exception:
                _llm_terms = []
            if _llm_terms:
                recovery_tiers = [_llm_terms] + recovery_tiers
            if recovery_tiers:
                recovery_cap = inspect_cap + max(24, remaining * 6)
                before_recovery = len(accepted_all)
                await _run_tiers(recovery_tiers, recovery_cap)
                try:
                    from .. import cost_telemetry as _ct
                    await _ct.record_model_call(
                        call_kind="scene_recovery", model="metadata",
                        input_tokens=0, output_tokens=0,
                        verdict=f"recovered={len(accepted_all) - before_recovery} terms={[t for tier in recovery_tiers for t in tier]}")
                except Exception:
                    pass
        if fetches_ok:
            search_error = None
        if accepted_all or rejected_all or carried_rejections:
            result = {
                "results": accepted_all,
                "rejected": rejected_all,
                "carried_rejections": carried_rejections,
            }


    async def commit(fenced_db):
        return await _attach_scene_stock_committing(
            fenced_db, project=project, scene=scene, replace_existing=replace_existing, user=user,
            store=store, visual_titles=visual_titles, media_type=media_type, op_id=op_id,
            stock_result=result, search_error=search_error, query_override=query_override,
            used_external_ids=used_external_ids,
        )
    return await asset_commit.run(db, lease, commit)


async def _attach_scene_stock_committing(
    db, *, project: dict, scene: dict, replace_existing: bool, user: dict, store: dict,
    visual_titles: list, media_type: str, stock_result, search_error, op_id: Optional[str] = None,
    query_override: str | None = None, used_external_ids: Optional[set] = None,
) -> dict:
    """Select and commit stock assets for one scene. Never raises for scene-level failures.

    Insert-first: the new candidates are written before the scene's previous stock
    selection is removed. Any storage failure rolls the scene back to its previous
    selection and charges nothing. Duplicate-key conflicts are actual duplicates and
    are skipped; every other write error is a failure.
    """
    import logging
    logger = logging.getLogger("facelessforge.routes")
    project_id = project["id"]
    scene_id = str(scene.get("id") or scene.get("_id"))
    duration = _get_scene_duration(scene)
    num_needed = clips_to_find(duration)
    floor = min_distinct_clips(duration)
    outcome: dict = {
        "scene_id": scene_id, "status": "failed", "attached": 0, "charged": 0, "skipped": 0,
        "near_duplicates": 0, "details": [], "reason": None,
        "needed": num_needed, "coverage": 0,
    }
    # Judge budget cap (Troy, 13 Dec 2026): if judging stopped because
    # the operation's judge calls ran out, say so — "no relevant stock"
    # would blame the footage for a budget decision.
    _cap_blocked = any(
        isinstance(r, dict) and r.get("reject_reason") == "judge_budget_exhausted"
        for r in ((stock_result or {}).get("rejected") or [])
    ) or api_limits.judge_budget_exhausted()

    def _detail(status: str, **extra) -> None:
        outcome["details"].append({"scene_id": scene_id, "scene_number": scene.get("scene_number"), "status": status, **extra})

    originals = await db.assets.find(_stock_scene_query(project_id, scene_id), {"_id": 0}).to_list(500)
    user_clips = await db.assets.find(
        {**_scene_clip_query(project_id, scene_id),
         "asset_type": {"$in": ["client_video", "client_image", "before_after"]}}, {"_id": 0},
    ).to_list(500)
    # User footage already on the scene counts toward pacing exactly like
    # stock. Replacement still replaces the stock selection only.
    combined_clips = list(originals) if replace_existing else [*originals, *user_clips]
    coverage_count = distinct_downloadable_clips(combined_clips, scene_id=scene_id)
    outcome["coverage"] = coverage_count
    intent = {
        "kind": "auto_attach", "scene_id": scene_id, "replace_existing": replace_existing,
        "op_id": op_id, "originals": originals, "account": store,
    }
    await asset_commit.set_intent(db, intent)
    # Rows tagged with this operation were committed by an earlier attempt that stopped
    # before recording the scene. Finish their accounting (idempotent) instead of
    # selecting and charging the scene again.
    carried = [o for o in originals if op_id and o.get("attach_op") == op_id]
    carried_committed = False
    if carried and (not replace_existing or len(carried) == len(originals)):
        # Replacement: every original is ours, so the earlier attempt had already removed
        # the old selection and written the whole replacement. Top-up: these rows are
        # committed attachments that stay. Either way they are paid for exactly once.
        # Cached clips were already paid for when first fetched: they cost
        # nothing to re-attach, so they are not debited again here either.
        carried_chargeable = [str(o["id"]) for o in carried if o.get("id") and not o.get("cached")]
        charged_now = 0
        try:
            if carried_chargeable:
                charged_now = await _debit_scene(
                    db, store=store, user_id=user["id"], asset_ids=carried_chargeable,
                    reason=f"auto-attach scene {scene.get('scene_number')} {duration}s",
                )
        except _CreditsExhausted:
            # Carried rows belong to an earlier committed attempt, and may already
            # be paid. Never delete them on a resume failure (top-up OR replacement).
            # This call's partial debits are reversed by the debit helper; a same-key
            # retry completes the remaining IDs without losing the paid selection.
            outcome.update(reason="credits_exhausted", attached=0)
            _detail("failed", reason="credits_exhausted")
            return outcome
        except Exception:  # noqa: BLE001
            import logging as _logging
            _logging.getLogger("facelessforge.routes").error("auto-attach resume debit failed project=%s scene=%s", project_id, scene_id, exc_info=True)
            outcome.update(reason="charge_failed", attached=0)
            _detail("failed", reason="charge_failed")
            return outcome
        for doc in carried:
            visual_titles.append(str(doc.get("name") or ""))
            _detail("attached", asset_id=doc["id"], order=doc.get("order"), start_offset=doc.get("start_offset"))
        outcome.update(attached=len(carried), charged=charged_now)
        # A finished replacement is not selected again. A top-up stops only when
        # the scene already has enough distinct clips. A long hold does not.
        enough_distinct = distinct_downloadable_clips(originals) >= num_needed
        if replace_existing or enough_distinct:
            target = carried if replace_existing else originals
            if target and len(target) < num_needed and not holds_cover(duration, target):
                await _retile_scene_holds(db, project_id, target, duration)
            outcome["status"] = _coverage_status(len(target), num_needed)
            if outcome["status"] == "partial":
                outcome["reason"] = "stretched_holds"
                _detail("partial", reason="stretched_holds", available=len(target), required=num_needed)
            if used_external_ids is not None:
                for clip in target:
                    if clip.get("external_id"):
                        used_external_ids.add(str(clip["external_id"]))
            return outcome
        carried_committed = True
    if not replace_existing and user_clips and coverage_count >= num_needed:
        # The scene is covered (by the user's own footage, alone or with
        # stock). Never report it failed for finding no new stock.
        if carried_committed:
            outcome["status"] = "attached"
        else:
            outcome.update(status="skipped", skipped=1)
        _detail(outcome["status"], reason="user_footage_covers_scene", available=coverage_count, required=num_needed)
        return outcome
    if originals and not replace_existing:
        owned = coverage_count
        if owned >= num_needed:
            if carried_committed:
                outcome["status"] = _coverage_status(len(originals), num_needed)
            else:
                outcome.update(status="skipped", skipped=1)
                _detail("skipped", reason="already_has_stock")
            return outcome
        remaining = max(1, num_needed - owned)
        start_order = len(combined_clips)
        excluded = originals
    else:
        remaining = num_needed if replace_existing else max(1, num_needed - coverage_count)
        start_order = 0 if replace_existing else len(combined_clips)
        # A replacement set must be disjoint from the selection it replaces: the
        # unique stock index would otherwise reject the same clip while the original
        # still exists, and that would be indistinguishable from a real duplicate.
        excluded = originals if replace_existing else []

    query = _auto_stock_query(project, scene, override=query_override)

    excluded_ids: set[str] = set()
    project_blocked = {str(item) for item in (used_external_ids or set()) if item}
    for ea in excluded:
        if ea.get("external_id"):
            excluded_ids.add(str(ea.get("external_id")))
        if ea.get("preview_url"):
            excluded_ids.add(str(ea.get("preview_url")))

    async def _keep_existing_footage(reason: str):
        """Footage already on the scene covers it. Never fail that scene for a short search."""
        if replace_existing or coverage_count <= 0:
            return False
        if coverage_count < num_needed and not holds_cover(duration, combined_clips):
            await _retile_scene_holds(db, project_id, combined_clips, duration)
        outcome["status"] = _coverage_status(coverage_count, num_needed)
        outcome["reason"] = reason if outcome["status"] == "partial" else None
        _detail(outcome["status"], reason=reason, available=coverage_count, required=num_needed)
        if used_external_ids is not None:
            for clip in originals:
                if clip.get("external_id"):
                    used_external_ids.add(str(clip["external_id"]))
        return True

    if search_error is not None:
        logger.warning("auto-attach search failed scene=%s: %s", scene_id, search_error)
        if await _keep_existing_footage("search_failed"):
            return outcome
        outcome["reason"] = "search_failed"
        _detail("failed", reason=str(search_error)[:120])
        return outcome

    for previous in (stock_result or {}).get("carried_rejections") or []:
        if isinstance(previous, dict):
            outcome["details"].append(dict(previous))
    for rejected in (stock_result or {}).get("rejected") or []:
        if isinstance(rejected, dict):
            _detail(
                "skipped",
                reason=str(rejected.get("reject_reason") or "rejected")[:80],
                relevance_reason=rejected.get("relevance_reason"),
                title=rejected.get("title") or rejected.get("name"),
                external_id=rejected.get("external_id"),
                preview_url=rejected.get("preview_url"),
            )
    results = (stock_result.get("results") or []) if stock_result else []
    filtered = []
    for r in results:
        ext = str(r.get("external_id") or "")
        prev = str(r.get("preview_url") or "")
        if ext in excluded_ids or prev in excluded_ids or (ext and ext in project_blocked):
            continue
        filtered.append(r)
    unique = _dedup_by_preview(filtered)
    inspection_scene = {
        **scene,
        "_target_aspect": project.get("aspect_ratio") or "9:16",
        "_project_context": " | ".join(str(project.get(k) or "") for k in ("niche", "topic", "structured_brief")),
            "_project_id": project.get("id"),
    }
    unique, irrelevant = relevant_candidates(unique, inspection_scene, query)
    for rejected in irrelevant:
        _detail("skipped", reason="irrelevant_or_unverified", title=rejected.get("title") or rejected.get("name"))
    unique, near_duplicates = filter_distinct_titles(unique, visual_titles)
    for dup in near_duplicates:
        outcome["near_duplicates"] += 1
        _detail("skipped", reason="near_duplicate", title=dup.get("title") or dup.get("name"))
    unique = unique[:remaining]
    if not unique:
        # Nothing new. Keep footage the scene already has and stretch it.
        # A replacement that found nothing leaves the previous selection untouched.
        if await _keep_existing_footage("stretched_holds"):
            return outcome
        if _cap_blocked:
            outcome["reason"] = "judge_budget_exhausted"
            _detail(
                "failed", reason="judge_budget_exhausted",
                available=coverage_count, required=num_needed,
                message="Judge budget for this attach was reached before this scene could be filled. Run attach again to keep judging.",
            )
            return outcome
        rejected_now = (stock_result or {}).get("rejected") or []
        reject_reasons = [
            str(r.get("reject_reason") or "")
            for r in rejected_now if isinstance(r, dict) and r.get("reject_reason")
        ]
        dominant = max(set(reject_reasons), key=reject_reasons.count) if reject_reasons else "no_relevant_stock"
        outcome["reason"] = "no_relevant_stock"
        _detail(
            "failed", reason="no_relevant_stock",
            dominant_reject_reason=dominant,
            message=f"No footage attached. Most candidates were {dominant.replace('_', ' ')}.",
        )
        return outcome

    new_docs: list[dict] = []
    for i, asset in enumerate(unique):
        order = start_order + i
        new_docs.append({
            "id": str(uuid.uuid4()),
            "project_id": project_id,
            "scene_id": scene_id,
            "name": asset.get("title") or asset.get("name") or f"Asset {order+1}",
            "asset_type": asset.get("media_type") or asset.get("asset_type") or "stock_image",
            "file_path": None,
            "source": asset.get("source") or "pexels",
            "external_id": asset.get("external_id") or str(uuid.uuid4()),
            "preview_url": asset.get("preview_url"),
            "source_url": asset.get("source_url"),
            "download_url": asset.get("download_url"),
            "attribution_name": asset.get("attribution_name"),
            "attribution_url": asset.get("attribution_url"),
            "width": asset.get("width"),
            "height": asset.get("height"),
            "duration": asset.get("probed_duration") if isinstance(asset.get("probed_duration"), (int, float)) and not isinstance(asset.get("probed_duration"), bool) else 3,
            "probed_duration": asset.get("probed_duration"),
            "file_size": asset.get("file_size"),
            "relevance_score": asset.get("relevance_score"),
            "relevance_reason": asset.get("relevance_reason"),
            "visual_relevance": asset.get("visual_relevance"),
            "inspection_aspect": asset.get("inspection_aspect"),
            "inspected_timestamps": asset.get("inspected_timestamps"),
            "matched_query": asset.get("matched_query"),
            "tags": asset.get("tags") or [],
            "query": query,
            "status": "attached",
            "order": order,
            "start_offset": order * 3,  # 0,3,6,9...
            "scene_duration": duration,
            "attach_op": op_id,
            # Cached clips were already paid for when first fetched: they
            # cost nothing to re-attach.
            "cached": bool(asset.get("_from_cache")),
            "created_at": _now(),
            "updated_at": _now(),
        })

    await asset_commit.set_intent(db, {**intent, "candidates": new_docs})
    committed: list[dict] = []
    for doc in new_docs:
        try:
            await db.assets.insert_one(dict(doc))
        except Exception as exc:  # noqa: BLE001
            if _is_duplicate_key_error(exc):
                outcome["skipped"] += 1
                _detail("skipped", reason="duplicate")
                continue
            logger.error("auto-attach insert failed project=%s scene=%s", project_id, scene_id, exc_info=True)
            await _rollback_scene_assets(db, project_id, committed, restore=[])
            outcome.update(reason="storage_error", attached=0)
            _detail("failed", reason="storage_error")
            return outcome
        committed.append(doc)

    if committed and replace_existing and originals:
        # Never shrink. The previous selection stays unless the new set is at
        # least as large and meets the distinct-clip floor.
        if len(committed) < len(originals) or len(committed) < floor:
            await _rollback_scene_assets(db, project_id, committed, restore=[])
            outcome.update(reason="replacement_below_minimum", attached=0, status=_coverage_status(len(originals), num_needed))
            _detail(
                "skipped", reason="replacement_below_minimum",
                available=len(originals), required=floor, found=len(committed),
            )
            if used_external_ids is not None:
                for clip in originals:
                    if clip.get("external_id"):
                        used_external_ids.add(str(clip["external_id"]))
            return outcome
        # Originals go only now that the replacement is fully written. Delete by
        # captured id, never by scene, so another writer's rows are never removed.
        try:
            await db.assets.delete_many({"project_id": project_id, "id": {"$in": [o["id"] for o in originals]}})
        except Exception:  # noqa: BLE001
            logger.error("auto-attach replacement cleanup failed project=%s scene=%s", project_id, scene_id, exc_info=True)
            await _rollback_scene_assets(db, project_id, committed, restore=originals)
            outcome.update(reason="storage_error", attached=0)
            _detail("failed", reason="storage_error")
            return outcome

    if committed:
        # Cached clips were already paid for when first fetched: they cost
        # nothing to re-attach. Only newly fetched clips are debited.
        chargeable_ids = _chargeable_asset_ids(committed)
        charged_now = 0
        try:
            if chargeable_ids:
                charged_now = await _debit_scene(
                    db, store=store, user_id=user["id"], asset_ids=chargeable_ids,
                    reason=f"auto-attach scene {scene.get('scene_number')} {duration}s",
                )
        except _CreditsExhausted:
            await _rollback_scene_assets(db, project_id, committed, restore=originals if replace_existing else [])
            outcome.update(reason="credits_exhausted", attached=0)
            _detail("failed", reason="credits_exhausted")
            return outcome
        except Exception:  # noqa: BLE001
            logger.error("auto-attach debit failed project=%s scene=%s", project_id, scene_id, exc_info=True)
            await _rollback_scene_assets(db, project_id, committed, restore=originals if replace_existing else [])
            outcome.update(reason="charge_failed", attached=0)
            _detail("failed", reason="charge_failed")
            return outcome
        outcome["charged"] += charged_now

    final_clips = list(committed if replace_existing else [*combined_clips, *committed])
    final_coverage = distinct_downloadable_clips(final_clips, scene_id=scene_id)
    outcome["coverage"] = final_coverage
    if not final_clips or final_coverage <= 0:
        outcome["status"] = "failed"
        if _cap_blocked:
            outcome["reason"] = "judge_budget_exhausted"
            _detail(
                "failed", reason="judge_budget_exhausted",
                available=0, required=num_needed,
                message="Judge budget for this attach was reached before this scene could be filled. Run attach again to keep judging.",
            )
        else:
            rejected_now = (stock_result or {}).get("rejected") or []
            reject_reasons = [
                str(r.get("reject_reason") or "")
                for r in rejected_now if isinstance(r, dict) and r.get("reject_reason")
            ]
            dominant = max(set(reject_reasons), key=reject_reasons.count) if reject_reasons else "no_relevant_stock"
            outcome["reason"] = "no_relevant_stock"
            _detail(
                "failed", reason="no_relevant_stock",
                dominant_reject_reason=dominant,
                message=f"No footage attached. Most candidates were {dominant.replace('_', ' ')}.",
            )
        return outcome
    # Few distinct clips still cover the scene: each hold gets longer.
    # One clip is held for the whole scene. Two or more are never the same
    # clip back to back; the renderer alternates them and loops a short file.
    if final_coverage < num_needed and not holds_cover(duration, final_clips):
        await _retile_scene_holds(db, project_id, final_clips, duration)
    for doc in committed:
        visual_titles.append(doc["name"])
        await _record_stock_rights(db, project_id=project_id, scene_id=scene_id, doc=doc, user_id=user["id"])
        # Cache every fetched clip so the next attach reuses it first and
        # never re-searches or re-pays for the same footage.
        await _cache_stock_clip(db, doc, query, project_id=project_id)
        _detail("attached", asset_id=doc["id"], order=doc["order"], start_offset=doc["start_offset"])
    outcome["attached"] += len(committed)
    outcome["status"] = _coverage_status(final_coverage, num_needed)
    if outcome["status"] == "partial":
        if _cap_blocked:
            outcome["reason"] = "judge_budget_exhausted"
            _detail(
                "partial", reason="judge_budget_exhausted",
                available=final_coverage, required=num_needed,
                message="Judge budget for this attach was reached; this scene is short. Run attach again to keep judging.",
            )
        else:
            outcome["reason"] = "stretched_holds"
            _detail("partial", reason="stretched_holds", available=final_coverage, required=num_needed)
    elif not (carried_committed or committed):
        outcome["status"] = "skipped"
    if used_external_ids is not None:
        if replace_existing:
            for original in originals:
                if original.get("external_id"):
                    used_external_ids.discard(str(original["external_id"]))
        for clip in final_clips:
            if clip.get("external_id"):
                used_external_ids.add(str(clip["external_id"]))
    logger.info(
        "auto-attach scene %s duration=%s num_needed=%s committed=%d skipped=%d status=%s",
        scene.get("scene_number"), duration, num_needed, len(committed), outcome["skipped"], outcome["status"],
    )
    return outcome


def _auto_attach_summary(*, total: int, ordered: list, mock: bool, aborted: Optional[str], judge_budget: Optional[dict] = None) -> dict:
    summary = {
        "total": total,
        "attached": sum(r["attached"] for r in ordered),
        "skipped": sum(r["skipped"] for r in ordered),
        "near_duplicates_skipped": sum(r["near_duplicates"] for r in ordered),
        "failed": sum(1 for r in ordered if r["status"] == "failed"),
        "partial": sum(1 for r in ordered if r["status"] == "partial"),
        "credits_charged": sum(r["charged"] for r in ordered),
        "details": [d for r in ordered for d in r["details"]],
        "mock": mock,
        "aborted": aborted,
        "replayed": False,
    }
    if judge_budget is not None:
        summary["judge_budget"] = judge_budget
    return summary


# Background auto-attach runs, keyed by operation id. The event loop keeps a
# strong reference so a run is never garbage-collected mid-flight (same
# pattern as render._ACTIVE_TASKS); the done callback drops it on completion.
_ACTIVE_ATTACH_TASKS: dict[str, asyncio.Task] = {}


@router.post("/projects/{project_id}/auto-attach-assets")
async def auto_attach_assets(project_id: str, body: AutoAttachRequest, user=Depends(get_current_user)):
    """Start an auto-attach run and answer 202 immediately.

    The stock search walks every scene across Pixabay, Unsplash and Pexels and
    takes minutes — far longer than the 120s proxy read timeout — so the
    request must never be held open for the whole run. The run executes as a
    background task (the same ``asyncio.create_task`` pattern render uses) and
    its progress lives in the ``asset_operations`` record, polled via
    ``GET /projects/{id}/asset-operations/{operation_id}``.

    Writers of a project's stock selection (this route, manual scene attach) share
    one fenced asset lease, so a replacement, top-up or manual attach can never
    interleave with another. Replacement is insert-first and rolls back on failure,
    so a failed replacement leaves the previous selection in place. Credits are
    debited only for attachments that committed. With an ``idempotency_key`` a
    repeated request replays its stored outcome, and a failed request resumes
    without re-processing scenes it already finished.
    """
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    script = await db.scripts.find_one({"project_id": project_id}, {"_id": 0})
    if not revisions_match(project, script):
        raise HTTPException(status_code=409, detail="Script and derived scenes are not one revision. Retry after the script change finishes.")
    if user["role"] == "viewer":
        raise HTTPException(status_code=403, detail="Viewer cannot attach assets")
    if body.replace_existing and not body.idempotency_key:
        raise HTTPException(
            status_code=422,
            detail="replace_existing requires an idempotency_key so a repeated request cannot replace or charge twice.",
        )
    # The operation id is the poll key. A client key makes the run resumable and
    # replayable; without one the server mints an id so the run is still
    # observable instead of anonymous.
    op_id = f"{project_id}:{body.idempotency_key}" if body.idempotency_key else f"{project_id}:aa-{uuid.uuid4()}"
    if body.idempotency_key:
        prior = await db.asset_operations.find_one({"_id": op_id}, {"_id": 0})
        if prior and prior.get("status") == "completed":
            return {**(prior.get("summary") or {}), "replayed": True}

    lease = await project_lease.acquire(
        db, project_id, project_lease.ASSET_LEASE, ttl_seconds=project_lease.ASSET_LEASE_TTL_SECONDS,
    )
    if lease is None:
        # A retry while the first run is still working re-attaches to that run
        # instead of erroring: the user sees progress, not a 409.
        running = await _running_asset_operation(db, project_id)
        if running is not None:
            return JSONResponse(status_code=202, content={
                "status": "running",
                "operation_id": str(running.get("_id")),
                "message": "An asset update is already running for this project; following that run.",
            })
        raise HTTPException(status_code=409, detail=await _asset_update_busy_detail(db, project_id))
    task = asyncio.create_task(_run_auto_attach_safe(db, lease, project_id, project, body, user, op_id))
    _ACTIVE_ATTACH_TASKS[op_id] = task
    task.add_done_callback(lambda _t, _op_id=op_id: _drop_attach_task(_t, _op_id))
    return JSONResponse(status_code=202, content={
        "status": "running",
        "operation_id": op_id,
        "message": "Attaching your clips — this takes a couple of minutes.",
    })


def _drop_attach_task(task: asyncio.Task, op_id: str) -> None:
    """Forget a finished run. Retrieving a raised exception keeps a
    fire-and-forget run from logging "Task exception was never retrieved"."""
    _ACTIVE_ATTACH_TASKS.pop(op_id, None)
    if not task.cancelled():
        try:
            task.exception()
        except Exception:  # noqa: BLE001 - the outcome is already recorded
            pass


async def _running_asset_operation(db, project_id: str) -> dict | None:
    """The in-flight auto-attach operation for a project, if one is recorded."""
    return await db.asset_operations.find_one({"project_id": project_id, "status": "running"})


def _attach_error_detail(exc: HTTPException):
    """Detail worth showing for a failed attach run: a string or a JSON dict."""
    detail = getattr(exc, "detail", None)
    return detail if isinstance(detail, (str, dict)) else str(exc)


async def _mark_attach_operation(db, op_id: str, project_id: str, *, status: str, summary: dict | None = None, error=None, error_status: int | None = None) -> None:
    """Best-effort terminal write for an auto-attach operation record.

    Creates the record when the run died before ``_auto_attach_under_lease``
    wrote it (e.g. the revision check in the background worker), so the status
    endpoint always has something to answer with. Uses plain writes, not the
    lease-fenced ``_asset_write``: the mark must succeed even after the lease
    is lost, and the record is single-writer by operation id. Never raises:
    bookkeeping must not mask the outcome it records.
    """
    update: dict = {"status": status, "updated_at": _now()}
    if summary is not None:
        update["summary"] = summary
    if error is not None:
        update["error"] = error
    if error_status is not None:
        update["error_status"] = error_status
    try:
        existing = await db.asset_operations.find_one({"_id": op_id}, {"_id": 0, "summary": 1, "status": 1})
        if (existing or {}).get("status") == "completed":
            # A takeover run with the same idempotency key already finished
            # this operation: a stale writer's failure must not clobber it,
            # or the replay would see "failed" instead of "completed".
            return
        if summary is None and not (existing or {}).get("summary"):
            update["summary"] = {
                "total": 0, "attached": 0, "skipped": 0, "near_duplicates_skipped": 0,
                "failed": 0, "partial": 0, "credits_charged": 0, "details": [],
                "mock": False, "aborted": None, "replayed": False,
            }
        result = await db.asset_operations.update_one({"_id": op_id}, {"$set": update})
        if getattr(result, "matched_count", 0) != 1:
            try:
                await db.asset_operations.insert_one({
                    "_id": op_id, "project_id": project_id, "status": status,
                    "summary": update.get("summary"), "error": error,
                    "error_status": error_status,
                    "scene_results": {}, "created_at": _now(), "updated_at": _now(),
                })
            except Exception as exc:  # noqa: BLE001 - a concurrent writer already created it
                if not _is_duplicate_key_error(exc):
                    raise
    except Exception:  # noqa: BLE001 - the run's outcome is already decided
        logging.getLogger("facelessforge.routes").critical(
            "could not mark auto-attach operation %s op=%s", status, op_id, exc_info=True,
        )


async def _run_auto_attach_safe(db, lease, project_id: str, project: dict, body: AutoAttachRequest, user: dict, op_id: str) -> None:
    """Background worker for one auto-attach run (mirrors render._run_render_safe).

    Owns the asset lease and the per-operation API budget until the run ends.
    Every path releases the lease and leaves the operation record in a terminal
    state, so a polling client always gets an answer. A failed run stays
    resumable: a retry with the same idempotency key skips scenes this run
    already finished and never re-charges them.
    """
    logger = logging.getLogger("facelessforge.routes")
    op_budget = api_limits.OperationBudget()
    budget_token = api_limits.bind_budget(op_budget)
    # Spend brake + preflight (Troy, 14 Dec 2026): a fresh run budget
    # starts here; provider balances are recorded before any judging.
    api_limits.begin_run(project_id)
    try:
        from .. import spend_guard as _sg_attach

        op_budget.preflight = await _sg_attach.preflight_balances()  # type: ignore[attr-defined]
    except Exception:
        op_budget.preflight = None  # type: ignore[attr-defined]
    try:
        project = await db.projects.find_one({"id": project_id}, {"_id": 0})
        script = await db.scripts.find_one({"project_id": project_id}, {"_id": 0})
        if not revisions_match(project, script):
            await _mark_attach_operation(
                db, op_id, project_id, status="failed", error_status=409,
                error="Script and derived scenes are not one revision. Retry after the script change finishes.",
            )
            return
        summary = await _auto_attach_under_lease(db, lease, project_id, project, body, user, op_id)
        if isinstance(summary, dict) and summary.get("aborted") == "lease_lost":
            # _auto_attach_under_lease leaves a lease-lost run "running" so it
            # stays resumable; the poller still needs a terminal state, and a
            # retry with the same key resumes the finished scenes.
            await _mark_attach_operation(
                db, op_id, project_id, status="failed", summary=summary,
                error="Asset ownership changed; retry with the same idempotency key.",
            )
        # Hand the run's own outcome back: a stale holder whose lease was taken
        # over by the same key still reports its own result, not the takeover's.
        return summary
    except asset_commit.LeaseLost as exc:
        logger.warning("auto-attach lost its lease project=%s op=%s", project_id, op_id)
        await _mark_attach_operation(
            db, op_id, project_id, status="failed", error_status=409,
            error="Asset ownership changed; retry with the same idempotency key.",
        )
        raise HTTPException(status_code=409, detail="Asset ownership changed; retry with the same idempotency key.") from exc
    except asset_commit.CommitUncertain as exc:
        logger.exception("auto-attach commit uncertain project=%s op=%s", project_id, op_id)
        await _mark_attach_operation(
            db, op_id, project_id, status="failed", error_status=503,
            error="Asset commit requires reconciliation; retry after recovery.",
        )
        raise HTTPException(status_code=503, detail="Asset commit requires reconciliation; retry after recovery.") from exc
    except HTTPException as exc:
        await _mark_attach_operation(
            db, op_id, project_id, status="failed",
            error=_attach_error_detail(exc), error_status=exc.status_code,
        )
        raise
    except Exception as exc:  # noqa: BLE001 - a background failure must still end the poll
        logger.exception("auto-attach failed project=%s op=%s", project_id, op_id)
        await _mark_attach_operation(
            db, op_id, project_id, status="failed",
            error=f"{type(exc).__name__}: {exc}", error_status=500,
        )
    finally:
        api_limits.unbind_budget(budget_token)
        await project_lease.release(db, lease)


def _asset_operation_payload(op: dict, operation_id: str) -> dict:
    """Serialize an asset operation for polling: status, summary, error, progress."""
    payload = _ser(dict(op))
    payload["operation_id"] = operation_id
    payload.pop("scene_results", None)
    payload["scenes_finished"] = len(op.get("scene_results") or {})
    return payload


@router.get("/projects/{project_id}/asset-operations/{operation_id}")
async def get_asset_operation(project_id: str, operation_id: str, user=Depends(get_current_user)):
    """Poll one auto-attach run: running/completed/failed plus its summary."""
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user)
    op = await db.asset_operations.find_one({"_id": operation_id, "project_id": project_id})
    if not op:
        raise HTTPException(status_code=404, detail="Asset operation not found")
    return _asset_operation_payload(op, operation_id)


async def await_attach_operation(operation_id: str, *, timeout: float = 600.0) -> dict:
    """Wait for a background auto-attach run to reach a terminal state.

    Server-side callers (intake) use this after the 202 answer. Polls the
    stored operation record, so it works from any worker. Raises TimeoutError
    when the run has not finished within ``timeout`` seconds.
    """
    deadline = _now() + timedelta(seconds=timeout)
    while True:
        db = get_db()
        op = await db.asset_operations.find_one({"_id": operation_id})
        if op and op.get("status") in ("completed", "failed"):
            return _asset_operation_payload(op, operation_id)
        if _now() >= deadline:
            raise TimeoutError(f"auto-attach operation {operation_id} did not finish in {timeout}s")
        await asyncio.sleep(2)


async def _auto_attach_under_lease(db, lease, project_id: str, project: dict, body: AutoAttachRequest, user: dict, op_id: Optional[str]) -> dict:
    import logging
    logger = logging.getLogger("facelessforge.routes")
    now = _now()
    resumed: dict = {}
    if op_id:
        try:
            await _asset_write(db, lease, "asset_operations", "insert_one", {
                "_id": op_id, "project_id": project_id, "user_id": user["id"], "status": "running",
                "scene_results": {}, "created_at": now, "updated_at": now,
            })
        except Exception as exc:  # noqa: BLE001
            if not _is_duplicate_key_error(exc):
                raise
            prior = await db.asset_operations.find_one({"_id": op_id}, {"_id": 0}) or {}
            if prior.get("status") == "completed":
                return {**(prior.get("summary") or {}), "replayed": True}
            # The lease is ours, so no other writer is active: a non-completed record
            # was left by an interrupted run. Resume it.
            resumed = dict(prior.get("scene_results") or {})
            await _asset_write(db, lease, "asset_operations", "update_one", {"_id": op_id}, {"$set": {"status": "running", "updated_at": now}})

    try:
        scenes = await db.scenes.find({"project_id": project_id}).sort("scene_number", 1).to_list(500)
        if not scenes:
            raise HTTPException(status_code=400, detail="Generate scenes before auto-attach.")

        # Credits check: include unpaid carried rows, but do not require a second
        # balance for attachments this operation already committed and paid for.
        total_needed = 0
        scenes_needing_footage = 0
        carried_asset_ids: list[str] = []
        for scene in scenes:
            needed = clips_to_find(_get_scene_duration(scene))
            scene_id = str(scene.get("id") or scene.get("_id"))
            if (resumed.get(scene_id) or {}).get("status") in ("attached", "skipped", "partial"):
                continue  # finished and charged by an earlier attempt of this same operation
            count = await db.assets.count_documents(_scene_clip_query(project_id, scene_id))
            if op_id:
                carried = await db.assets.find(
                    {**_stock_scene_query(project_id, scene_id), "attach_op": op_id},
                    {"_id": 0, "id": 1},
                ).to_list(None)
                if carried and (not body.replace_existing or len(carried) == count):
                    carried_asset_ids.extend(row["id"] for row in carried)
                    total_needed += len(carried)
                    if body.replace_existing:
                        continue  # finish the committed replacement, not a new selection
            if count > 0 and not body.replace_existing:
                if count >= needed:
                    continue
                total_needed += needed - count
                scenes_needing_footage += 1
            else:
                total_needed += needed
                scenes_needing_footage += 1

        # Per-attach judge budget (Troy, 13 Dec 2026): cap Gemini judge
        # calls at max(120, scenes_needing * 3) so failure loops cannot
        # burn the prepay balance. Config: FF_JUDGE_CAP_FLOOR /
        # FF_JUDGE_CAP_PER_SCENE (both 0 disables).
        _op_budget = api_limits.current_budget()
        if _op_budget is not None:
            _judge_cap = _op_budget.set_judge_cap(scenes_needing_footage)
            logger.info(
                "auto-attach judge budget project=%s scenes_needing=%s cap=%s",
                project_id, scenes_needing_footage, _judge_cap,
            )

        sub = await db.subscriptions.find_one({"user_id": user["id"]}, {"_id": 0})
        if sub:
            store = {"collection": "subscriptions", "filter": {"user_id": user["id"]}, "field": "credits_remaining"}
            remaining = int(sub.get("credits_remaining", 30))
            paid_asset_ids = set(sub.get("charged_attach_ids") or [])
        else:
            ff_filter = {"tenant_id": user["id"]}
            ff = await db.ff_credits.find_one(ff_filter, {"_id": 0})
            if ff is None:
                ff_filter = {"user_id": user["id"]}
                ff = await db.ff_credits.find_one(ff_filter, {"_id": 0})
            if ff:
                store = {"collection": "ff_credits", "filter": ff_filter, "field": "credits"}
                remaining = int(ff.get("credits", 30))
                paid_asset_ids = set(ff.get("charged_attach_ids") or [])
                sub = {"credits_monthly": int(ff.get("credits", 30)), "plan": "free"}
            else:
                sub = {
                    "user_id": user["id"], "paddle_customer_id": None, "paddle_subscription_id": None,
                    "paddle_price_id": None, "plan": "free", "status": "active",
                    "credits_monthly": 30, "credits_remaining": 30,
                    "current_period_end": _now() + timedelta(days=30),
                    "created_at": _now(), "updated_at": _now(),
                }
                await _asset_write(db, lease, "subscriptions", "insert_one", dict(sub))
                store = {"collection": "subscriptions", "filter": {"user_id": user["id"]}, "field": "credits_remaining"}
                remaining = 30
                paid_asset_ids = set()
        # The entitlement belongs to the authenticated database user, never a request header.
        operator_unmetered = bool(
            user.get("role") == "admin" and sub.get("full_access") is True
            and sub.get("access_status") == "active"
        )
        if operator_unmetered:
            store = {**store, "operator_unmetered": True}
        total_needed -= sum(asset_id in paid_asset_ids for asset_id in carried_asset_ids)
        reset_at = sub.get("current_period_end") or _now() + timedelta(days=30)
        if hasattr(reset_at, "isoformat"):
            reset_at = reset_at.isoformat()
        # Credits cannot cover a live search until the reset: serve from the
        # clip cache instead. Cached footage was already paid for when first
        # fetched, so a cache-only attach costs nothing. Only when the cache
        # cannot cover every unfinished scene does this still raise 402.
        cache_only = False
        if not operator_unmetered and total_needed > 0 and remaining < total_needed:
            cache_only = await _cache_covers_all_scenes(
                db, project=project, scenes=scenes, resumed=resumed, body=body,
            )
            if not cache_only:
                raise HTTPException(status_code=402, detail={"code": "credits_exhausted", "reset_at": reset_at, "plan": sub.get("plan", "free"), "remaining": remaining, "required": total_needed, "quota": int(sub.get("credits_monthly", 30)), "message": f"Insufficient credits: {remaining} remaining, {total_needed} required. Need {total_needed} credits for {total_needed} assets (3s each)."})
        # Log the balance on every auto-attach run: the number that decides
        # whether the next attach (or render) can run before the reset.
        logger.info(
            "auto-attach credits user=%s remaining=%s required=%s quota=%s plan=%s reset=%s cache_only=%s",
            user["id"], remaining, total_needed, int(sub.get("credits_monthly", 30)), sub.get("plan", "free"), reset_at, cache_only,
        )
        # Titles already in the project keep near-duplicate filtering honest. In replace
        # mode only scenes finished by this same operation count; the rest are being replaced.
        if body.replace_existing:
            done_scene_ids = [sid for sid, r in resumed.items() if r.get("status") in ("attached", "skipped", "partial")]
            visual_titles = []
            if done_scene_ids:
                done_assets = await db.assets.find(
                    {"project_id": project_id, "scene_id": {"$in": done_scene_ids}, "asset_type": {"$in": STOCK_ASSET_TYPES}},
                    {"_id": 0, "name": 1},
                ).to_list(1000)
                visual_titles = [str(a.get("name") or "") for a in done_assets if a.get("name")]
        else:
            visual_titles = [
                str(a.get("name") or "")
                for a in await db.assets.find(
                    {"project_id": project_id, "asset_type": {"$in": STOCK_ASSET_TYPES}}, {"_id": 0, "name": 1},
                ).to_list(1000)
                if a.get("name")
            ]

        results: dict = {}
        aborted = None
        try:
            _user_assigned = await _preassign_user_footage(db, project_id, scenes, replace_existing=body.replace_existing)
            if _user_assigned:
                logger.info("auto-attach pre-assigned %s user clips project=%s", _user_assigned, project_id)
        except Exception:  # noqa: BLE001 - user pre-assign must not break stock attach
            logger.warning("user footage pre-assign failed project=%s", project_id, exc_info=True)
        used_external_ids = {
            str(asset.get("external_id"))
            for asset in await db.assets.find(
                {"project_id": project_id, "asset_type": {"$in": STOCK_ASSET_TYPES}},
                {"_id": 0, "external_id": 1},
            ).to_list(2000)
            if asset.get("external_id")
        }
        for scene in scenes:
            scene_id = str(scene.get("id") or scene.get("_id"))
            if (resumed.get(scene_id) or {}).get("status") in ("attached", "skipped", "partial"):
                results[scene_id] = resumed[scene_id]
                continue
            if not await project_lease.renew(db, lease, ttl_seconds=project_lease.ASSET_LEASE_TTL_SECONDS):
                aborted = "lease_lost"
                break
            explicit = (body.scene_queries or {}).get(scene_id) or []
            if not explicit and (project.get("visual_director") or {}).get("enabled"):
                from ..visual_director import stock_queries_by_scene
                explicit = stock_queries_by_scene(project.get("visual_director") or {}).get(scene_id) or []
            overrides = [q.strip() for q in explicit if isinstance(q, str) and 2 <= len(q.split()) <= 12 and len(q) <= 160][:8]
            scene_for_search = scene
            query_override = None
            if overrides:
                query_override = overrides[0]
                # Persist the override onto the scene document BEFORE
                # attaching: relevance evidence is fingerprinted against
                # the scene, and the render gate recomputes that
                # fingerprint from the persisted scene. Stamping against
                # an in-memory modified copy made legitimately attached
                # footage read as stale at render time.
                await db.scenes.update_one(
                    {"id": scene_id, "project_id": project_id},
                    {"$set": {"search_terms": overrides, "visual_direction": overrides[0],
                              "updated_at": _now()}},
                )
                scene = {**scene, "search_terms": overrides, "visual_direction": overrides[0]}
                scene_for_search = scene
            try:
                outcome = await _attach_scene_stock(
                    db, lease=lease, project=project, scene=scene_for_search, replace_existing=body.replace_existing, user=user,
                    store=store, visual_titles=visual_titles, media_type=body.media_type, op_id=op_id,
                    query_override=query_override, used_external_ids=used_external_ids, cache_only=cache_only,
                )
            except asset_commit.LeaseLost:
                aborted = "lease_lost"
                break
            except asset_commit.CommitUncertain:
                raise
            except Exception as exc:  # noqa: BLE001 - one scene must not abort the rest of the operation
                logger.error("auto-attach scene failed project=%s scene=%s", project_id, scene_id, exc_info=True)
                # Surface judge outages honestly instead of a generic scene_error.
                _reason = ("vision_judge_unavailable"
                           if type(exc).__name__ == "JudgeUnavailableError" else "scene_error")
                outcome = {
                    "scene_id": scene_id, "status": "failed", "attached": 0, "charged": 0, "skipped": 0,
                    "near_duplicates": 0, "reason": _reason,
                    "details": [{"scene_id": scene_id, "scene_number": scene.get("scene_number"),
                                 "status": "failed", "reason": _reason,
                                 "message": str(exc)[:220] if _reason != "scene_error" else ""}],
                }
            results[scene_id] = outcome
            if op_id:
                await _asset_write(db, lease, "asset_operations", "update_one", {"_id": op_id},
                    {"$set": {"scene_results": {**resumed, **results}, "updated_at": _now()}},
                )

        ordered = [results[str(s.get("id") or s.get("_id"))] for s in scenes if str(s.get("id") or s.get("_id")) in results]
        complete = aborted is None and len(ordered) == len(scenes) and all(r["status"] in ("attached", "skipped", "partial") for r in ordered)
        # Judge budget record (Troy, 13 Dec 2026): cap, calls used, and
        # exactly which scenes the cap left short, in the operation
        # summary and the telemetry receipt.
        _judge_budget = None
        _budget_now = api_limits.current_budget()
        if _budget_now is not None:
            _judge_budget = _budget_now.judge_snapshot()
            _scene_numbers = {
                str(s.get("id") or s.get("_id")): s.get("scene_number") for s in scenes
            }
            _judge_budget["scenes_short"] = [
                {
                    "scene_id": r["scene_id"],
                    "scene_number": _scene_numbers.get(r["scene_id"]),
                    "needed": int(r.get("needed") or 0),
                    "coverage": int(r.get("coverage") or 0),
                    "short_by": max(0, int(r.get("needed") or 0) - int(r.get("coverage") or 0)),
                }
                for r in ordered
                if _judge_budget["cap_hit"]
                and int(r.get("needed") or 0) > int(r.get("coverage") or 0)
            ]
            if _judge_budget["cap_hit"]:
                logger.warning(
                    "auto-attach judge budget exhausted project=%s cap=%s calls=%s scenes_short=%s",
                    project_id, _judge_budget["cap"], _judge_budget["calls_used"],
                    len(_judge_budget["scenes_short"]),
                )
        summary = _auto_attach_summary(total=len(scenes), ordered=ordered, mock=stock_service.is_mock_mode(), aborted=aborted, judge_budget=_judge_budget)
        attach_error = None
        if not complete:
            failed_reasons = [
                str(r.get("reason") or "")
                for r in ordered if r.get("status") == "failed" and r.get("reason")
            ]
            dominant = max(set(failed_reasons), key=failed_reasons.count) if failed_reasons else "attach_failed"
            attach_error = (
                f"Auto-attach failed for {summary['failed']} of {summary['total']} scenes"
                f" ({dominant.replace('_', ' ')})."
            )
        if op_id and aborted != "lease_lost":
            # Only a fully processed operation is final. Anything else stays resumable
            # with the same key and never re-charges scenes already committed.
            await _asset_write(db, lease, "asset_operations", "update_one", {"_id": op_id},
                {"$set": {
                    "status": "completed" if complete else "failed",
                    "summary": summary,
                    "error": attach_error,
                    "updated_at": _now(),
                }},
            )
            try:
                from .. import cost_telemetry as _ct
                _budget_for_receipt = api_limits.current_budget()
                _preflight = getattr(_budget_for_receipt, "preflight", None)
                if _judge_budget is not None and _preflight is not None:
                    _judge_budget["preflight"] = _preflight
                await _ct.build_receipt(
                    project_id, op_id=op_id, judge_budget=_judge_budget,
                    preflight=_preflight)
            except Exception:
                pass
        import logging as _logging
        _logging.getLogger("facelessforge.routes").info(
            "[ATTACH] %s attached %s failed project=%s mock=%s", summary["attached"], summary["failed"], project_id, summary["mock"],
        )
        return summary
    except (asset_commit.LeaseLost, asset_commit.CommitUncertain):
        raise
    except BaseException:
        if op_id:
            try:
                await _asset_write(db, lease, "asset_operations", "update_one", {"_id": op_id}, {"$set": {"status": "failed", "updated_at": _now()}})
            except Exception:  # noqa: BLE001
                logger.critical("could not mark auto-attach operation failed op=%s", op_id, exc_info=True)
        raise



def _clean_directed_queries(explicit) -> list[str]:
    return [q.strip() for q in (explicit or []) if isinstance(q, str) and 2 <= len(q.split()) <= 12 and len(q) <= 160][:8]


async def _run_directed_attach(db, project: dict, user: dict, plan: dict) -> dict:
    """Persist stock for a saved plan through the existing auto-attach lease.

    replace_existing stays false, so scenes that already have enough assets are
    skipped and customer selections are not deleted.
    """
    from ..models import AutoAttachRequest
    from ..visual_director import stock_queries_by_scene
    queries = {scene_id: _clean_directed_queries(items) for scene_id, items in stock_queries_by_scene(plan).items()}
    queries = {scene_id: items for scene_id, items in queries.items() if items}
    if not queries:
        return {"attached": 0, "skipped": 0, "failed": 0, "aborted": None, "reason": "no_stock_shots"}
    key = "vd-" + str(plan.get("source_hash") or "plan")[:24]
    body = AutoAttachRequest(
        replace_existing=False, media_type="videos", idempotency_key=key, scene_queries=queries,
    )
    lease = await project_lease.acquire(
        db, project["id"], project_lease.ASSET_LEASE, ttl_seconds=project_lease.ASSET_LEASE_TTL_SECONDS,
    )
    if lease is None:
        return {"attached": 0, "skipped": 0, "failed": 0, "aborted": "lease_busy"}
    try:
        return await _auto_attach_under_lease(db, lease, project["id"], project, body, user, f"{project['id']}:{key}")
    except HTTPException as exc:
        return {"attached": 0, "skipped": 0, "failed": 0, "aborted": "attach_rejected", "detail": exc.detail}
    except Exception:
        logging.getLogger("facelessforge.routes").exception("directed attach failed project=%s", project.get("id"))
        return {"attached": 0, "skipped": 0, "failed": 0, "aborted": "attach_failed"}
    finally:
        await project_lease.release(db, lease)


@router.post("/projects/{project_id}/visual-direction")
async def generate_visual_direction(project_id: str, refresh: bool = False, user=Depends(get_current_user)):
    """Explicit Gemini planning. Stock search, download and attachment stay in Python."""
    from ..visual_director import direct, checked_shots, source_hash, DirectorError
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    if project.get("production_mode") == "commercial_ad":
        raise HTTPException(400, "Directed stock visuals are not enabled for client-asset projects")
    if await db.render_jobs.find_one({"project_id": project_id, "status": {"$in": [
            "queued", "validating", "preparing_assets", "rendering", "verifying"]}}):
        raise HTTPException(409, "Wait for the current render before changing visual direction")
    scenes = await db.scenes.find({"project_id": project_id}, {"_id": 0}).sort("scene_number", 1).to_list(500)
    script = await db.scripts.find_one({"project_id": project_id}, {"_id": 0}) or {}
    text = script.get("full_script") or ""
    if not text or not scenes:
        raise HTTPException(400, "Generate the script and scenes first")
    previous = project.get("visual_director") or {}
    plan = previous
    if not refresh and previous.get("source_hash") == source_hash(scenes, text):
        try:
            checked_shots(previous, scenes, text)
        except DirectorError:
            plan = None
        else:
            plan = previous
            await db.projects.update_one({"id": project_id}, {"$set": {"visual_director.enabled": True}})
    else:
        plan = None
    if plan is None:
        token = str(uuid.uuid4())
        now = _now()
        lease = await db.projects.update_one({"id": project_id, "$or": [
            {"visual_director_lease": {"$exists": False}},
            {"visual_director_lease.until": {"$lt": now}}]},
            {"$set": {"visual_director_lease": {"token": token, "until": now + timedelta(seconds=120)}}})
        if not lease.modified_count:
            raise HTTPException(409, "Visual direction is already being generated")
        try:
            plan = await direct(scenes, text)
            current_scenes = await db.scenes.find({"project_id": project_id}, {"_id": 0}).sort("scene_number", 1).to_list(500)
            current_script = await db.scripts.find_one({"project_id": project_id}, {"_id": 0}) or {}
            if source_hash(current_scenes, current_script.get("full_script") or "") != plan["source_hash"]:
                raise HTTPException(409, "The script or scenes changed; the old visual plan was preserved")
            plan.update({"enabled": True, "created_at": _now()})
            saved = await db.projects.update_one({"id": project_id, "visual_director_lease.token": token},
                                                 {"$set": {"visual_director": plan, "updated_at": _now()}})
            if not saved.matched_count:
                raise HTTPException(409, "Planning lease expired; no plan was saved")
        except DirectorError as exc:
            raise HTTPException(422, str(exc)) from None
        finally:
            await db.projects.update_one({"id": project_id, "visual_director_lease.token": token},
                                         {"$unset": {"visual_director_lease": ""}})
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    attachment = await _run_directed_attach(db, project, user, plan)
    view = await _attach_project_view(db, await db.projects.find_one({"id": project_id}, {"_id": 0}))
    view["visual_attachment"] = attachment
    return view


@router.post("/projects/{project_id}/visual-direction/disable")
async def disable_visual_direction(project_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    await db.projects.update_one({"id": project_id}, {"$set": {"visual_director.enabled": False}})
    return await _attach_project_view(db, await db.projects.find_one({"id": project_id}, {"_id": 0}))


# ============================ THUMBNAIL IMAGE GENERATION ============================

@router.get("/thumbnails/meta")
async def thumbnails_meta(user=Depends(get_current_user)):
    return thumb_images.provider_info()


async def _used_thumbnail_photo_ids(db, project_id: str) -> set[str]:
    """Pexels photo ids already saved for this project, however they were stored."""
    used: set[str] = set()
    cursor = db.assets.find(
        {"project_id": project_id},
        {"_id": 0, "external_id": 1, "stock_external_id": 1, "source": 1, "asset_type": 1},
    )
    async for asset in cursor:
        stock_id = asset.get("stock_external_id")
        if stock_id:
            used.add(str(stock_id))
        if asset.get("source") in {"pexels", "pexels_stock", "thumbnail_pexels"} and asset.get("external_id"):
            used.add(str(asset["external_id"]))
    return used


@router.post("/projects/{project_id}/thumbnails/{brief_asset_id}/generate")
async def generate_thumbnail_image_endpoint(
    project_id: str, brief_asset_id: str,
    body: GenerateThumbnailImagesRequest,
    user=Depends(get_current_user),
):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    if user["role"] == "viewer":
        raise HTTPException(status_code=403, detail="Viewer cannot generate images")
    brief_asset = await db.assets.find_one(
        {"id": brief_asset_id, "project_id": project_id, "asset_type": "thumbnail_concept"},
        {"_id": 0},
    )
    if not brief_asset:
        raise HTTPException(status_code=404, detail="Thumbnail brief not found")
    brief = brief_asset.get("brief") or {}
    used_photos = await _used_thumbnail_photo_ids(db, project_id)

    batch = await thumb_images.generate_thumbnail_images(
        project, brief, variants=body.variants, project_id=project_id,
        exclude_photo_ids=used_photos,
    )
    generated = batch.images
    if not generated:
        raise HTTPException(
            status_code=502,
            detail=batch.error or "Image generation failed. No image provider returned a picture.",
        )

    now = _now()
    for g in generated:
        g["brief_asset_id"] = brief_asset_id
        g["created_at"] = now
        g["updated_at"] = now
    saved, duplicate_message = await thumb_images.insert_generated_thumbnails(db, generated)
    if not saved:
        raise HTTPException(
            status_code=409,
            detail=duplicate_message or "That photo is already saved on this project. Generate again for a different image.",
        )
    generated = saved

    est_cost = 0.02 * len(generated) if not generated[0].get("mock") else 0
    if est_cost:
        await db.projects.update_one(
            {"id": project_id},
            {"$set": {"estimated_cost": float(project.get("estimated_cost", 0)) + est_cost, "updated_at": now}},
        )
    return await _attach_project_view(db, await db.projects.find_one({"id": project_id}, {"_id": 0}))


@router.post("/projects/{project_id}/thumbnails/{asset_id}/select")
async def select_thumbnail(project_id: str, asset_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    if user["role"] == "viewer":
        raise HTTPException(status_code=403, detail="Viewer cannot select thumbnails")
    asset = await db.assets.find_one(
        {"id": asset_id, "project_id": project_id, "asset_type": "generated_thumbnail"},
        {"_id": 0},
    )
    if not asset:
        raise HTTPException(status_code=404, detail="Generated thumbnail not found")
    now = _now()
    # Demote any currently selected thumbnail
    await db.assets.update_many(
        {"project_id": project_id, "asset_type": "generated_thumbnail", "status": "selected"},
        {"$set": {"status": "generated", "updated_at": now}},
    )
    await db.assets.update_one(
        {"id": asset_id, "project_id": project_id},
        {"$set": {"status": "selected", "updated_at": now}},
    )
    await db.projects.update_one(
        {"id": project_id},
        {"$set": {"selected_thumbnail_asset_id": asset_id, "updated_at": now}},
    )
    return await _attach_project_view(db, await db.projects.find_one({"id": project_id}, {"_id": 0}))


@router.post("/projects/{project_id}/thumbnails/{asset_id}/reject")
async def reject_thumbnail(project_id: str, asset_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    if user["role"] == "viewer":
        raise HTTPException(status_code=403, detail="Viewer cannot reject thumbnails")
    asset = await db.assets.find_one(
        {"id": asset_id, "project_id": project_id, "asset_type": "generated_thumbnail"},
        {"_id": 0},
    )
    if not asset:
        raise HTTPException(status_code=404, detail="Generated thumbnail not found")
    now = _now()
    await db.assets.update_one(
        {"id": asset_id, "project_id": project_id},
        {"$set": {"status": "rejected", "updated_at": now}},
    )
    # If the rejected one was selected, clear project pointer
    if project.get("selected_thumbnail_asset_id") == asset_id:
        await db.projects.update_one(
            {"id": project_id},
            {"$set": {"selected_thumbnail_asset_id": None, "updated_at": now}},
        )
    return await _attach_project_view(db, await db.projects.find_one({"id": project_id}, {"_id": 0}))


# ============================ VOICEOVER (TTS) ============================
from .. import tts as tts_service
from ..models import GenerateVoiceoverRequest


@router.get("/tts/meta")
async def tts_meta(user=Depends(get_current_user)):
    db = get_db()
    s = await _settings_for(db, user["id"])
    clone = s.get("voice_clone") or {}
    info = tts_service.provider_info(user_clone_voice_id=clone.get("voice_id") if clone.get("status") == "ready" else None)
    info["elevenlabs_affiliate_url"] = tts_service.elevenlabs_affiliate_url()
    info["voice_clone"] = {"status": clone.get("status") or "none", "name": clone.get("name")}
    info["standard_voice_source"] = s.get("voice_key_source") or "server"
    return info


def _voice_style_for(project: dict, override: Optional[str]) -> str:
    """Resolve a narrator preset ("NEUTRAL_FEMALE_NARRATOR") or style word ("calm").

    Preset/override strings are passed through untouched so tts.py resolves the
    ElevenLabs voice ID; free-form project.voice_style labels are normalized to
    a preset or style word so a female selection actually gets a female voice.
    """
    if override:
        return override
    raw = (project.get("voice_style") or "").strip()
    if not raw:
        return os.environ.get("DEFAULT_VOICE_STYLE", "narrator")
    preset = tts_service._normalize_preset(raw)
    if preset in tts_service.VOICE_MAP:
        return preset
    low = raw.lower()
    for key in tts_service.VOICE_STYLE_MAP.keys():
        if key in low:
            return key
    if "female" in low:
        return "NEUTRAL_FEMALE_NARRATOR"
    if "male" in low or "deep" in low or "narrator" in low:
        return "NEUTRAL_MALE_NARRATOR"
    if "upbeat" in low or "energy" in low or "fast" in low:
        return "energetic"
    if "doc" in low or "neutral" in low:
        return "documentary"
    return os.environ.get("DEFAULT_VOICE_STYLE", "narrator")


async def _voice_key_resolution(db, user: dict, project: dict, voice: str):
    """Return (voice_id_override, api_key_override) for a voiceover request.

    Personal clones always run on the user's own ElevenLabs key. Standard
    voices run on the server key unless the user switched standard voices to
    their own key in Settings. Returns (None, None) for plain server-key
    standard voices.
    """
    from ..byok import decrypted_keys as _keys
    try:
        s = await _settings_for(db, user["id"])
    except Exception:  # noqa: BLE001 - settings unavailable: server-key standard voices still work
        s = {}
    keys = _keys(s.get("provider_keys"))
    user_key = keys.get("elevenlabs")
    voice_key = (voice or "").strip()
    clone = s.get("voice_clone") or {}
    if voice_key == tts_service.PERSONAL_CLONE_CHOICE_ID or (project.get("voice_style") == tts_service.PERSONAL_CLONE_CHOICE_ID and not voice_key):
        if clone.get("status") != "ready" or not clone.get("voice_id"):
            raise HTTPException(status_code=422, detail="You have not cloned your voice yet. Add your ElevenLabs key and clone your voice in Settings → Voices.")
        if not user_key:
            raise HTTPException(status_code=422, detail="Your personal clone runs on your own ElevenLabs account. Add your ElevenLabs API key in Settings → Voices.")
        return clone["voice_id"], user_key
    if (s.get("voice_key_source") or "server") == "byok" and user_key:
        vid, _cid = tts_service.resolve_voice_choice(voice_key or project.get("voice_style"))
        return vid, user_key
    return None, None


async def _record_voice_fit(db, project_id: str, script_version: str, attempts: int,
                          tts_calls: int, llm_calls: int, measured: float, actions: list) -> None:
    """Persist fitting provenance. Never raises — observability only."""
    try:
        project = await db.projects.find_one({"id": project_id}, {"_id": 0}) or {}
        await db.projects.update_one(
            {"id": project_id},
            {"$set": {"voice_fit": {
                "script_version": script_version,
                "attempts": attempts,
                "tts_calls": tts_calls,
                "llm_calls": llm_calls,
                "measured_seconds": round(float(measured or 0), 2),
                "target_seconds": project.get("target_duration"),
                "actions": list(actions or []),
                "updated_at": _now().isoformat(),
            }, "updated_at": _now()}},
        )
    except Exception:  # noqa: BLE001
        pass


def _directed_plan_saved(project: dict) -> bool:
    """A saved Visual Director plan is completed scene work, like the scenes."""
    plan = project.get("visual_director") or {}
    return bool(plan.get("enabled") and plan.get("shots"))


async def _scene_work_exists(db, project: dict, project_id: str) -> bool:
    """True once scenes or a Visual Director plan exist for the project.

    Narration-length correction must never republish a script over completed
    scene work, so the check runs against the stored scenes, not a cached view.
    """
    if _directed_plan_saved(project):
        return True
    found = await db.scenes.find({"project_id": project_id}, {"_id": 0}).to_list(1)
    return bool(found)


async def _reusable_selected_voiceover(
    db, project: dict, project_id: str, narration_budget: float,
    voice: str, tone: Optional[str], text_override: Optional[str],
) -> Optional[dict]:
    """Return the selected full-script take when it already fits the budget.

    A retry must never charge a second take while a valid one is selected.
    Explicit intent always regenerates: new text, another voice or tone, or a
    take that no longer fits the selected duration.
    """
    if (text_override or "").strip():
        return None
    selected_id = project.get("selected_voiceover_asset_id")
    if not selected_id:
        return None
    from ..render import is_renderable_voice

    asset = await db.assets.find_one(
        {"project_id": project_id, "id": selected_id, "asset_type": "voiceover_audio", "scene_id": None},
        {"_id": 0},
    )
    if not asset or not is_renderable_voice(asset):
        return None
    if (asset.get("voice_style") or "") != (voice or ""):
        return None
    if (asset.get("tone") or None) != (tone or None):
        return None
    try:
        measured = float(asset.get("duration") or 0)
    except (TypeError, ValueError):
        return None
    if measured <= 0 or not narration_fits_budget(measured, narration_budget):
        return None
    return asset


async def _persist_fitted_scene_timeline(
    db, project_id: str, target_seconds: float, *, intro_seconds: float,
) -> int:
    """Re-anchor stored scene timing to the fitted narration budget.

    The duration fallback moves the selected target to the measured take, so
    stored scenes keep their content but must carry the frame allocation the
    new budget implies — exactly what render-time normalization computes.
    Scene IDs, narration text and every attachment keep their identity; the
    Visual Director plan is hashed over IDs and narration only, so it stays
    valid. Returns the number of scenes re-anchored.
    """
    from ..timing import TimingContract, normalize_scene_timeline

    scenes = await db.scenes.find({"project_id": project_id}, {"_id": 0}).sort("scene_number", 1).to_list(500)
    if not scenes:
        return 0
    timing = TimingContract.from_target(float(target_seconds), intro_seconds=intro_seconds)
    normalized = normalize_scene_timeline(scenes, narration_frames=timing.narration_frames, fps=timing.fps)
    timing_keys = ("scene_number", "start_frame", "end_frame", "duration_frames",
                   "start_time", "end_time", "duration")
    re_anchored = 0
    for scene in normalized:
        result = await db.scenes.update_one(
            {"id": scene.get("id"), "project_id": project_id},
            {"$set": {key: scene.get(key) for key in timing_keys}},
        )
        re_anchored += 1 if getattr(result, "matched_count", 0) else 0
    logger = logging.getLogger("facelessforge.routes")
    logger.info(
        "duration fallback re-anchored %s/%s scenes to %.2fs narration budget project=%s",
        re_anchored, len(scenes), timing.narration_seconds, project_id,
    )
    return re_anchored


@router.post("/projects/{project_id}/voiceover/generate-script")
async def generate_full_voiceover(
    project_id: str,
    body: GenerateVoiceoverRequest = Body(default=None),
    user=Depends(get_current_user),
):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    expected_revision = int(project.get("content_revision") or 0)
    if user["role"] == "viewer":
        raise HTTPException(status_code=403, detail="Viewer cannot generate voiceovers")
    script = await db.scripts.find_one({"project_id": project_id}, {"_id": 0})
    if not script or not script.get("full_script", "").strip():
        raise HTTPException(status_code=400, detail="Generate a script before voiceover.")
    body = body or GenerateVoiceoverRequest()
    text = (body.text_override or script["full_script"]).strip()
    voice = _voice_style_for(project, body.voice_style)

    asset_id = str(uuid.uuid4())
    script_source = (script.get("source") or "ai_generated").lower()
    from ..timing import TimingContract as _TimingContract
    narration_budget = float(project.get("target_duration") or 30) - float(
        _TimingContract.from_project(project).intro_seconds)  # Pride2/Astra#1: intro is 0s
    fit = project.get("voice_fit") or {}
    script_version = f"{script.get('id')}:{script.get('updated_at')}"
    # Idempotent retries: a valid selected take is reused, never re-charged.
    reused = await _reusable_selected_voiceover(
        db, project, project_id, narration_budget, voice, body.tone, body.text_override,
    )
    if reused is not None:
        logger = logging.getLogger("facelessforge.routes")
        logger.info(
            "voiceover generate-script reused selected take %s project=%s (no provider call)",
            reused.get("id"), project_id,
        )
        return await _attach_project_view(db, await db.projects.find_one({"id": project_id}, {"_id": 0}))
    if fit.get("script_version") == script_version:
        attempts_used = int(fit.get("attempts") or 0)
    else:
        attempts_used = 0
    if attempts_used >= 3:
        raise HTTPException(status_code=409, detail={
            "code": "voice_correction_exhausted",
            "message": "Voiceover correction budget exhausted for this script (initial + 2 corrections). Edit the script or apply an explicit duration fit.",
            "attempts": attempts_used,
        })
    actions: list = []
    llm_calls = 0
    duration_suggestion = None
    current_text = text
    current_script_id = script.get("id")
    payload = None
    while True:
        attempts_used += 1
        try:
            _vid_override, _key_override = await _voice_key_resolution(db, user, project, voice)
            payload = await tts_service.generate_voiceover(
                text=current_text, voice_style=voice, tone=body.tone or project.get("tone"), project_id=project_id,
                voice_id=_vid_override or project.get("voice_id"), api_key_override=_key_override,
                asset_id=asset_id if attempts_used == 1 else str(uuid.uuid4()),
                scene_id=None, name_suffix="(Full script)",
            )
        except HTTPException:
            raise
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:  # noqa: BLE001
            raise HTTPException(status_code=502, detail=f"Voiceover generation failed: {e}")
        measured = float(payload.get("duration") or 0)
        if measured <= 0:
            raise HTTPException(status_code=502, detail="Voiceover provider returned invalid audio (no measurable duration).")
        if narration_fits_budget(measured, narration_budget):
            actions.append(f"attempt {attempts_used}: measured {measured:.2f}s fits {narration_budget:.2f}s budget")
            break
        # Outside tolerance. Keep the spoken take and move the target to the
        # length that take fits. Manual text is never rewritten. Once scenes
        # or a Visual Director plan exist, the script is frozen as well: a
        # narration-length mismatch republishes the script and would destroy
        # the completed scenes, directed stock and concepts, so only the
        # duration moves. Stop only when the audio cannot fit any legal
        # duration (5s to 60min).
        intro_seconds = 0.0 if project.get("production_mode") == "commercial_ad" else 2.5
        scene_work = await _scene_work_exists(db, project, project_id)
        if scene_work and script_source != "manual":
            actions.append(
                f"attempt {attempts_used}: measured {measured:.2f}s outside {narration_budget:.2f}s budget — "
                "scenes and directed visuals are kept; target duration unchanged"
            )
        if script_source == "manual" or attempts_used >= 3 or scene_work:
            fitted = suggest_fitted_duration(voiceover_seconds=measured, intro_seconds=intro_seconds)
            current_target = int(float(project.get("target_duration") or 0))
            if fitted is not None and int(fitted) != current_target:
                actions.append(
                    f"attempt {attempts_used}: measured {measured:.2f}s outside {narration_budget:.2f}s — "
                    f"target kept at {current_target}s; explicit duration fit to {int(fitted)}s available"
                )
                duration_suggestion = int(fitted)
                break
            actions.append(
                f"attempt {attempts_used}: measured {measured:.2f}s outside {narration_budget:.2f}s and no legal duration fits"
            )
            await _record_voice_fit(
                db, project_id, script_version, attempts_used,
                1 if script_source == "manual" else attempts_used,
                llm_calls, measured, actions,
            )
            code = "voiceover_length_mismatch" if script_source == "manual" else (
                "voiceover_duration_unfit" if scene_work else "voiceover_fit_exhausted")
            message = (
                f"Narration is {measured:.1f}s and cannot fit any duration from 5s to 60min "
                f"within 5% of a {current_target:.0f}s target."
            )
            if scene_work:
                message += (
                    " The generated narration and every scene, directed visual and concept"
                    " were kept; regenerate the voiceover or edit the script explicitly."
                )
            raise HTTPException(status_code=400, detail={
                "code": code,
                "message": message,
                "measured_seconds": round(measured, 2),
                "narration_budget_seconds": round(narration_budget, 2),
                "autofit_suggestion": None,
            })
        # Bounded AI correction: same generator, length instruction scaled to the
        # measured shortfall/overrun. Meaning preserved; full new text is spoken
        # (never truncated to fit). attempts_used counts this correction.
        factor = narration_budget / measured
        current_words = len(current_text.split())
        intro_seconds = 0.0 if project.get("production_mode") == "commercial_ad" else 2.5
        from ..timing import voice_wpm as _voice_wpm
        _wpm = _voice_wpm(project.get("voice_id") or project.get("voice_style"))
        corrected_target = max(5.0, min(3600.0, round((current_words * factor) * 60 / _wpm + intro_seconds)))
        actions.append(
            f"attempt {attempts_used}: measured {measured:.2f}s vs {narration_budget:.2f}s budget — "
            f"regenerating AI script at {corrected_target:.0f}s budget"
        )
        regen_project = dict(project, target_duration=corrected_target)
        corrected = await gen.generate_script(regen_project)
        llm_calls += 1
        current_text = (corrected.get("full_script") or "").strip()
        if not current_text:
            raise HTTPException(status_code=502, detail="Script correction produced empty text.")
        new_script_doc = {
            "id": str(uuid.uuid4()),
            "project_id": project_id,
            **corrected,
            "source": "ai_generated",
            "created_at": _now(),
            "updated_at": _now(),
        }
        published = await _publish_script_change(
            db, project, project_id, document=new_script_doc, expected_revision=expected_revision,
        )
        expected_revision = int(project.get("content_revision") or 0)
        current_script_id = new_script_doc["id"]
        script_version = f"{current_script_id}:{new_script_doc['updated_at']}"
        _ = published

    payload["text_excerpt"] = text[:240]
    payload["created_at"] = _now()
    payload["updated_at"] = _now()
    # Auto-select: mirror the thumbnail auto-chain so render preflight passes
    # immediately after generation. Any previously selected full-script voiceover
    # is demoted to keep the per-project exclusivity invariant.
    payload["status"] = "selected"
    await db.assets.update_many(
        {
            "project_id": project_id,
            "asset_type": "voiceover_audio",
            "scene_id": None,
            "status": "selected",
        },
        {"$set": {"status": "generated", "updated_at": _now()}},
    )
    await db.assets.insert_one(dict(payload))
    # Troy's duration rule: the selected target never moves silently.
    # The measured take is stored; a fitted duration is recorded as a
    # suggestion for the explicit /render/autofit-duration action.
    await _record_voice_fit(db, project_id, script_version, attempts_used, attempts_used, llm_calls,
                            float(payload.get("duration") or 0), actions)
    if duration_suggestion is not None:
        try:
            _fit_doc = (await db.projects.find_one({"id": project_id}, {"_id": 0}) or {}).get("voice_fit") or {}
            _fit_doc["autofit_suggestion"] = duration_suggestion
            _fit_doc["autofit_endpoint"] = f"/api/projects/{project_id}/render/autofit-duration"
            await db.projects.update_one(
                {"id": project_id}, {"$set": {"voice_fit": _fit_doc, "updated_at": _now()}})
        except Exception:  # noqa: BLE001
            pass
    project_set = {"selected_voiceover_asset_id": payload["id"], "updated_at": _now()}

    if not payload.get("mock"):
        cost = float(payload.get("cost_estimate") or 0)
        if cost:
            project_set["estimated_cost"] = float(project.get("estimated_cost", 0)) + cost
    await db.projects.update_one({"id": project_id}, {"$set": project_set})
    return await _attach_project_view(db, await db.projects.find_one({"id": project_id}, {"_id": 0}))


@router.post("/projects/{project_id}/scenes/{scene_id}/voiceover/generate")
async def generate_scene_voiceover(
    project_id: str, scene_id: str,
    body: GenerateVoiceoverRequest = Body(default=None),
    user=Depends(get_current_user),
):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    if user["role"] == "viewer":
        raise HTTPException(status_code=403, detail="Viewer cannot generate voiceovers")
    scene = await db.scenes.find_one({"id": scene_id, "project_id": project_id}, {"_id": 0})
    if not scene:
        raise HTTPException(status_code=404, detail="Scene not found")
    body = body or GenerateVoiceoverRequest()
    text = (body.text_override or scene.get("narration_text") or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Scene has no narration text. Generate scenes first.")
    voice = _voice_style_for(project, body.voice_style)

    asset_id = str(uuid.uuid4())
    try:
        _svid, _skey = await _voice_key_resolution(db, user, project, _voice_style_for(project, body.voice_style if body else None))
        payload = await tts_service.generate_voiceover(
            text=text, voice_style=voice, tone=body.tone or project.get("tone"), project_id=project_id, voice_id=_svid or project.get("voice_id"), api_key_override=_skey,
            asset_id=asset_id, scene_id=scene_id,
            name_suffix=f"(Scene {scene.get('scene_number', '?'):02d})" if isinstance(scene.get('scene_number'), int) else "(Scene)",
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"Voiceover generation failed: {e}")

    payload["text_excerpt"] = text[:240]
    payload["scene_number"] = scene.get("scene_number")
    payload["created_at"] = _now()
    payload["updated_at"] = _now()
    # Demote any other voiceover for this scene to "generated", mark this one selected
    await db.assets.update_many(
        {"project_id": project_id, "scene_id": scene_id, "asset_type": "voiceover_audio", "status": "selected"},
        {"$set": {"status": "generated", "updated_at": _now()}},
    )
    payload["status"] = "selected"
    await db.assets.insert_one(dict(payload))

    # The selected project duration owns the timeline. Measured voiceover
    # length is recorded on the asset and fitted at render time. Extending
    # this scene's end_time without moving the following starts overlapped
    # the ranges and silently replaced target_duration.

    if not payload.get("mock"):
        cost = float(payload.get("cost_estimate") or 0)
        if cost:
            await db.projects.update_one(
                {"id": project_id},
                {"$set": {"estimated_cost": float(project.get("estimated_cost", 0)) + cost, "updated_at": _now()}},
            )
    return await _attach_project_view(db, await db.projects.find_one({"id": project_id}, {"_id": 0}))


@router.post("/projects/{project_id}/voiceover/{asset_id}/select")
async def select_voiceover(project_id: str, asset_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    if user["role"] == "viewer":
        raise HTTPException(status_code=403, detail="Viewer cannot select voiceovers")
    asset = await db.assets.find_one(
        {"id": asset_id, "project_id": project_id, "asset_type": "voiceover_audio"},
        {"_id": 0},
    )
    if not asset:
        raise HTTPException(status_code=404, detail="Voiceover not found")
    now = _now()
    if asset.get("scene_id"):
        # Per-scene exclusivity
        await db.assets.update_many(
            {"project_id": project_id, "scene_id": asset["scene_id"],
             "asset_type": "voiceover_audio", "status": "selected"},
            {"$set": {"status": "generated", "updated_at": now}},
        )
        await db.assets.update_one(
            {"id": asset_id, "project_id": project_id},
            {"$set": {"status": "selected", "updated_at": now}},
        )
    else:
        # Full-script exclusivity — demote prior selected full-script voiceovers
        await db.assets.update_many(
            {"project_id": project_id, "scene_id": None,
             "asset_type": "voiceover_audio", "status": "selected"},
            {"$set": {"status": "generated", "updated_at": now}},
        )
        await db.assets.update_one(
            {"id": asset_id, "project_id": project_id},
            {"$set": {"status": "selected", "updated_at": now}},
        )
        await db.projects.update_one(
            {"id": project_id},
            {"$set": {"selected_voiceover_asset_id": asset_id, "updated_at": now}},
        )
    return await _attach_project_view(db, await db.projects.find_one({"id": project_id}, {"_id": 0}))


@router.post("/projects/{project_id}/voiceover/{asset_id}/reject")
async def reject_voiceover(project_id: str, asset_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    if user["role"] == "viewer":
        raise HTTPException(status_code=403, detail="Viewer cannot reject voiceovers")
    asset = await db.assets.find_one(
        {"id": asset_id, "project_id": project_id, "asset_type": "voiceover_audio"},
        {"_id": 0},
    )
    if not asset:
        raise HTTPException(status_code=404, detail="Voiceover not found")
    now = _now()
    await db.assets.update_one(
        {"id": asset_id, "project_id": project_id},
        {"$set": {"status": "rejected", "updated_at": now}},
    )
    if not asset.get("scene_id") and project.get("selected_voiceover_asset_id") == asset_id:
        await db.projects.update_one(
            {"id": project_id},
            {"$set": {"selected_voiceover_asset_id": None, "updated_at": now}},
        )
    return await _attach_project_view(db, await db.projects.find_one({"id": project_id}, {"_id": 0}))


@router.delete("/projects/{project_id}/voiceover/{asset_id}")
async def delete_voiceover(project_id: str, asset_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    if user["role"] == "viewer":
        raise HTTPException(status_code=403, detail="Viewer cannot delete voiceovers")
    asset = await db.assets.find_one(
        {"id": asset_id, "project_id": project_id, "asset_type": "voiceover_audio"},
        {"_id": 0},
    )
    if not asset:
        raise HTTPException(status_code=404, detail="Voiceover not found")
    # Best-effort artifact removal via storage abstraction
    try:
        from ..storage import STATIC_ROOT, get_storage as _gs
        store = _gs()
        # IDs are server-issued: a registered path cannot grant permission to
        # delete another asset, even within the same project's directory.
        allowed_keys = {f"audio/{project_id}/{asset_id}{ext}" for ext in (".mp3", ".wav")}
        root = STATIC_ROOT.resolve()
        if asset.get("storage_key"):
            key = asset["storage_key"]
            if key in allowed_keys:
                path = root / key
                # LocalStorage resolves symlinks, so check before dispatching.
                if store.mode != "local" or path.resolve() == path:
                    store.delete(key=key)
        elif asset.get("file_path"):
            # Legacy records have no storage key. Accept only the canonical
            # location issued for this asset, rejecting symlink escapes too.
            p = Path(asset["file_path"]).resolve()
            if p in {root / key for key in allowed_keys} and p.is_file():
                p.unlink()
    except Exception:  # noqa: BLE001
        pass
    await db.assets.delete_one({"id": asset_id, "project_id": project_id})
    if project.get("selected_voiceover_asset_id") == asset_id:
        await db.projects.update_one(
            {"id": project_id},
            {"$set": {"selected_voiceover_asset_id": None, "updated_at": _now()}},
        )
    return await _attach_project_view(db, await db.projects.find_one({"id": project_id}, {"_id": 0}))


# ============================ MUSIC (per-project background tracks) ============================
from .. import audio_mix as audio_mix_service

MUSIC_ALLOWED_EXTS = {".mp3", ".wav", ".m4a", ".ogg", ".flac"}
MUSIC_MAX_BYTES = 20 * 1024 * 1024
MUSIC_MAX_SECONDS = 600.0
MUSIC_GAIN_MIN_DB = -30.0
MUSIC_GAIN_MAX_DB = -6.0
MUSIC_GAIN_DEFAULT_DB = -14.0


@router.post("/projects/{project_id}/music/upload")
async def upload_music(project_id: str, file: UploadFile = File(...),
                       rights_confirmed: bool = Form(False),
                       rights_note: str = Form(""),
                       user=Depends(get_current_user)):
    """Tenant-owned music upload. Never becomes audible without selection + rights."""
    import tempfile
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    if user["role"] == "viewer":
        raise HTTPException(status_code=403, detail="Viewer cannot upload music")
    ext = (Path(file.filename or "").suffix or "").lower()
    if ext not in MUSIC_ALLOWED_EXTS:
        raise HTTPException(status_code=422, detail=f"Unsupported audio type {ext or 'unknown'}")
    # Same pre-read guard as client assets: an oversized declared body is refused
    # before it is buffered.
    if file.size is not None and file.size > MUSIC_MAX_BYTES:
        raise HTTPException(status_code=413, detail="Music file exceeds 20 MB")
    raw = await file.read()
    if len(raw) > MUSIC_MAX_BYTES:
        raise HTTPException(status_code=413, detail="Music file exceeds 20 MB")
    if len(raw) < 1024:
        raise HTTPException(status_code=422, detail="Music file is empty")
    tmp = Path(tempfile.gettempdir()) / f"music-upload-{uuid.uuid4().hex}{ext}"
    try:
        tmp.write_bytes(raw)
        # Same probe contract as narration uploads: a missing or failing ffprobe is a 422, not a 500.
        duration = await asyncio.to_thread(_inspect_client_audio, tmp)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass
    if duration > MUSIC_MAX_SECONDS:
        raise HTTPException(status_code=422, detail="Music track exceeds 600 seconds")
    from ..storage import get_storage as _gs
    asset_id = str(uuid.uuid4())
    key = f"music/{project_id}/{asset_id}{ext}"
    staged = _stage_upload_copy(raw, key, ext)
    try:
        saved = _gs().save_file(staged, key, "audio/mpeg")
    except Exception:
        # A storage outage must not orphan the staged copy in $TMPDIR.
        try:
            staged.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass
        raise
    doc = {
        "id": asset_id,
        "project_id": project_id,
        "name": file.filename or "music track",
        "asset_type": "music_audio",
        "file_path": None,
        "storage_key": saved.key,
        "preview_url": saved.preview_path or saved.url,
        "source": "upload",
        "duration": duration,
        "rights_confirmed": bool(rights_confirmed),
        "rights_note": (rights_note or "")[:200],
        "mock": False,
        "created_at": _now(),
        "updated_at": _now(),
    }
    await db.assets.insert_one(dict(doc))
    if rights_confirmed:
        await db.projects.update_one(
            {"id": project_id},
            {"$set": {"music_enabled": True, "selected_music_asset_id": asset_id,
                      "music_gain_db": MUSIC_GAIN_DEFAULT_DB,
                      "music_ducking_enabled": True,
                      "music_rights_confirmed": True, "updated_at": _now()}},
        )
    return await _attach_project_view(db, await db.projects.find_one({"id": project_id}, {"_id": 0}))


def _stage_upload_copy(raw: bytes, key: str, ext: str, prefix: str = "music-store"):
    """Persist upload bytes to a temp path for the storage backend.

    The caller owns the returned path and must unlink it when storage fails. A
    partial write here is removed before the error propagates.
    """
    import tempfile
    tmp = Path(tempfile.gettempdir()) / f"{prefix}-{uuid.uuid4().hex}{ext}"
    try:
        tmp.write_bytes(raw)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass
        raise
    return tmp


@router.post("/projects/{project_id}/music/{asset_id}/select")
async def select_music(project_id: str, asset_id: str, body: MusicSelectRequest,
                       user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    if user["role"] == "viewer":
        raise HTTPException(status_code=403, detail="Viewer cannot select music")
    asset = await db.assets.find_one(
        {"id": asset_id, "project_id": project_id, "asset_type": "music_audio"},
        {"_id": 0},
    )
    if not asset:
        raise HTTPException(status_code=404, detail="Music asset not found for this project")
    gain = body.music_gain_db
    if gain is None:
        gain = project.get("music_gain_db", MUSIC_GAIN_DEFAULT_DB)
    try:
        gain = float(gain)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="music_gain_db must be a number")
    if not (MUSIC_GAIN_MIN_DB <= gain <= MUSIC_GAIN_MAX_DB):
        raise HTTPException(status_code=422, detail="music_gain_db must be between -30 and -6 dB")
    ducking = body.music_ducking_enabled
    if ducking is None:
        ducking = project.get("music_ducking_enabled", True)
    rights = bool(body.rights_confirmed or asset.get("rights_confirmed")
                  or project.get("music_rights_confirmed"))
    if not rights:
        raise HTTPException(status_code=422, detail="Rights confirmation is required before music can be selected")
    patch_asset: dict = {"rights_confirmed": True, "updated_at": _now()}
    if body.rights_note is not None:
        patch_asset["rights_note"] = body.rights_note[:200]
    await db.assets.update_one({"id": asset_id, "project_id": project_id}, {"$set": patch_asset})
    await db.projects.update_one(
        {"id": project_id},
        {"$set": {"music_enabled": True, "selected_music_asset_id": asset_id,
                  "music_gain_db": gain, "music_ducking_enabled": bool(ducking),
                  "music_rights_confirmed": True, "updated_at": _now()}},
    )
    return await _attach_project_view(db, await db.projects.find_one({"id": project_id}, {"_id": 0}))


@router.delete("/projects/{project_id}/music")
async def disable_music(project_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    if user["role"] == "viewer":
        raise HTTPException(status_code=403, detail="Viewer cannot change music")
    await db.projects.update_one(
        {"id": project_id},
        {"$set": {"music_enabled": False, "selected_music_asset_id": None,
                  "updated_at": _now()}},
    )
    return await _attach_project_view(db, await db.projects.find_one({"id": project_id}, {"_id": 0}))


# ============================ RENDER QUEUE (Phase 6) ============================
from .. import render as render_service
from ..models import RenderStartRequest


@router.get("/projects/{project_id}/render/preflight")
async def render_preflight(project_id: str, user=Depends(get_current_user)):
    """Return validation checklist for the render UI."""
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user)
    script = await db.scripts.find_one({"project_id": project_id}, {"_id": 0})
    scenes = await db.scenes.find({"project_id": project_id}).sort("scene_number", 1).to_list(500)
    metadata = await db.metadata_packages.find_one({"project_id": project_id}, {"_id": 0})
    assets = await db.assets.find({"project_id": project_id}, {"_id": 0}).to_list(1000)
    return render_service.validate_prerequisites(project, script, scenes, metadata, assets)


@router.post("/projects/{project_id}/render/autofit-duration")
async def render_autofit_duration(project_id: str, user=Depends(get_current_user)):
    """Explicit user action: move the selected duration to fit measured narration.

    Idempotent — already-fitting selections return ok without writing.
    This is the only path that changes target_duration besides direct project
    edits; render/start never moves it.
    """
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    if user["role"] == "viewer":
        raise HTTPException(status_code=403, detail="Viewer cannot change duration")
    try:
        suggestion = await render_service.autofit_project_duration(project_id)
    except render_service.RenderSubmissionBusy as e:
        raise HTTPException(status_code=409, detail=str(e)[:300])
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e)[:300])
    # The write succeeded. Validate the newly selected duration in the response,
    # not the stale project snapshot read before the explicit fit.
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    try:
        project_after = await db.projects.find_one({"id": project_id}, {"_id": 0}) or {}
        fit = dict(project_after.get("voice_fit") or {})
        fit["actions"] = list(fit.get("actions") or []) + [
            f"explicit duration fit {suggestion['from']}s -> {suggestion['to']}s"]
        await db.projects.update_one(
            {"id": project_id}, {"$set": {"voice_fit": fit, "updated_at": _now()}})
    except Exception:  # noqa: BLE001
        pass
    script = await db.scripts.find_one({"project_id": project_id}, {"_id": 0})
    scenes = await db.scenes.find({"project_id": project_id}).sort("scene_number", 1).to_list(500)
    metadata = await db.metadata_packages.find_one({"project_id": project_id}, {"_id": 0})
    assets = await db.assets.find({"project_id": project_id}, {"_id": 0}).to_list(1000)
    return {
        "autofit": suggestion,
        "preflight": render_service.validate_prerequisites(project, script, scenes, metadata, assets),
    }


@router.post("/projects/{project_id}/render/start")
async def render_start(project_id: str,
                       body: RenderStartRequest = Body(default=None),
                       user=Depends(get_current_user)):
    db = get_db()
    # Per-tenant spend caps + metering
    try:
        u = await db.users.find_one({"id": user["id"]}, {"_id": 0})
        cap = (u or {}).get("monthly_cap")
        used = (u or {}).get("used_this_month", 0)
        if cap is not None and used >= cap:
            raise HTTPException(status_code=402, detail={"code": "spend_cap_exceeded", "cap": cap, "used": used})
    except HTTPException:
        raise
    except Exception:
        pass
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    if user["role"] == "viewer":
        raise HTTPException(status_code=403, detail="Viewer cannot start renders")
    body = body or RenderStartRequest()
    # Voice selector moved from /generate-script to /render payload — allow last-minute voice change
    # DB: voice_id now lives on projects table (not just scripts)
    # Also handle burn_subtitles + aspect_ratio overrides at render time (not during production)
    update_fields = {}
    if body.voice_id or body.voice_style:
        if body.voice_style:
            update_fields["voice_style"] = body.voice_style
        if body.voice_id:
            update_fields["voice_id"] = body.voice_id
            # normalize voice_id to voice_style for TTS resolver
            update_fields["voice_style"] = body.voice_id
    if body.aspect_ratio in ("9:16", "1:1", "16:9"):
        update_fields["aspect_ratio"] = body.aspect_ratio
        # also keep resolution in sync
        if body.aspect_ratio == "16:9":
            update_fields["resolution"] = "1920x1080"
        elif body.aspect_ratio == "1:1":
            update_fields["resolution"] = "1080x1080"
        else:
            update_fields["resolution"] = "1080x1920"
    if body.burn_subtitles is not None:
        update_fields["burn_subtitles"] = bool(body.burn_subtitles)
    if update_fields:
        update_fields["updated_at"] = _now()
        await db.projects.update_one({"id": project_id}, {"$set": update_fields})
        project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    # Validate prereqs first so caller gets a clean 400 before queuing
    script = await db.scripts.find_one({"project_id": project_id}, {"_id": 0})
    scenes = await db.scenes.find({"project_id": project_id}).sort("scene_number", 1).to_list(500)
    metadata = await db.metadata_packages.find_one({"project_id": project_id}, {"_id": 0})
    assets = await db.assets.find({"project_id": project_id}, {"_id": 0}).to_list(1000)
    check = render_service.validate_prerequisites(project, script, scenes, metadata, assets)
    if not check["ok"]:
        footage_issues = [
            item for item in check["issues"] if "required distinct clips" in str(item)
        ]
        detail: dict = {
            "message": " ".join(footage_issues) if footage_issues else "Render prerequisites not met",
            "issues": check["issues"],
            "checklist": check["checklist"],
        }
        # The requested target is authoritative: render/start never moves it.
        # Surface the explicit-fit option so the user can apply it deliberately.
        suggestion = check.get("autofit_suggestion")
        if suggestion and check["issues"] == ["Voiceover fits selected duration"]:
            detail["autofit_suggestion"] = suggestion
            detail["autofit_endpoint"] = f"/api/projects/{project_id}/render/autofit-duration"
        raise HTTPException(status_code=400, detail=detail)
    # Pass burn_subtitles and aspect to queue (burn defaults True — captions on by default, untick to render without)
    # Rate-limit is charged only once a render actually queues (after prereq validation).
    _check_render_rate(user["id"])
    try:
        job = await render_service.queue_render(
            project_id, requested_by=user["id"], burn_subtitles=bool(body.burn_subtitles),
            aspect_ratio=body.aspect_ratio,
            expected_inputs=project_lease.render_input_snapshot(project),
        )
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=_scrub_email(str(e)))
    _record_render(user["id"])
    import logging as _logging
    _logging.getLogger("facelessforge.render").info("render start project=%s user=%s", project_id, _scrub_email(user.get("email","")))
    return _render_job_payload(job)


@router.get("/projects/{project_id}/render/jobs")
async def render_list_jobs(project_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user)
    jobs = await db.render_jobs.find({"project_id": project_id}, {"_id": 0})\
        .sort("created_at", -1).to_list(50)
    return [_render_job_payload(j) for j in jobs]


@router.get("/projects/{project_id}/render/jobs/{job_id}")
async def render_get_job(project_id: str, job_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user)
    job = await db.render_jobs.find_one({"id": job_id, "project_id": project_id}, {"_id": 0})
    if not job:
        raise HTTPException(status_code=404, detail="Render job not found")
    return _render_job_payload(job)


@router.get("/projects/{project_id}/render/jobs/{job_id}/download")
async def download_render_job(
    project_id: str,
    job_id: str,
    download: bool = False,
    user=Depends(get_current_user),
):
    """Redirect to a freshly resolved URL for one completed render job.

    ``download=1`` signs the object with an attachment disposition so the MP4
    is saved by the browser. Without it the URL stays inline for the player.
    """
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user)
    job = await db.render_jobs.find_one({
        "id": job_id,
        "project_id": project_id,
        "status": {"$in": list(render_service.COMPLETED_RENDER_STATUS_VALUES)},
    }, {"_id": 0})
    if not job:
        raise HTTPException(status_code=404, detail="Completed render not found")
    attachment = _download_filename(project) if download else None
    delivery_url = resolve_delivery_url(job, download_filename=attachment)
    if not delivery_url:
        raise HTTPException(status_code=404, detail="Render artifact is unavailable")
    return RedirectResponse(url=delivery_url, status_code=302)


@router.post("/projects/{project_id}/render/jobs/{job_id}/cancel")
async def render_cancel_job(project_id: str, job_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    if user["role"] == "viewer":
        raise HTTPException(status_code=403, detail="Viewer cannot cancel renders")
    ok = await render_service.cancel_render(project_id, job_id)
    if not ok:
        raise HTTPException(status_code=400, detail="Job is not cancellable in its current state.")
    job = await db.render_jobs.find_one({"id": job_id, "project_id": project_id}, {"_id": 0})
    return _ser(job)


@router.post("/projects/{project_id}/render/jobs/{job_id}/add-captions", status_code=202)
async def render_add_captions(
    project_id: str,
    job_id: str,
    background_tasks: BackgroundTasks,
    user=Depends(get_current_user),
):
    """Burn captions onto a NEW copy of a completed render — no re-render.

    The finished MP4 is fetched from storage, captions are burned in with
    the render pipeline's own Whisper/subtitle code (reusing an existing
    SRT/ASS when one survived, transcribing with faster-whisper otherwise),
    and the captioned copy is uploaded under a new key. The original file
    is never overwritten. No credits are charged: this is a post-process
    on a render that was already paid for. Progress is polled through the
    normal GET render-jobs endpoint.
    """
    from ..add_captions import run_add_captions

    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    if user["role"] == "viewer":
        raise HTTPException(status_code=403, detail="Viewer cannot add captions")
    source = await db.render_jobs.find_one({"id": job_id, "project_id": project_id}, {"_id": 0})
    if not source:
        raise HTTPException(status_code=404, detail="Render job not found")
    if str(source.get("status", "")).lower() not in render_service.COMPLETED_RENDER_STATUS_VALUES:
        raise HTTPException(status_code=400, detail="Only a completed render can have captions added")
    # Idempotent: a captions job already running for this source is returned
    # instead of starting a second burn on the same video.
    existing = await db.render_jobs.find_one(
        {"project_id": project_id, "source_job_id": job_id, "kind": "add_captions",
         "status": {"$in": ["queued", "rendering", "validating", "preparing_assets", "verifying"]}},
        {"_id": 0})
    if existing:
        return _render_job_payload(existing)
    new_job_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    doc = {
        "id": new_job_id,
        "project_id": project_id,
        "source_job_id": job_id,
        "kind": "add_captions",
        "status": "rendering",
        "progress": 5,
        "current_step": "starting",
        "output_path": None,
        "output_url": None,
        "release_eligible": False,
        "duration": source.get("duration"),
        "error_message": None,
        "requested_by": user["id"],
        "started_at": None,
        "completed_at": None,
        "created_at": now,
        "updated_at": now,
        "burn_subtitles": True,
        "captions_burned": False,
        "aspect_ratio": source.get("aspect_ratio") or project.get("aspect_ratio") or "9:16",
        "render_mode": source.get("render_mode") or "editorial",
    }
    await db.render_jobs.insert_one(dict(doc))
    background_tasks.add_task(run_add_captions, project_id, job_id, new_job_id, user["id"])
    return _render_job_payload(doc)


# Also add batch via external proxy for VideoForge compatibility
@router.post("/external/render-video/batch")
async def external_batch_render(
    body: dict = Body(...),
    user=Depends(get_current_user),
):
    """VideoForge batch: accept {urls: [5 urls]} or {items: [{title, script}]} batch 5."""
    db = get_db()
    from .external_api import ExternalRenderRequest, ExternalSceneInput
    from .. import render as render_service
    items = body.get("items") or body.get("urls") or []
    if not items:
        raise HTTPException(status_code=400, detail="provide items or urls (5)")
    out = []
    for it in items[:5]:
        if isinstance(it, str):
            it = {"title": f"Batch {it[:40]}", "script": f"Content for {it}", "source": "batch_url", "external_asset_id": it}
        # forward to external logic minimally: create project
        try:
            title = it.get("title", "Batch Video")
            script = it.get("script", "Batch script")
            pid = str(uuid.uuid4())
            await db.projects.insert_one({
                "id": pid, "user_id": user["id"], "name": title[:120], "niche": "batch", "topic": script[:500],
                "audience": "general", "tone": "informative", "target_duration": 60,
                "voice_style": "neutral male narrator", "visual_style": "cinematic b-roll",
                "monetisation_intent": "batch", "cta_goal": "subscribe", "status": "DRAFT",
                "quality_score": 0, "estimated_cost": 0.0, "created_at": _now(), "updated_at": _now()
            })
            # seed script
            await db.scripts.insert_one({
                "id": str(uuid.uuid4()), "project_id": pid, "hook_option_one": script[:120], "hook_option_two": "", "hook_option_three": "",
                "selected_hook": script[:120], "full_script": script, "retention_beats": [], "cta_block": "",
                "word_count": len(script.split()), "estimated_duration": 60, "created_at": _now(), "updated_at": _now()
            })
            out.append({"project_id": pid, "title": title, "status": "created"})
        except Exception as e:
            out.append({"error": str(e), "item": it})
    return {"batch_size": len(out), "jobs": out}


# ============================ PROD FIXES: billing balance + full render + thumbnails ============================
import time as _time
_RENDER_RATE = {}
def _scrub_email(s: str) -> str:
    import re
    return re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[email-redacted]", str(s))
def _check_render_rate(user_id: str):
    now = _time.time()
    bucket = [t for t in _RENDER_RATE.get(user_id, []) if now - t < 3600]
    if len(bucket) >= 5:
        raise HTTPException(status_code=429, detail="Rate limited: 5 renders per hour",
                            headers={"Retry-After": str(int(3600 - (now - bucket[0])) + 1)})
    _RENDER_RATE[user_id] = bucket  # prune only; do NOT append here

def _record_render(user_id: str):
    _RENDER_RATE.setdefault(user_id, []).append(_time.time())

@router.get("/billing/balance")
async def billing_balance(user=Depends(get_current_user)):
    """Return the real balance. Never invent one when the source is unavailable.

    The primary billing status carries ``operator_unmetered`` for admin accounts.
    The Redis tenant mirror is a second real source, but it is not authoritative
    for admin/unmetered status, so it is reported with that flag false and an
    explicit ``balance_source`` marker. If neither source can be read we fail
    closed with 503 rather than fabricating a 30-credit balance.
    """
    try:
        from ..billing import get_billing_status_for_user
        return await get_billing_status_for_user(user)
    except Exception:
        logging.getLogger("facelessforge.routes").warning(
            "billing status unavailable user=%s", user.get("id"), exc_info=True)
    try:
        import redis
        r = redis.Redis(
            host=os.getenv("REDIS_HOST", "localhost"),
            port=int(os.getenv("REDIS_PORT", "6379")),
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
        data = r.hgetall(f"tenant:{user['id']}") or {}
        raw = data.get("credits")
        if raw is not None:
            credits = int(raw or 0)
            return {
                "operator_unmetered": False,
                "credits": credits, "remaining": credits, "balance": credits,
                "can_generate": credits > 0,
                "balance_source": "redis_tenant_mirror",
            }
    except Exception:
        logging.getLogger("facelessforge.routes").warning(
            "billing redis mirror unavailable user=%s", user.get("id"), exc_info=True)
    raise HTTPException(status_code=503, detail={
        "code": "billing_unavailable",
        "message": "Credit balance is temporarily unavailable; no balance was assumed.",
    })

@router.get("/billing/credits")
async def billing_credits(user=Depends(get_current_user)):
    """Credit balance used by the dashboard. Same payload as /billing/balance."""
    return await billing_balance(user)

@router.get("/thumbnails/{asset_id}")
async def get_thumbnail(asset_id: str, request: Request, user=Depends(get_current_user)):
    from ..db import get_db as _get_db
    from ..storage import STATIC_ROOT as _STATIC_ROOT
    from fastapi.responses import FileResponse, Response
    from pathlib import Path
    db = _get_db()
    asset = await db.assets.find_one({"id": asset_id}, {"_id": 0})
    if not asset:
        fallback = Path(__file__).parent.parent / "static" / "thumbs" / "fallback.png"
        if fallback.exists():
            return FileResponse(str(fallback), media_type="image/png")
        return Response(status_code=404, content=b"not found")
    # Serve only the canonical artifact issued for this asset. IDs are
    # server-issued, so a stored file_path/storage_key can never authorize
    # reading another asset's file or anything outside the storage root.
    project_id = asset.get("project_id")
    allowed_keys = {f"thumbs/{project_id}/{asset_id}{ext}" for ext in (".png", ".jpg", ".jpeg", ".webp", ".svg")}
    root = _STATIC_ROOT.resolve()
    served = None
    if asset.get("storage_key"):
        key = asset["storage_key"]
        if key in allowed_keys:
            p = root / key
            # Local storage resolves symlinks, so check before dispatching.
            if p.resolve() == p and p.is_file():
                served = p
    elif asset.get("file_path"):
        # Legacy records have no storage key. Accept only the canonical
        # location issued for this asset, rejecting symlink escapes too.
        p = Path(asset["file_path"]).resolve()
        if p in {root / key for key in allowed_keys} and p.is_file():
            served = p
    if served is not None:
        ext = served.suffix.lower()
        ct = "image/png" if ext==".png" else "image/jpeg" if ext in (".jpg",".jpeg") else "image/svg+xml" if ext==".svg" else "image/png"
        return FileResponse(str(served), media_type=ct, headers={"Content-Disposition": f'inline; filename="{asset_id}{ext}"'})
    url = asset.get("preview_url")
    # A storage_key outside the canonical thumbnail path must not be signed.
    # The stored preview URL, if any, is the same fallback as before.
    key = asset.get("storage_key")
    if isinstance(key, str) and key in allowed_keys:
        fresh = resolve_asset_url(asset)
        if fresh:
            url = fresh
    if url:
        return Response(status_code=302, headers={"Location": url})
    fallback = Path(__file__).parent.parent / "static" / "thumbs" / "fallback.png"
    if fallback.exists():
        return FileResponse(str(fallback), media_type="image/png")
    return Response(status_code=404, content=b"fallback not found")

@router.post("/render/full/{project_id}")
async def render_full(project_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    active = await db.render_jobs.find_one({"project_id": project_id, "status": {"$in": list(render_service.ACTIVE_RENDER_STATUS_VALUES)}}, {"_id": 0})
    if active:
        return {"queued": True, "job": _ser(active), "idempotent": True}
    script = await db.scripts.find_one({"project_id": project_id}, {"_id": 0})
    scenes = await db.scenes.find({"project_id": project_id}).sort("scene_number", 1).to_list(500)
    metadata = await db.metadata_packages.find_one({"project_id": project_id}, {"_id": 0})
    assets = await db.assets.find({"project_id": project_id}, {"_id": 0}).to_list(1000)
    check = render_service.validate_prerequisites(project, script, scenes, metadata, assets)
    if not check["ok"]:
        raise HTTPException(status_code=400, detail={"message": "Prerequisites not met", "issues": check["issues"]})
    # Rate-limit is charged only once a render actually queues (after prereq validation).
    _check_render_rate(user["id"])
    try:
        job = await render_service.queue_render(project_id, requested_by=user["id"])
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=_scrub_email(str(e)))
    _record_render(user["id"])
    import logging as _logging
    _logging.getLogger("facelessforge.render").info("full render queued project=%s user=%s", project_id, _scrub_email(user.get("email","")))
    return {"queued": True, "job": _ser(job)}

@router.post("/projects/{project_id}/render/full")
async def render_full_alias(project_id: str, user=Depends(get_current_user)):
    return await render_full(project_id, user)

# --- Waitlist (public) ---
from pydantic import BaseModel as _BM2
class _WaitlistReq2(_BM2):
    email: str

@router.post("/waitlist")
async def join_waitlist(body: _WaitlistReq2):
    email = (body.email or "").strip().lower()
    if "@" not in email:
        raise HTTPException(status_code=400, detail="valid email required")
    db = get_db()
    existing = await db.waitlist.find_one({"email": email}, {"_id": 0})
    if existing:
        raise HTTPException(status_code=409, detail="already on waitlist")
    doc = {"id": str(uuid.uuid4()), "email": email, "created_at": _now()}
    await db.waitlist.insert_one(doc)
    return {"ok": True, "email": email}

@router.get("/waitlist")
async def list_waitlist(user=Depends(require_roles("admin"))):
    db = get_db()
    items = await db.waitlist.find({}, {"_id": 0}).sort("created_at", -1).to_list(1000)
    return items


# ============================ ADMIN DIAGNOSTICS / RETENTION ============================
from .. import retention as retention_service
from ..storage import get_storage as _get_storage_backend
from ..storage import storage_status as storage_status_fn


def _provider_modes() -> dict:
    ollama_ready = bool(os.environ.get("OLLAMA_MODEL", "").strip())
    claude_ready = bool(os.environ.get("ANTHROPIC_API_KEY", "").strip())
    return {
        "llm_text": {
            "mode": "live" if (ollama_ready or claude_ready) else "fallback",
            "provider": "ollama" if ollama_ready else ("anthropic" if claude_ready else "none"),
            "model": os.environ.get("OLLAMA_MODEL") or os.environ.get("LLM_MODEL", "claude-3-5-sonnet-20241022"),
            "ollama_ready": ollama_ready,
            "claude_ready": claude_ready,
        },
        "thumbnail_image": {
            "mode": "mock" if thumb_images.is_mock_mode() else "live",
            "provider": os.environ.get("THUMBNAIL_IMAGE_PROVIDER", "gemini_nano_banana"),
            "model": os.environ.get("THUMBNAIL_IMAGE_MODEL", "gemini-3.1-flash-image-preview"),
        },
        "tts": {
            "mode": "mock" if tts_service.is_mock_mode() else "live",
            "provider": os.environ.get("TTS_PROVIDER", "openai"),
            "model": os.environ.get("OPENAI_TTS_MODEL", "tts-1"),
        },
        "stock_footage": {
            "mode": "mock" if stock_service.is_mock_mode() else "live",
            "provider": "pexels",
        },
    }


def _live_storage_probe() -> dict:
    """Run a live storage write/read/delete probe so Diagnostics reflects
    reality, not just config presence. A misconfigured endpoint (bad DNS,
    wrong bucket, bad creds) previously reported healthy here while every
    asset save failed downstream."""
    try:
        probe = _get_storage_backend().probe()
        return {
            "probe_ok": bool(probe.get("ok")),
            "probe_latency_ms": probe.get("latency_ms"),
            "probe_error": probe.get("error"),
            "probed_at": probe.get("probed_at"),
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "probe_ok": False,
            "probe_latency_ms": None,
            "probe_error": str(exc)[:200],
            "probed_at": None,
        }


@router.get("/admin/diagnostics")
async def admin_diagnostics(_admin=Depends(require_roles("admin"))):
    """Single-pane production-readiness check. Admin only."""
    from ..system import probe_ffmpeg_status
    sys_status = probe_ffmpeg_status()

    dev_mode = os.environ.get("DEV_MODE", "false").lower() in ("1", "true", "yes")
    frontend_url = os.environ.get("FRONTEND_URL", "")
    cors_origins = [o.strip() for o in (frontend_url or "").split(",") if o.strip()]
    if not cors_origins and dev_mode:
        cors_origins = ["http://localhost:3000", "http://127.0.0.1:3000"]

    db = get_db()
    project_count = await db.projects.count_documents({})
    user_count = await db.users.count_documents({})
    active_renders = await db.render_jobs.count_documents(
        {"status": {"$in": list(render_service.ACTIVE_RENDER_STATUS_VALUES)}}
    )

    # Live dependency probes: redis ping + mongo ping (system must be green).
    system_ok = bool(sys_status.get("ffmpeg"))
    deps = {}
    try:
        import redis
        rurl = os.environ.get("REDIS_URL") or "redis://127.0.0.1:6379"
        r = redis.asyncio.from_url(rurl, decode_responses=True, socket_connect_timeout=2)
        pong = await asyncio.wait_for(r.ping(), timeout=3)
        await r.aclose()
        deps["redis_ping"] = bool(pong) and pong is True
    except Exception as exc:  # noqa: BLE001
        deps["redis_ping"] = False
        deps["redis_error"] = str(exc)[:200]
    try:
        await asyncio.wait_for(db.command("ping", read_preference="primary"), timeout=3)
        deps["mongo_ping"] = True
    except Exception as exc:  # noqa: BLE001
        deps["mongo_ping"] = False
        deps["mongo_error"] = str(exc)[:200]

    render_counts = {
        "queued": await db.render_jobs.count_documents({"status": {"$in": ["queued", "QUEUED"]}}),
        "rendering": await db.render_jobs.count_documents({"status": {"$in": ["rendering", "RENDERING"]}}),
        "validating": await db.render_jobs.count_documents({"status": {"$in": ["validating", "VALIDATING"]}}),
        "preparing_assets": await db.render_jobs.count_documents({"status": {"$in": ["preparing_assets", "PREPARING_ASSETS"]}}),
        "completed": await db.render_jobs.count_documents({"status": {"$in": list(render_service.COMPLETED_RENDER_STATUS_VALUES)}}),
        "failed": await db.render_jobs.count_documents(
            {"status": {"$in": ["failed", "FAILED", "error", "ERROR"]}}
        ),
        "needs_render": await db.render_jobs.count_documents(
            {"status": {"$in": ["needs_render", "generated", "draft"]}}
        ),
    }

    # The storage probe is synchronous boto3 (put/head/delete) with no timeout
    # of its own, and it runs on the event loop: a stalled R2 call blocks the
    # whole API server (Dec 2026: Diagnostics hung ~60s in the browser while
    # the probe alone takes ~3.5s healthy). Run it in a thread and cap it.
    try:
        storage_probe = await asyncio.wait_for(
            asyncio.to_thread(_live_storage_probe), timeout=10
        )
    except asyncio.TimeoutError:
        storage_probe = {
            "probe_ok": False,
            "probe_latency_ms": None,
            "probe_error": "storage probe timed out after 10s",
            "probed_at": None,
        }

    storage_info = {
        **retention_service.disk_usage_report(),
        **storage_status_fn(),
        **storage_probe,
    }

    ok = bool(
        system_ok
        and deps.get("redis_ping")
        and deps.get("mongo_ping")
        and storage_info.get("probe_ok")
    )

    return {
        "service": "facelessforge",
        "ok": ok,
        "deps": deps,
        "dev_mode": dev_mode,
        "cookie_mode": "lax+insecure" if dev_mode else "none+secure",
        "cors": {
            "origins": cors_origins,
            "regex_fallback": dev_mode,
            "wildcard": (not cors_origins),
        },
        "binaries": {
            "ffmpeg_path": sys_status.get("ffmpeg"),
            "ffmpeg_source": sys_status.get("ffmpeg_source"),
            "ffprobe_path": sys_status.get("ffprobe"),
            "ffprobe_source": sys_status.get("ffprobe_source"),
        },
        "providers": _provider_modes(),
        "storage": storage_info,
        "render_queue": {
            "active_jobs": active_renders,
            "concurrency": "single asyncio worker per pod",
            "lock": "per-project asyncio Lock + DB status guard",
            "timeout_seconds": int(os.environ.get("RENDER_TIMEOUT_SECONDS", "600")),
        },
        "render_counts": render_counts,
        "data_counts": {
            "users": user_count,
            "projects": project_count,
        },
    }


@router.get("/admin/retention/preview")
async def admin_retention_preview(_admin=Depends(require_roles("admin"))):
    """Count what a retention sweep would remove. Does not delete or update anything."""
    return await retention_service.preview_cleanup()


@router.post("/admin/retention/run")
async def admin_retention_run(_admin=Depends(require_roles("admin"))):
    """Manually trigger the retention sweep. Returns the cleanup report."""
    return await retention_service.run_cleanup_once()


# ============================ EXPORTS ============================

@router.get("/projects/{project_id}/export/script.txt")
async def export_script_txt(project_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user)
    script = await db.scripts.find_one({"project_id": project_id}, {"_id": 0})
    if not script:
        raise HTTPException(status_code=404, detail="No script")
    body = (
        f"# {project['name']}\n\n"
        f"## Hook\n{script['selected_hook']}\n\n"
        f"## Full Script\n{script['full_script']}\n\n"
        f"## CTA\n{script['cta_block']}\n"
    )
    return PlainTextResponse(body, headers={"Content-Disposition": f'attachment; filename="{project_id}-script.txt"'})


@router.get("/projects/{project_id}/export/scenes.csv")
async def export_scenes_csv(project_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user)
    scenes = await db.scenes.find({"project_id": project_id}).sort("scene_number", 1).to_list(500)
    csv = scenes_to_csv(scenes)
    return PlainTextResponse(csv, media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{project_id}-scenes.csv"'})


@router.get("/projects/{project_id}/export/metadata.json")
async def export_metadata_json(project_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user)
    metadata = await db.metadata_packages.find_one({"project_id": project_id}, {"_id": 0})
    if not metadata:
        raise HTTPException(status_code=404, detail="No metadata")
    return _ser(metadata)


@router.get("/projects/{project_id}/export/package.zip")
async def export_package_zip(project_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user)
    script = await db.scripts.find_one({"project_id": project_id}, {"_id": 0})
    scenes = await db.scenes.find({"project_id": project_id}).sort("scene_number", 1).to_list(500)
    metadata = await db.metadata_packages.find_one({"project_id": project_id}, {"_id": 0})
    assets = await db.assets.find({"project_id": project_id}, {"_id": 0}).to_list(500)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("project.json", json.dumps(_ser(project), indent=2, default=str))
        if script:
            zf.writestr("script.txt",
                f"# {project['name']}\n\n## Hook\n{script['selected_hook']}\n\n## Full Script\n{script['full_script']}\n\n## CTA\n{script['cta_block']}\n")
            zf.writestr("script.json", json.dumps(_ser(script), indent=2, default=str))
        if scenes:
            zf.writestr("scenes.csv", scenes_to_csv(scenes))
            zf.writestr("scenes.json", json.dumps([_ser(s) for s in scenes], indent=2, default=str))
        if metadata:
            zf.writestr("metadata.json", json.dumps(_ser(metadata), indent=2, default=str))
        if assets:
            zf.writestr("assets.json", json.dumps([_ser(a) for a in assets], indent=2, default=str))
            voiceovers = [a for a in assets if a.get("asset_type") == "voiceover_audio"]
            if voiceovers:
                # Trim heavy fields, keep what a renderer / client needs
                summary = []
                for v in voiceovers:
                    summary.append({
                        "id": v.get("id"),
                        "scene_id": v.get("scene_id"),
                        "scene_number": v.get("scene_number"),
                        "voice_style": v.get("voice_style"),
                        "duration": v.get("duration"),
                        "provider": v.get("provider"),
                        "model": v.get("model"),
                        "mock": v.get("mock"),
                        "status": v.get("status"),
                        "preview_url": resolve_asset_url(v) or v.get("preview_url"),
                        "preview_path": v.get("preview_path"),
                        "text_excerpt": v.get("text_excerpt"),
                        "is_full_script": v.get("scene_id") is None,
                        "selected_for_project": (project.get("selected_voiceover_asset_id") == v.get("id")),
                    })
                zf.writestr("voiceovers.json", json.dumps(summary, indent=2, default=str))
        # Final render metadata (latest completed) — never include internal file_path
        latest = await db.render_jobs.find_one(
            {"project_id": project_id, "status": {"$in": list(render_service.COMPLETED_RENDER_STATUS_VALUES)}, "output_url": {"$ne": None}},
            {"_id": 0},
            sort=[("completed_at", -1)],
        )
        if latest:
            latest_payload = _render_job_payload(latest)
            zf.writestr("render.json", json.dumps({
                "job_id": latest.get("id"),
                "status": latest.get("status"),
                "duration": latest.get("duration"),
                "file_size": latest.get("file_size"),
                "url": latest_payload.get("output_url"),
                "completed_at": (latest.get("completed_at").isoformat()
                    if isinstance(latest.get("completed_at"), datetime) else latest.get("completed_at")),
                **_output_frame(project, latest),
                "fps": 30,
                "video_codec": "h264",
                "audio_codec": "aac",
            }, indent=2, default=str))
        zf.writestr("README.md",
            f"# {project['name']}\n\nGenerated with FacelessForge.\n\n"
            f"- Niche: {project['niche']}\n- Topic: {project['topic']}\n"
            f"- Target duration: {project['target_duration']}s\n- Quality: {project.get('quality_score',0)}/100\n")
    buf.seek(0)
    return StreamingResponse(
        iter([buf.read()]),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{project_id}-package.zip"'},
    )


# ============================ ANALYTICS ============================

@router.get("/analytics/overview")
async def analytics_overview(user=Depends(get_current_user)):
    db = get_db()
    # Filter: is_demo=false AND is_template=false AND user_id=current_user.id unless admin
    # For admin troy@ethinx.solutions show all non-demo but with badge ADMIN VIEW (frontend)
    is_admin = user["role"] == "admin"
    is_troy = user.get("email") == "troy@ethinx.solutions"
    if is_admin:
        # Admin sees all non-demo/non-template across all users (for troy, that's 5 after hiding 112/170 demo)
        # Still filter is_demo/is_template so demo seeds hidden even for admin, but show badge
        q = {"is_demo": {"$ne": True}, "is_template": {"$ne": True}}
        # For troy, also ensure we don't leak other users' private projects? Task says show all but with badge, so no user_id filter
        is_admin_view = True
    else:
        q = {"user_id": user["id"], "is_demo": {"$ne": True}, "is_template": {"$ne": True}}
        is_admin_view = False
    projects_coll = db.projects
    # Totals must be exact — never cap the listing cursor (the old
    # to_list(1000)/to_list(500) caps made dashboard, projects page and
    # diagnostics disagree once the DB grew past the caps).
    total = await projects_coll.count_documents(q)
    status_rows = await projects_coll.aggregate([
        {"$match": q},
        {"$group": {"_id": "$status", "n": {"$sum": 1}}},
    ]).to_list(length=None)
    status_counts = {str(r.get("_id") or "DRAFT"): int(r.get("n") or 0) for r in status_rows}
    niche_rows = await projects_coll.aggregate([
        {"$match": q},
        {"$group": {"_id": "$niche", "n": {"$sum": 1}}},
    ]).to_list(length=None)
    niche_counts = {str(r.get("_id") or "other"): int(r.get("n") or 0) for r in niche_rows}
    avg_rows = await projects_coll.aggregate([
        {"$match": {**q, "quality_score": {"$type": "number"}}},
        {"$group": {"_id": None, "avg": {"$avg": "$quality_score"}}},
    ]).to_list(length=None)
    avg_q = round(float((avg_rows[0].get("avg") if avg_rows else 0) or 0), 1)
    completed = status_counts.get("COMPLETED", 0)
    failed = status_counts.get("FAILED", 0)
    draft = status_counts.get("DRAFT", 0)
    in_progress = max(0, total - completed - failed - draft)

    # projects over time (all matching projects, grouped by day)
    by_day_rows = await projects_coll.aggregate([
        {"$match": {**q, "created_at": {"$type": "date"}}},
        {"$group": {
            "_id": {"$dateToString": {"format": "%Y-%m-%d", "date": "$created_at"}},
            "n": {"$sum": 1},
        }},
    ]).to_list(length=None)
    by_day = {str(r.get("_id") or ""): int(r.get("n") or 0) for r in by_day_rows if r.get("_id")}
    # EST MONTHLY OUTPUT = weekly completion pace x 4.3 weeks/month.
    # The x4.3 multiplier only makes sense on a WEEKLY count: the old
    # code counted the last 30 days and still multiplied by 4.3,
    # inflating the projection ~4.3x (14 in 30d showed as 60.2/month).
    cutoff_7d = _now() - timedelta(days=7)
    completed_last_7d = await projects_coll.count_documents(
        {**q, "status": "COMPLETED", "created_at": {"$gte": cutoff_7d}}
    )
    cutoff = _now() - timedelta(days=30)
    completed_last_30d = await projects_coll.count_documents(
        {**q, "status": "COMPLETED", "created_at": {"$gte": cutoff}}
    )
    # Fallback: a 30-day count is already a monthly pace, use it as-is.
    monthly_output_projection = round(completed_last_7d * 4.3, 1) if completed_last_7d else round(completed_last_30d, 1) if completed_last_30d else 0.0
    # TOTAL EST COST = EST OUTPUT * 7 credits (default render band; actual
    # charge is 6/7/23 by length). 572 min total should not multiply.
    total_estimated_cost_credits = round(monthly_output_projection * 7, 1)

    # Queue info: max 3 concurrent, rest queued (for 135 ready, show 3 rendering, 132 queued)
    try:
        active_jobs = await db.render_jobs.count_documents({"status": {"$in": list(render_service.ACTIVE_RENDER_STATUS_VALUES)}})
        rendering_jobs = await db.render_jobs.count_documents({"status": {"$in": ["validating", "VALIDATING", "preparing_assets", "PREPARING_ASSETS", "rendering", "RENDERING", "verifying", "VERIFYING"]}})
        queued_jobs = await db.render_jobs.count_documents({"status": {"$in": ["queued", "QUEUED"]}})
        # If many READY_TO_RENDER projects but not yet queued as jobs, estimate queued as READY count - active
        ready_projects = status_counts.get("READY_TO_RENDER", 0)
        # For display: Queue 3 rendering, X queued
        queue_display = f"Queue {min(rendering_jobs, 3)} rendering, {max(0, ready_projects - min(rendering_jobs, 3) + queued_jobs)} queued" if ready_projects > 3 else None
    except Exception:
        active_jobs = queued_jobs = rendering_jobs = 0
        queue_display = None

    return {
        "total_projects": total,
        "completed": completed,
        "in_progress": in_progress,
        "average_quality_score": round(avg_q, 1),
        "total_estimated_cost": total_estimated_cost_credits,
        "total_estimated_cost_credits": total_estimated_cost_credits,
        "total_estimated_cost_formula": "1 render = 7cr (default band; 6/7/23 by length)",
        "monthly_output_projection": monthly_output_projection,
        "monthly_output_formula": "completed_last_7d * 4.3",
        "completed_last_30d": completed_last_30d,
        "completed_last_7d": completed_last_7d,
        "is_admin_view": is_admin_view,
        "render_queue": {"active": rendering_jobs, "queued": queued_jobs, "max": 3, "display": queue_display, "ready_projects": status_counts.get("READY_TO_RENDER", 0)},
        "status_counts": status_counts,
        "niche_counts": niche_counts,
        "projects_over_time": sorted([{"date": d, "count": c} for d, c in by_day.items()], key=lambda x: x["date"]),
    }


# ============================ ALERTS ============================
from .. import alerts as alerts_service


@router.get("/alerts/evaluate")
async def alerts_evaluate(user=Depends(get_current_user)):
    """Evaluate alert rules without sending. Gatus polls this over HTTPS."""
    db = get_db()
    return await alerts_service.evaluate(db)


@router.post("/alerts/test")
async def alerts_test(confirm: bool = False, user=Depends(get_current_user)):
    """Non-destructive Gotify test. Dry-run unless ?confirm=true."""
    if not confirm:
        return {"sent": False, "dry_run": True,
                "message": "Dry run — re-issue with ?confirm=true to dispatch.",
                "alerts_enabled": alerts_service.is_enabled()}
    return await alerts_service.notify(
        "manual-test", "FacelessForge test notification",
        "Operator-initiated test from /api/alerts/test.", {"user_id": user.get("id")},
        priority=3)



# ============================ GENERATION JOBS ============================
# Long generation (script rewrite loop, scene planning, voice-fit) runs as a
# backend job the UI polls, so a slow-but-alive run can never look failed
# because a browser/proxy gave up waiting (Troy, 13 Dec 2026).

GENERATION_JOB_KINDS = ("script", "scenes", "voiceover", "plan", "metadata", "thumbnails")
_ACTIVE_GEN_TASKS: dict = {}


def _job_view(job: dict) -> dict:
    return {
        "id": job.get("id"),
        "project_id": job.get("project_id"),
        "kind": job.get("kind"),
        "status": job.get("status"),
        "stage": job.get("stage"),
        "stage_text": job.get("stage_text"),
        "error": job.get("error"),
        "summary": job.get("summary"),
        "created_at": job.get("created_at").isoformat() if isinstance(job.get("created_at"), datetime) else job.get("created_at"),
        "updated_at": job.get("updated_at").isoformat() if isinstance(job.get("updated_at"), datetime) else job.get("updated_at"),
    }


async def _job_set(db, job_id: str, **fields) -> None:
    fields["updated_at"] = _now()
    try:
        await db.generation_jobs.update_one({"id": job_id}, {"$set": fields})
    except Exception:  # noqa: BLE001 - bookkeeping must not kill the job
        pass


async def _run_generation_job(db, job_id: str, project_id: str, kind: str, user: dict, body: dict) -> None:
    async def heartbeat():
        while True:
            await asyncio.sleep(20)
            await _job_set(db, job_id, heartbeat_at=_now())

    hb = asyncio.create_task(heartbeat())
    try:
        if kind == "script":
            await _job_set(db, job_id, stage="script", stage_text="Writing your script — longer videos take a few minutes")
            await generate_script_endpoint(project_id, user=user)
            summary = {"message": "Script ready"}
        elif kind == "scenes":
            await _job_set(db, job_id, stage="scenes", stage_text="Planning scenes and visuals")
            await generate_scenes_endpoint(project_id, _JobRequest(body), user=user)
            summary = {"message": "Scenes ready"}
        elif kind == "voiceover":
            await _job_set(db, job_id, stage="voiceover", stage_text="Recording the voiceover — if the length is off, it retries automatically")
            vo_body = GenerateVoiceoverRequest(
                voice_style=body.get("voice_style"), tone=body.get("tone"),
                text_override=body.get("text_override"),
            )
            await generate_full_voiceover(project_id, body=vo_body, user=user)
            summary = {"message": "Voiceover ready"}
        elif kind == "metadata":
            await _job_set(db, job_id, stage="metadata", stage_text="Writing titles, description, chapters, and thumbnail concepts")
            await generate_metadata_endpoint(project_id, user=user)
            summary = {"message": "Metadata ready"}
        elif kind == "thumbnails":
            await _job_set(db, job_id, stage="thumbnails", stage_text="Creating thumbnail concepts")
            await generate_thumbnails_endpoint(project_id, user=user)
            summary = {"message": "Thumbnail concepts ready"}
        else:  # plan: script + scenes + footage probe in one pass
            await _job_set(db, job_id, stage="script", stage_text="Writing your script in 10-second scenes")
            await generate_script_endpoint(project_id, user=user)
            await _job_set(db, job_id, stage="scenes", stage_text="Planning visuals for every scene")
            await generate_scenes_endpoint(project_id, _JobRequest(body), user=user)
            await _job_set(db, job_id, stage="probe", stage_text="Checking footage exists for every scene")
            probe = await _run_footage_probe(db, project_id)
            summary = {"message": "Script, scenes and footage check ready", "footage_probe": probe}
        await _job_set(db, job_id, status="completed", stage="done", stage_text="Done", summary=summary)
    except HTTPException as exc:
        detail = exc.detail
        msg = detail.get("message") if isinstance(detail, dict) else str(detail)
        await _job_set(db, job_id, status="failed", stage="failed", stage_text="Failed", error=msg)
    except Exception as exc:  # noqa: BLE001
        logging.getLogger("facelessforge.routes").exception("generation job failed job=%s", job_id)
        await _job_set(db, job_id, status="failed", stage="failed", stage_text="Failed", error=f"Generation failed: {exc}")
    finally:
        hb.cancel()
        _ACTIVE_GEN_TASKS.pop(job_id, None)


class _JobRequest:
    """Minimal stand-in for starlette Request.json() inside jobs."""

    def __init__(self, body: dict | None):
        self._body = body or {}

    async def json(self):
        return self._body


@router.post("/projects/{project_id}/jobs")
async def start_generation_job(project_id: str, body: dict = Body(default=None), user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    if user["role"] == "viewer":
        raise HTTPException(status_code=403, detail="Viewer cannot generate")
    body = body or {}
    kind = str(body.get("kind") or "").strip().lower()
    if kind not in GENERATION_JOB_KINDS:
        raise HTTPException(status_code=422, detail="Unknown generation job kind")
    running = await db.generation_jobs.find_one(
        {"project_id": project_id, "kind": kind, "status": "running"}, {"_id": 0},
    )
    if running:
        return JSONResponse(status_code=202, content={**_job_view(running), "reattached": True})
    job = {
        "id": str(uuid.uuid4()), "project_id": project_id, "user_id": user["id"],
        "kind": kind, "status": "running", "stage": "starting",
        "stage_text": "Starting…", "error": None, "summary": None,
        "created_at": _now(), "updated_at": _now(), "heartbeat_at": _now(),
    }
    await db.generation_jobs.insert_one(dict(job))
    task = asyncio.create_task(_run_generation_job(db, job["id"], project_id, kind, user, body))
    _ACTIVE_GEN_TASKS[job["id"]] = task
    return JSONResponse(status_code=202, content=_job_view(job))


async def _job_or_stale(db, job: dict) -> dict:
    if job.get("status") == "running":
        hb = job.get("heartbeat_at") or job.get("updated_at")
        if isinstance(hb, datetime) and hb.tzinfo is None:
            hb = hb.replace(tzinfo=timezone.utc)  # Mongo returns naive UTC
        if isinstance(hb, datetime) and (_now() - hb).total_seconds() > 1200 and job.get("id") not in _ACTIVE_GEN_TASKS:
            await _job_set(db, job["id"], status="failed", stage="failed", stage_text="Failed",
                           error="This run was interrupted (the server restarted). Nothing was charged for the unfinished part — run it again.")
            job = await db.generation_jobs.find_one({"id": job["id"]}, {"_id": 0}) or job
    return job


@router.get("/projects/{project_id}/jobs/latest")
async def latest_generation_job(project_id: str, kind: str = "", user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=False)
    query: dict = {"project_id": project_id}
    if kind:
        query["kind"] = kind
    job = await db.generation_jobs.find_one(query, {"_id": 0}, sort=[("created_at", -1)])
    if not job:
        return {"job": None}
    return {"job": _job_view(await _job_or_stale(db, job))}


@router.get("/projects/{project_id}/jobs/{job_id}")
async def generation_job_status(project_id: str, job_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=False)
    job = await db.generation_jobs.find_one({"id": job_id, "project_id": project_id}, {"_id": 0})
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return _job_view(await _job_or_stale(db, job))


# ============================ FOOTAGE PROBE ============================

CLIPS_PER_SCENE_NEEDED = 3


def _probe_verdict(candidates: int) -> str:
    if candidates >= CLIPS_PER_SCENE_NEEDED:
        return "ok"
    if candidates >= 1:
        return "weak"
    return "none"


def _probe_supported_seconds(rows: list[dict]) -> float:
    return round(sum(float(r.get("duration") or 0) for r in rows if r.get("verdict") == "ok"), 1)


async def _probe_scene_candidates(db, project: dict, scene: dict) -> int:
    """Count plausible footage for one scene: library first, then live stock.

    Count only — no judging, no downloads. This is the feasibility check that
    runs while planning, before any render is promised.
    """
    terms = [str(t).strip() for t in (scene.get("search_terms") or []) if str(t or "").strip()][:3]
    if not terms:
        terms = [str(scene.get("visual_direction") or project.get("topic") or "").strip()]
    count = 0
    try:
        cached = await _cached_clips_for_terms(db, terms, set(), 12, "both")
        count += len(cached)
    except Exception:  # noqa: BLE001
        pass
    if count >= CLIPS_PER_SCENE_NEEDED:
        return count
    try:
        found = await stock_service.search_stock_aggregated(
            query=terms[0], media_type="both", per_page=12,
            orientation="portrait" if project.get("aspect_ratio") == "9:16" else None,
        )
        results = [r for r in ((found or {}).get("results") or []) if isinstance(r, dict)]
        if (found or {}).get("mock"):
            results = []
        count += len(results)
    except Exception:  # noqa: BLE001 - a failed probe counts as no evidence, not a crash
        pass
    return count


async def _run_footage_probe(db, project_id: str, *, revise: bool = True) -> dict:
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    scenes = await db.scenes.find({"project_id": project_id}, {"_id": 0}).sort("scene_number", 1).to_list(500)
    sem = asyncio.Semaphore(4)

    async def probe_one(scene):
        async with sem:
            return await _probe_scene_candidates(db, project, scene)

    counts = await asyncio.gather(*(probe_one(s) for s in scenes)) if scenes else []
    rows = []
    for scene, count in zip(scenes, counts):
        rows.append({
            "scene_id": scene.get("id"), "scene_number": scene.get("scene_number"),
            "duration": _get_scene_duration(scene), "candidates": int(count),
            "verdict": _probe_verdict(int(count)),
            "terms": list(scene.get("search_terms") or [])[:4],
        })
    revised = 0
    if revise:
        for row, scene in zip(rows, scenes):
            if row["verdict"] == "ok":
                continue
            try:
                new_terms = await gen.recovery_search_terms(scene, project, row["terms"])
            except Exception:  # noqa: BLE001
                new_terms = []
            new_terms = [t for t in (new_terms or []) if isinstance(t, str) and t.strip()][:4]
            if not new_terms:
                continue
            await db.scenes.update_one(
                {"id": scene.get("id"), "project_id": project_id},
                {"$set": {"search_terms": new_terms, "updated_at": _now()}},
            )
            scene = {**scene, "search_terms": new_terms}
            count = await probe_one(scene)
            row.update({"candidates": int(count), "verdict": _probe_verdict(int(count)),
                        "terms": new_terms, "revised": True})
            revised += 1
    shortfall = [
        {**r, "missing": CLIPS_PER_SCENE_NEEDED - r["candidates"]}
        for r in rows if r["verdict"] != "ok"
    ]
    probe = {
        "checked_at": _now().isoformat(),
        "scenes": rows,
        "scenes_total": len(rows),
        "scenes_ok": sum(1 for r in rows if r["verdict"] == "ok"),
        "clips_needed": len(rows) * CLIPS_PER_SCENE_NEEDED,
        "supported_seconds": _probe_supported_seconds(rows),
        "revised_scenes": revised,
        "shortfall": shortfall,
    }
    patch = {"footage_probe": probe, "updated_at": _now()}
    patch["footage_shortfall"] = (
        {"scenes": shortfall, "supported_seconds": probe["supported_seconds"],
         "target_seconds": project.get("target_duration")}
        if shortfall else None
    )
    await db.projects.update_one({"id": project_id}, {"$set": patch})
    return probe


@router.post("/projects/{project_id}/footage/probe")
async def footage_probe_endpoint(project_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    return await _run_footage_probe(db, project_id)


@router.post("/projects/{project_id}/footage/shorten")
async def footage_shorten_endpoint(project_id: str, user=Depends(get_current_user)):
    """Choice (a): shorten the video to what the footage supports."""
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    probe = project.get("footage_probe") or {}
    supported = float(probe.get("supported_seconds") or 0)
    if supported < 30:
        raise HTTPException(status_code=422, detail="The footage check found under 30 seconds of covered scenes. Try hunting more footage or uploading your own clips first.")
    new_target = int(supported)
    await db.projects.update_one(
        {"id": project_id},
        {"$set": {"target_duration": new_target, "footage_shortfall": None, "updated_at": _now()}},
    )
    return {"ok": True, "target_duration": new_target,
            "message": f"Target set to {new_target}s — regenerate the plan so the script matches the footage."}


@router.post("/projects/{project_id}/footage/hunt-more")
async def footage_hunt_more_endpoint(project_id: str, user=Depends(get_current_user)):
    """Choice (c): broaden the shortfall scenes' search angles and re-probe."""
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    probe = await _run_footage_probe(db, project_id, revise=True)
    return {"ok": True, "footage_probe": probe}


# ============================ USER FOOTAGE ============================

SLICE_SECONDS = 10.0
MAX_SLICE_CHUNKS = 60


def _slice_plan(duration: float, chunk_seconds: float = SLICE_SECONDS) -> list[tuple[float, float]]:
    """(start, length) per 10-second chunk; a tail under 2s merges into the last chunk."""
    duration = float(duration or 0)
    if duration <= 0:
        return []
    plan = []
    start = 0.0
    while start < duration and len(plan) < MAX_SLICE_CHUNKS:
        length = min(chunk_seconds, duration - start)
        plan.append((round(start, 3), round(length, 3)))
        start += chunk_seconds
    if len(plan) >= 2 and plan[-1][1] < 2.0:
        prev_start, prev_len = plan[-2]
        plan[-2] = (prev_start, round(prev_len + plan[-1][1], 3))
        plan.pop()
    return plan


async def _slice_user_video(db, *, project_id: str, parent: dict, raw: bytes, ext: str, user: dict) -> list[dict]:
    """Slice an uploaded video into 10-second chunks with thumbnails."""
    import tempfile
    from ..storage import get_storage as _gs

    duration = float(parent.get("duration") or 0)
    plan = _slice_plan(duration)
    if len(plan) <= 1:
        return []
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return []
    src = Path(tempfile.gettempdir()) / f"slice-src-{uuid.uuid4().hex}{ext}"
    src.write_bytes(raw)
    chunks: list[dict] = []
    try:
        for index, (start, length) in enumerate(plan):
            chunk_id = str(uuid.uuid4())
            out_path = Path(tempfile.gettempdir()) / f"slice-{chunk_id}.mp4"
            proc = await asyncio.create_subprocess_exec(
                ffmpeg, "-y", "-ss", str(start), "-i", str(src), "-t", str(length),
                "-vf", "scale='min(1920,iw)':-2", "-c:v", "libx264", "-preset", "veryfast",
                "-c:a", "aac", "-movflags", "+faststart", str(out_path),
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.communicate(), timeout=300)
            if not out_path.exists() or out_path.stat().st_size == 0:
                continue
            thumb_url = None
            thumb_path = Path(tempfile.gettempdir()) / f"slice-{chunk_id}.jpg"
            tproc = await asyncio.create_subprocess_exec(
                ffmpeg, "-y", "-ss", "1", "-i", str(out_path), "-frames:v", "1", str(thumb_path),
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(tproc.communicate(), timeout=60)
            key = f"assets/{project_id}/{chunk_id}.mp4"
            # LocalStorage.save_file moves the source file into storage, so
            # capture the byte size before saving (stat afterwards 404s).
            out_size = out_path.stat().st_size
            saved = _gs().save_file(out_path, key, "video/mp4")
            if thumb_path.exists() and thumb_path.stat().st_size > 0:
                tsaved = _gs().save_file(thumb_path, f"assets/{project_id}/{chunk_id}.jpg", "image/jpeg")
                thumb_url = tsaved.preview_path or tsaved.url
                thumb_path.unlink(missing_ok=True)
            doc = {
                "id": chunk_id, "project_id": project_id, "scene_id": None,
                "name": f"{(parent.get('name') or 'Upload')[:120]} — part {index + 1}",
                "asset_type": "client_video",
                "file_path": str(saved.file_path) if saved.file_path else None,
                "storage_key": saved.key,
                "preview_url": thumb_url or saved.preview_path or saved.url,
                "source": "client_upload", "provenance": "user_upload",
                "owner_user_id": user["id"],
                "parent_asset_id": parent.get("id"), "chunk_index": index,
                "chunk_start": start, "duration": length,
                "mime_type": "video/mp4", "size_bytes": out_size,
                "width": parent.get("width"), "height": parent.get("height"),
                "tags": [], "status": "ready",
                "uploaded_at": _now(), "created_at": _now(), "updated_at": _now(),
            }
            await db.assets.insert_one(dict(doc))
            chunks.append(_ser(doc))
            out_path.unlink(missing_ok=True)
    finally:
        src.unlink(missing_ok=True)
    return chunks


@router.post("/projects/{project_id}/assets/{asset_id}/assign")
async def assign_user_asset(project_id: str, asset_id: str, body: dict = Body(default=None), user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    scene_id = str((body or {}).get("scene_id") or "").strip()
    scene = await db.scenes.find_one({"id": scene_id, "project_id": project_id}, {"_id": 0})
    if not scene:
        raise HTTPException(status_code=404, detail="Scene not found for this project")
    asset = await db.assets.find_one({"id": asset_id, "project_id": project_id}, {"_id": 0})
    if not asset:
        raise HTTPException(status_code=404, detail="Asset not found")
    count = await db.assets.count_documents(_scene_clip_query(project_id, scene_id))
    await db.assets.update_one(
        {"id": asset_id, "project_id": project_id},
        {"$set": {"scene_id": scene_id, "status": "attached", "order": int(count or 0),
                  "scene_duration": _get_scene_duration(scene), "updated_at": _now()}},
    )
    clips = await db.assets.find(_scene_clip_query(project_id, scene_id), {"_id": 0}).to_list(100)
    if clips:
        await _retile_scene_holds(db, project_id, clips, _get_scene_duration(scene))
    return {"ok": True, "asset_id": asset_id, "scene_id": scene_id}


async def _preassign_user_footage(db, project_id: str, scenes: list, *, replace_existing: bool) -> int:
    """User footage first: fill scenes below the pacing floor from the pool.

    Runs before the stock search so auto-attach only hunts external footage
    for the gaps the user's own clips cannot cover.
    """
    if replace_existing:
        return 0
    pool = await db.assets.find(
        {"project_id": project_id, "scene_id": None,
         "asset_type": {"$in": ["client_video", "client_image", "before_after"]},
         "status": {"$in": ["ready", "generated"]}},
        {"_id": 0},
    ).sort("created_at", 1).to_list(500)
    # Prefer sliced chunks over whole parents when both are in the pool.
    pool.sort(key=lambda a: (0 if a.get("parent_asset_id") else 1, str(a.get("created_at") or "")))
    if not pool:
        return 0
    assigned = 0
    for scene in scenes:
        scene_id = str(scene.get("id") or scene.get("_id"))
        needed = clips_to_find(_get_scene_duration(scene))
        have = await db.assets.count_documents(_scene_clip_query(project_id, scene_id))
        while have < needed and pool:
            clip = pool.pop(0)
            await db.assets.update_one(
                {"id": clip["id"], "project_id": project_id},
                {"$set": {"scene_id": scene_id, "status": "attached", "order": int(have),
                          "scene_duration": _get_scene_duration(scene), "updated_at": _now()}},
            )
            have += 1
            assigned += 1
        clips = await db.assets.find(_scene_clip_query(project_id, scene_id), {"_id": 0}).to_list(100)
        if clips:
            await _retile_scene_holds(db, project_id, clips, _get_scene_duration(scene))
    return assigned


@router.get("/assets/my-uploads")
async def my_uploads(user=Depends(get_current_user)):
    db = get_db()
    own_projects = await db.projects.find({"user_id": user["id"]}, {"_id": 0, "id": 1, "name": 1}).to_list(1000)
    names = {p["id"]: p.get("name") for p in own_projects}
    uploads = await db.assets.find(
        {"$or": [{"owner_user_id": user["id"]},
                 {"project_id": {"$in": list(names)}, "provenance": {"$in": ["user_upload", "client_upload"]}}],
         "asset_type": {"$in": ["client_video", "client_image", "before_after", "brand_image", "brand_logo"]}},
        {"_id": 0},
    ).sort("created_at", -1).to_list(1000)
    out = []
    for a in uploads:
        out.append({**_asset_payload(a), "project_name": names.get(a.get("project_id"))})
    return {"uploads": out, "count": len(out)}


@router.get("/assets/library-stats")
async def library_stats(user=Depends(get_current_user)):
    db = get_db()
    library_count = await db.stock_clip_cache.count_documents({})
    library_bytes = 0
    async for doc in db.stock_clip_cache.find({}, {"_id": 0, "file_size": 1}):
        try:
            library_bytes += int(doc.get("file_size") or 0)
        except (TypeError, ValueError):
            pass
    own = await my_uploads(user=user)
    uploads_bytes = sum(int(u.get("size_bytes") or 0) for u in own["uploads"])
    return {
        "library_count": library_count,
        "library_mb": round(library_bytes / (1024 * 1024), 1),
        "my_uploads_count": own["count"],
        "my_uploads_mb": round(uploads_bytes / (1024 * 1024), 1),
    }


# ============================ VOICE CLONING (BYOK) ============================

CLONE_SAMPLE_MIN_SECONDS = 10.0
CLONE_SAMPLE_MAX_SECONDS = 600.0


@router.get("/settings/voices")
async def get_voice_settings(user=Depends(get_current_user)):
    db = get_db()
    s = await _settings_for(db, user["id"])
    from ..byok import masked_view as _view
    clone = s.get("voice_clone") or {}
    return {
        "elevenlabs_key": _view(s.get("provider_keys")).get("elevenlabs"),
        "voice_clone": {
            "status": clone.get("status") or "none",
            "name": clone.get("name"),
            "created_at": clone.get("created_at").isoformat() if isinstance(clone.get("created_at"), datetime) else clone.get("created_at"),
        },
        "voice_key_source": s.get("voice_key_source") or "server",
        "affiliate_url": tts_service.elevenlabs_affiliate_url(),
    }


@router.post("/settings/voices/clone")
async def create_my_voice_clone(
    file: UploadFile = File(...),
    consent: str = Form(""),
    name: str = Form(""),
    user=Depends(get_current_user),
):
    if str(consent).strip().lower() not in ("true", "1", "yes", "on"):
        raise HTTPException(status_code=422, detail="Tick the consent box: this must be your own voice, or a voice you have permission to clone.")
    db = get_db()
    s = await _settings_for(db, user["id"])
    from ..byok import decrypted_keys as _keys
    user_key = _keys(s.get("provider_keys")).get("elevenlabs")
    if not user_key:
        raise HTTPException(status_code=422, detail="Voice cloning uses your own ElevenLabs account. Add your ElevenLabs API key above first, then clone.")
    ext = (Path(file.filename or "").suffix or "").lower()
    if ext not in CLIENT_AUDIO_EXTS:
        raise HTTPException(status_code=422, detail="Use an audio file: mp3, wav, m4a, ogg or flac.")
    raw = await file.read()
    if not raw or len(raw) > CLIENT_AUDIO_MAX_BYTES:
        raise HTTPException(status_code=422, detail="That sample is empty or over 20 MB. Use 1–5 minutes of clear speech.")
    import tempfile
    tmp = Path(tempfile.gettempdir()) / f"clone-sample-{uuid.uuid4().hex}{ext}"
    try:
        tmp.write_bytes(raw)
        duration = _inspect_client_audio(tmp)
    finally:
        tmp.unlink(missing_ok=True)
    if duration < CLONE_SAMPLE_MIN_SECONDS:
        raise HTTPException(status_code=422, detail="That sample is too short. Record at least 30 seconds — 1–5 minutes of clear speech works best.")
    if duration > CLONE_SAMPLE_MAX_SECONDS:
        raise HTTPException(status_code=422, detail="That sample is over 10 minutes. Trim it to 1–5 minutes of clear speech.")
    existing = s.get("voice_clone") or {}
    try:
        created = await tts_service.create_voice_clone(user_key, name or "My FacelessForge voice", raw, file.filename or f"sample{ext}")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if existing.get("voice_id"):
        await tts_service.delete_voice_clone(user_key, existing["voice_id"])
    clone = {"voice_id": created["voice_id"], "name": created["name"], "status": "ready", "created_at": _now()}
    await db.provider_settings.update_one(
        {"user_id": user["id"]}, {"$set": {"voice_clone": clone, "updated_at": _now()}},
    )
    return {"ok": True, "voice_clone": {"status": "ready", "name": clone["name"]},
            "message": "Your voice clone is ready — pick “Your voice — personal clone” when you create a video."}


@router.delete("/settings/voices/clone")
async def delete_my_voice_clone(user=Depends(get_current_user)):
    db = get_db()
    s = await _settings_for(db, user["id"])
    from ..byok import decrypted_keys as _keys
    user_key = _keys(s.get("provider_keys")).get("elevenlabs")
    clone = s.get("voice_clone") or {}
    removed = True
    if clone.get("voice_id") and user_key:
        removed = await tts_service.delete_voice_clone(user_key, clone["voice_id"])
    await db.provider_settings.update_one(
        {"user_id": user["id"]}, {"$unset": {"voice_clone": ""}, "$set": {"updated_at": _now()}},
    )
    return {"ok": True, "removed_from_elevenlabs": removed}


@router.post("/settings/voices/clone/test-line")
async def test_my_voice_clone(body: dict = Body(default=None), user=Depends(get_current_user)):
    db = get_db()
    s = await _settings_for(db, user["id"])
    from ..byok import decrypted_keys as _keys
    user_key = _keys(s.get("provider_keys")).get("elevenlabs")
    clone = s.get("voice_clone") or {}
    if clone.get("status") != "ready" or not clone.get("voice_id") or not user_key:
        raise HTTPException(status_code=422, detail="Clone your voice first, then test it here.")
    text = str((body or {}).get("text") or "Hello — this is my voice, cloned with FacelessForge.").strip()[:300]
    payload = await tts_service.generate_voiceover(
        text=text, voice_style=tts_service.PERSONAL_CLONE_CHOICE_ID,
        project_id=f"clone-test-{user['id']}", voice_id=clone["voice_id"],
        api_key_override=user_key, name_suffix="(Clone test)",
    )
    return {"ok": True, "duration": payload.get("duration"),
            "audio_url": payload.get("preview_url") or payload.get("url")}


@router.post("/settings/voices/key-source")
async def set_voice_key_source(body: dict = Body(default=None), user=Depends(get_current_user)):
    source = str((body or {}).get("source") or "server").strip().lower()
    if source not in ("server", "byok"):
        raise HTTPException(status_code=422, detail="Choose server (standard voices included) or byok (all voiceover on your ElevenLabs key).")
    db = get_db()
    await _settings_for(db, user["id"])
    await db.provider_settings.update_one(
        {"user_id": user["id"]}, {"$set": {"voice_key_source": source, "updated_at": _now()}},
    )
    return {"ok": True, "voice_key_source": source}


# ============================ SETTINGS ============================

SETTINGS_DEFAULTS = {
    "default_tone": "calm-authoritative",
    "default_visual_style": "cinematic b-roll",
    "default_voice": "aussie-expressive-male",
    "default_duration": 300,
    "default_aspect_ratio": "9:16",
    "cost_limit_monthly": 50.0,
    "preferred_provider": "deepseek/deepseek-chat",
    "ollama_model": "qwen2.5:3b-instruct",
    "voice_key_source": "server",
}


async def _settings_for(db, user_id) -> dict:
    s = await db.provider_settings.find_one({"user_id": user_id}, {"_id": 0})
    if not s:
        s = {"user_id": user_id, **SETTINGS_DEFAULTS, "created_at": _now(), "updated_at": _now()}
        await db.provider_settings.insert_one(s)
    for k, v in SETTINGS_DEFAULTS.items():
        s.setdefault(k, v)
    return s


async def _enforce_cost_limit(db, user):
    """Pause generation at the monthly AI cost limit with a clear error."""
    from ..cost_telemetry import month_spend_usd, month_window, set_context
    s = await _settings_for(db, user["id"])
    from ..byok import decrypted_keys as _byok_keys
    set_context(user_id=user["id"], preferred_provider=s.get("preferred_provider"),
                provider_keys=_byok_keys(s.get("provider_keys")),
                ollama_model=s.get("ollama_model"))
    limit = float(s.get("cost_limit_monthly") or 0)
    if limit > 0:
        spend = await month_spend_usd(db, user["id"])
        if spend >= limit:
            _start, reset = month_window()
            raise HTTPException(status_code=402, detail={
                "code": "cost_limit_reached",
                "message": (
                    f"Monthly AI cost limit reached (${spend:.4f} of ${limit:.2f}). "
                    f"Generation is paused until {reset.strftime('%d %B %Y')} or until you raise the limit in Settings."
                ),
                "spend_usd": spend, "limit_usd": limit,
            })


@router.get("/settings")
async def get_settings(user=Depends(get_current_user)):
    db = get_db()
    s = await _settings_for(db, user["id"])
    from ..cost_telemetry import month_spend_usd, month_window
    from ..generation import provider_status
    _start, reset = month_window()
    out = _ser(s)
    out.pop("provider_keys", None)  # ciphertext never leaves the server
    from ..byok import masked_view as _byok_view
    out["provider_keys"] = _byok_view(s.get("provider_keys"))
    out["month_spend_usd"] = await month_spend_usd(db, user["id"])
    out["cost_reset_date"] = reset.date().isoformat()
    providers = provider_status()
    for p in providers:
        last = await db.cost_events.find_one(
            {"$or": [{"provider": p["id"]}, {"model": {"$regex": f"^{p['model'][:12]}"}}]},
            {"ts": 1}, sort=[("ts", -1)],
        ) if p.get("model") else None
        p["last_success_at"] = last["ts"].isoformat() if last and last.get("ts") else None
    out["providers"] = providers
    return out


@router.patch("/settings")
async def update_settings(body: ProviderSettingsUpdate, user=Depends(get_current_user)):
    db = get_db()
    patch = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    patch["updated_at"] = _now()
    await db.provider_settings.update_one(
        {"user_id": user["id"]},
        {"$set": patch, "$setOnInsert": {"user_id": user["id"], "created_at": _now()}},
        upsert=True,
    )
    s = await db.provider_settings.find_one({"user_id": user["id"]}, {"_id": 0})
    out = _ser(s)
    out.pop("provider_keys", None)
    from ..byok import masked_view as _byok_view
    out["provider_keys"] = _byok_view(s.get("provider_keys"))
    return out


class ProviderKeyBody(BaseModel):
    api_key: str = Field(min_length=8, max_length=512)


@router.put("/settings/provider-keys/{provider}")
async def save_provider_key(provider: str, body: ProviderKeyBody, user=Depends(get_current_user)):
    from ..byok import KEY_PROVIDERS, encrypt_key, suffix_of
    provider = (provider or "").strip().lower()
    if provider not in KEY_PROVIDERS:
        raise HTTPException(status_code=422, detail="That provider does not take an API key.")
    ct = encrypt_key(body.api_key)
    if ct is None:
        raise HTTPException(status_code=503, detail="Key storage is not available right now.")
    db = get_db()
    await _settings_for(db, user["id"])
    await db.provider_settings.update_one(
        {"user_id": user["id"]},
        {"$set": {f"provider_keys.{provider}": {"ciphertext": ct, "suffix": suffix_of(body.api_key), "updated_at": _now()},
                  "updated_at": _now()}},
    )
    return {"provider": provider, "saved": True, "suffix": suffix_of(body.api_key)}


@router.delete("/settings/provider-keys/{provider}")
async def remove_provider_key(provider: str, user=Depends(get_current_user)):
    from ..byok import KEY_PROVIDERS
    provider = (provider or "").strip().lower()
    if provider not in KEY_PROVIDERS:
        raise HTTPException(status_code=422, detail="That provider does not take an API key.")
    db = get_db()
    await db.provider_settings.update_one(
        {"user_id": user["id"]},
        {"$unset": {f"provider_keys.{provider}": ""}, "$set": {"updated_at": _now()}},
    )
    return {"provider": provider, "saved": False}


@router.post("/settings/provider-keys/{provider}/test")
async def test_provider_key_endpoint(provider: str, user=Depends(get_current_user)):
    from ..byok import PROVIDERS, decrypted_keys
    from ..generation import test_provider_key
    provider = (provider or "").strip().lower()
    if provider not in PROVIDERS:
        raise HTTPException(status_code=422, detail="Unknown provider.")
    db = get_db()
    s = await _settings_for(db, user["id"])
    keys = decrypted_keys(s.get("provider_keys"))
    if provider == "elevenlabs":
        from .. import tts as _tts
        result = await _tts.test_elevenlabs_key(keys.get("elevenlabs") or "")
        return {"provider": provider, **result}
    result = await test_provider_key(provider, key_override=keys.get(provider),
                                     ollama_model=s.get("ollama_model"))
    return {"provider": provider, **result}


@router.get("/providers/ollama/models")
async def ollama_models(user=Depends(get_current_user)):
    """List local Ollama generation models for the Settings dropdown."""
    from ..generation import ollama_base_url, OLLAMA_DEFAULT_MODEL
    import httpx as _httpx
    db = get_db()
    s = await _settings_for(db, user["id"])
    selected = (s.get("ollama_model") or OLLAMA_DEFAULT_MODEL).strip()
    try:
        async with _httpx.AsyncClient(timeout=_httpx.Timeout(connect=3.0, read=8.0, write=5.0, pool=2.0)) as client:
            resp = await client.get(ollama_base_url() + "/api/tags")
        if resp.status_code != 200:
            return {"reachable": False, "models": [], "selected": selected,
                    "message": "Local model unreachable."}
        models = []
        for m in (resp.json().get("models") or []):
            name = (m.get("name") or "").strip()
            if not name:
                continue
            details = m.get("details") or {}
            families = [str(f).lower() for f in (details.get("families") or [])]
            family = str(details.get("family") or "").lower()
            if "embed" in name.lower() or "bert" in families or "bert" in family:
                continue  # embedding-only model — cannot generate text
            models.append({"name": name, "size": m.get("size")})
        return {"reachable": True, "models": models, "selected": selected,
                "message": "" if models else "No generation models installed on the local model server."}
    except Exception:
        return {"reachable": False, "models": [], "selected": selected,
                "message": "Local model unreachable."}


# ============================ ADMIN USERS ============================

@router.get("/admin/users")
async def admin_list_users(user=Depends(require_roles("admin"))):
    db = get_db()
    users = await db.users.find({}, {"_id": 0, "password_hash": 0}).to_list(1000)
    return [_ser(u) for u in users]


@router.patch("/admin/users/{user_id}/role")
async def admin_update_role(user_id: str, role: str = Body(..., embed=True), _admin=Depends(require_roles("admin"))):
    if role not in ("admin", "creator", "editor", "viewer"):
        raise HTTPException(status_code=422, detail="Invalid role")
    db = get_db()
    await db.users.update_one({"id": user_id}, {"$set": {"role": role, "updated_at": _now()}})
    u = await db.users.find_one({"id": user_id}, {"_id": 0, "password_hash": 0})
    return _ser(u) if u else {"ok": True}



# ============================ SHARE LINKS ============================

SHAREABLE_STATUSES = {"METADATA_GENERATED", "ASSETS_READY", "READY_TO_RENDER", "COMPLETED"}


def _share_payload(project: dict) -> dict:
    return {
        "enabled": bool(project.get("share_enabled")),
        "token": project.get("share_token") if project.get("share_enabled") else None,
        "title_override": project.get("share_title_override"),
        "view_count": int(project.get("share_view_count") or 0),
        "last_viewed_at": project.get("share_last_viewed_at").isoformat()
            if isinstance(project.get("share_last_viewed_at"), datetime) else project.get("share_last_viewed_at"),
    }


@router.post("/projects/{project_id}/share")
async def enable_share(project_id: str, body: ShareUpdate = Body(default=None), user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    if project.get("status") not in SHAREABLE_STATUSES:
        raise HTTPException(
            status_code=400,
            detail=f"Project must be one of {sorted(SHAREABLE_STATUSES)} to be shared (current: {project.get('status')})",
        )
    patch = {
        "share_enabled": True,
        "updated_at": _now(),
    }
    if not project.get("share_token"):
        import secrets
        patch["share_token"] = secrets.token_urlsafe(24)
    if body is not None and body.title_override is not None:
        patch["share_title_override"] = body.title_override.strip() or None
    await db.projects.update_one({"id": project_id}, {"$set": patch})
    updated = await db.projects.find_one({"id": project_id}, {"_id": 0})
    return _share_payload(updated)


@router.patch("/projects/{project_id}/share")
async def update_share(project_id: str, body: ShareUpdate, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    patch = {"updated_at": _now()}
    if body.title_override is not None:
        patch["share_title_override"] = body.title_override.strip() or None
    await db.projects.update_one({"id": project_id}, {"$set": patch})
    updated = await db.projects.find_one({"id": project_id}, {"_id": 0})
    return _share_payload(updated)


@router.delete("/projects/{project_id}/share")
async def disable_share(project_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    await db.projects.update_one(
        {"id": project_id},
        {"$set": {"share_enabled": False, "updated_at": _now()}},
    )
    updated = await db.projects.find_one({"id": project_id}, {"_id": 0})
    return _share_payload(updated)


@router.post("/projects/{project_id}/share/regenerate")
async def regenerate_share_token(project_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    import secrets
    patch = {
        "share_token": secrets.token_urlsafe(24),
        "share_view_count": 0,
        "share_last_viewed_at": None,
        "updated_at": _now(),
    }
    await db.projects.update_one({"id": project_id}, {"$set": patch})
    updated = await db.projects.find_one({"id": project_id}, {"_id": 0})
    return _share_payload(updated)


@router.get("/public/share/{token}")
async def public_share(token: str):
    """Read-only public view of a shared project. No auth required."""
    if not token or len(token) < 8:
        raise HTTPException(status_code=404, detail="Share link not found")
    db = get_db()
    project = await db.projects.find_one({"share_token": token, "share_enabled": True}, {"_id": 0})
    if not project:
        raise HTTPException(status_code=404, detail="Share link not found or disabled")
    if project.get("status") not in SHAREABLE_STATUSES:
        raise HTTPException(status_code=404, detail="Project is no longer shareable")

    metadata = await db.metadata_packages.find_one({"project_id": project["id"]}, {"_id": 0})
    thumbnails = await db.assets.find(
        {"project_id": project["id"], "asset_type": "thumbnail_concept"}, {"_id": 0}
    ).to_list(10)
    # Selected generated thumbnail (if any)
    selected_thumb = None
    if project.get("selected_thumbnail_asset_id"):
        selected_thumb = await db.assets.find_one(
            {"id": project["selected_thumbnail_asset_id"], "project_id": project["id"]},
            {"_id": 0},
        )

    # Selected full-script voiceover (if any)
    selected_voice = None
    if project.get("selected_voiceover_asset_id"):
        selected_voice = await db.assets.find_one(
            {"id": project["selected_voiceover_asset_id"], "project_id": project["id"], "asset_type": "voiceover_audio"},
            {"_id": 0},
        )

    # Latest completed render job (final video)
    final_render = await db.render_jobs.find_one(
        {"project_id": project["id"], "status": {"$in": list(render_service.COMPLETED_RENDER_STATUS_VALUES)}, "output_url": {"$ne": None}},
        {"_id": 0},
        sort=[("completed_at", -1)],
    )
    final_render_payload = (
        _render_job_payload(final_render)
        if render_service.has_visual_release_evidence(final_render) else None
    )

    # Increment view count and update last viewed
    await db.projects.update_one(
        {"id": project["id"]},
        {"$inc": {"share_view_count": 1}, "$set": {"share_last_viewed_at": _now()}},
    )

    display_title = (
        project.get("share_title_override")
        or (metadata or {}).get("selected_title")
        or project["name"]
    )

    # White-label branding: fetch owner's provider_settings for customizable brand
    branding = None
    try:
        owner_settings = await db.provider_settings.find_one({"user_id": project["user_id"]}, {"_id": 0})
        if owner_settings:
            branding = {
                "brand_name": owner_settings.get("brand_name"),
                "brand_logo_url": owner_settings.get("brand_logo_url"),
                "brand_color": owner_settings.get("brand_color"),
                "white_label_enabled": bool(owner_settings.get("white_label_enabled")),
                "custom_domain": owner_settings.get("custom_domain"),
            }
            # If white_label not enabled, null out brand to use default FacelessForge
            if not branding["white_label_enabled"]:
                branding = {"brand_name": None, "white_label_enabled": False}
    except Exception:
        branding = None

    # Read-only, scrub private fields
    return {
        "display_title": display_title,
        "project_name": project["name"],
        "niche": project["niche"],
        "status": project["status"],
        "quality_score": int(project.get("quality_score") or 0),
        "metadata": {
            "selected_title": (metadata or {}).get("selected_title"),
            "description": (metadata or {}).get("description"),
            "tags": (metadata or {}).get("tags") or [],
            "hashtags": (metadata or {}).get("hashtags") or [],
            "chapters": (metadata or {}).get("chapters") or [],
            "pinned_comment": (metadata or {}).get("pinned_comment"),
        } if metadata else None,
        "thumbnails": [
            {"name": t.get("name"), "brief": t.get("brief")}
            for t in thumbnails if t.get("brief")
        ],
        "selected_thumbnail_url": resolve_asset_url(selected_thumb) if selected_thumb else None,
        "selected_voiceover": ({
            "preview_url": resolve_asset_url(selected_voice),
            "duration": selected_voice.get("duration"),
            "voice_style": selected_voice.get("voice_style"),
        } if selected_voice else None),
        "final_video": ({
            "url": final_render_payload.get("output_url"),
            "duration": final_render.get("duration"),
            **_output_frame(project, final_render),
            "download_url": final_render_payload.get("output_url"),
            "gcs_mirror": final_render_payload.get("output_url"),
            "r2_mirror": final_render_payload.get("output_url"),
        } if final_render_payload else None),
        "posting_guidance": {
            "youtube_title": (metadata or {}).get("selected_title"),
            "description": (metadata or {}).get("description"),
            "tags": (metadata or {}).get("tags") or [],
            "hashtags": (metadata or {}).get("hashtags") or [],
            "steps": [
                "Upload MP4 native — don't re-encode (1080p 30fps H.264/AAC)",
                "Title: Copy YouTube title from share page (<70 chars)",
                "Description: Paste full description + add your company.com link first line",
                "Tags: Copy tags block; add niche hashtag",
                "Thumbnail: Download selected thumbnail as custom thumbnail 1280x720",
                "Scheduling: Post 10am-2pm local, add chapters, pin comment",
                "Shorts/Reels: Crop center 1080x1920 if vertical needed",
            ],
            "cta": "Need help? Reply — support@ethinx.solutions — ABN 60 578 933 517",
        },
        "download": ({
            "mp4": final_render_payload.get("output_url"),
            "gcs_mirror": final_render_payload.get("output_url"),
            "r2_url": final_render_payload.get("output_url"),
            "filename": f"{(project.get('name') or 'facelessforge').replace(' ', '_')}.mp4",
        } if final_render_payload else None),
        "shared_at": project.get("updated_at").isoformat()
            if isinstance(project.get("updated_at"), datetime) else project.get("updated_at"),
        "branding": branding,
        "abn": "EthinX Solutions ABN 60 578 933 517",
    }


# ── Email: Your video IS ready — {FirstName} {company.com} ──

@router.get("/projects/{project_id}/email/preview")
async def email_preview(project_id: str, user=Depends(get_current_user)):
    """Preview the Your video IS ready cold email for a project (no send)."""
    from ..email import render_video_ready_email, get_email_service_status
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user)
    final = await db.render_jobs.find_one(
        {"project_id": project_id, "status": {"$in": list(render_service.COMPLETED_RENDER_STATUS_VALUES)}, "output_url": {"$ne": None}},
        {"_id": 0},
        sort=[("completed_at", -1)],
    )
    if not render_service.has_visual_release_evidence(final):
        raise HTTPException(status_code=409, detail="Visual QA has not cleared the render.")
    mp4_url = resolve_delivery_url(final) or f"/api/projects/{project_id}/download"
    share_url = None
    if project.get("share_enabled") and project.get("share_token"):
        base = os.environ.get("FRONTEND_URL", "https://facelessforge.ethinx.solutions").rstrip("/")
        share_url = f"{base}/s/{project['share_token']}"
    preview = render_video_ready_email(user=user, project=project, mp4_url=mp4_url, share_url=share_url)
    return {
        "service": get_email_service_status(),
        "project_id": project_id,
        "mp4_url": mp4_url,
        "share_url": share_url,
        "gcs_mirror": mp4_url,
        "download": mp4_url,
        "email": preview,
        "posting_guidance": preview["text"].split("POSTING GUIDANCE")[1][:1200] if "POSTING GUIDANCE" in preview["text"] else None,
    }


@router.post("/projects/{project_id}/email/send")
async def email_send(project_id: str, user=Depends(get_current_user)):
    """Send Your video IS ready email to project owner (owner or admin). Triggers actual send/log."""
    from ..email import send_video_ready_email
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=False)
    final = await db.render_jobs.find_one(
        {"project_id": project_id, "status": {"$in": list(render_service.COMPLETED_RENDER_STATUS_VALUES)}, "output_url": {"$ne": None}},
        {"_id": 0},
        sort=[("completed_at", -1)],
    )
    if not render_service.has_visual_release_evidence(final):
        raise HTTPException(status_code=409, detail="Visual QA has not cleared the render.")
    mp4_url = resolve_delivery_url(final)
    if not mp4_url:
        raise HTTPException(status_code=400, detail="No completed render — MP4 not ready yet")
    owner = await db.users.find_one({"id": project["user_id"]}, {"_id": 0})
    if not owner:
        raise HTTPException(status_code=404, detail="Project owner not found")
    share_url = None
    if project.get("share_enabled") and project.get("share_token"):
        base = os.environ.get("FRONTEND_URL", "https://facelessforge.ethinx.solutions").rstrip("/")
        share_url = f"{base}/s/{project['share_token']}"
    result = await send_video_ready_email(user=owner, project=project, mp4_url=mp4_url, share_url=share_url)
    return result


@router.get("/projects/{project_id}/download")
async def download_redirect(project_id: str, user=Depends(get_current_user)):
    """Redirect to MP4 download (R2/GCS mirror)."""
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user)
    final = await db.render_jobs.find_one(
        {"project_id": project_id, "status": {"$in": list(render_service.COMPLETED_RENDER_STATUS_VALUES)}},
        {"_id": 0},
        sort=[("completed_at", -1)],
    )
    if not final:
        raise HTTPException(status_code=404, detail="No completed render for download")
    delivery_url = resolve_delivery_url(final)
    if not delivery_url:
        raise HTTPException(status_code=404, detail="Render artifact is unavailable")
    return RedirectResponse(url=delivery_url, status_code=302)


@router.get("/email/status")
async def email_status(user=Depends(get_current_user)):
    """Email service config check (any authenticated user)."""
    from ..email import get_email_service_status
    return get_email_service_status()

@router.post("/projects/auto-generate")
async def auto_generate_project(request: Request, user=Depends(get_current_user)):
    """Auto-generate from queue - picks next topic, creates project, generates script/scenes, attaches assets, renders.
    Spec: FacelessForge Auto Button https://facelessforge.ethinx.solutions/api/projects/auto-generate
    Idempotent, thread-capped, BullMQ+Redis style via semaphore, pins versions, health /api/health.
    """
    ensure_operator(user)
    from app.workers.forge_loop import run_forge_once
    try:
        body = {}
        try:
            body = await request.json()
        except Exception:
            body = {}
        result = await run_forge_once(user_id=user["id"])
        return {"status": "ok", "project_id": result.get("project_id"), "youtube_url": result.get("youtube_url"), "result": result}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)[:800])
@router.post("/auto-generate")
async def auto_generate_alias(request: Request, user=Depends(get_current_user)):
    ensure_operator(user)
    from app.workers.forge_loop import run_forge_once
    try:
        result = await run_forge_once(user_id=user["id"])
        return {"status": "ok", "project_id": result.get("project_id"), "result": result}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)[:800])


@router.get("/projects/{project_id}/receipt")
async def get_production_receipt(project_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user)
    job = await db.render_jobs.find_one({"project_id": project_id, "status": {"$in": list(render_service.COMPLETED_RENDER_STATUS_VALUES)}}, {"_id": 0}, sort=[("completed_at", -1)])
    if not job:
        raise HTTPException(status_code=404, detail="No completed render")
    script = await db.scripts.find_one({"project_id": project_id}, {"_id": 0})
    # Real credits: DeepSeek $0.01 + Pexels $0 + ElevenLabs chars/1000*0.10 + R2 0.072GB*0.023=0.001656
    chars = len((script or {}).get("full_script", "") or "")
    elevenlabs_cost = round(chars / 1000 * 0.10, 4)
    deepseek_cost = 0.01
    storage_cost = round(0.072 * 0.023, 4)  # 72MB avg render * R2 $0.023/GB
    pexels_cost = 0.0
    total_real = round(deepseek_cost + elevenlabs_cost + storage_cost, 4)
    turnaround = int((job.get("completed_at") - job.get("started_at")).total_seconds()) if job.get("completed_at") and job.get("started_at") else int(job.get("duration") or 0)
    human_minutes = max(1, round(turnaround / 60 * 0.2))
    return {
        "turnaround_seconds": turnaround,
        "human_minutes": human_minutes,
        "rework_reserve": 2,
        "fully_loaded_cost": round(total_real + 0.05, 2),
        "variable_cost": {"deepseek": deepseek_cost, "elevenlabs": elevenlabs_cost, "pexels": pexels_cost, "ffmpeg": 0, "storage": storage_cost},
        "total": total_real,
        "job_id": job["id"],
    }


# === v6.2 Release Contract ===
from app.qa import run_checks as qa_run_checks
from app.release_manifest import build_manifest
import hashlib
import json as _json

@router.get("/projects/{project_id}/release/manifest")
async def get_release_manifest(project_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user)
    m = await db.release_manifests.find_one({"project_id": project_id}, {"_id": 0}, sort=[("created_at", -1)])
    if not m:
        raise HTTPException(status_code=404, detail="No manifest — render not completed")
    return m

@router.get("/projects/{project_id}/qa/report")
async def get_qa_report(project_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user)
    r = await db.qa_reports.find_one({"project_id": project_id}, {"_id": 0}, sort=[("created_at", -1)])
    if not r:
        raise HTTPException(status_code=404, detail="No QA report")
    return r

@router.post("/projects/{project_id}/approve")
async def approve_release(project_id: str, body: dict = Body(...), user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    job_id = body.get("job_id")
    if not job_id:
        raise HTTPException(status_code=400, detail="job_id required")
    job = await db.render_jobs.find_one({"id": job_id, "project_id": project_id}, {"_id": 0})
    if not job or not job.get("output_url"):
        raise HTTPException(status_code=404, detail="Job not found or not completed")
    # Must have watched entire video — check watch event
    watch = await db.watch_events.find_one({"project_id": project_id, "job_id": job_id, "user_id": user["id"], "completed": True})
    if not watch:
        raise HTTPException(status_code=400, detail="Must watch entire video before approving (log watch event)")
    manifest = await db.release_manifests.find_one({"project_id": project_id, "job_id": job_id}, {"_id": 0})
    if not manifest:
        raise HTTPException(status_code=404, detail="No manifest for this job")
    # Hash current manifest
    mh = hashlib.sha256(_json.dumps(manifest, sort_keys=True).encode()).hexdigest()
    vh = manifest.get("video_hash", "")
    # Store approval with exact hashes
    await db.approvals.update_one({"project_id": project_id}, {"$set": {"project_id": project_id, "job_id": job_id, "video_hash": vh, "manifest_hash": mh, "approver_id": user["id"], "approval_time": _now()}}, upsert=True)
    return {"ok": True, "video_hash": vh, "manifest_hash": mh}

@router.post("/projects/{project_id}/watch")
async def log_watch(project_id: str, body: dict = Body(...), user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user)
    await db.watch_events.insert_one({"project_id": project_id, "job_id": body.get("job_id"), "user_id": user["id"], "currentTime": body.get("currentTime", 0), "duration": body.get("duration", 0), "completed": bool(body.get("completed")), "created_at": _now()})
    return {"ok": True}

@router.get("/projects/{project_id}/rights")
async def get_rights(project_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user)
    items = await db.rights_registry.find({"project_id": project_id}, {"_id": 0}).to_list(100)
    return items

@router.post("/projects/{project_id}/rights")
async def add_right(project_id: str, body: dict = Body(...), user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    body["project_id"] = project_id
    body["created_at"] = _now().isoformat()
    await db.rights_registry.insert_one(body)
    return {"ok": True}

@router.get("/projects/{project_id}/disclosure")
async def get_disclosure(project_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user)
    m = await db.release_manifests.find_one({"project_id": project_id}, {"_id": 0}, sort=[("created_at", -1)])
    return m.get("disclosure_decision") if m else {"contains_synthetic_media": True, "is_altered": False, "rationale": "ElevenLabs voice is synthetic"}

@router.post("/projects/{project_id}/disclosure")
async def set_disclosure(project_id: str, body: dict = Body(...), user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    await db.projects.update_one({"id": project_id}, {"$set": {"disclosure_decision": body, "updated_at": _now()}})
    return {"ok": True, "disclosure": body}

@router.post("/projects/{project_id}/intake")
async def post_intake(project_id: str, body: dict = Body(...), user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    # Validate no shell, no internal URLs
    import re, shlex
    text = _json.dumps(body)
    if "shell=True" in text or "169.254" in text or "127.0.0.1" in text:
        raise HTTPException(status_code=400, detail="Blocked: possible injection or internal URL")
    body["project_id"] = project_id
    body["tenant_id"] = user["id"]
    body["version"] = body.get("version", 1)
    body["created_at"] = _now().isoformat()
    await db.intake_packets.insert_one(body)
    return {"ok": True}

@router.get("/projects/{project_id}/claims")
async def get_claims(project_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user)
    items = await db.claim_ledger.find({"project_id": project_id}, {"_id": 0}).to_list(100)
    return items

@router.post("/projects/{project_id}/claims")
async def post_claim(project_id: str, body: dict = Body(...), user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    body["project_id"] = project_id
    body["created_at"] = _now().isoformat()
    await db.claim_ledger.insert_one(body)
    return {"ok": True}

@router.post("/projects/{project_id}/publish-intent")
async def create_publish_intent(project_id: str, body: dict = Body(...), user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user, write=True)
    channel_id = body.get("channel_id") or "default"
    release_id = body.get("release_id") or project_id
    # Unique index
    try:
        await db.publish_intents.create_index([("release_id", 1), ("channel_id", 1)], unique=True)
    except: pass
    # Check approval valid
    manifest = await db.release_manifests.find_one({"project_id": project_id}, {"_id": 0}, sort=[("created_at", -1)])
    approval = await db.approvals.find_one({"project_id": project_id}, {"_id": 0})
    if not manifest or not approval or manifest.get("video_hash") != approval.get("video_hash"):
        raise HTTPException(status_code=400, detail="Publish blocked: no valid approval for current video_hash/manifest_hash")
    job = await db.render_jobs.find_one(
        {"id": manifest.get("job_id"), "project_id": project_id}, {"_id": 0},
    )
    require_publishable_render(job)
    # Check QA
    qa = await db.qa_reports.find_one({"project_id": project_id, "job_id": job["id"]}, {"_id": 0}, sort=[("created_at", -1)])
    if qa and qa.get("blocked"):
        raise HTTPException(status_code=400, detail=f"Publish blocked: QA blocked {qa['blocked']}")
    try:
        doc = {"release_id": release_id, "channel_id": channel_id, "project_id": project_id, "job_id": manifest.get("job_id"), "status": "pending", "created_at": _now().isoformat()}
        await db.publish_intents.insert_one(doc)
    except Exception as e:
        if "duplicate" in str(e).lower():
            raise HTTPException(status_code=409, detail="Publish intent already exists for this release+channel")
        raise
    return {"ok": True, "intent": doc}

@router.post("/projects/{project_id}/release-stale-lock")
async def release_stale_project_lock(project_id: str, user=Depends(get_current_user)):
    """Operator recovery endpoint to clear a stuck auto-attach lease or stale commit barrier."""
    ensure_operator(user)
    db = get_db()
    outcome = await project_lease.force_release_stale_asset_lock(db, project_id)
    if outcome.get("reason") == "project_not_found":
        raise HTTPException(status_code=404, detail="Project not found")
    if outcome.get("reason") == "lock_still_active":
        raise HTTPException(status_code=409, detail="Asset lock is still active and below stale recovery threshold")
    return {"ok": True, **outcome}


@router.get("/projects/{project_id}/compliance/checklist")
async def get_compliance_checklist(project_id: str, user=Depends(get_current_user)):
    db = get_db()
    project = await db.projects.find_one({"id": project_id}, {"_id": 0})
    _ensure_project_access(project, user)
    # Return static checklist per Research p11
    return {
        "mandatory": ["acceptable subject/conduct", "truthful metadata", "audience classification", "AI/sponsorship disclosures", "no artificial engagement"],
        "monetization_risk": ["original editorial contribution", "meaningful distinction", "coherent story", "no unsupported expert persona", "copyright permission"],
        "rights": ["every asset permitted use", "voice/likeness consent", "commercial terms"],
        "technical": ["exact master passes QA G", "subtitle sidecars + thumbnail approved", "no draft watermark"],
        "human": ["approver watched entire video", "checked packaging", "selected destination/visibility/schedule"],
        "publishing": ["correct channel authorized", "credentials valid", "quotas: 100 videos.insert, 100 search.list, caption 400, thumbnail 50"],
    }
