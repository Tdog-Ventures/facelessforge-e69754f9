"""Attach judge budget at 10s scenes (13 Dec 2026): short scenes must get
enough judged candidates to reach the 3-distinct-clip render floor."""
from __future__ import annotations

from backend.app import asset_relevance, scene_terms


def test_judge_cap_for_10s_scene_covers_floor_search():
    assert scene_terms.min_distinct_clips(10) == 3
    assert scene_terms.scene_judge_cap(10) >= 30
    assert scene_terms.scene_judge_cap(5) >= 30


def test_judge_cap_still_scales_for_long_scenes():
    assert scene_terms.scene_judge_cap(30) >= scene_terms.scene_judge_cap(10)


def test_prefilter_shortlist_wide_enough_for_short_scenes():
    pool = [{"title": f"candidate {i}", "preview_url": f"https://x/{i}"} for i in range(40)]
    scene = {"narration_text": "Sydney Harbour Bridge construction workers", "search_terms": ["bridge"]}
    shortlist, cut = asset_relevance.prefilter_shortlist(pool, scene, "bridge", needed=3)
    assert len(shortlist) >= 12
    assert len(shortlist) + len(cut) == 40
