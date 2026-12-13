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


def set_context(*, project_id=None, scene_id=None, op_id=None, job_id=None, user_id=None, preferred_provider=None):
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
    query = {"ts": {"$gte": start}, "$or": [{"user_id": user_id}, {"project_id": {"$in": owned}}]}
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


def price_call_usd(input_tokens, output_tokens) -> tuple[float, bool]:
    """Return (usd, estimated). Estimated=True when token counts missing."""
    if input_tokens is None and output_tokens is None:
        return _env_float("JUDGE_CALL_ESTIMATE_USD", 0.01), True
    inp = _env_float("GEMINI_INPUT_USD_PER_1M", 0.30)
    out = _env_float("GEMINI_OUTPUT_USD_PER_1M", 2.50)
    usd = (int(input_tokens or 0) / 1_000_000) * inp + (int(output_tokens or 0) / 1_000_000) * out
    return usd, False


def _usage_counts(response):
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
                            input_tokens=None, output_tokens=None):
    """Record one paid model call. Fail-open."""
    try:
        if response is not None and input_tokens is None and output_tokens is None:
            input_tokens, output_tokens = _usage_counts(response)
        usd, estimated = price_call_usd(input_tokens, output_tokens)
        aud = usd * _env_float("USD_AUD_RATE", 1.52)
        ctx = dict(_CTX.get() or {})
        doc = {
            "id": str(uuid.uuid4()),
            "ts": datetime.now(timezone.utc),
            "call_kind": call_kind,
            "model": model,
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
        }
        from .db import get_db
        await get_db().cost_events.insert_one(doc)
        return doc
    except Exception as exc:  # telemetry must never break the product
        logger.warning("cost telemetry record failed: %s", exc)
        return None


async def build_receipt(project_id: str, *, job_id=None, op_id=None) -> dict | None:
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
