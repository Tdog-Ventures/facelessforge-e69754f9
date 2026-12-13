"""Per-attach Gemini judge budget cap (Troy, 13 Dec 2026).

Failure loops (recovery tiers re-judging pools) burned ~7,700 judge-call
equivalents in four days while a normal 90s video needs ~18 calls. The
cap bounds judge calls per attach operation at
max(FF_JUDGE_CAP_FLOOR, scenes_needing_footage * FF_JUDGE_CAP_PER_SCENE),
stops judging at the cap, and records the shortfall honestly. The
judge-outage fast-fail (6 vision_failed aborts the scene) is separate
and must keep working: a cap stop is never a judge failure.
"""
from __future__ import annotations

import asyncio

import pytest

from backend.app import api_limits, asset_relevance, cost_telemetry


def _budget(monkeypatch, floor=120, per_scene=3):
    monkeypatch.setenv("FF_JUDGE_CAP_FLOOR", str(floor))
    monkeypatch.setenv("FF_JUDGE_CAP_PER_SCENE", str(per_scene))
    return api_limits.OperationBudget()


def test_cap_scales_with_scenes_needing_footage(monkeypatch):
    budget = _budget(monkeypatch)
    assert budget.set_judge_cap(6) == 120          # floor wins for small ops
    assert budget.set_judge_cap(40) == 120         # 40*3 == floor
    assert budget.set_judge_cap(180) == 540        # 30-min video scales up
    assert budget.judge_snapshot()["scenes_needing_footage"] == 180


def test_cap_env_override_and_disable(monkeypatch):
    budget = _budget(monkeypatch, floor=5, per_scene=1)
    assert budget.set_judge_cap(6) == 6
    disabled = _budget(monkeypatch, floor=0, per_scene=0)
    assert disabled.set_judge_cap(50) is None
    for _ in range(500):
        assert disabled.take_judge_call() is True
    assert disabled.judge_cap_hit is False


def test_take_judge_call_stops_at_cap(monkeypatch):
    budget = _budget(monkeypatch, floor=3, per_scene=0)
    budget.set_judge_cap(1)
    assert [budget.take_judge_call() for _ in range(5)] == [True, True, True, False, False]
    assert budget.judge_calls == 3
    assert budget.judge_cap_hit is True
    assert budget.exhausted_reason == "judge_budget_exhausted"
    snap = budget.judge_snapshot()
    assert snap["cap"] == 3 and snap["calls_used"] == 3 and snap["cap_hit"] is True


def test_judge_frame_returns_cap_reason_without_network(monkeypatch):
    monkeypatch.setenv("FF_ALLOW_PAID_API_CALLS", "1")
    budget = _budget(monkeypatch, floor=1, per_scene=0)
    budget.set_judge_cap(1)
    assert budget.take_judge_call() is True  # cap now exhausted
    token = api_limits.bind_budget(budget)
    try:
        verdict = asyncio.run(asset_relevance.judge_frame(b"img", "image/jpeg", "narration", "query"))
    finally:
        api_limits.unbind_budget(token)
    assert verdict == {"accepted": False, "score": None, "reason": "judge_budget_exhausted"}


def _candidate(i: int) -> dict:
    return {
        "external_id": f"clip-{i}",
        "download_url": f"https://example.test/{i}.mp4",
        "preview_url": f"https://example.test/{i}.jpg",
        "title": f"bridge clip {i}",
        "source": "pexels",
        "media_type": "stock_video",
        "duration": 10,
        "width": 1280,
        "height": 720,
    }


def _stub_inspect(counter: dict):
    async def _inspect(candidate, scene, query):
        counter["inspected"] += 1
        if not api_limits.judge_call_permitted():
            return asset_relevance._reject(candidate, "judge_budget_exhausted")
        counter["judged"] += 1
        accepted = dict(candidate)
        accepted["visual_relevance"] = {"accepted": True, "score": 90, "reason": "ok"}
        accepted["relevance_score"] = 90
        return accepted

    return _inspect


def test_select_stops_judging_at_scaled_cap(monkeypatch):
    monkeypatch.setenv("PREFILTER_ENABLED", "false")
    budget = _budget(monkeypatch, floor=8, per_scene=0)
    budget.set_judge_cap(3)
    token = api_limits.bind_budget(budget)
    counter = {"inspected": 0, "judged": 0}
    monkeypatch.setattr(asset_relevance, "_inspect_one", _stub_inspect(counter))
    scene = {"narration_text": "Sydney Harbour Bridge", "search_terms": ["bridge"]}
    pool = [_candidate(i) for i in range(30)]
    try:
        accepted, rejected = asyncio.run(
            asset_relevance.select_footage_candidates(pool, scene, "bridge", needed=10)
        )
    finally:
        api_limits.unbind_budget(token)
    assert counter["judged"] == 8                      # cap honoured exactly
    assert budget.judge_calls == 8
    assert len(accepted) == 8                          # work done before cap kept
    assert budget.judge_cap_hit is True
    cap_rejects = [r for r in rejected if r.get("reject_reason") == "judge_budget_exhausted"]
    assert cap_rejects, "uninspected remainder must be stamped judge_budget_exhausted"
    assert counter["inspected"] <= 12                  # loop stopped, pool not ground


def test_select_normal_attach_unaffected(monkeypatch):
    monkeypatch.setenv("PREFILTER_ENABLED", "false")
    budget = _budget(monkeypatch)  # default floor 120
    budget.set_judge_cap(3)
    token = api_limits.bind_budget(budget)
    counter = {"inspected": 0, "judged": 0}
    monkeypatch.setattr(asset_relevance, "_inspect_one", _stub_inspect(counter))
    scene = {"narration_text": "Sydney Harbour Bridge", "search_terms": ["bridge"]}
    pool = [_candidate(i) for i in range(6)]
    try:
        accepted, rejected = asyncio.run(
            asset_relevance.select_footage_candidates(pool, scene, "bridge", needed=3)
        )
    finally:
        api_limits.unbind_budget(token)
    assert len(accepted) == 3
    assert budget.judge_cap_hit is False
    assert not [r for r in rejected if r.get("reject_reason") == "judge_budget_exhausted"]


def test_cap_reason_is_not_a_judge_failure():
    """The fast-fail counts vision_failed only; a cap stop must not trip it."""
    verdict = asset_relevance._reject(_candidate(1), "judge_budget_exhausted")
    failures = sum(
        1 for v in [verdict] if isinstance(v, dict) and v.get("reject_reason") == "vision_failed"
    )
    assert failures == 0


class _FakeCursor:
    def __init__(self, docs):
        self._docs = docs

    async def to_list(self, _limit=None):
        return list(self._docs)


class _FakeEvents:
    def __init__(self, docs):
        self._docs = docs

    def find(self, query, projection=None):
        kinds = set((query.get("call_kind") or {}).get("$in") or [])
        return _FakeCursor([d for d in self._docs if d.get("call_kind") in kinds])


class _FakeDb:
    def __init__(self, docs):
        self.cost_events = _FakeEvents(docs)


def test_judge_qa_daily_spend_sums_judge_and_qa_only():
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    db = _FakeDb([
        {"call_kind": "relevance_judge", "cost_aud": 0.30, "ts": now},
        {"call_kind": "visual_qa", "cost_aud": 0.25, "ts": now},
        {"call_kind": "llm_json", "cost_aud": 9.99, "ts": now},
    ])
    total = asyncio.run(cost_telemetry.judge_qa_spend_today_aud(db, "p1", now=now))
    assert total == pytest.approx(0.55)
