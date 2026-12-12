"""Regression: operator upload falls back to the operator's own YouTube
token when the project owner's tenant has none.

Found live 12 Dec 2026: the only QA-passed render belonged to the
launch-test2 account, so /api/youtube/upload resolved credentials by
project owner, found no token, and refused the admin operator whose
channel was connected. Operator publishing (ensure_operator) uploads to
the operator's channel, so the operator's stored token is the correct
fallback.
"""
import sys
from types import SimpleNamespace

import pytest

from app.routes import youtube


class _Find:
    def __init__(self, doc):
        self.doc = doc

    async def find_one(self, query, projection=None, sort=None):
        return self.doc


class _Insert:
    async def insert_one(self, doc):
        return SimpleNamespace(inserted_id="x")


class _FakeCreds:
    def refresh(self, request):
        return None


class _FakeRequest:
    def next_chunk(self):
        return None, {"id": "vid123", "status": {"privacyStatus": "private"}}


class _FakeVideos:
    def insert(self, part, body, media_body):
        assert body["status"]["privacyStatus"] == "private"
        return _FakeRequest()


class _FakeService:
    def videos(self):
        return _FakeVideos()


def _install_google_fakes(monkeypatch):
    discovery = SimpleNamespace(build=lambda *a, **k: _FakeService())
    http = SimpleNamespace(MediaFileUpload=lambda *a, **k: object())
    requests_mod = SimpleNamespace(Request=lambda: object())
    monkeypatch.setitem(sys.modules, "googleapiclient.discovery", discovery)
    monkeypatch.setitem(sys.modules, "googleapiclient.http", http)
    monkeypatch.setitem(sys.modules, "google.auth.transport.requests", requests_mod)


@pytest.mark.asyncio
async def test_operator_token_fallback_when_project_owner_has_none(monkeypatch, tmp_path):
    video = tmp_path / "render.mp4"
    video.write_bytes(b"\x00" * 1024)
    project = {"id": "proj-1", "user_id": "owner-1", "tenant_id": "owner-tenant", "name": "Bakery"}
    db = SimpleNamespace(
        projects=_Find(project),
        metadata_packages=_Find(None),
        render_jobs=_Find({"id": "job-1", "project_id": "proj-1"}),
        forge_runs=_Insert(),
    )
    monkeypatch.setattr(youtube, "get_db", lambda: db)
    monkeypatch.setattr(youtube, "ensure_operator", lambda user: None)

    async def fake_verified(db_, job):
        return video

    monkeypatch.setattr(youtube, "verified_local_render_path", fake_verified)

    seen_tenants = []

    async def fake_creds(db_, tenant_id, *, allow_env_fallback=False):
        seen_tenants.append(tenant_id)
        return _FakeCreds() if tenant_id == "operator-tenant" else None

    monkeypatch.setattr(youtube, "_get_tenant_youtube_credentials", fake_creds)
    _install_google_fakes(monkeypatch)

    body = youtube.YoutubeUploadRequest(project_id="proj-1", privacy="private")
    user = {"id": "admin-1", "tenant_id": "operator-tenant", "role": "admin"}
    result = await youtube.youtube_upload(body, user=user)
    assert result["youtube_video_id"] == "vid123"
    assert seen_tenants == ["owner-tenant", "operator-tenant"]


@pytest.mark.asyncio
async def test_no_fallback_for_non_admin(monkeypatch, tmp_path):
    video = tmp_path / "render.mp4"
    video.write_bytes(b"\x00" * 1024)
    project = {"id": "proj-1", "user_id": "owner-1", "tenant_id": "owner-tenant", "name": "Bakery"}
    db = SimpleNamespace(
        projects=_Find(project),
        metadata_packages=_Find(None),
        render_jobs=_Find({"id": "job-1", "project_id": "proj-1"}),
        forge_runs=_Insert(),
    )
    monkeypatch.setattr(youtube, "get_db", lambda: db)
    monkeypatch.setattr(youtube, "ensure_operator", lambda user: None)

    async def fake_verified(db_, job):
        return video

    monkeypatch.setattr(youtube, "verified_local_render_path", fake_verified)

    seen_tenants = []

    async def fake_creds(db_, tenant_id, *, allow_env_fallback=False):
        seen_tenants.append(tenant_id)
        return _FakeCreds() if tenant_id == "operator-tenant" else None

    monkeypatch.setattr(youtube, "_get_tenant_youtube_credentials", fake_creds)
    _install_google_fakes(monkeypatch)

    from fastapi import HTTPException

    body = youtube.YoutubeUploadRequest(project_id="proj-1", privacy="private")
    user = {"id": "owner-1", "tenant_id": "operator-tenant", "role": "creator"}
    with pytest.raises(HTTPException) as exc:
        await youtube.youtube_upload(body, user=user)
    assert exc.value.status_code == 503
    assert seen_tenants == ["owner-tenant"]
