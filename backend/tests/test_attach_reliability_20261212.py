"""Regression tests for the 12 Dec 2026 auto-attach reliability fix.

Acceptance failure: sequential candidate inspection committed ~1 clip per
300s scene cap; the op finished failed at 15:00 but the UI never surfaced it;
the 24h access token then expired with no refresh path, so retry 401'd.
"""
from __future__ import annotations

import asyncio
import os
import time

import pytest

from backend.app import asset_relevance


def _candidates(n):
    return [
        {
            "external_id": str(i),
            "download_url": f"https://example.test/{i}.mp4",
            "media_type": "stock_video",
            "title": f"rugby league clip {i}",
        }
        for i in range(n)
    ]


def _scene():
    return {"narration_text": "Rugby league history", "visual_direction": "stadium"}


def test_inspection_runs_in_parallel_batches(monkeypatch):
    async def slow_inspect(candidate, scene, query):
        await asyncio.sleep(0.25)
        return dict(candidate)

    monkeypatch.setattr(asset_relevance, "_inspect_one", slow_inspect)
    monkeypatch.setattr(asset_relevance, "candidate_is_relevant", lambda *a: True)
    monkeypatch.setenv("FF_ATTACH_INSPECT_CONCURRENCY", "6")

    start = time.monotonic()
    accepted, rejected = asyncio.run(
        asset_relevance.select_footage_candidates(
            _candidates(12), _scene(), "rugby league", needed=6))
    elapsed = time.monotonic() - start

    assert len(accepted) == 6
    # Sequential would take >= 6 * 0.25 = 1.5s; one parallel batch ~0.25s.
    assert elapsed < 1.0


def test_renew_stop_prevents_inspection(monkeypatch):
    calls = []

    async def inspect(candidate, scene, query):
        calls.append(candidate["external_id"])
        return dict(candidate)

    async def renew():
        return False

    monkeypatch.setattr(asset_relevance, "_inspect_one", inspect)
    accepted, rejected = asyncio.run(
        asset_relevance.select_footage_candidates(
            _candidates(10), _scene(), "rugby league", needed=3, renew=renew))
    assert accepted == []
    assert calls == []


def test_inspect_budget_still_bounds_work(monkeypatch):
    calls = []

    async def inspect(candidate, scene, query):
        calls.append(candidate["external_id"])
        return asset_relevance._reject(candidate, "vision_rejected")

    monkeypatch.setattr(asset_relevance, "_inspect_one", inspect)
    monkeypatch.setenv("FF_ATTACH_INSPECT_CONCURRENCY", "6")
    accepted, rejected = asyncio.run(
        asset_relevance.select_footage_candidates(
            _candidates(40), _scene(), "rugby league", needed=1))
    assert accepted == []
    # budget = max(INSPECT_CAP=6, needed*4=4) = 6
    assert len(calls) <= 6
    assert len(rejected) == len(calls)


def test_inspect_timeout_rejects_instead_of_hanging(monkeypatch):
    async def hang(candidate, scene, query):
        await asyncio.sleep(30)
        return dict(candidate)

    monkeypatch.setattr(asset_relevance, "_inspect_one", hang)
    monkeypatch.setenv("FF_ATTACH_INSPECT_TIMEOUT", "10")
    monkeypatch.setenv("FF_ATTACH_INSPECT_CONCURRENCY", "2")
    start = time.monotonic()
    accepted, rejected = asyncio.run(
        asset_relevance.select_footage_candidates(
            _candidates(2), _scene(), "rugby league", needed=1))
    assert time.monotonic() - start < 15
    assert accepted == []
    assert len(rejected) == 2


def test_refresh_token_roundtrip_and_type_guard(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "test-secret-for-refresh-roundtrip")
    from backend.app.auth import (
        create_access_token, create_refresh_token, verify_refresh_token)

    refresh = create_refresh_token("user-123")
    assert verify_refresh_token(refresh) == "user-123"
    access = create_access_token("user-123", "a@b.c", "user")
    assert verify_refresh_token(access) is None
    assert verify_refresh_token(None) is None
    assert verify_refresh_token("not-a-token") is None


def test_wall_cap_default_raised():
    from pathlib import Path
    src = Path("backend/app/project_lease.py").read_text()
    assert 'AUTO_ATTACH_MAX_SECONDS", "900"' in src
