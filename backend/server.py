from fastapi import FastAPI, Depends
from app.auth import get_current_user
from app.publishing_access import ensure_operator
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.routing import Match
from contextlib import asynccontextmanager
# Production observability: surface module INFO logs (render progress, Pexels
# query strings, LLM fallback decisions) to stderr/docker logs.  Without this,
# the root logger stays at WARNING and critical debugging context is dropped.
import logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
scheduler_logger = logging.getLogger("facelessforge.scheduler")
# ``app.routes`` is the canonical API router package.  Importing the small
# compatibility ``fix_router`` here silently omitted authentication (and most
# of the API) from the deployed application.
from app.routes import router as api_router
from app.billing_secure import router as billing_router
import os
# Revenue unblock - Invite bypass for agency sales (FORGE)
DISABLE_GOOGLE_OAUTH = os.getenv("DISABLE_GOOGLE_OAUTH", "false").lower() == "true"
ALLOW_INVITE_BYPASS = os.getenv("ALLOW_INVITE_BYPASS", "false").lower() == "true"
INVITE_CODE = os.getenv("INVITE_CODE", "FORGE")
if DISABLE_GOOGLE_OAUTH or ALLOW_INVITE_BYPASS:
    print(f"Invite bypass active: DISABLE_GOOGLE_OAUTH={DISABLE_GOOGLE_OAUTH} INVITE_CODE={INVITE_CODE}")

@asynccontextmanager
async def lifespan(app: FastAPI):
    # startup
    try:
        from app.db import init_db, ensure_indexes
        init_db()
        await ensure_indexes()
        # ensure forge collections
        from app.db import get_db
        db = get_db()
        await db.forge_runs.create_index("created_at")
        await db.forge_runs.create_index("project_id")
        await db.niches.create_index("name", unique=True)
    except Exception as e:
        print(f"startup indexes failed: {e}")
    # scheduler
    try:
        import os as _os
        if _os.getenv("FORGE_SCHEDULER_ENABLED", "true").lower() not in ("1", "true"):
            scheduler_logger.info(
                "scheduler: startup skipped — FORGE_SCHEDULER_ENABLED=false "
                "(no scheduler, no job registered)"
            )
        else:
            from app.workers.forge_loop import restore_scheduler_setting, ensure_niches
            await ensure_niches()
            await restore_scheduler_setting()
    except Exception as e:
        scheduler_logger.warning("scheduler: startup failed: %s", e)
    # recover orphaned render jobs from crashes/restarts
    try:
        from app.render import recover_stale_jobs
        recovered = await recover_stale_jobs()
        print(f"render stale-job recovery: {recovered} recovered")
    except Exception as e:
        print(f"render stale-job recovery failed: {e}")
    yield
    # shutdown
    try:
        from app.workers.forge_loop import get_scheduler
        s = get_scheduler()
        if s:
            s.shutdown(wait=False)
    except Exception:
        pass
    try:
        from app.db import close_db
        close_db()
    except Exception:
        pass

from fastapi.staticfiles import StaticFiles


class ImmutableStaticFiles(StaticFiles):
    """Content-hashed /static assets can be cached for a year."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if getattr(response, "status_code", None) == 200:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response
from pathlib import Path as _P2
_static_dir = _P2(__file__).parent / "static"
_static_dir.mkdir(parents=True, exist_ok=True)

# In container: /app/backend/server.py -> /app/frontend/build
# Locally: /opt/facelessforge/deploy/backend/server.py -> /opt/facelessforge/deploy/frontend/build
frontend_build = _P2(__file__).parent.parent / "frontend" / "build"

app = FastAPI(title="FacelessForge Production", version="5.0", docs_url="/api/docs", redoc_url="/api/redoc", lifespan=lifespan)
# Static mount for /api/static/* - must be before routers
app.mount("/api/static", StaticFiles(directory=str(_static_dir)), name="static")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://ethinx.solutions","https://facelessforge.ethinx.solutions","https://www.ethinx.solutions"],
    allow_credentials=True, allow_methods=["*"], allow_headers=["*"],
)

try:
    from app.compliance import ComplianceGuard
    app.add_middleware(ComplianceGuard)
except ImportError:
    pass

app.include_router(api_router)
app.include_router(billing_router)
from app.billing_dodo import router as dodo_router
app.include_router(dodo_router)


def _partial_route_methods(route, scope) -> set[str]:
    """Find allowed methods inside FastAPI's included-router wrappers."""
    included_router = getattr(route, "original_router", None)
    methods = set() if included_router is not None else set(getattr(route, "methods", set()) or set())
    if included_router is not None:
        for child in included_router.routes:
            match, _ = child.matches(scope)
            if match in (Match.FULL, Match.PARTIAL):
                methods.update(_partial_route_methods(child, scope))
    return methods


