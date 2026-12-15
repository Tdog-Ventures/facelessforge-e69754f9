"""Long-form scripts generate in sections (13 Dec 2026): a single LLM
call cannot emit a ~6,000-word JSON script without truncating."""
import pytest

from backend.app import generation


@pytest.mark.asyncio
async def test_sectioned_script_assembles_to_budget(monkeypatch):
    calls = []

    async def fake_llm(system, user, cache_key=""):
        calls.append(cache_key)
        if cache_key.endswith("-outline"):
            return {
                "hook_option_one": "h1", "hook_option_two": "h2", "hook_option_three": "h3",
                "selected_hook": "h1",
                "sections": [{"title": f"Part {i}", "beats": "beats", "words": 800} for i in range(3)],
            }
        return {"section_text": " ".join(["word"] * 800)}

    monkeypatch.setattr(generation, "_llm_json", fake_llm)
    project = {"id": "lf1", "topic": "Bridge history", "niche": "history", "tone": "calm-authoritative"}
    out = await generation._generate_script_sectioned(project, 2400, 720)
    assert out is not None
    assert len(out["full_script"].split()) == 2400
    assert out["retention_beats"] == ["Part 0", "Part 1", "Part 2"]
    assert calls[0].endswith("-outline") and len(calls) == 4


@pytest.mark.asyncio
async def test_sectioned_script_aborts_on_empty_section(monkeypatch):
    async def fake_llm(system, user, cache_key=""):
        if cache_key.endswith("-outline"):
            return {"sections": [{"title": "A", "beats": "b", "words": 800}]}
        return {"section_text": ""}

    monkeypatch.setattr(generation, "_llm_json", fake_llm)
    project = {"id": "lf2", "topic": "Bridge history"}
    assert await generation._generate_script_sectioned(project, 2400, 720) is None
