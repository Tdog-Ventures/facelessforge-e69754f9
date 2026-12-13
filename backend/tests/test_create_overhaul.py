"""Create Project overhaul (13 Dec 2026): voices, tone settings, visual params, paste-script."""
import asyncio
import pytest
from fastapi import HTTPException

from app.tts import (
    VOICE_CHOICES, TONE_VOICE_SETTINGS, resolve_voice_choice,
    voice_settings_for, _voice_id_for, _voice_id, BANNED_VOICE_IDS,
)
from app.generation import visual_style_params, goal_cta_directive, _scene_visual_prompt
from app.render import style_grade, _ken_burns_filter


def test_voice_choices_are_real_and_banned_free():
    assert len(VOICE_CHOICES) >= 8
    for c in VOICE_CHOICES:
        assert c["voice_id"].lower() not in BANNED_VOICE_IDS
        assert c["label"] and c["description"] and c["pairs_with"]
    labels = " ".join(c["label"] for c in VOICE_CHOICES).lower()
    assert "narrator" not in labels
    aussie = [c for c in VOICE_CHOICES if "aussie" in c["label"].lower()]
    assert len(aussie) >= 2  # male + female Australian options


def test_resolve_voice_choice_paths():
    vid, cid = resolve_voice_choice("deep-dramatic-male")
    assert cid == "deep-dramatic-male" and vid == "nPczCjzI2devNBz1zQrb"
    vid, cid = resolve_voice_choice("neutral male narrator")  # legacy label
    assert cid == "aussie-expressive-male"
    vid, _ = resolve_voice_choice("f1cjR1nonQ70hmW0yRhF")  # banned clone
    assert vid.lower() not in BANNED_VOICE_IDS
    vid, cid = resolve_voice_choice(None)
    assert cid == "aussie-expressive-male"
    assert _voice_id().lower() not in BANNED_VOICE_IDS
    assert _voice_id_for("NEUTRAL_MALE_NARRATOR").lower() not in BANNED_VOICE_IDS


def test_tone_voice_settings_all_six_tones():
    assert set(TONE_VOICE_SETTINGS) == {
        "calm-authoritative", "curious-expert", "cinematic",
        "energetic", "mysterious", "warm-narrative",
    }
    energetic = voice_settings_for("energetic")
    calm = voice_settings_for("calm-authoritative")
    assert energetic["style"] > calm["style"]
    assert energetic["stability"] < calm["stability"]
    for s in TONE_VOICE_SETTINGS.values():
        assert 0 <= s["stability"] <= 1 and 0 <= s["similarity_boost"] <= 1 and 0 <= s["style"] <= 1


def test_visual_style_params_differ():
    cinematic = visual_style_params("cinematic b-roll")
    archival = visual_style_params("archival + painterly")
    moody = visual_style_params("moody minimal")
    cards = visual_style_params("stock + text cards")
    assert archival["source_preference"] == "archive_first"
    assert cinematic["source_preference"] == "stock"
    assert moody["grade"] != cinematic["grade"]
    assert cards["text_card_density"] == "high"
    assert visual_style_params("bogus")["source_preference"] == "stock"


def test_scene_prompt_carries_style_directive():
    out = _scene_visual_prompt(["Scene one narration."], narration_dur=87.5, target_dur=90,
                               scene_duration=30, topic="Bridges", niche="history",
                               visual_style="archival + painterly")
    assert "archival" in out.lower()
    assert "archive_first" not in out  # directive in words, not raw params


def test_goal_cta_directive():
    out = goal_cta_directive({"monetisation_intent": "Sell my product", "cta_goal": "Buy product"})
    assert "selling" in out.lower() and "buy" in out.lower()
    out2 = goal_cta_directive({"monetisation_intent": "ads", "cta_goal": "subscribe"})
    assert "watch time" in out2.lower() and "subscribe" in out2.lower()


def test_render_grade_wired():
    assert style_grade({"visual_style": "moody minimal"}) != style_grade({"visual_style": "cinematic b-roll"})
    vf = _ken_burns_filter("zoom_in", 1080, 1920, grade=style_grade({"visual_style": "moody minimal"}))
    assert "saturation=0.75" in vf
    vf2 = _ken_burns_filter("zoom_in", 1080, 1920)
    assert "saturation=0.75" not in vf2


def test_create_model_accepts_script_text_and_voice():
    from app.models import ProjectCreate
    body = ProjectCreate(
        name="Paste test", niche="history", topic="A topic that is long enough",
        audience="general", tone="energetic", target_duration=120,
        voice_style="aussie-expressive-male", voice_id="HhZz3hiP5lrqMIJOxTVX",
        aspect_ratio="16:9", script_text="word " * 40,
    )
    assert body.script_text.startswith("word")
    assert body.aspect_ratio == "16:9"
