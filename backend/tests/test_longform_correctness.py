"""AUD-05 longform correctness tests, adapted to the merged series.

Adaptations vs the AUD-05 patch as written (see MERGE.md):
- AUD-01 deleted ``_upload_to_youtube`` from the legacy route, so the test
  that exercised its public-upload gate is replaced by a test asserting the
  merged reality: no upload function exists and ``longform_generate`` returns
  the AUD-01 blocked stub. AUD-05's hardening (private default,
  ALLOW_PUBLIC_YOUTUBE_UPLOAD gate, no fake mock success) must be re-applied
  to whatever upload path replaces the stub, and re-tested there.
- AUD-04 made the pipeline async, so the generate tests patch the async
  functions (``_call_openrouter_10min`` / ``_get_broll_clips_via_teaser`` /
  ``_render_longform_async``) with AsyncMock instead of the sync names.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from app.routes import longform


def test_longform_request_defaults_to_private_and_has_single_job_id():
    req = longform.LongformRequest(companyName="Acme")
    assert req.privacy == "private"
    assert "jobId" in longform.LongformRequest.model_fields


def test_legacy_route_has_no_upload_path_and_generate_returns_blocked_stub():
    """AUD-01 supersedes AUD-05's _upload_to_youtube gate: the function is
    gone and the legacy route must never upload. The public-upload gate is
    untestable here by design — it belongs to the future upload path."""
    assert not hasattr(longform, "_upload_to_youtube")


@pytest.mark.asyncio
async def test_longform_generate_returns_blocked_youtube_stub(tmp_path, monkeypatch):
    out = tmp_path / "job0.mp4"
    out.write_bytes(b"video-data")
    monkeypatch.setattr(longform, "_call_openrouter_10min", AsyncMock(return_value={"title": "T", "description": "D", "tags": ["t"], "script": "S"}))
    monkeypatch.setattr(longform, "_get_broll_clips_via_teaser", AsyncMock(return_value=[]))
    monkeypatch.setattr(longform, "_render_longform_async", AsyncMock(return_value=out))
    monkeypatch.setattr(longform, "get_storage", lambda: SimpleNamespace(
        save_file=Mock(return_value=SimpleNamespace(url="https://cdn/longform/job0.mp4", key="longform/job0.mp4", file_path=None, remote=True))
    ))
    monkeypatch.setattr(
        longform,
        "get_db",
        lambda: SimpleNamespace(longform_projects=SimpleNamespace(update_one=AsyncMock())),
    )
    req = longform.LongformRequest(companyName="Acme", industry="Builder", jobId="job0")
    resp = await longform.longform_generate(req, None, user={"id": "u1", "email": "u@e.com", "role": "admin"})
    assert resp.youtube == {"videoId": None, "status": "blocked", "url": None, "mock": False,
                            "reason": "Render is not release_eligible"}


@pytest.mark.asyncio
async def test_longform_generate_uploads_to_storage_and_avoids_mongo_conflict(tmp_path, monkeypatch):
    out = tmp_path / "job1.mp4"
    out.write_bytes(b"video-data")
    monkeypatch.setattr(longform, "STORAGE_DIR", tmp_path)
    monkeypatch.setattr(
        longform,
        "_call_openrouter_10min",
        AsyncMock(return_value={"title": "T", "description": "D", "tags": ["t"], "script": "S"}),
    )
    monkeypatch.setattr(longform, "_get_broll_clips_via_teaser", AsyncMock(return_value=[]))
    monkeypatch.setattr(longform, "_render_longform_async", AsyncMock(return_value=out))

    save_file = Mock(return_value=SimpleNamespace(
        url="https://videos.ethinx.solutions/longform/job1.mp4",
        key="longform/job1.mp4",
        file_path=None,
        remote=True,
    ))
    monkeypatch.setattr(longform, "get_storage", lambda: SimpleNamespace(save_file=save_file))

    recorded = {}

    async def fake_update_one(filt, update, upsert=False):
        recorded["filter"] = filt
        recorded["update"] = update
        recorded["upsert"] = upsert

    monkeypatch.setattr(
        longform,
        "get_db",
        lambda: SimpleNamespace(longform_projects=SimpleNamespace(update_one=fake_update_one)),
    )

    req = longform.LongformRequest(companyName="Acme", industry="Builder", jobId="job1")
    resp = await longform.longform_generate(req, None, user={"id": "u1", "email": "u@e.com", "role": "admin"})
    save_file.assert_called_once_with(out, "longform/job1.mp4", "video/mp4")
    assert resp.publicUrl == "https://videos.ethinx.solutions/longform/job1.mp4"
    assert "created_at" not in recorded["update"]["$set"]
    assert "created_at" in recorded["update"]["$setOnInsert"]


@pytest.mark.asyncio
async def test_longform_generate_propagates_db_failure(tmp_path, monkeypatch):
    out = tmp_path / "job2.mp4"
    out.write_bytes(b"video-data")
    monkeypatch.setattr(longform, "STORAGE_DIR", tmp_path)
    monkeypatch.setattr(longform, "_call_openrouter_10min", AsyncMock(return_value={"title": "T", "description": "D", "tags": [], "script": "S"}))
    monkeypatch.setattr(longform, "_get_broll_clips_via_teaser", AsyncMock(return_value=[]))
    monkeypatch.setattr(longform, "_render_longform_async", AsyncMock(return_value=out))
    monkeypatch.setattr(longform, "get_storage", lambda: SimpleNamespace(
        save_file=Mock(return_value=SimpleNamespace(url="https://cdn/longform/job2.mp4", key="longform/job2.mp4", file_path=None, remote=True))
    ))
    monkeypatch.setattr(
        longform,
        "get_db",
        lambda: SimpleNamespace(longform_projects=SimpleNamespace(update_one=AsyncMock(side_effect=RuntimeError("db down")))),
    )

    req = longform.LongformRequest(companyName="Acme", industry="Builder", jobId="job2")
    with pytest.raises(HTTPException) as exc:
        await longform.longform_generate(req, None, user={"id": "u1", "email": "u@e.com", "role": "admin"})
    assert exc.value.status_code == 503
