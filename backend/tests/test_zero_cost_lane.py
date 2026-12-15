"""Zero-cost lane tests (Troy, 14 Dec 2026): local judge routing, the
402 latch, the per-run spend brake, and local QA aggregation.

All provider HTTP is mocked; conftest already forbids paid calls.
"""
from __future__ import annotations

import json

import pytest

from app import api_limits, asset_relevance, cost_telemetry, video_qa


@pytest.fixture(autouse=True)
def _reset_state(monkeypatch):
    api_limits._gemini_depleted = False
    api_limits._run_spend_aud.clear()
    monkeypatch.setenv("FF_JUDGE_RUN_BUDGET_AUD", "0.50")
    yield
    api_limits._gemini_depleted = False
    api_limits._run_spend_aud.clear()


def test_provider_env_resolution(monkeypatch):
    monkeypatch.setenv("FF_JUDGE_PROVIDER", "ollama")
    assert api_limits.judge_provider() == "ollama"
    monkeypatch.setenv("FF_JUDGE_PROVIDER", "gemini")
    assert api_limits.judge_provider() == "gemini"
    monkeypatch.setenv("FF_JUDGE_PROVIDER", "auto")
    assert api_limits.judge_provider() == "gemini"
    api_limits.mark_gemini_depleted()
    assert api_limits.judge_provider() == "ollama"


def test_run_budget_brake():
    api_limits.begin_run("proj-1")
    assert not api_limits.run_budget_exhausted()
    api_limits.record_run_spend(0.30)
    assert not api_limits.run_budget_exhausted()
    api_limits.record_run_spend(0.25)
    assert api_limits.run_budget_exhausted()
    assert api_limits.judge_call_permitted() is False
    snap = api_limits.run_budget_snapshot()
    assert snap["ceiling_aud"] == 0.50
    assert snap["spent_aud"] == pytest.approx(0.55)
    assert snap["exhausted"] is True
    # A fresh run resets the accumulator.
    api_limits.begin_run("proj-1")
    assert api_limits.run_spend_aud() == 0.0
    assert api_limits.judge_call_permitted() is True


def test_run_budget_disabled_at_zero(monkeypatch):
    monkeypatch.setenv("FF_JUDGE_RUN_BUDGET_AUD", "0")
    api_limits.begin_run("proj-1")
    api_limits.record_run_spend(99.0)
    assert not api_limits.run_budget_exhausted()


def test_gemini_rates_match_billing_evidence():
    # Google billing 13 Dec 2026: input A$1.66/1.462M tok, output
    # A$2.16/381,945 tok at USD_AUD 1.52 → US$0.75 / US$3.72 per 1M.
    usd, estimated = cost_telemetry.price_call_usd(1_000_000, 1_000_000, provider="gemini")
    assert estimated is False
    assert usd == pytest.approx(0.75 + 3.72)
    usd0, _ = cost_telemetry.price_call_usd(5_000, 500, provider="ollama")
    assert usd0 == 0.0


class _FakeResponse:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"http {self.status_code}")

    def json(self):
        return self._payload


class _FakeOllamaClient:
    """Records calls; answers show/caption/judge by prompt shape."""

    calls = []

    def __init__(self, *a, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, json=None):
        _FakeOllamaClient.calls.append((url, json))
        if url.endswith("/api/show"):
            return _FakeResponse({"capabilities": ["vision", "completion"]})
        prompt = (json or {}).get("prompt", "")
        if "What is the main subject" in prompt:
            return _FakeResponse({"response": "A steel arch bridge over harbour water with traffic.",
                                  "prompt_eval_count": 40, "eval_count": 18})
        import json as _json
        return _FakeResponse({"response": _json.dumps(
            {"same_subject": True, "score": 88, "reason": "bridge matches brief"}),
            "prompt_eval_count": 90, "eval_count": 22})


@pytest.mark.asyncio
async def test_local_judge_two_step(monkeypatch):
    import httpx

    monkeypatch.setenv("FF_LOCAL_VISION_MODEL", "moondream:latest")
    monkeypatch.setattr(httpx, "AsyncClient", _FakeOllamaClient)
    recorded = []

    async def _record(**kw):
        recorded.append(kw)

    monkeypatch.setattr(cost_telemetry, "record_model_call", _record)
    verdict = await asset_relevance.judge_local_frame(
        b"\xff\xd8fakejpeg", "Scene: bridge carries traffic", "harbour bridge")
    assert verdict["accepted"] is True
    assert verdict["score"] == 88
    assert verdict["judge_provider"] == "ollama"
    assert verdict["subject_center"] == {"x": 0.5, "y": 0.5}
    assert len(recorded) == 2
    assert all(r["provider"] == "ollama" for r in recorded)


