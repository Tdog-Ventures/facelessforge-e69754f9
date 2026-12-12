"""Fenced, Mongo-backed leases that serialize project-level writers.

FacelessForge runs several API and worker processes, so an in-process
asyncio.Lock cannot serialize writers that share a project. The lease state
lives on the project document itself: acquisition and protected project writes
are single-document compare-and-set operations. Cross-collection asset writes
use the non-expiring commit barrier in asset_commit.py. No multi-document
transaction is required, and none is assumed.

Fields stored on the project document for each lease prefix:

    <prefix>_holder   token of the current holder, or None when free
    <prefix>_expires  UTC expiry of the current holder's lease
    <prefix>_fence    monotonically increasing fencing counter

Acquisition bumps the fence with a CAS on its previous value. Protected project
writes and asset-barrier entry filter on (holder token, fence). Once a lease has
expired and been taken over, that stale filter matches nothing. Asset takeover
is additionally refused while the current holder has a commit barrier pinned.
"""
from __future__ import annotations

import asyncio
import logging
import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

logger = logging.getLogger("facelessforge.lease")

# Serializes project-mode/commercial updates against render submission and
# render release (see render.queue_render, render._run_render, update_project).
RENDER_LEASE = "render_lease"
# Serializes stock-asset selection writers: auto-attach replace/top-up and
# manual scene attachment.
ASSET_LEASE = "asset_lease"

RENDER_LEASE_TTL_SECONDS = 90
ASSET_LEASE_TTL_SECONDS = 120
# Hard wall-clock cap for a single auto-attach workflow (prevents 30+ min stuck locks).
AUTO_ATTACH_MAX_WALL_SECONDS = max(60, int(os.getenv("AUTO_ATTACH_MAX_SECONDS", "900")))
STALE_ASSET_LOCK_RECOVERY_SECONDS = max(300, int(os.getenv("STALE_ASSET_LOCK_RECOVERY_SECONDS", "600")))

# Project fields that the render prerequisite checks and the commercial release
# gates read. Writes to any of them must be serialized with render submission.
RENDER_INPUT_FIELDS = (
    "production_mode",
    "target_duration",
    "client_name",
    "structured_brief",
    "verified_cta",
    "brand_assets_supplied",
)

_LEASE_FIELD_PREFIXES = ("render_lease_", "asset_lease_")


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class Lease:
    project_id: str
    prefix: str
    token: str
    fence: int

    def guard(self) -> dict:
        """Filter fragment that matches only while this lease is still held."""
        return {f"{self.prefix}_holder": self.token, f"{self.prefix}_fence": self.fence}


async def acquire(db, project_id: str, prefix: str, *, ttl_seconds: int) -> Optional[Lease]:
    """Take the lease if it is free or expired. Returns None when busy or missing."""
    fence_field = f"{prefix}_fence"
    current = await db.projects.find_one({"id": project_id}, {"_id": 0, fence_field: 1})
    if current is None:
        return None
    if fence_field in current:
        previous = int(current.get(fence_field) or 0)
        fence_filter = {fence_field: previous}
    else:
        previous = 0
        fence_filter = {fence_field: {"$exists": False}}
    now = _now()
    token = uuid.uuid4().hex
    query = {
            "id": project_id,
            **fence_filter,
            "$or": [{f"{prefix}_holder": None}, {f"{prefix}_expires": {"$lt": now}}],
        }
    if prefix == ASSET_LEASE:
        # A commit barrier is deliberately NOT a lease. Expiry cannot transfer
        # ownership while cross-document asset/account writes may be in flight.
        query["asset_commit_barrier"] = None
    result = await db.projects.update_one(
        query,
        {"$set": {
            f"{prefix}_holder": token,
            f"{prefix}_expires": now + timedelta(seconds=ttl_seconds),
            fence_field: previous + 1,
        }},
    )
    if getattr(result, "matched_count", 0) != 1:
        return None
    return Lease(project_id=project_id, prefix=prefix, token=token, fence=previous + 1)


async def acquire_with_retry(
    db, project_id: str, prefix: str, *, ttl_seconds: int, attempts: int = 40, delay: float = 0.25,
) -> Optional[Lease]:
    """Bounded wait for a short-lived holder. Returns None if still busy."""
    for attempt in range(max(1, attempts)):
        lease = await acquire(db, project_id, prefix, ttl_seconds=ttl_seconds)
        if lease is not None:
            return lease
        if attempt + 1 < attempts:
            await asyncio.sleep(delay)
    return None


async def renew(db, lease: Lease, *, ttl_seconds: int) -> bool:
    """Extend a held lease. False means it was lost and the caller must abort."""
    result = await db.projects.update_one(
        {"id": lease.project_id, **lease.guard()},
        {"$set": {f"{lease.prefix}_expires": _now() + timedelta(seconds=ttl_seconds)}},
    )
    return getattr(result, "matched_count", 0) == 1


