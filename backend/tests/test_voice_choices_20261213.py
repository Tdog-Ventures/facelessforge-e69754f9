"""Voice picker (Troy, 13 Dec 2026): Avago Bling added, Adwewin Bling
recognisable by name, banned-voice guard untouched."""
from __future__ import annotations

from backend.app import tts


def test_avago_bling_resolves_to_its_elevenlabs_voice():
    voice_id, choice = tts.resolve_voice_choice("avago-bling")
    assert voice_id == "LMccyvLB3eNj1UYveh6q"
    assert choice == "avago-bling"
    entry = tts.VOICE_CHOICE_BY_ID["avago-bling"]
    assert entry["label"] == "Avago Bling — Aussie male"


def test_adwewin_bling_label_keeps_stable_id():
    entry = tts.VOICE_CHOICE_BY_ID["aussie-warm-female"]
    assert entry["label"] == "Adwewin Bling — Aussie & warm female"
    assert entry["voice_id"] == "45QK5CxiD3FlRfGSmrSb"
    voice_id, choice = tts.resolve_voice_choice("aussie-warm-female")
    assert (voice_id, choice) == ("45QK5CxiD3FlRfGSmrSb", "aussie-warm-female")


def test_banned_voice_still_blocked():
    guarded = tts._guard_voice_id("f1cjR1nonQ70hmW0yRhF")
    assert guarded != "f1cjR1nonQ70hmW0yRhF"


def test_default_voice_unchanged():
    assert tts.DEFAULT_VOICE_CHOICE == "aussie-expressive-male"
    assert len(tts.VOICE_CHOICES) == 9  # troy-clone removed 13 Dec 2026 (BYOK personal clones)