@pytest.mark.asyncio
async def test_judge_frame_ollama_routing_and_cap(monkeypatch):
    monkeypatch.setenv("FF_JUDGE_PROVIDER", "ollama")
    monkeypatch.setenv("FF_LOCAL_VISION_MODEL", "moondream:latest")
    import httpx

    monkeypatch.setattr(httpx, "AsyncClient", _FakeOllamaClient)

    async def _record(**kw):
        return None

    monkeypatch.setattr(cost_telemetry, "record_model_call", _record)
    verdict = await asset_relevance.judge_frame(b"\xff\xd8x", "image/jpeg", "n", "q")
    assert verdict["accepted"] is True
    # Run ceiling reached → judging stops with the honest reason.
    api_limits.begin_run("proj-cap")
    api_limits.record_run_spend(0.50)
    verdict2 = await asset_relevance.judge_frame(b"\xff\xd8x", "image/jpeg", "n", "q")
    assert verdict2 == {"accepted": False, "score": None, "reason": "judge_budget_exhausted"}


def test_ollama_qa_evaluator_aggregation(monkeypatch, tmp_path):
    monkeypatch.setenv("FF_LOCAL_VISION_MODEL", "moondream:latest")
    from PIL import Image

    frames = []
    for i in range(16):
        p = tmp_path / f"frame_{i:03d}.png"
        Image.new("RGB", (108, 192), (40, 90, 160)).save(p)
        frames.append({"frame_ref": p.name, "timestamp": float(i), "path": str(p)})

    def _fake_generate(model, prompt, image_b64=None, fmt=None):
        if image_b64:
            return {"response": "Frames show a bridge over water.", "prompt_eval_count": 10, "eval_count": 8}
        return {"response": json.dumps({"status": "PASS", "score": 85, "issues": []}),
                "prompt_eval_count": 10, "eval_count": 8}

    evaluator = video_qa._ollama_evaluator()
    assert evaluator is not None
    # Patch the inner generator by rebuilding with a stubbed httpx layer is
    # overkill; instead monkeypatch httpx.Client used inside _generate.
    import httpx

    class _Client:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, json=None):
            body = json or {}
            payload = _fake_generate(body.get("model"), body.get("prompt", ""),
                                     (body.get("images") or [None])[0], body.get("format"))
            return _FakeResponse(payload)

    monkeypatch.setattr(httpx, "Client", _Client)
    raw = evaluator("job-1", frames)
    result = video_qa.validate_visual_result(raw, video_id="job-1", frame_count=16)
    assert result.status == "PASS"
    assert result.score == 85
    assert result.issues == []


def test_operator_provider_resolution(monkeypatch):
    monkeypatch.setenv("FF_JUDGE_PROVIDER", "operator")
    assert api_limits.judge_provider() == "operator"


@pytest.mark.asyncio
async def test_operator_verdict_file(monkeypatch, tmp_path):
    import json as _json

    monkeypatch.setenv("FF_JUDGE_PROVIDER", "operator")
    verdicts = tmp_path / "verdicts.json"
    verdicts.write_text(_json.dumps({
        "scene-1:pexels:123": {"accepted": True, "score": 90, "reason": "operator: blue sky matches"},
        "scene-1:pexels:456": {"accepted": False, "score": 10, "reason": "operator: desert, not sky"},
    }))
    monkeypatch.setenv("FF_OPERATOR_VERDICTS", str(verdicts))
    asset_relevance._OPERATOR_KEY.set("scene-1:pexels:123")
    v = await asset_relevance.judge_frame(b"x", "image/jpeg", "n", "q")
    assert v["accepted"] is True and v["judge_provider"] == "operator"
    asset_relevance._OPERATOR_KEY.set("scene-1:pexels:456")
    v = await asset_relevance.judge_frame(b"x", "image/jpeg", "n", "q")
    assert v["accepted"] is False
    asset_relevance._OPERATOR_KEY.set("scene-1:pexels:999")
    v = await asset_relevance.judge_frame(b"x", "image/jpeg", "n", "q")
    assert v == {"accepted": False, "score": None, "reason": "operator_verdict_missing"}
