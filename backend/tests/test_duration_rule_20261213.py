"""Troy duration rule (13 Dec 2026): +-5% at per-voice rates, no silent retarget."""
from app.timing import target_word_count, voice_wpm, words_per_minute


def test_measured_voice_rate():
    assert voice_wpm("aussie-expressive-male") == 200
    assert voice_wpm("HhZz3hiP5lrqMIJOxTVX") == 200
    assert words_per_minute("aussie-expressive-male") == 200


def test_unmeasured_voice_uses_default():
    assert voice_wpm("warm-storyteller-male") == 185
    assert voice_wpm(None) == 185


def test_sixty_second_budget_at_voice_rate():
    # 60s target -> 57.5s narration at 200wpm = 192 spoken words
    assert target_word_count(57.5, voice="aussie-expressive-male") == 192
    # default voice keeps the 185 calibration
    assert target_word_count(57.5) == 177


def test_ollama_calls_price_at_zero():
    from app.cost_telemetry import price_call_usd
    usd, estimated = price_call_usd(1200, 800, provider="ollama", model="qwen2.5:3b-instruct")
    assert usd == 0.0 and estimated is False
