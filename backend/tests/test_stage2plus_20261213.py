"""Stage 2+ (13 Dec 2026): generation jobs, footage probe, user-footage
slicing, BYOK voice cloning, user-centric copy."""
from __future__ import annotations

import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.app import tts
from backend.app.byok import KEY_PROVIDERS, masked_view
from backend.app.routes.api import (
    _probe_supported_seconds,
    _probe_verdict,
    _attach_scene_stock_committing,
    _slice_plan,
    _slice_user_video,
)
from backend.app.render import _scene_is_user_only
from backend.app.scene_terms import distinct_downloadable_clips


# --- voice cloning / copy -------------------------------------------------

def test_picker_has_no_hardcoded_troy_clone():
    ids = [c["id"] for c in tts.VOICE_CHOICES]
    assert "troy-clone" not in ids
    assert len(ids) == 9
    for choice in tts.VOICE_CHOICES:
        assert "Troy" not in choice["description"]
        assert "Tdog" not in choice["description"]
        assert "Troy" not in choice["label"]


def test_legacy_troy_clone_still_resolves_for_old_projects():
    voice_id, choice = tts.resolve_voice_choice("troy-clone")
    assert voice_id == tts.TDOG2_VOICE_ID
    assert choice == "troy-clone"


def test_personal_clone_choice_is_user_centric():
    choice = tts.personal_clone_choice("abc123voice")
    assert choice["id"] == "personal-clone"
    assert choice["label"] == "Your voice — personal clone"
    assert "sound like you" in choice["description"]
    info = tts.provider_info(user_clone_voice_id="abc123voice")
    ids = [c["id"] for c in info["voice_choices"]]
    assert "personal-clone" in ids
    info_plain = tts.provider_info()
    assert "personal-clone" not in [c["id"] for c in info_plain["voice_choices"]]


def test_banned_voice_still_blocked():
    assert tts._guard_voice_id("f1cjR1nonQ70hmW0yRhF") != "f1cjR1nonQ70hmW0yRhF"


def test_elevenlabs_is_a_byok_key_provider():
    assert "elevenlabs" in KEY_PROVIDERS
    view = masked_view({"elevenlabs": {"ciphertext": "x", "suffix": "2a59"}})
    assert view["elevenlabs"] == {"saved": True, "suffix": "2a59"}


def test_affiliate_url_is_the_confirmed_link():
    assert tts.elevenlabs_affiliate_url() == "https://try.elevenlabs.io/xxsv7adtmcgq"


# --- footage probe --------------------------------------------------------

def test_probe_verdict_thresholds():
    assert _probe_verdict(3) == "ok"
    assert _probe_verdict(9) == "ok"
    assert _probe_verdict(2) == "weak"
    assert _probe_verdict(1) == "weak"
    assert _probe_verdict(0) == "none"


def test_probe_supported_seconds_counts_only_covered_scenes():
    rows = [
        {"verdict": "ok", "duration": 10},
        {"verdict": "weak", "duration": 10},
        {"verdict": "ok", "duration": 9.5},
        {"verdict": "none", "duration": 10},
    ]
    assert _probe_supported_seconds(rows) == 19.5


# --- user footage slicing ---------------------------------------------------

def test_slice_plan_35s_video():
    plan = _slice_plan(35)
    assert plan == [(0.0, 10.0), (10.0, 10.0), (20.0, 10.0), (30.0, 5.0)]


def test_slice_plan_merges_tiny_tail():
    plan = _slice_plan(31)
    assert plan == [(0.0, 10.0), (10.0, 10.0), (20.0, 11.0)]


def test_slice_plan_short_video_single_chunk():
    assert _slice_plan(8) == [(0.0, 8.0)]
    assert _slice_plan(0) == []


def test_user_footage_counts_toward_distinct_clip_floor():
    clips = [
        {"id": "u1", "asset_type": "client_video", "scene_id": "s1", "storage_key": "assets/p/u1.mp4"},
        {"id": "u2", "asset_type": "client_video", "scene_id": "s1", "storage_key": "assets/p/u2.mp4"},
        {"id": "u3", "asset_type": "client_image", "scene_id": "s1", "file_path": "/app/backend/static/assets/p/u3.jpg"},
        {"id": "bad", "asset_type": "client_video", "scene_id": "s1", "status": "rejected", "storage_key": "x"},
        {"id": "other", "asset_type": "client_video", "scene_id": "s2", "storage_key": "assets/p/other.mp4"},
    ]
    assert distinct_downloadable_clips(clips, scene_id="s1") == 3