@app.middleware("http")
async def reserve_api_namespace(request, call_next):
    """Do not allow the React catch-all route to consume API requests.

    A matching API path with the wrong method remains a JSON 405.  An unknown
    API path is a JSON 404.  CORS preflights pass to CORSMiddleware unchanged.
    """
    if request.url.path.startswith("/api/") and request.method != "OPTIONS":
        allowed_methods: set[str] = set()
        for route in app.router.routes:
            # The React fallback is deliberately broad, but it is not an API
            # route and must not turn API failures into HTML responses.
            if getattr(route, "path", None) == "/{full_path:path}":
                continue
            match, _ = route.matches(request.scope)
            if match is Match.FULL:
                return await call_next(request)
            if match is Match.PARTIAL:
                allowed_methods.update(_partial_route_methods(route, request.scope))
        if allowed_methods:
            return JSONResponse(
                status_code=405,
                content={"detail": "Method Not Allowed"},
                headers={"Allow": ", ".join(sorted(allowed_methods))},
            )
        return JSONResponse(status_code=404, content={"detail": "Not Found"})
    return await call_next(request)


@app.middleware("http")
async def public_security_headers(request, call_next):
    """Headers for the public site. No script policy, so the app keeps working."""
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Content-Security-Policy", "frame-ancestors 'self'")
    forwarded = request.headers.get("x-forwarded-proto", request.url.scheme)
    if forwarded == "https":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    return response
# External render API (pipeline)
try:
    from app.external_api import router as external_router
    app.include_router(external_router, prefix="/api")
    print("External API mounted at /api/external")
except Exception as e:
    print(f"External API mount failed: {e}")
# YouTube + Forge Loop
try:
    from app.routes.youtube import router as youtube_router
    app.include_router(youtube_router)
    print("YouTube mounted")
except Exception as e:
    print(f"YouTube mount failed: {e}")
try:
    from app.routes.youtube_oauth import router as youtube_oauth_router
    app.include_router(youtube_oauth_router)
    print("YouTube OAuth (per-tenant) mounted")
except Exception as e:
    print(f"YouTube OAuth mount failed: {e}")
try:
    from app.routes.longform import router as longform_router
    app.include_router(longform_router)
    print("Longform mounted")
except Exception as e:
    print(f"Longform mount failed: {e}")
try:
    from app.workers.forge_loop import forge_router, topics_router
    app.include_router(forge_router)
    app.include_router(topics_router)
    print("Forge loop mounted")
except Exception as e:
    print(f"Forge mount failed: {e}")
try:
    from app.videoforge_proxy import router as vf_router
    app.include_router(vf_router)
    # also mount clip shim if not exists
    from fastapi import APIRouter
    import httpx
    from fastapi import Request
    from fastapi.responses import JSONResponse
    clip_router = APIRouter(prefix="/api/videoforge", tags=["videoforge-clip"])
    @clip_router.post("/clip")
    async def clip_shim(body: dict):
        # shim for spec: POST /api/videoforge/clip {youtube_url, clip to 3 shorts}
        # Shorts clipping is NOT implemented. The previous stub returned fabricated
        # https://www.youtube.com/shorts/mock_... URLs, which is a mock fallback and is
        # forbidden by BOOT.md HARD RULE 3. Fail loudly instead of returning fake clips.
        from fastapi import HTTPException
        url = body.get("youtube_url") or body.get("url") or ""
        raise HTTPException(status_code=501, detail="VideoForge Shorts clipping is not implemented - mock shorts URLs forbidden per BOOT.md HARD RULE 3")
    # avoid duplicate if already exists
    existing = [r.path for r in app.routes]
    if "/api/videoforge/clip" not in existing:
        app.include_router(clip_router)
    print("VideoForge clip shim mounted")
