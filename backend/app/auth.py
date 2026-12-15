"""Authentication utilities: password hashing, JWT, current-user dependency."""
import os
from datetime import datetime, timezone, timedelta
from typing import Optional

import bcrypt
import jwt
from fastapi import HTTPException, Request, Depends

JWT_ALGORITHM = "HS256"
ACCESS_TTL_MINUTES = 60  # 1 hour; the 7-day refresh cookie rotates silently (frontend auto-refreshes on 401)
REFRESH_TTL_DAYS = 7


def hash_password(password: str) -> str:
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except Exception:
        return False


def _secret() -> str:
    return os.environ["JWT_SECRET"]


def create_access_token(user_id: str, email: str, role: str, token_version: int = 0) -> str:
    payload = {
        "sub": user_id,
        "email": email,
        "role": role,
        "tv": int(token_version or 0),
        "exp": datetime.now(timezone.utc) + timedelta(minutes=ACCESS_TTL_MINUTES),
        "type": "access",
    }
    return jwt.encode(payload, _secret(), algorithm=JWT_ALGORITHM)


def create_refresh_token(user_id: str, token_version: int = 0) -> str:
    import uuid as _uuid
    payload = {
        "sub": user_id,
        "tv": int(token_version or 0),
        "jti": _uuid.uuid4().hex,
        "exp": datetime.now(timezone.utc) + timedelta(days=REFRESH_TTL_DAYS),
        "type": "refresh",
    }
    return jwt.encode(payload, _secret(), algorithm=JWT_ALGORITHM)


def verify_refresh_payload(token: Optional[str]) -> Optional[dict]:
    """Return the full payload for a valid refresh token, else None."""
    if not token:
        return None
    try:
        payload = jwt.decode(token, _secret(), algorithms=[JWT_ALGORITHM])
    except jwt.InvalidTokenError:
        return None
    if payload.get("type") != "refresh":
        return None
    return payload


def verify_refresh_token(token: Optional[str]) -> Optional[str]:
    """Return the user_id for a valid refresh token, else None."""
    payload = verify_refresh_payload(token)
    return payload.get("sub") if payload else None


def set_auth_cookies(response, access_token: str, refresh_token: str, request: Optional[Request] = None) -> None:
    dev_mode = os.environ.get("DEV_MODE", "false").lower() in ("1", "true", "yes")
    # In production (cross-origin HTTPS), cookies need SameSite=None + Secure.
    # In dev (same-origin HTTP), SameSite=Lax + Secure=False.
    # When the request is available, derive the flags from the actual scheme so
    # the app works on HTTP deployments without manual DEV_MODE toggles.
    if request is not None:
        proto = request.headers.get("x-forwarded-proto", request.url.scheme)
        secure = proto == "https"
        samesite = "none" if secure else "lax"
    else:
        samesite = "lax" if dev_mode else "none"
        secure = not dev_mode
    response.set_cookie(
        key="access_token", value=access_token, httponly=True,
        secure=secure, samesite=samesite, max_age=ACCESS_TTL_MINUTES * 60, path="/",
    )
    response.set_cookie(
        key="refresh_token", value=refresh_token, httponly=True,
        secure=secure, samesite=samesite, max_age=REFRESH_TTL_DAYS * 86400, path="/",
    )


def clear_auth_cookies(response) -> None:
    response.delete_cookie("access_token", path="/")
    response.delete_cookie("refresh_token", path="/")


def _read_token(request: Request) -> Optional[str]:
    token = request.cookies.get("access_token")
    if token:
        return token
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        return auth_header[7:]
    return None


async def get_current_user(request: Request):
    from .db import get_db
    token = _read_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    try:
        payload = jwt.decode(token, _secret(), algorithms=[JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")
    if payload.get("type") != "access":
        raise HTTPException(status_code=401, detail="Invalid token type")
    db = get_db()
    user = await db.users.find_one({"id": payload["sub"]}, {"_id": 0, "password_hash": 0})
    if not user:
        raise HTTPException(status_code=401, detail="User not found")
    # Token-version check: bumping user.token_version (password reset,
    # sign-out-everywhere) revokes every outstanding access token at once.
    # Legacy tokens without a tv claim count as version 0.
    if int(payload.get("tv", 0) or 0) != int(user.get("token_version", 0) or 0):
        raise HTTPException(status_code=401, detail="Session revoked. Sign in again.")
    return user


def require_roles(*roles: str):
    async def dep(user=Depends(get_current_user)):
        if user.get("role") not in roles:
            raise HTTPException(status_code=403, detail="Forbidden: insufficient role")
        return user
    return dep
