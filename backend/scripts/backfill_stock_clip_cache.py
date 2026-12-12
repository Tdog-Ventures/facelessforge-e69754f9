#!/usr/bin/env python3
"""One-off backfill: seed the persistent stock clip cache from existing assets.

Every clip auto-attach ever fetched is already stored as an asset row, but
the cache (stock_clip_cache) is what lets a later attach reuse that footage
without re-searching or re-paying for it. This script copies the stock assets
already in the database into the cache, keyed by (source, external_id), with
the asset's own `query` as its first search term.

Safety:
- DRY-RUN by default: prints the plan, performs ZERO writes.
- --apply performs idempotent upserts (same (source, external_id) key the
  live code uses, so re-running it never duplicates a clip).
- Only stock assets (asset_type stock_video / stock_image / stock_photo) are
  copied. Assets without an external_id are skipped.
- Never deletes or modifies existing assets.

Usage:
  MONGO_URL=... DB_NAME=... python3 backfill_stock_clip_cache.py            # dry-run
  MONGO_URL=... DB_NAME=... python3 backfill_stock_clip_cache.py --apply    # live
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone

STOCK_ASSET_TYPES = ("stock_video", "stock_image", "stock_photo")


def _now():
    return datetime.now(timezone.utc)


async def collect_candidates(db, limit: int):
    """Stock assets with an external_id, oldest first."""
    cursor = db.assets.find(
        {"asset_type": {"$in": list(STOCK_ASSET_TYPES)}, "external_id": {"$ne": None}},
        {"_id": 0},
    ).sort("created_at", 1)
    rows = await cursor.to_list(limit)
    seen: set[tuple[str, str]] = set()
    out = []
    for row in rows:
        external_id = str(row.get("external_id") or "").strip()
        if not external_id:
            continue
        key = (str(row.get("source") or "pexels"), external_id)
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out


async def run(mongo_uri: str, db_name: str, apply: bool, limit: int) -> int:
    import motor.motor_asyncio

    client = motor.motor_asyncio.AsyncIOMotorClient(mongo_uri)
    db = client[db_name]
    try:
        rows = await collect_candidates(db, limit)
        print(f"stock assets with an external_id: {len(rows)} distinct (source, external_id)")
        if not apply:
            print("DRY-RUN: no writes performed. Re-run with --apply to seed the cache.")
            return 0
        now = _now()
        upserted = 0
        for row in rows:
            source = str(row.get("source") or "pexels")
            external_id = str(row.get("external_id"))
            query = str(row.get("query") or "").strip()
            update = {
                "$setOnInsert": {
                    "source": source,
                    "external_id": external_id,
                    "preview_url": row.get("preview_url"),
                    "source_url": row.get("source_url"),
                    "download_url": row.get("download_url"),
                    "title": row.get("title") or row.get("name"),
                    "name": row.get("title") or row.get("name"),
                    "media_type": row.get("media_type") or row.get("asset_type"),
                    "width": row.get("width"),
                    "height": row.get("height"),
                    "duration": row.get("duration") if isinstance(row.get("duration"), (int, float)) else None,
                    "tags": list(row.get("tags") or []),
                    # NOTE: `queries` is NOT in $setOnInsert: it is grown by
                    # the $addToSet below, and Mongo rejects updating one
                    # path with two operators in a single update.
                    "first_seen_at": row.get("created_at") or now,
                },
                "$set": {"last_used_at": now},
            }
            if query:
                update["$addToSet"] = {"queries": query}
            result = await db.stock_clip_cache.update_one(
                {"source": source, "external_id": external_id}, update, upsert=True,
            )
            if result.upserted_id is not None:
                upserted += 1
        print(f"APPLIED: {upserted} new cache docs, {len(rows) - upserted} already cached")
        return 0
    finally:
        client.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mongo", default=os.environ.get("MONGO_URL"),
                        help="MongoDB URI (default: $MONGO_URL)")
    parser.add_argument("--db", default=os.environ.get("DB_NAME", "facelessforge"))
    parser.add_argument("--limit", type=int, default=5000)
    parser.add_argument("--apply", action="store_true",
                        help="Actually write cache rows (default is dry-run)")
    args = parser.parse_args()
    if not args.mongo:
        print("error: provide --mongo or set MONGO_URL", file=sys.stderr)
        return 2
    import asyncio
    return asyncio.run(run(args.mongo, args.db, args.apply, args.limit))


if __name__ == "__main__":
    raise SystemExit(main())
