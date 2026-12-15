"""MongoDB connection singleton and startup helpers."""
import os
from motor.motor_asyncio import AsyncIOMotorClient

_client: AsyncIOMotorClient = None
_db = None


def init_db():
    global _client, _db
    _client = AsyncIOMotorClient(
        os.environ["MONGO_URL"],
        connectTimeoutMS=5000,
        socketTimeoutMS=5000,
        serverSelectionTimeoutMS=5000,
        timeoutMS=8000,
    )
    _db = _client[os.environ["DB_NAME"]]
    return _db


def get_db():
    if _db is None:
        init_db()
    return _db


def close_db():
    if _client is not None:
        _client.close()


async def ensure_indexes():
    db = get_db()
    # Forge auto-post collections
    try:
        await db.forge_runs.create_index("created_at")
        await db.forge_runs.create_index("project_id")
        await db.forge_runs.create_index("id", unique=True, sparse=True)
        await db.niches.create_index("name", unique=True)
        await db.youtube_tokens.create_index("id", unique=True)
        await db.longform_projects.create_index("id", unique=True)
        await db.longform_projects.create_index("user_id")
        # seed niches if empty
        if await db.niches.count_documents({}) == 0:
            import uuid
            from datetime import datetime, timezone
            now = datetime.now(timezone.utc)
            for _n in ["AI side hustles", "Faceless automation"]:
                await db.niches.update_one({"name": _n}, {"$setOnInsert": {"id": str(uuid.uuid4()), "name": _n, "created_at": now}}, upsert=True)
    except Exception:
        pass
    await db.users.create_index("email", unique=True)
    await db.users.create_index("id", unique=True)
    await db.projects.create_index("id", unique=True)
    await db.projects.create_index("user_id")
    await db.scripts.create_index("project_id", unique=True)
    await db.scenes.create_index("project_id")
    await db.metadata_packages.create_index("project_id", unique=True)
    await db.assets.create_index("project_id")
    await db.render_jobs.create_index("project_id")
    await db.render_jobs.create_index([("project_id", 1), ("status", 1)])
    await db.render_jobs.create_index("created_at")
    await db.cost_logs.create_index("project_id")
    await db.provider_settings.create_index("user_id")
    await db.login_attempts.create_index("identifier")
    # Auth rate limiting + refresh-token revocation (secfix2)
    await db.login_attempts.create_index("created_at", expireAfterSeconds=86400)
    await db.login_attempts.create_index([("identifier", 1), ("created_at", -1)])
    await db.revoked_refresh_tokens.create_index("jti", unique=True)
    await db.revoked_refresh_tokens.create_index("expires_at", expireAfterSeconds=0)
    # Share tokens
    await db.projects.create_index("share_token", sparse=True, unique=True)
    # Password reset tokens (TTL on expires_at)
    await db.password_reset_tokens.create_index("token", unique=True)
    await db.password_reset_tokens.create_index("expires_at", expireAfterSeconds=0)
    await db.password_reset_attempts.create_index("identifier")
    # YouTube OAuth consent states (TTL on expires_at). Deletion is asynchronous:
    # the callback keeps validating expires_at so a stale state is rejected even
    # before the TTL monitor removes it.
    try:
        await db.youtube_oauth_states.create_index("state", unique=True, sparse=True)
        await db.youtube_oauth_states.create_index("expires_at", expireAfterSeconds=0)
    except Exception:
        pass
    # Assets
    await db.assets.create_index([("project_id", 1), ("scene_id", 1), ("external_id", 1), ("source", 1)])
    # Stock clip cache: every clip auto-attach fetches is cached once and
    # reused first, so the same footage is never searched or paid for twice.
    # One document per (source, external_id); `queries` holds the terms that
    # found it, so a later scene can match on term overlap.
    try:
        await db.stock_clip_cache.create_index([("source", 1), ("external_id", 1)], unique=True)
        await db.stock_clip_cache.create_index("queries")
        await db.stock_clip_cache.create_index("last_used_at")
    except Exception:
        pass
    # Unique only when external_id is set — protects scene stock attachments from double-attach
    # races without conflicting with briefs / generated_thumbnail assets that have no external_id.
    try:
        await db.assets.create_index(
            [("project_id", 1), ("scene_id", 1), ("external_id", 1), ("source", 1)],
            unique=True,
            partialFilterExpression={"external_id": {"$exists": True, "$type": "string"}},
            name="assets_stock_unique",
        )
    except Exception:  # index already exists with different options — ignore in dev
        pass
    # Approval + intent lock — prevents double upload / race (Research p12-13)
    try:
        await db.publish_intents.create_index([("release_id", 1), ("channel_id", 1)], unique=True)
    except Exception:
        pass
    try:
        await db.approvals.create_index([("release_id", 1), ("valid", 1)])
    except Exception:
        pass
    try:
        await db.watch_logs.create_index([("release_id", 1), ("user_id", 1)])
    except Exception:
        pass
    try:
        await db.watch_events.create_index([("project_id", 1), ("job_id", 1), ("user_id", 1)])
    except Exception:
        pass
    # Dodo billing idempotency (billing_dodo.py webhook upserts on these keys).
    # Without unique indexes the "mark processed after grant" ordering is the
    # only defence against duplicate fulfillment under concurrent deliveries.
    try:
        await db.webhook_events.create_index("webhook_id", unique=True)
    except Exception:
        pass
    try:
        await db.payments.create_index("payment_id", unique=True)
    except Exception:
        pass
