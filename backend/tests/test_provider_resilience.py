from unittest.mock import AsyncMock

import httpx
import pytest

from app import billing_dodo, tts


def test_dodo_mapping_detects_duplicate_and_crossed_product_ids(monkeypatch):
    monkeypatch.setenv("DODO_PRODUCT_CREATOR", "pdt_shared_id")
    monkeypatch.setenv("DODO_PRODUCT_PRO", "pdt_shared_id")
    report = billing_dodo.validate_dodo_product_mapping()
    assert report["ok"] is False
    assert any("Duplicate Dodo product ID" in msg for msg in report["issues"])

    monkeypatch.setenv("DODO_PRODUCT_CREATOR", "pdt_pro_live")
    monkeypatch.setenv("DODO_PRODUCT_PRO", "pdt_creator_live")
    monkeypatch.setenv("DODO_EXPECTED_PRODUCT_CREATOR", "pdt_creator_live")
    monkeypatch.setenv("DODO_EXPECTED_PRODUCT_PRO", "pdt_pro_live")
    crossed = billing_dodo.validate_dodo_product_mapping()
    assert crossed["ok"] is False
    assert any("DODO_PRODUCT_CREATOR" in msg for msg in crossed["issues"])
    assert any("DODO_PRODUCT_PRO" in msg for msg in crossed["issues"])


@pytest.mark.asyncio
async def test_tts_fails_over_from_elevenlabs_quota_error_to_kokoro(monkeypatch):
    monkeypatch.setenv("TTS_PROVIDER", "elevenlabs")
    monkeypatch.setenv("TTS_FALLBACK_PROVIDER", "kokoro")
    monkeypatch.setenv("USE_MOCK_ELEVENLABS", "false")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-el-key")
    monkeypatch.setenv("KOKORO_TTS_URL", "http://127.0.0.1:8765")

    req = httpx.Request("POST", "https://api.elevenlabs.io/v1/text-to-speech/voice")
    quota_err = httpx.HTTPStatusError("quota", request=req, response=httpx.Response(402, request=req))
    monkeypatch.setattr(tts, "_synthesize_with_elevenlabs", AsyncMock(side_effect=quota_err))
    monkeypatch.setattr(
        tts,
        "_synthesize_with_kokoro",
        AsyncMock(return_value={"provider": "kokoro", "mock": False, "url": "/audio/x.wav"}),
    )

    res = await tts.generate_voiceover("Hello world", project_id="p1")
    assert res["provider"] == "kokoro"
    assert res["failover_from"] == "elevenlabs"


@pytest.mark.asyncio
async def test_tts_fails_closed_when_kokoro_and_fallback_both_fail(monkeypatch):
    monkeypatch.setenv("TTS_PROVIDER", "kokoro")
    monkeypatch.setenv("TTS_FALLBACK_PROVIDER", "elevenlabs")
    monkeypatch.setenv("USE_MOCK_ELEVENLABS", "false")
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    monkeypatch.setattr(tts, "_synthesize_with_kokoro", AsyncMock(side_effect=RuntimeError("sidecar down")))

    with pytest.raises(RuntimeError, match="no healthy fallback TTS provider succeeded"):
        await tts.generate_voiceover("Hello world", project_id="p1")
