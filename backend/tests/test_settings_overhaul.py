"""Settings overhaul (13 Dec 2026): defaults, spend, limit enforcement, provider chain."""
import asyncio
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

from app.cost_telemetry import month_window, month_spend_usd, set_context
from app.generation import provider_chain, provider_status
from app.routes.api import _enforce_cost_limit, SETTINGS_DEFAULTS


def test_month_window():
    start, reset = month_window(datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc))
    assert start == datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert reset == datetime(2027, 1, 1, tzinfo=timezone.utc)


class _Cursor:
    def __init__(self, docs): self.docs = docs
    def __aiter__(self): return self._gen()
    async def _gen(self):
        for d in self.docs: yield d


class _Coll:
    def __init__(self, docs): self.docs = docs
    def find(self, query, proj=None):
        if "ts" in query:
            start = query["ts"]["$gte"]
            owned = set(query["$or"][1]["project_id"]["$in"])
            uid = query["$or"][0]["user_id"]
            return _Cursor([d for d in self.docs if d["ts"] >= start and (d.get("user_id") == uid or d.get("project_id") in owned)])
        return _Cursor(self.docs)


class _DB:
    def __init__(self):
        now = datetime.now(timezone.utc)
        self.projects = _Coll([{"id": "p1", "user_id": "u1"}])
        self.cost_events = _Coll([
            {"ts": now, "user_id": "u1", "project_id": "p1", "cost_usd": 1.50},
            {"ts": now, "user_id": None, "project_id": "p1", "cost_usd": 0.25},   # legacy, owned project
            {"ts": now, "user_id": "other", "project_id": "px", "cost_usd": 9.99},  # not ours
        ])
        self.provider_settings = _Settings()


class _Settings:
    def __init__(self): self.doc = None
    async def find_one(self, q, proj=None): return self.doc
    async def insert_one(self, doc): self.doc = doc


def test_month_spend_counts_user_and_owned_projects():
    spend = asyncio.run(month_spend_usd(_DB(), "u1"))
    assert spend == 1.75


def test_limit_enforcement_blocks_and_allows():
    db = _DB()
    db.provider_settings.doc = {"user_id": "u1", **SETTINGS_DEFAULTS, "cost_limit_monthly": 1.0}
    with pytest.raises(HTTPException) as exc:
        asyncio.run(_enforce_cost_limit(db, {"id": "u1"}))
    assert exc.value.status_code == 402
    assert exc.value.detail["code"] == "cost_limit_reached"
    assert "Settings" in exc.value.detail["message"]
    db.provider_settings.doc["cost_limit_monthly"] = 50.0
    asyncio.run(_enforce_cost_limit(db, {"id": "u1"}))  # no raise


def test_provider_chain_prefers_setting():
    set_context(preferred_provider="anthropic/claude-sonnet-4-5-20250929")
    assert provider_chain()[0] == "anthropic"
    set_context(preferred_provider="gemini/gemini-3-flash-preview")
    assert provider_chain()[0] == "gemini"
    set_context(preferred_provider="deepseek/deepseek-chat")
    assert provider_chain() == ["deepseek", "anthropic", "gemini", "openai", "groq"]
    assert "kimi" not in provider_chain()


def test_provider_status_never_leaks_keys(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-secret-value")
    status = provider_status()
    assert all("secret" not in str(s).lower() for s in status)
    assert next(s for s in status if s["id"] == "deepseek")["configured"] is True


def test_settings_defaults_cover_create_fields():
    for k in ("default_tone", "default_visual_style", "default_voice", "default_duration", "default_aspect_ratio"):
        assert k in SETTINGS_DEFAULTS
