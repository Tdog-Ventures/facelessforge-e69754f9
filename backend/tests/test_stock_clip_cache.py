"""Persistent stock clip cache: cache every fetched clip, reuse first, free re-attach.

Until the credit reset (2026-12-18), auto-attach must serve from the cache
when the balance cannot cover a live search, and cached clips must never be
charged again. A cached clip costs nothing: it was paid for when first
fetched. No provider is contacted.
"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException

from backend.app.models import AutoAttachRequest
from backend.app.routes import api as api_routes
from backend.app.scene_terms import clips_to_find
from backend.tests.test_auto_attach_assets import (
    DISTINCT_TITLES, PID, UID, _balance, _call_attach, _db, _patch_stock, _project, _scene, _user,
)


# Cached titles must be genuinely distinct subjects: the near-duplicate
# guard drops titles sharing 3+ subject words at Jaccard >= 0.25.
CACHED_TITLES = [
    "Cached clip ocean waves crashing rocky shore",
    "Cached clip city traffic night rain streets",
    "Cached clip forest trail sunlight through trees",
    "Cached clip desert dunes golden hour sand",
    "Cached clip mountain lake reflection dawn",
    "Cached clip bakery bread loaves wooden shelf",
]


async def _seed_cache(db, scene, project, count, *, prefix="cached", media_type="stock_video"):
    """Cache `count` clips under every tier term for the scene."""
    query = api_routes._auto_stock_query(project, scene)
    tiers = api_routes.stock_query_tiers(scene, project, query)
    terms = [t for tier in tiers for t in tier] or [query]
    assert terms, "scene must produce at least one search term"
    for i in range(count):
        item = {
            "source": "pexels",
            "external_id": f"{prefix}{i}",
            "preview_url": f"pv-{prefix}{i}",
            "title": CACHED_TITLES[i % len(CACHED_TITLES)],
            "media_type": media_type,
        }
        for term in terms:
            await api_routes._cache_stock_clip(db, item, term)
    return terms


def _attach(db):
    return _call_attach(PID, AutoAttachRequest(), _user())


def test_cache_stock_clip_upserts_one_doc_per_clip():
    db = _db(credits=10)

    async def scenario():
        item = {"source": "pexels", "external_id": "ext1", "preview_url": "pv-ext1", "title": "Clip one"}
        await api_routes._cache_stock_clip(db, item, "video editing timeline")
        await api_routes._cache_stock_clip(db, item, "editing desk")
        await api_routes._cache_stock_clip(
            db, {"source": "pexels", "external_id": "ext2", "preview_url": "pv-ext2", "title": "Clip two"},
            "video editing timeline",
        )

    asyncio.run(scenario())
    docs = db.stock_clip_cache.docs
    assert len(docs) == 2, "one document per (source, external_id), not one per query"
    first = next(d for d in docs if d["external_id"] == "ext1")
    assert sorted(first["queries"]) == ["editing desk", "video editing timeline"]
    assert first["source"] == "pexels"
    assert first["last_used_at"] is not None


@pytest.mark.asyncio
async def test_cached_clips_for_terms_matches_terms_and_excludes():
    db = _db(credits=10)
    scene = _scene()
    project = _project()
    await _seed_cache(db, scene, project, 3, prefix="term-a")
    # One clip under an unrelated term only.
    await api_routes._cache_stock_clip(
        db, {"source": "pexels", "external_id": "other0", "preview_url": "pv-other0",
             "title": "Unrelated kitchen clip", "media_type": "stock_video"},
        "chef chopping vegetables",
    )
    terms = [t for tier in api_routes.stock_query_tiers(scene, project, api_routes._auto_stock_query(project, scene)) for t in tier]

    found = await api_routes._cached_clips_for_terms(db, terms, set(), 10)
    # Order is most-recently-used first, so compare as a set: all three were
    # seeded in the same instant and their last_used_at values tie.
    assert sorted(d["external_id"] for d in found) == ["term-a0", "term-a1", "term-a2"]
    assert all(d.get("_from_cache") for d in found)

    found = await api_routes._cached_clips_for_terms(db, terms, {"term-a0"}, 10)
    assert sorted(d["external_id"] for d in found) == ["term-a1", "term-a2"]

    found = await api_routes._cached_clips_for_terms(db, ["chef chopping vegetables"], set(), 10)
    assert [d["external_id"] for d in found] == ["other0"]

    # Media-type filter: a cached image is not footage for a videos-only attach.
    await api_routes._cache_stock_clip(
        db, {"source": "pexels", "external_id": "img0", "preview_url": "pv-img0",
             "title": "Still photo", "media_type": "stock_image"},
        terms[0],
    )
    found = await api_routes._cached_clips_for_terms(db, terms, set(), 10, media_type="videos")
    assert "img0" not in [d["external_id"] for d in found]


def test_chargeable_asset_ids_excludes_cached():
    committed = [
        {"id": "a1", "cached": False},
        {"id": "a2", "cached": True},
        {"id": "a3"},
    ]
    assert api_routes._chargeable_asset_ids(committed) == ["a1", "a3"]


def test_auto_attach_uses_cache_when_credits_too_low(monkeypatch):
    # A 10s scene needs 4 clips; 2 credits cannot cover a live search.
    assert clips_to_find(10.0) == 4
    db = _db(credits=2)
    _patch_stock(monkeypatch, db, DISTINCT_TITLES)
    scene = _scene()
    asyncio.run(_seed_cache(db, scene, _project(), 4))

    async def no_live_search(*_args, **_kwargs):
        raise AssertionError("live stock search must not run when the cache covers the scene")

    monkeypatch.setattr(api_routes.stock_service, "search_stock_aggregated", no_live_search, raising=False)

    result = asyncio.run(asyncio.wait_for(_attach(db), timeout=5))

    assert result["failed"] == 0
    assert result["attached"] == 4
    assert result["credits_charged"] == 0, "cached clips were already paid for once"
    assert _balance(db) == 2, "no credits spent on a cache-only attach"
    assert len(db.assets.docs) == 4
    assert all(row.get("cached") for row in db.assets.docs), "every committed clip came from the cache"


def test_auto_attach_still_402_when_cache_cannot_cover(monkeypatch):
    db = _db(credits=2)
    _patch_stock(monkeypatch, db, DISTINCT_TITLES)
    scene = _scene()
    asyncio.run(_seed_cache(db, scene, _project(), 2))  # 2 of 4 needed: not covered

    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(asyncio.wait_for(_attach(db), timeout=5))

    assert excinfo.value.status_code == 402
    assert excinfo.value.detail["code"] == "credits_exhausted"
    assert excinfo.value.detail["remaining"] == 2
    assert excinfo.value.detail["required"] == 4
    assert _balance(db) == 2
    assert db.assets.docs == []


def test_auto_attach_charges_only_new_clips(monkeypatch):
    # 6 credits, 4 needed, 2 already cached: only the 2 live clips are charged.
    db = _db(credits=6)
    _patch_stock(monkeypatch, db, DISTINCT_TITLES)
    scene = _scene()
    asyncio.run(_seed_cache(db, scene, _project(), 2))

    result = asyncio.run(asyncio.wait_for(_attach(db), timeout=5))

    assert result["failed"] == 0
    assert result["attached"] == 4
    assert result["credits_charged"] == 2, "only the newly fetched clips are debited"
    assert _balance(db) == 4
    cached_rows = [row for row in db.assets.docs if row.get("cached")]
    fresh_rows = [row for row in db.assets.docs if not row.get("cached")]
    assert len(cached_rows) == 2
    assert len(fresh_rows) == 2
    assert len(db.credit_transactions.docs) == 2
