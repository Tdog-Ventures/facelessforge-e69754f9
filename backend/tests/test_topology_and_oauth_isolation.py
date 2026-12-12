from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.api import jobs
from app.routes import longform, youtube


@pytest.mark.asyncio
async def test_longform_health_requires_operator_and_hides_internal_topology():
    with pytest.raises(HTTPException) as exc:
        await longform.longform_health(user={"id": "u1", "role": "user"})
    assert exc.value.status_code == 403

    data = await longform.longform_health(user={"id": "a1", "role": "admin"})
    assert data["ok"] is True
    for sensitive_key in ("teaser_api", "storage", "r2_bucket", "r2_public"):
        assert sensitive_key not in data


@pytest.mark.asyncio
async def test_jobs_test_requires_admin_and_disabled_in_prod(monkeypatch):
    with pytest.raises(HTTPException) as exc:
        await jobs.jobs_test(user={"id": "u1", "role": "user"})
    assert exc.value.status_code == 403

    monkeypatch.setenv("FACELESSFORGE_ENV", "production")
    monkeypatch.delenv("ENABLE_JOBS_TEST_ENDPOINT", raising=False)
    with pytest.raises(HTTPException) as exc2:
        await jobs.jobs_test(user={"id": "a1", "role": "admin"})
    assert exc2.value.status_code == 404


@pytest.mark.asyncio
async def test_youtube_status_isolates_tenant_tokens_from_shared_env(monkeypatch):
    monkeypatch.setenv("YOUTUBE_REFRESH_TOKEN", "shared-env-token")
    monkeypatch.setenv("ALLOW_SHARED_YOUTUBE_ENV_TOKEN", "false")
    db = SimpleNamespace(youtube_tokens=SimpleNamespace(find_one=AsyncMock(return_value=None)))
    monkeypatch.setattr(youtube, "get_db", lambda: db)

    status = await youtube.youtube_status(user={"id": "tenant-a", "tenant_id": "tenant-a", "role": "admin"})
    assert status["connected"] is False
    assert status["token_scope"] == "none"
    db.youtube_tokens.find_one.assert_awaited_once_with({"tenant_id": "tenant-a"}, {"_id": 0})