except Exception as e:
    print(f"VF clip shim failed: {e}")

@app.get("/api/health")
def health():
    return {"status":"ok","forge":"active"}

@app.get("/healthz")
def healthz():
    return {"status":"ok"}

@app.get("/api/health/detailed")
def health_detailed():
    import os, shutil, time
    from pathlib import Path
    now = time.time()
    # ollama
    ollama_status = {"reachable": False, "models": [], "latency_ms": None}
    try:
        import httpx
        start = time.time()
        r = httpx.get("http://localhost:11434/api/tags", timeout=3.0)
        if r.status_code == 200:
            data = r.json()
            models = [m.get("name") for m in data.get("models", [])]
            ollama_status = {"reachable": True, "models": models, "latency_ms": int((time.time()-start)*1000)}
        else:
            ollama_status = {"reachable": False, "status_code": r.status_code, "latency_ms": int((time.time()-start)*1000)}
    except Exception as e:
        ollama_status = {"reachable": False, "error": type(e).__name__}
    # elevenlabs / pexels presence (no secret leak)
    elevenlabs_present = bool((os.getenv("ELEVENLABS_API_KEY") or "").strip() and len((os.getenv("ELEVENLABS_API_KEY") or "").strip()) > 10)
    pexels_present = bool((os.getenv("PEXELS_API_KEY") or "").strip() and len((os.getenv("PEXELS_API_KEY") or "").strip()) > 10)
    elevenlabs_voice = bool((os.getenv("ELEVENLABS_VOICE_ID") or "").strip())
    # R2 reachable (head bucket)
    r2_status = {"reachable": False}
    try:
        import boto3
        from app.storage import resolve_storage_credentials, s3_client_config
        endpoint = os.getenv("STORAGE_ENDPOINT_URL") or os.getenv("STORAGE_ENDPOINT") or ""
        bucket = os.getenv("STORAGE_BUCKET") or ""
        key, secret, _cred_source = resolve_storage_credentials()
        if endpoint and bucket and key and secret:
            client = boto3.client("s3", endpoint_url=endpoint, aws_access_key_id=key, aws_secret_access_key=secret, region_name=os.getenv("STORAGE_REGION","auto"), config=s3_client_config(endpoint, connect_timeout=3, read_timeout=3))
            client.head_bucket(Bucket=bucket)
            r2_status = {"reachable": True, "bucket": bucket, "endpoint": endpoint}
        else:
            r2_status = {"reachable": False, "error": "config_missing"}
    except Exception as e:
        r2_status = {"reachable": False, "error": type(e).__name__}
    # redis
    redis_status = {"reachable": False}
    try:
        import redis
        r = redis.Redis(host=os.getenv("REDIS_HOST","localhost"), port=int(os.getenv("REDIS_PORT","6379")), db=0, socket_connect_timeout=2, decode_responses=True)
        pong = r.ping()
        info = r.info("server") if pong else {}
        redis_status = {"reachable": bool(pong), "version": info.get("redis_version") if isinstance(info, dict) else None}
    except Exception as e:
        redis_status = {"reachable": False, "error": type(e).__name__}
    # disk
    disk = {}
    try:
        total, used, free = shutil.disk_usage("/")
        disk = {"total_gb": round(total/1024**3,1), "used_gb": round(used/1024**3,1), "free_gb": round(free/1024**3,1), "use_percent": round(used/total*100,1)}
    except Exception as e:
        disk = {"error": type(e).__name__}
    return {
        "status": "ok",
        "timestamp": int(now),
        "forge": "active",
        "checks": {
            "ollama": ollama_status,
            "elevenlabs": {"key_present": elevenlabs_present, "voice_configured": elevenlabs_voice},
            "pexels": {"key_present": pexels_present},
            "r2": r2_status,
            "redis": redis_status,
            "disk": disk,
        },
        "version": "5.0",
    }

try:
 print("Dodo mounted")
except Exception as e:
 print(e)
try:
 from app.workers.autopost import autopost_router
 app.include_router(autopost_router)
 print("Autopost mounted")
except Exception as e:
 print(f"Autopost mount failed {e}")

