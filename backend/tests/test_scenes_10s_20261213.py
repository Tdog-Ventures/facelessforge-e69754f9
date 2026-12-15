"""10-second scenes (Troy, 13 Dec 2026): count, batching, word-exactness,
and per-batch failure fallback for generate_scene_plan."""
from __future__ import annotations

import asyncio
import math
import re

from backend.app import generation


def _project(target_duration: int) -> dict:
    return {
        "id": "p-scenes10", "topic": "The history of the Sydney Harbour Bridge",
        "niche": "history", "audience": "curious viewers",
        "target_duration": target_duration, "production_mode": "editorial",
        "visual_style": "archival + painterly",
    }


def _script(sentences: int) -> str:
    return " ".join(
        f"Sentence number {i} carries enough plain spoken words to fill its time well."
        for i in range(1, sentences + 1)
    )


def _fake_factory(fail_calls: set[int] | None = None):
    calls: list[int] = []

    async def fake_llm(system, user, cache_key=None):
        calls.append(1)
        if fail_calls and len(calls) in fail_calls:
            return None
        match = re.search(r"exactly (\d+) scenes", user)
        count = int(match.group(1)) if match else 1
        start_match = re.search(r"numbered (\d+) to", user)
        start = int(start_match.group(1)) if start_match else 1
        return {"scenes": [
            {
                "scene_number": start + i,
                "narration_text": "model paraphrase that must be discarded",
                "visual_direction": f"archival photograph of the bridge, view {start + i}",
                "caption_text": "Bridge",
                "search_terms": ["Sydney Harbour Bridge", "archival photograph",
                                 "steel arch", "construction workers"],
            }
            for i in range(count)
        ]}

    return fake_llm, calls


def test_90s_video_gets_nine_10s_scenes(monkeypatch):
    fake, calls = _fake_factory()
    monkeypatch.setattr(generation, "_llm_json", fake)
    script = _script(21)  # 231 words ≈ 90s at 150wpm
    scenes = asyncio.run(generation.generate_scene_plan(
        _project(90), {"full_script": script},
    ))
    assert len(scenes) == 9
    assert " ".join(s["narration_text"] for s in scenes) == script
    assert all(s["visual_direction"] for s in scenes)
    assert all(len(s["search_terms"]) >= 4 for s in scenes)
    assert all(s["visual_style_params"]["source_preference"] == "archive_first" for s in scenes)
    total = sum(s["duration"] for s in scenes)
    assert abs(total - 87.5) < 0.6  # 90s target minus 2.5s intro


def test_1800s_video_gets_180_scenes_in_batches(monkeypatch):
    fake, calls = _fake_factory()
    monkeypatch.setattr(generation, "_llm_json", fake)
    script = _script(407)  # 4,477 words ≈ 30 min narration
    scenes = asyncio.run(generation.generate_scene_plan(
        _project(1800), {"full_script": script},
    ))
    assert len(scenes) == 180
    assert len(calls) == math.ceil(180 / generation._scene_batch_size())
    assert len(calls) > 1  # never one giant call
    assert " ".join(s["narration_text"] for s in scenes) == script
    assert [s["scene_number"] for s in scenes] == list(range(1, 181))
    assert all(len(s["search_terms"]) >= 4 for s in scenes)


def test_failed_batch_falls_back_without_losing_scenes_or_words(monkeypatch):
    fake, calls = _fake_factory(fail_calls={2})
    monkeypatch.setattr(generation, "_llm_json", fake)
    monkeypatch.setattr(generation, "_scene_batch_size", lambda: 4)
    script = _script(21)
    scenes = asyncio.run(generation.generate_scene_plan(
        _project(90), {"full_script": script},
    ))
    assert len(calls) == 3  # batches of 4, 4, 1
    assert len(scenes) == 9
    assert " ".join(s["narration_text"] for s in scenes) == script
    fallback = scenes[4:8]  # second batch
    assert all(s["visual_direction"] for s in fallback)
    assert all(s["search_terms"] for s in fallback)
    assert all(s["narration_text"] for s in scenes)


def test_short_script_cannot_starve_into_empty_scenes(monkeypatch):
    fake, _calls = _fake_factory()
    monkeypatch.setattr(generation, "_llm_json", fake)
    script = "First point. Second point. Third point. Fourth point."  # 8 words
    scenes = asyncio.run(generation.generate_scene_plan(
        _project(300), {"full_script": script},
    ))
    assert len(scenes) == 4  # word guard: >= 2 words per scene
    assert all(s["narration_text"] for s in scenes)
    assert " ".join(s["narration_text"] for s in scenes) == script


def test_scene_duration_env_clamp(monkeypatch):
    monkeypatch.setenv("SCENE_DURATION_SECONDS", "10")
    assert generation._scene_duration_seconds() == 10
    monkeypatch.setenv("SCENE_DURATION_SECONDS", "999")
    assert generation._scene_duration_seconds() == 30
    monkeypatch.setenv("SCENE_DURATION_SECONDS", "junk")
    assert generation._scene_duration_seconds() == 10
