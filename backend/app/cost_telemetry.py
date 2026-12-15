"""Per-video cost telemetry: exact receipts instead of estimates.

Every paid model call (relevance judge, visual QA, thumbnails) records a
cost_events row with real token counts from the provider response. A
cost_receipts row aggregates events per project/job so each video carries
an exact marginal-cost receipt. Telemetry is fail-open: a telemetry error
must never break attach or render.

Pricing defaults are dated estimates until production telemetry replaces
them; override via env:
  GEMINI_INPUT_USD_PER_1M, GEMINI_OUTPUT_USD_PER_1M, USD_AUD_RATE,
  JUDGE_CALL_ESTIMATE_USD (fallback when usage metadata is absent).
"""
from __future__ import annotations

import contextvars
import logging
import os
import time
import uuid
from datetime import datetime, timezone

logger = logging.getLogger("facelessforge.cost_telemetry")

_CTX: contextvars.ContextVar[dict] = contextvars.ContextVar("ff_cost_ctx", default={})


def set_context(*, project_id=None, scene_id=None, op_id=None, job_id=None, user_id=None, preferred_provider=None, provider_keys=None, ollama_model=None):
    ctx = dict(_CTX.get() or {})
    if project_id:
        ctx["project_id"] = str(project_id)
    if scene_id:
        ctx["scene_id"] = str(scene_id)
    if op_id:
        ctx["op_id"] = str(op_id)
    if job_id:
        ctx["job_id"] = str(job_id)
    if user_id:
        ctx["user_id"] = str(user_id)
    if preferred_provider:
        ctx["preferred_provider"] = str(preferred_provider)
    if provider_keys is not None:
        ctx["provider_keys"] = dict(provider_keys)
    if ollama_model:
        ctx["ollama_model"] = str(ollama_model)
    _CTX.set(ctx)


def get_context() -> dict:
    return dict(_CTX.get() or {})


def month_window(now=None):
    """(start, reset) datetimes for the current UTC calendar month."""
    now = now or datetime.now(timezone.utc)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    reset = (start.replace(year=start.year + 1, month=1) if start.month == 12
             else start.replace(month=start.month + 1))
    return start, reset


async def month_spend_usd(db, user_id) -> float:
    """Month-to-date AI spend (USD) for a user from cost_events telemetry.

    Counts events stamped with the user id plus legacy events on projects
    the user owns, so the figure matches the telemetry either way.
    """
    start, _reset = month_window()
    owned = [p["id"] async for p in db.projects.find({"user_id": user_id}, {"id": 1})]
    # BYOK spend is the user's own money — never counts against EthinX limits.
    query = {"ts": {"$gte": start}, "byok": {"$ne": True}, "$or": [{"user_id": user_id}, {"project_id": {"$in": owned}}]}
    total = 0.0
    async for ev in db.cost_events.find(query, {"cost_usd": 1}):
        try:
            total += float(ev.get("cost_usd") or 0)
        except (TypeError, ValueError):
            pass
    return round(total, 6)


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except (TypeError, ValueError):
        return default


# Real per-provider rates (USD per 1M tokens, input/output). A/B 13 Dec 2026:
# DeepSeek script measured 2,974 in / 1,072 out ≈ US$0.001 — the old flat
# US$0.08/script overstated DeepSeek ~80x.
# Gemini rates re-derived 14 Dec 2026 from Google Cloud Billing actuals
# (13 Dec: input 1,462,190 tok = A$1.66 → US$0.75/1M; output 381,945 tok
# = A$2.16 → US$3.72/1M at USD_AUD 1.52). The old 0.30/2.50 undercounted
# real billed spend by ~2x and hid a balance exhaustion; do not lower
# these without fresh billing evidence.
PROVIDER_RATES_USD_PER_1M = {
    "deepseek": (0.14, 0.28),
    "anthropic": (3.00, 15.00),
    "gemini": (0.75, 3.72),
    "kimi": (0.60, 2.50),
    "openai": (0.15, 0.60),
    "groq": (0.59, 0.79),
    "ollama": (0.0, 0.0),
    "operator": (0.0, 0.0),  # human/agent verdicts: no API spend
}


def _provider_for_model(model) -> str:
    m = str(model or "").lower()
    if m.startswith(("claude", "anthropic")):
        return "anthropic"
    if m.startswith(("gemini", "google")):
        return "gemini"
    if m.startswith(("kimi", "moonshot")):
        return "kimi"
    if m.startswith("deepseek"):
        return "deepseek"
    if m.startswith(("gpt", "openai")):
        return "openai"
    if m.startswith(("llama", "groq", "mixtral")):
        return "groq"
    return "gemini"


