"""Spend preflight: provider balances before money moves (Troy, 14 Dec 2026).

Every attach run and render run records what the paid providers reported
at run start, so a receipt can prove the run knew its headroom before it
spent. Both checks are free API reads (Gemini models.list, ElevenLabs
subscription) and fail open with an honest "error" status — a preflight
failure never blocks a run, it is recorded.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone

logger = logging.getLogger("facelessforge.spend_guard")


def _gemini_status() -> dict:
    key = (os.getenv("GOOGLE_API_KEY") or os.getenv("GOOGLE_GENAI_API_KEY") or "").strip()
    if not key:
        return {"status": "unconfigured"}
    try:
        from google import genai

        client = genai.Client(api_key=key)
        models = client.models.list()
        first = next(iter(models), None)
        # models.list is unmetered: it proves reachability, not balance.
        # Depletion latches from the first real judge call's 402.
        return {"status": "reachable", "models_visible": first is not None,
                "balance_probed": False}
    except Exception as exc:  # noqa: BLE001 - record, never raise
        text = f"{type(exc).__name__}: {exc}"
        lowered = text.lower()
        if "resource_exhausted" in lowered or "402" in text or "quota" in lowered or "deplet" in lowered:
            return {"status": "depleted", "detail": text[:200]}
        return {"status": "error", "detail": text[:200]}


def _elevenlabs_status() -> dict:
    key = (os.getenv("ELEVENLABS_API_KEY") or "").strip()
    if not key:
        return {"status": "unconfigured"}
    try:
        import time

        import httpx

        # The server key is TTS-scoped: /v1/user/subscription 401s, but
        # character-stats is readable. Report 30-day usage; remaining
        # balance is not exposed to this key scope.
        now = int(time.time())
        resp = httpx.get(
            "https://api.elevenlabs.io/v1/usage/character-stats",
            headers={"xi-api-key": key},
            params={"start_unix": now - 30 * 86400, "end_unix": now},
            timeout=20,
        )
        resp.raise_for_status()
        data = resp.json()
        total = 0
        series = data.get("usage") if isinstance(data, dict) else None
        if isinstance(series, dict):
            for values in series.values():
                if isinstance(values, list):
                    total += sum(int(v or 0) for v in values)
        if not series:
            return {"status": "unavailable",
                    "note": "character-stats empty for TTS-scoped key; balance not exposed"}
        return {"status": "ok", "credits_used_30d": total,
                "credits_remaining": None,
                "note": "remaining balance not exposed to TTS-scoped key"}
    except Exception as exc:  # noqa: BLE001 - record, never raise
        return {"status": "error", "detail": f"{type(exc).__name__}: {exc}"[:200]}


async def preflight_balances() -> dict:
    """Snapshot provider headroom. Sync HTTP runs off the event loop."""
    import asyncio

    gemini, elevenlabs = await asyncio.gather(
        asyncio.to_thread(_gemini_status),
        asyncio.to_thread(_elevenlabs_status),
    )
    from . import api_limits

    snap = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "judge_provider": api_limits.judge_provider(),
        "gemini": gemini,
        "elevenlabs": elevenlabs,
        "run_budget": api_limits.run_budget_snapshot(),
    }
    if gemini.get("status") == "depleted":
        api_limits.mark_gemini_depleted()
        snap["judge_provider"] = api_limits.judge_provider()
    logger.info(
        "spend preflight gemini=%s elevenlabs=%s provider=%s",
        gemini.get("status"), elevenlabs.get("status"), snap["judge_provider"],
    )
    return snap
