import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.routes import longform


@pytest.mark.asyncio
async def test_run_ffmpeg_async_does_not_block_event_loop():
    ticks = 0

    async def heartbeat():
        nonlocal ticks
        for _ in range(5):
            await asyncio.sleep(0.02)
            ticks += 1

    hb = asyncio.create_task(heartbeat())
    rc, stdout, _stderr = await longform._run_ffmpeg_async(
        [sys.executable, "-c", "import time; time.sleep(0.15); print('ok')"],
        timeout=5,
    )
    await hb
    assert rc == 0
    assert b"ok" in stdout
    assert ticks >= 3


@pytest.mark.asyncio
async def test_run_ffmpeg_async_kills_subprocess_on_timeout():
    with pytest.raises(asyncio.TimeoutError):
        await longform._run_ffmpeg_async(
            [sys.executable, "-c", "import time; time.sleep(10)"],
            timeout=0.1,
        )


@pytest.mark.asyncio
async def test_longform_generate_offloads_blocking_upload_and_stays_responsive(tmp_path, monkeypatch):
    monkeypatch.setattr(longform, "STORAGE_DIR", tmp_path)
    out = tmp_path / "job1.mp4"
    out.write_bytes(b"video-bytes")

    monkeypatch.setattr(
        longform,
        "_call_openrouter_10min",
        AsyncMock(return_value={"title": "T", "description": "D", "tags": ["a"], "script": "S"}),
    )
    monkeypatch.setattr(longform, "_get_broll_clips_via_teaser", AsyncMock(return_value=[]))
    monkeypatch.setattr(longform, "_render_longform_async", AsyncMock(return_value=out))

    # Merged-series adaptation: AUD-01 deleted _upload_to_youtube, so the
    # blocking call under test is now AUD-05's storage upload
    # (get_storage().save_file). The AUD-04 invariant is unchanged: a slow
    # blocking upload must not stall the event loop — the merged code runs it
    # via asyncio.to_thread.
    def slow_save_file(local_path, key, content_type):
        time.sleep(0.15)
        return SimpleNamespace(url="https://cdn/longform/job1.mp4", key=key, file_path=None, remote=True)

    monkeypatch.setattr(longform, "get_storage", lambda: SimpleNamespace(save_file=slow_save_file))

    class _Col:
        update_one = AsyncMock(return_value=None)

    class _DB:
        longform_projects = _Col()

    monkeypatch.setattr(longform, "get_db", lambda: _DB())

    ticks = 0

    async def heartbeat():
        nonlocal ticks
        for _ in range(4):
            await asyncio.sleep(0.02)
            ticks += 1

    req = longform.LongformRequest(companyName="Acme", industry="Builder", jobId="job1")
    hb = asyncio.create_task(heartbeat())
    resp = await longform.longform_generate(req, None, user={"id": "u1", "email": "a@b.com", "role": "admin"})
    await hb
    assert resp.jobId == "job1"
    assert resp.youtube["status"] == "blocked"  # AUD-01: legacy route never uploads
    assert ticks >= 3