def price_call_usd(input_tokens, output_tokens, provider=None, model=None) -> tuple[float, bool]:
    """Return (usd, estimated) from real token counts and the rate table."""
    key = (provider or _provider_for_model(model)).lower()
    if PROVIDER_RATES_USD_PER_1M.get(key) == (0.0, 0.0):
        return 0.0, False  # local/operator judging spends no API money
    if input_tokens is None and output_tokens is None:
        return _env_float("JUDGE_CALL_ESTIMATE_USD", 0.01), True
    inp, out = PROVIDER_RATES_USD_PER_1M.get(key, PROVIDER_RATES_USD_PER_1M["gemini"])
    if key == "gemini":
        inp = _env_float("GEMINI_INPUT_USD_PER_1M", inp)
        out = _env_float("GEMINI_OUTPUT_USD_PER_1M", out)
    usd = (int(input_tokens or 0) / 1_000_000) * inp + (int(output_tokens or 0) / 1_000_000) * out
    return usd, False


def pop_spend() -> dict:
    """Real spend accumulated in this context since the last pop."""
    ctx = dict(_CTX.get() or {})
    out = {
        "usd": round(float(ctx.pop("spend_usd", 0.0) or 0.0), 6),
        "input_tokens": int(ctx.pop("spend_input_tokens", 0) or 0),
        "output_tokens": int(ctx.pop("spend_output_tokens", 0) or 0),
        "provider": ctx.pop("last_provider", None),
        "model": ctx.pop("last_model", None),
    }
    _CTX.set(ctx)
    return out


def _usage_counts(response):
    if isinstance(response, dict):
        usage = response.get("usage") or response.get("usageMetadata") or {}
        if "prompt_tokens" in usage or "completion_tokens" in usage:
            return usage.get("prompt_tokens"), usage.get("completion_tokens")
        if "input_tokens" in usage or "output_tokens" in usage:
            return usage.get("input_tokens"), usage.get("output_tokens")
        return usage.get("promptTokenCount"), usage.get("candidatesTokenCount")
    usage = getattr(response, "usage_metadata", None)
    if usage is None:
        return None, None
    inp = getattr(usage, "prompt_token_count", None)
    out = getattr(usage, "candidates_token_count", None)
    if out is None:
        total = getattr(usage, "total_token_count", None)
        if total is not None and inp is not None:
            out = max(0, int(total) - int(inp))
    return inp, out


async def record_model_call(*, call_kind: str, model: str, response=None,
                            latency_ms=None, verdict=None, source=None,
                            input_tokens=None, output_tokens=None, provider=None, byok=False):
    """Record one paid model call. Fail-open."""
    try:
        if response is not None and input_tokens is None and output_tokens is None:
            input_tokens, output_tokens = _usage_counts(response)
        provider = provider or _provider_for_model(model)
        usd, estimated = price_call_usd(input_tokens, output_tokens, provider=provider, model=model)
        aud = usd * _env_float("USD_AUD_RATE", 1.52)
        ctx = dict(_CTX.get() or {})
        doc = {
            "id": str(uuid.uuid4()),
            "ts": datetime.now(timezone.utc),
            "call_kind": call_kind,
            "model": model,
            "provider": provider,
            "project_id": ctx.get("project_id"),
            "user_id": ctx.get("user_id"),
            "scene_id": ctx.get("scene_id"),
            "op_id": ctx.get("op_id"),
            "job_id": ctx.get("job_id"),
            "source": source,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "latency_ms": latency_ms,
            "verdict": verdict,
            "cost_usd": round(usd, 8),
            "cost_aud": round(aud, 8),
            "estimated": estimated,
            "byok": bool(byok),
        }
        ctx["spend_usd"] = float(ctx.get("spend_usd") or 0.0) + usd
        ctx["spend_input_tokens"] = int(ctx.get("spend_input_tokens") or 0) + int(input_tokens or 0)
        ctx["spend_output_tokens"] = int(ctx.get("spend_output_tokens") or 0) + int(output_tokens or 0)
        ctx["last_provider"] = provider
        ctx["last_model"] = model
        _CTX.set(ctx)
        # Feed the per-run spend brake with real recorded judge/QA cost.
        if call_kind in JUDGE_QA_KINDS:
            try:
                from . import api_limits as _al
                _al.record_run_spend(aud, ctx.get("project_id"))
            except Exception:
                pass
        from .db import get_db
        await get_db().cost_events.insert_one(doc)
        return doc
    except Exception as exc:  # telemetry must never break the product
        logger.warning("cost telemetry record failed: %s", exc)
        return None