# Mount FacelessForge UI (React build) at root
_SITE = "https://facelessforge.ethinx.solutions"
_DEFAULT_TITLE = "FacelessForge — Post a faceless video every day, without a camera"
_DEFAULT_DESCRIPTION = (
    "Automated faceless YouTube channel: script, AI voiceover, stock footage, "
    "captions, and a finished video ready to upload — no filming required."
)
_ROUTE_META = {
    "": (_DEFAULT_TITLE, _DEFAULT_DESCRIPTION),
    "pricing": (
        "Pricing — FacelessForge",
        "FacelessForge plans: Basic $29 a month, Pro $85 a month, and Advanced $299 a month. Render costs depend on length, from 6 credits.",
    ),
    "login": ("Log in — FacelessForge", "Log in to FacelessForge."),
    "register": ("Create an account — FacelessForge", "Create a FacelessForge account."),
    "privacy": (
        "Privacy policy — FacelessForge",
        "Privacy policy for FacelessForge, operated by ETHINX Systems in Adelaide, South Australia.",
    ),
    "terms": (
        "Terms of service — FacelessForge",
        "Terms of service for FacelessForge, including billing, refunds, and acceptable use.",
    ),
    "license": (
        "License and attribution — FacelessForge",
        "Stock footage attribution for Pexels, Pixabay, and Unsplash, and the FacelessForge app license.",
    ),
}
_NOT_FOUND_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>Page not found — FacelessForge</title>
<meta name="robots" content="noindex"/>
<style>body{margin:0;background:#0f141f;color:#e2e8f0;font-family:Inter,ui-sans-serif,system-ui,sans-serif}main{max-width:40rem;margin:0 auto;padding:4rem 1.5rem}a{color:#00E5FF}</style>
</head><body><main><h1>This page does not exist.</h1><p>The link may be out of date.</p><p><a href="/">Back to FacelessForge</a></p></main></body></html>"""


def _html_for_route(html: str, full_path: str) -> str:
    import re
    from app.public_files import canonical_url, html_text
    path = (full_path or "").strip("/")
    title, description = _ROUTE_META.get(path, (_DEFAULT_TITLE, _DEFAULT_DESCRIPTION))
    title = html_text(title)
    description = html_text(description)
    canonical = html_text(canonical_url(_SITE, full_path))

    def sub(pattern, value, source):
        return re.sub(pattern, lambda _match: _match.group(1) + value + '"', source, count=1)

    html = re.sub(r"<title>.*?</title>", lambda _match: f"<title>{title}</title>", html, count=1)
    html = sub(r'(<meta name="description" content=")[^"]*"', description, html)
    html = sub(r'(<meta property="og:title" content=")[^"]*"', title, html)
    html = sub(r'(<meta property="og:description" content=")[^"]*"', description, html)
    html = sub(r'(<meta property="og:url" content=")[^"]*"', canonical, html)
    html = sub(r'(<meta name="twitter:title" content=")[^"]*"', title, html)
    html = sub(r'(<meta name="twitter:description" content=")[^"]*"', description, html)
    html = sub(r'(<link rel="canonical" href=")[^"]*"', canonical, html)
    return html


if frontend_build.exists():
    _static_assets = frontend_build / "static"
    if _static_assets.exists():
        app.mount("/static", ImmutableStaticFiles(directory=str(_static_assets)), name="frontend-static")
    _media_assets = frontend_build / "media"
    if _media_assets.exists():
        app.mount("/media", ImmutableStaticFiles(directory=str(_media_assets)), name="frontend-media")

    @app.api_route("/", methods=["GET", "HEAD"])
    @app.api_route("/{full_path:path}", methods=["GET", "HEAD"])
    async def serve_spa(full_path: str = ""):
        from fastapi.responses import FileResponse, HTMLResponse
        from app.public_files import public_file, is_spa_document
        asset = public_file(frontend_build, full_path) if full_path else None
        if asset:
            return FileResponse(asset, headers={"Cache-Control": "public, max-age=86400"})
        if is_spa_document(full_path):
            index = frontend_build / "index.html"
            if index.exists():
                html = _html_for_route(index.read_text(encoding="utf-8"), full_path)
                return HTMLResponse(html, headers={"Cache-Control": "no-cache"})
            return {"message": "FacelessForge UI not built"}
        return HTMLResponse(_NOT_FOUND_HTML, status_code=404, headers={"Cache-Control": "no-cache"})
else:
    @app.get("/")
    def root():
        return {"message": "FacelessForge UI build not found at " + str(frontend_build)}
try:
 from promo_swarm.app import app as promo_app
 # mount promo swarm under /api/promo for unified health
 from fastapi.responses import JSONResponse
 import httpx
 print("Promo swarm available at :8095")
except Exception as e:
 print(f"Promo swarm mount check failed {e}")

# === TEASER FALLBACK PATCH (R2 + local) ===
import pathlib as _pl, os as _os
from fastapi.responses import FileResponse, JSONResponse
import subprocess as _sp, shutil as _sh

_TEASER_TMP = _pl.Path("/tmp")
_TEASER_DIR = _pl.Path("/app/teasers")
_TEASER_DIR.mkdir(parents=True, exist_ok=True)
# also check local 8081's own /tmp and /app/teasers equivalent for container? Use both
_R2_BUCKET_PATCH = _os.getenv("STORAGE_BUCKET","facelessforge-prod")
_R2_ENDPOINT_PATCH = _os.getenv("STORAGE_ENDPOINT_URL") or _os.getenv("STORAGE_ENDPOINT","https://9d1310958fd8b19bb31d13f6ebe66581.r2.cloudflarestorage.com")
def _r2_client_patch():
    try:
        import boto3
        from app.storage import resolve_storage_credentials, s3_client_config
        _key, _secret, _src = resolve_storage_credentials()
        if not _key or not _secret:
            return None
        return boto3.client("s3", endpoint_url=_R2_ENDPOINT_PATCH, aws_access_key_id=_key, aws_secret_access_key=_secret, region_name="auto", config=s3_client_config(_R2_ENDPOINT_PATCH))
    except: return None

@app.api_route("/teasers/{jobId}.mp4", methods=["GET","HEAD"])
async def serve_teaser_8081(jobId: str):
    clean = jobId.replace(".mp4","").strip()
    if ".." in clean or "/" in clean: return JSONResponse({"detail":"invalid"}, status_code=400)
    cands = [_TEASER_TMP/f"{clean}.mp4", _TEASER_DIR/f"{clean}.mp4", _pl.Path(f"/tmp/{clean}.mp4"), _pl.Path(f"/app/teasers/{clean}.mp4"), _pl.Path(f"/opt/facelessforge/deploy/backend/static/renders/{clean}.mp4")]
    for p in cands:
        if p.exists() and p.is_file() and p.stat().st_size>0:
            return FileResponse(str(p), media_type="video/mp4", filename=f"{clean}.mp4", headers={"Cache-Control":"public, max-age=3600"})
    # try R2
    try:
        c=_r2_client_patch()
        if c:
            tmp=_TEASER_TMP/f"{clean}.mp4"
            try:
                c.download_file(_R2_BUCKET_PATCH, f"teasers/{clean}.mp4", str(tmp))
                if tmp.exists() and tmp.stat().st_size>0:
                    try: _sh.copy2(tmp, _TEASER_DIR/f"{clean}.mp4")
                    except: pass
                    return FileResponse(str(tmp), media_type="video/mp4")
            except: pass
            try:
                obj=c.get_object(Bucket=_R2_BUCKET_PATCH, Key=f"teasers/{clean}.mp4")
                body=obj['Body'].read()
                tmp.write_bytes(body)
                return FileResponse(str(tmp), media_type="video/mp4")
            except: pass
    except: pass
    return JSONResponse({"detail":"not found","jobId":clean}, status_code=404)

@app.get("/debug/files")
def debug_files_8081(user=Depends(get_current_user)):
    ensure_operator(user)
    import datetime, pathlib
    locals=[]
    for p in [_TEASER_TMP, _TEASER_DIR]:
        if p.exists():
            for f in p.glob("*.mp4"):
                try: locals.append({"path":str(f),"size":f.stat().st_size})
                except: pass
    r2=[]
    err=None
    try:
        c=_r2_client_patch()
        if c:
            r=c.list_objects_v2(Bucket=_R2_BUCKET_PATCH, Prefix="teasers/", MaxKeys=5)
            for o in r.get("Contents",[]): r2.append({"Key":o["Key"],"Size":o["Size"]})
    except Exception as e: err=str(e)
    return {"local_files":locals,"r2_files":r2,"r2_error":err}
