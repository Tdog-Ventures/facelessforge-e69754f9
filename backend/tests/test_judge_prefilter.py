"""Judge pre-filter: metadata shortlist before the vision judge.

The judge remains the final gate; the pre-filter only decides which
candidates are worth a paid judge call.
"""
from app.asset_relevance import prefilter_score, prefilter_shortlist

SCENE = {
    "narration_text": "Queensland rugby league lost for years before Origin",
    "search_terms": ["queensland rugby league"],
    "visual_direction": "archival rugby league",
}
QUERY = "queensland rugby league"


def _cand(title, source="pexels", media_type="stock_video", **kw):
    base = {"title": title, "source": source, "media_type": media_type,
            "source_url": f"https://example.com/{title.replace(' ', '-')}",
            "download_url": "https://example.com/x.mp4", "external_id": title,
            "duration": 20, "width": 1280, "height": 720}
    base.update(kw)
    return base


def test_relevant_title_scores_higher():
    good = _cand("Queensland rugby league team 1924", source="wikimedia_commons", media_type="stock_image")
    junk = _cand("Jellyfish drifting in blue water")
    assert prefilter_score(good, SCENE, QUERY) > prefilter_score(junk, SCENE, QUERY)


def test_shortlist_caps_and_keeps_best():
    pool = [_cand(f"Random clip {i}") for i in range(20)]
    pool.append(_cand("Queensland rugby league state team", source="wikimedia_commons", media_type="stock_image"))
    shortlist, cut = prefilter_shortlist(pool, SCENE, QUERY, needed=3)
    assert len(shortlist) == 6  # max(minimum 6, 3*2)
    assert len(cut) == 15
    assert any("Queensland rugby league" in c["title"] for c in shortlist)


def test_prefilter_disabled_env(monkeypatch):
    monkeypatch.setenv("PREFILTER_ENABLED", "false")
    pool = [_cand(f"Clip {i}") for i in range(10)]
    shortlist, cut = prefilter_shortlist(pool, SCENE, QUERY, needed=2)
    assert len(shortlist) == 10 and cut == []