JUDGE_QA_KINDS = ("relevance_judge", "visual_qa")


async def judge_qa_spend_today_aud(db, project_id, *, now=None) -> float:
    """Today's (UTC) judge+QA telemetry spend for one project, in AUD."""
    now = now or datetime.now(timezone.utc)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    total = 0.0
    events = await db.cost_events.find(
        {"project_id": str(project_id), "call_kind": {"$in": list(JUDGE_QA_KINDS)},
         "ts": {"$gte": start}},
        {"cost_aud": 1},
    ).to_list(10000)
    for ev in events:
        try:
            total += float(ev.get("cost_aud") or 0)
        except (TypeError, ValueError):
            pass
    return round(total, 6)


async def build_receipt(project_id: str, *, job_id=None, op_id=None, judge_budget: dict | None = None,
                        preflight: dict | None = None) -> dict | None:
    """Aggregate cost_events into a per-video receipt. Fail-open."""
    try:
        from .db import get_db
        db = get_db()
        query = {"project_id": str(project_id)}
        if job_id:
            query["job_id"] = str(job_id)
        events = await db.cost_events.find(query, {"_id": 0}).to_list(10000)
        by_kind: dict[str, dict] = {}
        total_usd = 0.0
        total_aud = 0.0
        estimated_calls = 0
        for e in events:
            kind = e.get("call_kind") or "unknown"
            slot = by_kind.setdefault(kind, {"calls": 0, "cost_usd": 0.0, "cost_aud": 0.0,
                                             "input_tokens": 0, "output_tokens": 0})
            slot["calls"] += 1
            slot["cost_usd"] += float(e.get("cost_usd") or 0)
            slot["cost_aud"] += float(e.get("cost_aud") or 0)
            slot["input_tokens"] += int(e.get("input_tokens") or 0)
            slot["output_tokens"] += int(e.get("output_tokens") or 0)
            total_usd += float(e.get("cost_usd") or 0)
            total_aud += float(e.get("cost_aud") or 0)
            if e.get("estimated"):
                estimated_calls += 1
        receipt = {
            "id": str(uuid.uuid4()),
            "project_id": str(project_id),
            "job_id": str(job_id) if job_id else None,
            "op_id": str(op_id) if op_id else None,
            "ts": datetime.now(timezone.utc),
            "total_calls": len(events),
            "estimated_calls": estimated_calls,
            "by_kind": by_kind,
            "total_cost_usd": round(total_usd, 8),
            "total_cost_aud": round(total_aud, 8),
        }
        if judge_budget is not None:
            receipt["judge_budget"] = dict(judge_budget)
        # Spend-brake evidence (Troy, 14 Dec 2026): provider balances at
        # run start + the run ceiling vs real recorded spend.
        if preflight is not None:
            receipt["preflight"] = dict(preflight)
        try:
            from . import api_limits as _al2
            receipt["run_budget"] = _al2.run_budget_snapshot(str(project_id))
            receipt["judge_provider"] = _al2.judge_provider()
        except Exception:
            pass
        # Per-project daily judge+QA warn (Troy, 13 Dec 2026): warn only,
        # never a hard stop — the per-attach cap is the hard bound.
        try:
            from . import api_limits as _al
            warn_threshold = float(_al.current_limits().judge_daily_warn_aud)
        except Exception:
            warn_threshold = 0.50
        spend_today = await judge_qa_spend_today_aud(db, project_id)
        receipt["judge_daily"] = {
            "spend_aud_today": spend_today,
            "warn_threshold_aud": warn_threshold,
            "warn": bool(warn_threshold > 0 and spend_today >= warn_threshold),
        }
        if receipt["judge_daily"]["warn"]:
            logger.warning(
                "judge+QA daily spend warn project=%s spend_aud_today=%.4f threshold=%.2f",
                project_id, spend_today, warn_threshold,
            )
        await db.cost_receipts.insert_one(dict(receipt))
        return receipt
    except Exception as exc:
        logger.warning("cost receipt build failed: %s", exc)
        return None


class CallTimer:
    def __enter__(self):
        self.t0 = time.monotonic()
        return self

    def __exit__(self, *exc):
        self.ms = int((time.monotonic() - self.t0) * 1000)
        return False


def record_model_call_background(**kwargs):
    """Schedule a telemetry record from sync code. Fail-open."""
    try:
        import asyncio
        loop = asyncio.get_running_loop()
        loop.create_task(record_model_call(**kwargs))
    except Exception as exc:
        logger.warning("cost telemetry background record failed: %s", exc)
