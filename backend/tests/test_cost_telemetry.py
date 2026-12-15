"""Cost telemetry: pricing math, fail-open recording, receipt aggregation."""
from types import SimpleNamespace

import pytest

from app import cost_telemetry


def test_price_call_with_tokens():
    usd, estimated = cost_telemetry.price_call_usd(1_000_000, 1_000_000)
    assert estimated is False
    assert usd == pytest.approx(0.75 + 3.72)  # billed rates, Google billing 13 Dec 2026


def test_price_call_missing_usage_is_estimated():
    usd, estimated = cost_telemetry.price_call_usd(None, None)
    assert estimated is True
    assert usd == pytest.approx(0.01)


def test_usage_counts_from_response():
    resp = SimpleNamespace(usage_metadata=SimpleNamespace(
        prompt_token_count=1200, candidates_token_count=80, total_token_count=1280))
    assert cost_telemetry._usage_counts(resp) == (1200, 80)


class _Coll:
    def __init__(self):
        self.docs = []

    async def insert_one(self, doc):
        self.docs.append(doc)

    def find(self, query, projection=None):
        docs = [d for d in self.docs if all(d.get(k) == v for k, v in query.items())]

        class _Cursor:
            async def to_list(self, n):
                return docs[:n]
        return _Cursor()


@pytest.mark.asyncio
async def test_record_and_receipt(monkeypatch):
    db = SimpleNamespace(cost_events=_Coll(), cost_receipts=_Coll())
    monkeypatch.setattr("app.db.get_db", lambda: db)
    cost_telemetry.set_context(project_id="proj-1", scene_id="scene-1")
    resp = SimpleNamespace(usage_metadata=SimpleNamespace(
        prompt_token_count=1000, candidates_token_count=50, total_token_count=1050))
    doc = await cost_telemetry.record_model_call(
        call_kind="relevance_judge", model="gemini-test", response=resp, latency_ms=42)
    assert doc is not None
    assert doc["project_id"] == "proj-1"
    assert doc["estimated"] is False
    assert doc["cost_usd"] == pytest.approx(1000 / 1e6 * 0.75 + 50 / 1e6 * 3.72, abs=1e-9)
    receipt = await cost_telemetry.build_receipt("proj-1")
    assert receipt["total_calls"] == 1
    assert receipt["total_cost_usd"] == pytest.approx(doc["cost_usd"], abs=1e-9)
    assert receipt["by_kind"]["relevance_judge"]["calls"] == 1


@pytest.mark.asyncio
async def test_record_fail_open(monkeypatch):
    def boom():
        raise RuntimeError("db down")
    monkeypatch.setattr("app.db.get_db", boom)
    doc = await cost_telemetry.record_model_call(
        call_kind="relevance_judge", model="gemini-test", input_tokens=10, output_tokens=5)
    assert doc is None  # fail-open, never raises
