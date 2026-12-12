from unittest.mock import AsyncMock

import pytest

from app import generation, render
from app.routes import longform


@pytest.mark.asyncio
async def test_longform_openrouter_fails_closed_without_static_fallback_opt_in(monkeypatch):
    monkeypatch.setattr(longform, "OPENROUTER_API_KEY", "")
    monkeypatch.delenv("ALLOW_STATIC_TEMPLATE_FALLBACK", raising=False)
    with pytest.raises(RuntimeError, match="silent static script fallback is disabled"):
        await longform._call_openrouter_10min("Acme", "Builder")

    monkeypatch.setenv("ALLOW_STATIC_TEMPLATE_FALLBACK", "true")
    payload = await longform._call_openrouter_10min("Acme", "Builder")
    assert payload["template_fallback"] is True
    assert payload["monetization_eligible"] is False


def test_longform_render_rejects_empty_broll_noise_fallback_by_default(tmp_path, monkeypatch):
    monkeypatch.setattr(longform, "STORAGE_DIR", tmp_path)
    monkeypatch.delenv("ALLOW_STATIC_TEMPLATE_FALLBACK", raising=False)
    with pytest.raises(ValueError, match="synthetic navy/noise placeholder rendering is disabled"):
        longform._render_longform("job1", "Acme", "Builder", "script", [], target_seconds=60)


@pytest.mark.asyncio
async def test_generation_fails_closed_in_production_when_llm_unavailable(monkeypatch):
    monkeypatch.setenv("FACELESSFORGE_ENV", "production")
    monkeypatch.delenv("ALLOW_DETERMINISTIC_TEMPLATE_FALLBACK", raising=False)
    monkeypatch.setattr(generation, "_llm_json", AsyncMock(return_value=None))
    with pytest.raises(RuntimeError, match="silent deterministic template fallback is disabled"):
        await generation.generate_script({"id": "p1", "topic": "How solar panels work", "duration_seconds": 30})


def test_render_release_eligibility_blocks_template_fallback():
    assert render.release_eligible_after_qa(
        commercial=False,
        deterministic_blocked=[],
        video_qa={"release_eligible": True},
        verification_passed=True,
        template_fallback=True,
    ) is False
