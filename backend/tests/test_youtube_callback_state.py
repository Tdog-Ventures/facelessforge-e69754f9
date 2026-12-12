"""Regression: /api/youtube/callback identifies the user from the single-use
DB state record (Google top-level redirect carries no app auth), and stores
the refresh token in youtube_tokens where the upload path reads it.

Root cause fixed 12 Dec 2026: YOUTUBE_REDIRECT_URI pointed at the other
module's callback (youtube_oauth.py), which rejected youtube.py DB states
with 400 "Invalid state (tampered or expired)" on every connect attempt.
"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.routes import youtube


class _States:
    def __init__(self, docs):
        self.docs = docs

    async def find_one_and_delete(self, query):
        for i, d in enumerate(self.docs):
            if d["state"] == query["state"] and d["expires_at"] > query["expires_at"]["$gt"]:
                return self.docs.pop(i)
        return None


class _Users:
    async def find_one(self, query, projection=None):
        if query.get("id") == "user-1":
            return {"id": "user-1", "tenant_id": "tenant-1", "role": "operator"}
        return None


class _Tokens:
    def __init__(self):
        self.updates = []

    async def update_one(self, filt, update, upsert=False):
        self.updates.append((filt, update, upsert))


def _fake_db(state="state-abc"):
    return SimpleNamespace(
        youtube_oauth_states=_States([{
            "state": state,
            "user_id": "user-1",
            "expires_at": datetime.now(timezone.utc) + timedelta(minutes=5),
        }]),
        users=_Users(),
        youtube_tokens=_Tokens(),
    )


class _FakeResponse:
    status_code = 200

    def json(self):
        return {"refresh_token": "rt-test", "access_token": "at-test",
                "scope": "https://www.googleapis.com/auth/youtube", "expires_in": 3600}


class _FakeClient:
    def __init__(self, *a, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, data=None):
        return _FakeResponse()


@pytest.mark.asyncio
async def test_callback_resolves_user_from_state_and_stores_token(monkeypatch):
    db = _fake_db()
    monkeypatch.setattr(youtube, "get_db", lambda: db)
    monkeypatch.setattr(youtube, "ensure_operator", lambda user: None)
    monkeypatch.setenv("YOUTUBE_CLIENT_ID", "cid")
    monkeypatch.setenv("YOUTUBE_CLIENT_SECRET", "csecret")
    monkeypatch.setenv("YOUTUBE_REDIRECT_URI",
                       "https://facelessforge.ethinx.solutions/api/youtube/callback")
    import httpx
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

    resp = await youtube.youtube_callback(
        SimpleNamespace(headers={}, base_url="https://facelessforge.ethinx.solutions/"),
        code="code-123", state="state-abc")

    assert resp.status_code == 200
    assert len(db.youtube_tokens.updates) == 1
    filt, update, upsert = db.youtube_tokens.updates[0]
    assert filt == {"tenant_id": "tenant-1"}
    assert update["$set"]["user_id"] == "user-1"
    assert update["$set"]["refresh_token"] == "rt-test"
    assert db.youtube_oauth_states.docs == []  # state consumed, single-use


@pytest.mark.asyncio
async def test_callback_rejects_unknown_state(monkeypatch):
    db = _fake_db()
    monkeypatch.setattr(youtube, "get_db", lambda: db)
    monkeypatch.setattr(youtube, "ensure_operator", lambda user: None)

    with pytest.raises(HTTPException) as exc:
        await youtube.youtube_callback(
            SimpleNamespace(headers={}, base_url="https://facelessforge.ethinx.solutions/"),
            code="code-123", state="not-a-real-state")
    assert exc.value.status_code == 400