@pytest.mark.asyncio
async def test_slice_user_video_survives_storage_move(tmp_path, monkeypatch):
    """LocalStorage.save_file moves the temp chunk; slicing must not stat it after."""
    from backend.app.routes import api as api_routes

    class FakeAssets:
        def __init__(self):
            self.docs = []

        async def insert_one(self, doc):
            self.docs.append(doc)

    class FakeDB:
        def __init__(self):
            self.assets = FakeAssets()

    class MovingStore:
        def save_file(self, local_path, key, content_type):
            target = tmp_path / key
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(local_path), target)
            return SimpleNamespace(file_path=target, key=key, preview_path=f"/api/static/{key}", url=f"/api/static/{key}")

    class FakeProc:
        async def communicate(self):
            return (b"", b"")

    async def fake_exec(*args, **kwargs):
        out = Path(args[-1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"x" * 123)
        return FakeProc()

    monkeypatch.setattr("backend.app.storage.get_storage", lambda: MovingStore())
    monkeypatch.setattr(api_routes.asyncio, "create_subprocess_exec", fake_exec)
    db = FakeDB()
    chunks = await _slice_user_video(
        db, project_id="p1", parent={"id": "parent1", "name": "Upload", "duration": 25, "width": 720, "height": 1280},
        raw=b"fake-video-bytes", ext=".mp4", user={"id": "u1"},
    )
    assert len(chunks) == 3
    assert [c["duration"] for c in chunks] == [10.0, 10.0, 5.0]
    assert all(c["size_bytes"] == 123 for c in chunks)
    assert len(db.assets.docs) == 3


class _Cursor:
    def __init__(self, docs):
        self.docs = docs

    async def to_list(self, _n):
        return [dict(d) for d in self.docs]


class _AttachAssets:
    def __init__(self, docs):
        self.docs = [dict(d) for d in docs]

    def find(self, query, *_a, **_k):
        out = []
        types = (query.get("asset_type") or {}).get("$in")
        for d in self.docs:
            if d.get("project_id") != query.get("project_id"):
                continue
            if d.get("scene_id") != query.get("scene_id"):
                continue
            if types and d.get("asset_type") not in types:
                continue
            out.append(d)
        return _Cursor(out)

    async def update_one(self, query, update, **_k):
        for d in self.docs:
            if d.get("id") == query.get("id"):
                d.update(update.get("$set", {}))
                return SimpleNamespace(matched_count=1)
        return SimpleNamespace(matched_count=0)


def _user_clip(i, hold=2.5):
    return {"id": f"u{i}", "project_id": "p1", "scene_id": "s1", "asset_type": "client_video",
            "name": f"clip {i}", "status": "attached", "duration": hold, "order": i,
            "storage_key": f"assets/p1/u{i}.mp4", "source": "client_upload", "provenance": "user_upload"}


@pytest.mark.asyncio
async def test_user_covered_scene_is_not_failed_for_no_stock(monkeypatch):
    from backend.app.routes import api as api_routes

    async def noop_intent(_db, _intent):
        return None

    monkeypatch.setattr(api_routes.asset_commit, "set_intent", noop_intent)
    db = SimpleNamespace(assets=_AttachAssets([_user_clip(i) for i in range(4)]))
    outcome = await _attach_scene_stock_committing(
        db, project={"id": "p1", "aspect_ratio": "9:16"},
        scene={"id": "s1", "scene_number": 1, "duration": 10.0},
        replace_existing=False, user={"id": "u1"}, store={}, visual_titles=[],
        media_type="both", stock_result=None, search_error=None,
    )
    assert outcome["status"] in ("attached", "skipped")
    assert outcome["details"][0]["reason"] == "user_footage_covers_scene"
    assert outcome["details"][0]["available"] == 4


@pytest.mark.asyncio
async def test_partly_user_covered_scene_is_partial_not_failed(monkeypatch):
    from backend.app.routes import api as api_routes

    async def noop_intent(_db, _intent):
        return None

    monkeypatch.setattr(api_routes.asset_commit, "set_intent", noop_intent)
    db = SimpleNamespace(assets=_AttachAssets([_user_clip(i) for i in range(2)]))
    outcome = await _attach_scene_stock_committing(
        db, project={"id": "p1", "aspect_ratio": "9:16"},
        scene={"id": "s1", "scene_number": 1, "duration": 10.0},
        replace_existing=False, user={"id": "u1"}, store={}, visual_titles=[],
        media_type="both", stock_result={"results": []}, search_error=None,
    )
    assert outcome["status"] == "partial"
    assert outcome["reason"] == "stretched_holds"


def test_scene_is_user_only():
    user = [{"scene_id": "s1", "asset_type": "client_video"}, {"scene_id": "s1", "asset_type": "client_image"}]
    assert _scene_is_user_only(user, "s1") is True
    mixed = user + [{"scene_id": "s1", "asset_type": "stock_video"}]
    assert _scene_is_user_only(mixed, "s1") is False
    assert _scene_is_user_only(user, "s2") is False
    assert _scene_is_user_only([], "s1") is False
