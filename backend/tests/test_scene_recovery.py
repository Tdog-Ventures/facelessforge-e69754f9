"""Scene-recovery retry: alternate narration-derived search angles.

A scene the main query tiers leave short gets new queries built from
what its narration names. The judge and licence gates are unchanged.
"""
from app.scene_terms import recovery_query_tiers, _narration_entities

PROJECT = {"topic": "State Origin history", "niche": "rugby league"}
SCENE3 = {
    "narration_text": "Queensland won 20 to 10. Meninga kicked seven from seven. That one night changed everything.",
    "search_terms": ["queensland rugby league"],
    "visual_direction": "queensland celebration",
}


def test_entities_find_named_people():
    ents = _narration_entities(SCENE3["narration_text"])
    assert "Meninga" in ents
    assert "Queensland" in ents


def test_recovery_terms_use_entities_and_topic():
    tiers = recovery_query_tiers(SCENE3, PROJECT, tried_terms=["queensland rugby league"])
    flat = [t for tier in tiers for t in tier]
    assert any("Meninga" in t for t in flat), flat
    assert any("State Origin" in t for t in flat), flat
    assert "queensland rugby league" not in [t.casefold() for t in flat]


def test_recovery_excludes_tried_terms():
    tiers = recovery_query_tiers(SCENE3, PROJECT, tried_terms=["Meninga State Origin history", "Meninga"])
    flat = [t.casefold() for tier in tiers for t in tier]
    assert "meninga" not in flat


def test_recovery_handles_empty_narration():
    tiers = recovery_query_tiers({"narration_text": ""}, PROJECT, tried_terms=[])
    flat = [t for tier in tiers for t in tier]
    assert flat  # topic-based angles still produced


def test_entities_drop_sentence_initial_grammar():
    ents = _narration_entities(
        "Queensland won 20 to 10. Meninga kicked seven from seven. "
        "From 1982, it became a best-of-three series. Then came the dynasty, "
        "2006 to 2013, with Smith, Thurston, Slater and Cronk."
    )
    assert "Meninga" in ents and "Smith" in ents and "1982" in ents
    assert "From" not in ents and "Then" not in ents and "That" not in ents
