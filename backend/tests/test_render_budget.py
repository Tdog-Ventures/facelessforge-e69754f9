"""Unit tests for the render time budget (14 Dec 2026 fix).

Incident: three 60s Harbour Bridge renders failed at 92-93% with
"Render exceeded its 240-second total time budget" — the old 4x
multiplier gave 240s against a measured need of ~275s (downloads +
QA judging + 14 encodes + concat). The budget is now 6x by default,
env-tunable, overhead-capped for long-form, and QA judging time is
excluded via _budget_pause.
"""
from __future__ import annotations

import asyncio

import pytest

from backend.app.render import (
    RENDER_BUDGET_OVERHEAD_CAP_SECONDS,
    RENDER_MIN_BUDGET_SECONDS,
    _budget_pause,
    render_budget_seconds,
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("FF_RENDER_SECONDS_PER_VIDEO_SECOND", raising=False)


def test_sixty_second_budget_covers_measured_need():
    # Old budget: 240s. Measured need: ~275s. New: 360s.
    assert render_budget_seconds(60) == 360.0


def test_long_form_budget_is_overhead_capped_not_six_times():
    # 30-minute render: duration + 30 min, not 3 hours.
    assert render_budget_seconds(1800) == 1800 + RENDER_BUDGET_OVERHEAD_CAP_SECONDS


def test_short_videos_get_the_floor():
    assert render_budget_seconds(10) == float(RENDER_MIN_BUDGET_SECONDS)
    assert render_budget_seconds(0) == float(RENDER_MIN_BUDGET_SECONDS)
    assert render_budget_seconds(None) == float(RENDER_MIN_BUDGET_SECONDS)


def test_env_override(monkeypatch):
    monkeypatch.setenv("FF_RENDER_SECONDS_PER_VIDEO_SECOND", "8")
    assert render_budget_seconds(60) == 480.0


def test_bad_env_falls_back_to_default(monkeypatch):
    monkeypatch.setenv("FF_RENDER_SECONDS_PER_VIDEO_SECOND", "banana")
    assert render_budget_seconds(60) == 360.0
    monkeypatch.setenv("FF_RENDER_SECONDS_PER_VIDEO_SECOND", "0")
    assert render_budget_seconds(60) == 360.0
    monkeypatch.setenv("FF_RENDER_SECONDS_PER_VIDEO_SECOND", "999")
    assert render_budget_seconds(60) == 360.0


def test_budget_pause_excludes_elapsed_time():
    async def scenario():
        loop = asyncio.get_running_loop()
        deadline = asyncio.timeout_at(loop.time() + 0.3)
        async with deadline:
            async with _budget_pause(deadline):
                await asyncio.sleep(0.5)
            # Still inside the budget: the 0.5s pause did not consume it.
            await asyncio.sleep(0.1)
        return True

    assert asyncio.run(scenario()) is True


def test_budget_pause_does_not_extend_budget():
    async def scenario():
        loop = asyncio.get_running_loop()
        deadline = asyncio.timeout_at(loop.time() + 0.2)
        with pytest.raises(TimeoutError):
            async with deadline:
                async with _budget_pause(deadline):
                    await asyncio.sleep(0.05)
                await asyncio.sleep(0.5)

    asyncio.run(scenario())
