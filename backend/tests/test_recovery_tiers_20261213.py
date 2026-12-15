"""Scene-recovery must run its alternate tiers, not re-grind the originals.

13 Dec 2026: _run_tiers(tier_list, cap) iterated the outer `tiers`
variable, so the recovery call re-ran the exhausted original search
terms forever (200+ judge calls on one scene, zero recovery). The fix
iterates tier_list. Guard both halves: recovery produces alternate
terms, and the tier runner consumes the list it is given.
"""
import pathlib

from app.scene_terms import recovery_query_tiers


def test_recovery_tiers_offer_alternate_angles():
    scene = {
        "narration_text": "By the early nineteen hundreds, the city was growing fast. Plans for a bridge started to take shape.",
        "search_terms": ["Sydney 1900s city growth", "Sydney Harbour Bridge blueprints"],
        "visual_direction": "Growing Sydney cityscape, bridge design sketches",
    }
    project = {"topic": "The history of the Sydney Harbour Bridge", "niche": "history"}
    tiers = recovery_query_tiers(scene, project, scene["search_terms"])
    flat = [t for tier in tiers for t in tier]
    assert flat, "recovery must offer alternate terms for a short scene"
    assert all(t not in scene["search_terms"] for t in flat)


def test_tier_runner_iterates_passed_tiers():
    src = pathlib.Path("backend/app/routes/api.py").read_text()
    assert "for tier in tier_list:" in src
    assert "async def _run_tiers(tier_list, cap: int)" in src


def test_recovery_terms_mine_visual_era_and_subjects():
    scene = {
        "narration_text": "By the early nineteen hundreds, the city was growing fast. Plans for a bridge started to take shape.",
        "search_terms": ["Sydney 1900s city growth", "Sydney Harbour Bridge blueprints"],
        "visual_direction": "Growing Sydney cityscape in the early 1900s, horse-drawn carriages, architectural sketches and blueprints of bridge designs",
    }
    project = {"topic": "The history of the Sydney Harbour Bridge", "niche": "history"}
    tiers = recovery_query_tiers(scene, project, scene["search_terms"])
    flat = [t.casefold() for tier in tiers for t in tier]
    assert any("1900s" in t for t in flat), flat
    assert any("blueprint" in t or "sketch" in t for t in flat), flat
