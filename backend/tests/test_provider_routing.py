"""Provider routing + real cost logging (A/B fixes, 13 Dec 2026)."""
import asyncio
import json

import pytest

from app import generation
from app.cost_telemetry import price_call_usd, pop_spend, set_context


def test_rate_math_matches_ab_measurement():
    # A/B measured DeepSeek script: 2,974 in / 1,072 out ≈ US$0.001
    usd, estimated = price_call_usd(2974, 1072, provider="deepseek")
    assert not estimated
    assert usd == pytest.approx((2974 * 0.14 + 1072 * 0.28) / 1_000_000, rel=1e-6)
    assert usd < 0.002  # not the old flat US$0.08
    usd_c, _ = price_call_usd(2974, 1072, provider="anthropic")
    assert usd_c == pytest.approx((2974 * 3.0 + 1072 * 15.0) / 1_000_000, rel=1e-6)
    usd_m, _ = price_call_usd(1000, 1000, model="claude-sonnet-4-5-20250929")
    assert usd_m == pytest.approx((1000 * 3.0 + 1000 * 15.0) / 1_000_000, rel=1e-6)


class _Resp:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload
        self.text = json.dumps(payload)

    def json(self):
        return self._payload


class _FakeClient:
    calls = []

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, **kwargs):
        _FakeClient.calls.append(url)
        if "anthropic.com" in url:
            return _Resp(500, {"error": "no funds"})
        if "deepseek.com" in url:
            return _Resp(200, {
                "choices": [{"message": {"content": '{"full_script": "hello world script"}'}}],
                "usage": {"prompt_tokens": 2974, "completion_tokens": 1072},
            })
        return _Resp(500, {"error": "unexpected"})


def _run_llm(monkeypatch, preferred):
    _FakeClient.calls = []
    monkeypatch.setattr(generation.httpx, "AsyncClient", _FakeClient)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("KIMI_API_KEY", "")
    monkeypatch.setenv("GOOGLE_API_KEY", "")
    monkeypatch.setenv("OLLAMA_MODEL", "")
    from app import api_limits
    monkeypatch.setattr(api_limits, "paid_call_permitted", lambda: True)
    async def _main():
        set_context(preferred_provider=preferred)
        pop_spend()
        out = await generation._llm_json("sys", "user", "routing-test")
        return out, pop_spend()
    return asyncio.run(_main())


def test_preferred_anthropic_attempted_first_then_falls_back(monkeypatch):
    out, spend = _run_llm(monkeypatch, "anthropic/claude-sonnet-4-5-20250929")
    assert out == {"full_script": "hello world script"}
    assert "anthropic.com" in _FakeClient.calls[0]
    assert "deepseek.com" in _FakeClient.calls[1]
    assert spend["provider"] == "deepseek"
    assert spend["input_tokens"] == 2974 and spend["output_tokens"] == 1072
    assert spend["usd"] == pytest.approx((2974 * 0.14 + 1072 * 0.28) / 1_000_000, rel=1e-3)


def test_preferred_deepseek_attempted_first(monkeypatch):
    out, _spend = _run_llm(monkeypatch, "deepseek/deepseek-chat")
    assert out == {"full_script": "hello world script"}
    assert "deepseek.com" in _FakeClient.calls[0]
    assert len(_FakeClient.calls) == 1


def test_chain_has_no_kimi_step():
    from app.generation import provider_status
    set_context(preferred_provider="deepseek/deepseek-chat")
    assert "kimi" not in generation.provider_chain()
    assert all(p["id"] != "kimi" for p in provider_status())
    set_context(preferred_provider="kimi/kimi-k2")  # legacy setting falls back safely
    assert generation.provider_chain()[0] == "deepseek"
