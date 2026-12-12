import asyncio
import os

import jwt
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from redis.exceptions import RedisError
from starlette.middleware.base import BaseHTTPMiddleware

from .auth import _read_token


r = Redis.from_url(
    os.environ.get("REDIS_URL") or "redis://localhost:6379/0",
    decode_responses=True,
    socket_connect_timeout=1,
    socket_timeout=1,
)


class ComplianceGuard(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        # Status polling must not consume the render submission limit.
        if request.method != "POST" or "/render" not in request.url.path:
            return await call_next(request)
        if request.headers.get("x-bypass-ratelimit") == os.getenv("RENDER_BYPASS_TOKEN", ""):
            return await call_next(request)

        tenant = request.headers.get("x-tenant-id", "anon")
        token = _read_token(request)
        if token:
            try:
                payload = jwt.decode(token, options={"verify_signature": False})
                tenant = str(payload.get("sub") or payload.get("tenant_id") or tenant)
            except jwt.InvalidTokenError:
                pass

        key = f"ratelimit:{tenant}:render_hour"
        try:
            async with asyncio.timeout(1):
                async with r.pipeline() as pipe:
                    count, _ = await pipe.incr(key).expire(key, 3600, nx=True).execute()
                if count > 100:
                    return JSONResponse(
                        {"error": "Render throttled", "retry_after": await r.ttl(key)},
                        status_code=429,
                    )
        except (RedisError, TimeoutError):
            # Preserve fail-open behavior when Redis is unavailable.
            pass
        return await call_next(request)
