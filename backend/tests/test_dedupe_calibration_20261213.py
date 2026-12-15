"""13 Dec 2026 fixes: title dedupe must not starve 10s scenes; script
budgets use the calibrated speaking rate and spoken-word counts."""
from __future__ import annotations

import pytest

from backend.app import asset_dedupe, generation
from backend.app.timing import target_word_count, words_per_minute


def test_distinct_archival_photos_of_one_subject_survive():
    titles = [
        "Sydney Harbour Bridge under construction.jpg",
        "Sydney Harbour Bridge construction with ferries in Sydney Cove.jpg",
        "Sydney Harbour Bridge under construction North Shore aerial.jpg",
        "Sydney ferry BELLUBERA and Sydney Harbour Bridge under construction.jpg",
    ]
    cands = [{"title": t, "source": "wikimedia_commons"} for t in titles]
    kept, rejected = asset_dedupe.filter_distinct_titles(cands, [])
    assert len(kept) == 4, rejected


def test_cross_scene_subject_overlap_does_not_block():
    prior = ["Aerial view of Sydney Harbour - the bridge is under construction"]
    cands = [{"title": "Sydney Harbour Bridge under construction seen from Bennelong Point.jpg", "source": "wikimedia_commons"}]
    kept, rejected = asset_dedupe.filter_distinct_titles(cands, prior)
    assert len(kept) == 1


def test_true_title_duplicates_still_drop():
    cands = [
        {"title": "video editing timeline interface software", "source": "pexels"},
        {"title": "video editing timeline interface software", "source": "pexels"},
        {"title": "video editing software timeline interface screen", "source": "pexels"},
    ]
    kept, rejected = asset_dedupe.filter_distinct_titles(cands, [])
    assert len(kept) == 1
    assert len(rejected) == 2


def test_calibrated_rate_and_spoken_word_count():
    assert words_per_minute() == 185
    assert target_word_count(57.5) == 177  # 60s target minus intro
    out = generation._finalize_script({
        "full_script": "In 1932 the bridge opened. 50000 tonnes of steel.",
        "selected_hook": "In 1932 the bridge opened.",
    }, 57.5)
    # digits become spoken words before counting: "nineteen thirty-two"
    assert "1932" not in out["full_script"]
    assert out["word_budget"] == 177
    assert out["estimated_duration"] == int(out["word_count"] * 60 / 185)


def test_prefilter_never_cuts_web_archive_candidates():
    from app.asset_relevance import prefilter_shortlist
    scene = {"narration_text": "Plans for a bridge started to take shape in the early nineteen hundreds.",
             "search_terms": ["early 1900s sydney cityscape"], "visual_direction": "1900s Sydney street"}
    pool = [{"source": "pexels", "title": f"Sydney Harbour Bridge modern {i}", "external_id": str(i),
             "download_url": "https://x/y.mp4"} for i in range(30)]
    pool.append({"source": "wikimedia_commons", "title": "Sydney Ferry BARRENJOEY 1930",
                 "external_id": "w1", "download_url": "https://x/w.jpg"})
    shortlist, cut = prefilter_shortlist(pool, scene, "early 1900s sydney cityscape", needed=1)
    assert any(c["external_id"] == "w1" for c in shortlist)
    assert all(c["source"] != "wikimedia_commons" for c in cut)


@pytest.mark.asyncio
async def test_judge_unavailable_fails_fast(monkeypatch):
    from app import asset_relevance as ar
    async def dead_inspect(candidate, scene, query):
        return ar._reject(candidate, "vision_failed")
    monkeypatch.setattr(ar, "_inspect_one", dead_inspect)
    pool = [{"source": "pexels", "title": f"clip {i}", "external_id": str(i),
             "download_url": "https://x/y.mp4"} for i in range(20)]
    scene = {"narration_text": "A bridge over the harbour.", "search_terms": ["bridge harbour"]}
    with pytest.raises(ar.JudgeUnavailableError):
        await ar.select_footage_candidates(pool, scene, "bridge harbour", needed=3)