async def still_held(db, lease: Lease) -> bool:
    doc = await db.projects.find_one({"id": lease.project_id, **lease.guard()}, {"_id": 0, "id": 1})
    return doc is not None


async def release(db, lease: Optional[Lease]) -> None:
    """Release only if still held. Never raises: a lost lease is already fenced."""
    if lease is None:
        return
    try:
        query = {"id": lease.project_id, **lease.guard()}
        if lease.prefix == ASSET_LEASE:
            query["asset_commit_barrier"] = None
        result = await db.projects.update_one(
            query,
            {"$set": {f"{lease.prefix}_holder": None, f"{lease.prefix}_expires": None}},
        )
        if getattr(result, "matched_count", 0) != 1 and lease.prefix == ASSET_LEASE:
            # A pinned commit barrier makes this CAS match nothing, so the
            # lease is never freed by any code path. That used to fail
            # silently; log it as an error so a wedged project is visible
            # instead of surfacing only as endless 409s.
            doc = await db.projects.find_one(
                {"id": lease.project_id}, {"_id": 0, "asset_commit_barrier": 1}
            )
            if (doc or {}).get("asset_commit_barrier"):
                logger.error(
                    "asset lease release blocked by pinned commit barrier "
                    "project=%s barrier=%s -- reconciliation required",
                    lease.project_id,
                    doc["asset_commit_barrier"],
                )
    except Exception:  # noqa: BLE001 - expiry releases it anyway
        logger.exception("lease release failed project=%s prefix=%s", lease.project_id, lease.prefix)


def strip_lease_fields(doc: Optional[dict]) -> Optional[dict]:
    """Remove internal lease state before a project document leaves the API."""
    if not doc:
        return doc
    return {k: v for k, v in doc.items() if not k.startswith((*_LEASE_FIELD_PREFIXES, "asset_commit_"))}


async def force_release_stale_asset_lock(
    db, project_id: str, *, stale_after_seconds: int = STALE_ASSET_LOCK_RECOVERY_SECONDS
) -> dict:
    """Operator recovery for a stuck asset lease or orphaned commit barrier older than stale_after_seconds."""
    now = _now()
    cutoff = now - timedelta(seconds=max(60, int(stale_after_seconds)))
    doc = await db.projects.find_one(
        {"id": project_id},
        {
            "_id": 0,
            "id": 1,
            "asset_lease_holder": 1,
            "asset_lease_expires": 1,
            "asset_commit_barrier": 1,
            "asset_commit_started": 1,
        },
    )
    if not doc:
        return {"released": False, "reason": "project_not_found"}

    holder = doc.get("asset_lease_holder")
    expires = doc.get("asset_lease_expires")
    barrier = doc.get("asset_commit_barrier")
    started = doc.get("asset_commit_started")

    if not holder and not barrier:
        return {"released": False, "reason": "not_locked"}

    lease_expired = expires is None or (isinstance(expires, datetime) and expires < now)
    barrier_stale = (
        barrier is None
        or started is None
        or (isinstance(started, datetime) and started < cutoff)
    )
    if not (lease_expired and barrier_stale):
        return {
            "released": False,
            "reason": "lock_still_active",
            "asset_lease_expires": expires.isoformat() if isinstance(expires, datetime) else None,
            "has_commit_barrier": bool(barrier),
        }

    result = await db.projects.update_one(
        {
            "id": project_id,
            "asset_lease_holder": holder,
            "asset_commit_barrier": barrier,
        },
        {
            "$set": {
                "asset_lease_holder": None,
                "asset_lease_expires": None,
                "asset_commit_barrier": None,
                "asset_commit_started": None,
            },
            "$inc": {"asset_lease_fence": 1},
        },
    )
    released = getattr(result, "matched_count", 0) == 1
    if released:
        logger.warning(
            "Operator force-released stale asset lock project=%s had_barrier=%s",
            project_id,
            bool(barrier),
        )
    return {"released": released, "reason": "released" if released else "concurrent_update"}


def render_input_snapshot(project: Optional[dict]) -> dict:
    """Capture the project fields a render submission was validated against."""
    project = project or {}
    return {
        "production_mode": project.get("production_mode") or "editorial",
        "target_duration": project.get("target_duration"),
        "client_name": project.get("client_name"),
        "structured_brief": project.get("structured_brief"),
        "verified_cta": project.get("verified_cta"),
        "brand_assets_supplied": bool(project.get("brand_assets_supplied")),
    }


def render_inputs_match(project: Optional[dict], snapshot: dict) -> bool:
    current = render_input_snapshot(project)
    return all(current.get(key) == value for key, value in snapshot.items())
