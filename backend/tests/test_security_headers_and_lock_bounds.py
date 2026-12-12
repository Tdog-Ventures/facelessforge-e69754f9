from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from starlette.testclient import TestClient

from app import project_lease


def test_security_headers_middleware_present_on_responses(monkeypatch):
    monkeypatch.setenv("FACELESSFORGE_ENV", "production")
    from backend.server import SecurityHeadersMiddleware
    from fastapi import FastAPI

    mini = FastAPI()
    mini.add_middleware(SecurityHeadersMiddleware)

    @mini.get("/ping")
    async def ping():
        return {"ok": True}

    client = TestClient(mini)
    resp = client.get("/ping")
    assert resp.status_code == 200
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"
    assert resp.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert "frame-ancestors 'none'" in resp.headers["content-security-policy"]
    assert "max-age=31536000" in resp.headers["strict-transport-security"]


@pytest.mark.asyncio
async def test_force_release_stale_asset_lock_recovers_expired_and_rejects_active():
    now = datetime.now(timezone.utc)
    active_doc = {
        "id": "p-active",
        "asset_lease_holder": "tok-1",
        "asset_lease_expires": now + timedelta(seconds=60),
        "asset_commit_barrier": None,
        "asset_commit_started": None,
    }
    db_active = SimpleNamespace(
        projects=SimpleNamespace(find_one=AsyncMock(return_value=active_doc), update_one=AsyncMock())
    )
    res_active = await project_lease.force_release_stale_asset_lock(db_active, "p-active")
    assert res_active["released"] is False
    assert res_active["reason"] == "lock_still_active"
    db_active.projects.update_one.assert_not_awaited()

    stale_doc = {
        "id": "p-stale",
        "asset_lease_holder": "tok-2",
        "asset_lease_expires": now - timedelta(minutes=35),
        "asset_commit_barrier": "bar-1",
        "asset_commit_started": now - timedelta(minutes=35),
    }
    db_stale = SimpleNamespace(
        projects=SimpleNamespace(
            find_one=AsyncMock(return_value=stale_doc),
            update_one=AsyncMock(return_value=SimpleNamespace(matched_count=1)),
        )
    )
    res_stale = await project_lease.force_release_stale_asset_lock(db_stale, "p-stale")
    assert res_stale["released"] is True
    assert res_stale["reason"] == "released"
