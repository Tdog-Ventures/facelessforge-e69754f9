"""Regression tests for the 28 Dec 2026 live-tree audit fixes."""
from __future__ import annotations

import pytest

from app import asset_relevance, generation, tts


def test_humanize_slug_titles():
    assert generation.humanize_title("why-the-sky-looks-blue") == "Why the Sky Looks Blue"
    assert generation.humanize_title("Why the sky looks blue") == "Why the sky looks blue"


def test_normalize_chapters_drops_marks_past_duration():
    chapters = generation.normalize_chapters(
        [
            {"time": "0:00", "label": "Intro"},
            {"time": "1:30", "label": "Middle"},
            {"time": "4:00", "label": "End"},
        ],
        duration_seconds=30,
    )
    assert chapters == [{"timestamp": "0:00", "title": "Intro"}]


def test_clean_search_terms_prefers_visual_direction_over_narration_filler():
    terms = generation._clean_search_terms(
        ["know", "sometimes", "bright", "beautiful"],
        "You know, sometimes the sky is bright and beautiful.",
        visual_direction="vibrant blue sky with gentle clouds",
    )
    joined = " ".join(terms).lower()
    assert "know" not in terms
    assert "sometimes" not in terms
    assert "sky" in joined or "blue" in joined or "clouds" in joined


def test_keyword_fallback_accepts_blue_sky_stock():
    scene = {
        "narration_text": "You know, sometimes the sky looks blue.",
        "visual_direction": "vibrant blue sky with gentle clouds",
        "search_terms": ["blue sky clouds"],
    }
    candidate = {
        "title": "Fluffy white clouds floating in the bright blue sky.jpg",
        "source_url": "https://example.test/blue-sky-clouds",
        "download_url": "https://example.test/sky.jpg",
        "external_id": "sky-1",
    }
    assert asset_relevance.keyword_relevance_accepts(candidate, scene, "blue sky clouds")


def test_judge_unavailable_reasons_are_not_collapsed():
    assert "local_vision_unconfigured" in asset_relevance.JUDGE_UNAVAILABLE_REASONS
    assert "local_vision_failed" in asset_relevance.JUDGE_UNAVAILABLE_REASONS
    rejected = asset_relevance._reject({"title": "sky"}, "local_vision_unconfigured")
    assert rejected["reject_reason"] == "local_vision_unconfigured"


def test_kokoro_voice_maps_picker_choice():
    assert tts.kokoro_voice_for("aussie-expressive-male") == "bm_george"
    assert tts.kokoro_voice_for("warm-friendly-female") == "af_bella"
    assert tts.kokoro_voice_for(voice_id="hpp4J3VqNfWAUOO0d1Us") == "af_bella"


@pytest.mark.asyncio
async def test_kokoro_failure_falls_back_to_elevenlabs(monkeypatch):
    monkeypatch.setenv("TTS_PROVIDER", "kokoro")
    monkeypatch.setenv("USE_MOCK_TTS", "false")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "configured")
    monkeypatch.delenv("TTS_FALLBACK_PROVIDER", raising=False)

    async def kokoro_down(*_a, **_k):
        raise RuntimeError("sidecar down")

    async def eleven_ok(text, voice_style, tone, project_id, asset_id, scene_id, name_suffix, voice_id=None, api_key_override=None):
        return {
            "id": asset_id, "provider": "elevenlabs", "voice_id": voice_id or "HhZz3hiP5lrqMIJOxTVX",
            "voice_style": voice_style, "duration": 3.0,
        }

    monkeypatch.setattr(tts, "_synthesize_with_kokoro", kokoro_down)
    monkeypatch.setattr(tts, "_synthesize_with_elevenlabs", eleven_ok)

    result = await tts.generate_voiceover(
        "The sky looks blue.", voice_style="narrator", project_id="p1",
    )
    assert result["provider"] == "elevenlabs"
    assert result.get("failover_from") == "kokoro"


@pytest.mark.asyncio
async def test_kokoro_and_elevenlabs_failure_reports_both_errors(monkeypatch):
    monkeypatch.setenv("TTS_PROVIDER", "kokoro")
    monkeypatch.setenv("USE_MOCK_TTS", "false")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "configured")

    async def boom(*_a, **_k):
        raise RuntimeError("provider exploded")

    monkeypatch.setattr(tts, "_synthesize_with_kokoro", boom)
    monkeypatch.setattr(tts, "_synthesize_with_elevenlabs", boom)

    with pytest.raises(RuntimeError, match="provider exploded"):
        await tts.generate_voiceover("Hello there.", voice_style="narrator", project_id="p1")


@pytest.mark.asyncio
async def test_chosen_voice_uses_elevenlabs_when_configured(monkeypatch):
    monkeypatch.setenv("TTS_PROVIDER", "kokoro")
    monkeypatch.setenv("USE_MOCK_TTS", "false")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "configured")
    seen = {}

    async def eleven_ok(text, voice_style, tone, project_id, asset_id, scene_id, name_suffix, voice_id=None, api_key_override=None):
        seen["voice_id"] = voice_id
        seen["voice_style"] = voice_style
        return {"id": asset_id, "provider": "elevenlabs", "voice_id": voice_id, "duration": 2.0}

    async def kokoro_should_not_run(*_a, **_k):
        raise AssertionError("Kokoro must not run when ElevenLabs can honour the chosen voice")

    monkeypatch.setattr(tts, "_synthesize_with_elevenlabs", eleven_ok)
    monkeypatch.setattr(tts, "_synthesize_with_kokoro", kokoro_should_not_run)

    result = await tts.generate_voiceover(
        "Hello there.",
        voice_style="avago-bling",
        voice_id="LMccyvLB3eNj1UYveh6q",
        project_id="p1",
    )
    assert result["provider"] == "elevenlabs"
    assert seen["voice_id"] == "LMccyvLB3eNj1UYveh6q"


def test_provider_info_reports_elevenlabs_when_key_configured(monkeypatch):
    monkeypatch.setenv("USE_MOCK_TTS", "false")
    monkeypatch.setenv("TTS_PROVIDER", "kokoro")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "configured")
    info = tts.provider_info()
    assert info["provider"] == "elevenlabs"
    assert info["elevenlabs_configured"] is True
