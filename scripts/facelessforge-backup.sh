#!/bin/bash
# FacelessForge backup — fail-loud, off-host copy to R2, freshness tracking.
#
# REWORKED (AUD-06, merged 2026-12-10): live /usr/local/bin/facelessforge-backup.sh
# structure with AUD-06's safeguards ported in. AUD-06's standalone script was
# NOT used as-is: it called host `mongodump` (not installed on the host) and
# dropped the R2 upload + freshness marker. This file keeps the live docker-exec
# mongodump, the R2 upload helper, and the freshness marker, and adds:
#   - umask 077 (all new files/dirs private by default)
#   - exact "*.$DATE" chmod on env copies (live had broken `chmod 600 $ROOT/env/.*`)
#   - pre-prune BEFORE dumping + pre-flight free-disk guard (BACKUP_MIN_FREE_KB,
#     default 10 GiB) so a full disk fails fast instead of mid-dump
#   - non-blocking Redis BGSAVE (never blocking SAVE) + --scan (never KEYS)
#
# Authoritative copy lives version-controlled at deploy/scripts/facelessforge-backup.sh.
# Install with: install -o root -g root -m 750 deploy/scripts/facelessforge-backup.sh /usr/local/bin/facelessforge-backup.sh
# This patch does NOT install it — review + install on the host is a separate step.
set -euo pipefail
umask 077

DATE=$(date +%Y%m%d-%H%M)
ROOT=/var/backups/facelessforge
HOSTNAME=$(hostname -s)
LOG_PREFIX="[facelessforge-backup ${DATE}]"
ENV_FILE=/opt/facelessforge/.env.facelessforge
MIN_FREE_KB="${BACKUP_MIN_FREE_KB:-10485760}" # 10 GiB minimum free disk guard (AUD-06)

fail() {
  echo "${LOG_PREFIX} ERROR: $*" >&2
  # The Gatus backup-freshness monitor and cron will surface the failure.
  exit 1
}

mkdir -p "$ROOT"/{env,mongo,pg,redis}
chmod 700 "$ROOT" "$ROOT"/env "$ROOT"/mongo "$ROOT"/pg "$ROOT"/redis

echo "${LOG_PREFIX} starting backup"

# 0. Pre-flight (AUD-06): prune expired backups FIRST to relieve disk pressure
# before writing new archives, then fail fast if free space is still too low.
find "$ROOT/env" -maxdepth 1 -type f -mtime +30 -delete
find "$ROOT" -maxdepth 1 -name "mongo-*.tgz" -type f -mtime +30 -delete
find "$ROOT/redis" -maxdepth 1 -type f -mtime +7 -delete
AVAIL_KB="$(df -Pk "$ROOT" | awk 'NR==2 {print $4}')"
if [[ -z "$AVAIL_KB" || "$AVAIL_KB" -lt "$MIN_FREE_KB" ]]; then
  echo "${LOG_PREFIX} ERROR: Insufficient free disk space on $ROOT (${AVAIL_KB:-0} KiB free < ${MIN_FREE_KB} KiB required). Aborting before dump." >&2
  exit 2
fi

# 1. envs
cp -a /opt/facelessforge/deploy/backend/.env "$ROOT/env/backend.env.$DATE" 2>/dev/null || fail "could not copy backend .env"
cp -a /opt/facelessforge/.env.facelessforge "$ROOT/env/docker.env.$DATE" 2>/dev/null || fail "could not copy docker .env"
cp -a /etc/caddy/certs/ethinx.solutions.crt "$ROOT/env/caddy.crt.$DATE" 2>/dev/null || true
cp -a /etc/caddy/certs/ethinx.solutions.key "$ROOT/env/caddy.key.$DATE" 2>/dev/null || true
chmod 600 "$ROOT"/env/*."$DATE"

# 2. mongo via docker exec (host mongodump not installed)
MONGO_TGZ="$ROOT/mongo-$DATE.tgz"
if docker ps --format '{{.Names}}' | grep -q "^facelessforge-mongo$"; then
  MONGO_TMP="mongo-dump-$DATE"
  docker exec facelessforge-mongo mongodump \
    --uri="mongodb://localhost:27017/facelessforge" \
    --out="/tmp/$MONGO_TMP" --quiet || fail "mongodump failed"
  docker cp "facelessforge-mongo:/tmp/$MONGO_TMP" "$ROOT/mongo/$DATE" || fail "docker cp mongo dump failed"
  docker exec facelessforge-mongo rm -rf "/tmp/$MONGO_TMP" || true
  if [ -d "$ROOT/mongo/$DATE" ]; then
    tar -czf "$MONGO_TGZ" -C "$ROOT/mongo" "$DATE" || fail "mongo tar failed"
    rm -rf "$ROOT/mongo/$DATE"
  else
    fail "mongo dump directory missing after docker cp"
  fi
else
  fail "facelessforge-mongo container not running"
fi
[ -f "$MONGO_TGZ" ] || fail "mongo backup archive missing"
chmod 600 "$MONGO_TGZ"

# 3. postgres (optional — fail only if postgres is up and dump fails)
if pg_isready -h 127.0.0.1 -q 2>/dev/null; then
  pg_dump -Fc -h 127.0.0.1 -U postgres facelessforge > "$ROOT/pg/pg-$DATE.dump" || fail "postgres pg_dump failed"
  chmod 600 "$ROOT/pg/pg-$DATE.dump"
fi

# 4. redis — non-blocking RDB + cursor-based SCAN (AUD-06; never blocking SAVE/KEYS)
command -v redis-cli >/dev/null 2>&1 || fail "redis-cli missing"
if redis-cli --rdb "$ROOT/redis/dump-$DATE.rdb" >/dev/null 2>&1; then
  chmod 600 "$ROOT/redis/dump-$DATE.rdb"
else
  # --rdb failed; fall back to async BGSAVE and copy the fresh RDB it writes.
  BGSAVE_START=$(date +%s)
  redis-cli BGSAVE >/dev/null 2>&1 || true
  for _ in $(seq 1 12); do
    if [ -f /var/lib/redis/dump.rdb ] && [ "$(stat -c %Y /var/lib/redis/dump.rdb)" -ge "$BGSAVE_START" ]; then
      break
    fi
    sleep 5
  done
  [ -f /var/lib/redis/dump.rdb ] && [ "$(stat -c %Y /var/lib/redis/dump.rdb)" -ge "$BGSAVE_START" ] || fail "redis BGSAVE did not produce a fresh dump.rdb"
  cp /var/lib/redis/dump.rdb "$ROOT/redis/dump-$DATE.rdb" || fail "redis dump copy failed"
  chmod 600 "$ROOT/redis/dump-$DATE.rdb"
fi
redis-cli --scan --pattern "tenant:*" 2>/dev/null | head -n 1000 > "$ROOT/redis/keys-$DATE.txt" || true
chmod 600 "$ROOT/redis/keys-$DATE.txt"
REDIS_TGZ="$ROOT/redis-$DATE.tgz"
tar -czf "$REDIS_TGZ" -C "$ROOT" "redis/dump-$DATE.rdb" "redis/keys-$DATE.txt" || fail "redis tar failed"
chmod 600 "$REDIS_TGZ"

# 5. off-host copy to R2
if [ -x /usr/local/bin/facelessforge-upload-backup.py ]; then
  MONGO_KEY="backups/${HOSTNAME}/mongo-${DATE}.tgz"
  REDIS_KEY="backups/${HOSTNAME}/redis-${DATE}.tgz"
  FF_ENV_FILE="$ENV_FILE" /usr/local/bin/facelessforge-upload-backup.py "$MONGO_TGZ" "$MONGO_KEY" || fail "R2 upload mongo failed"
  FF_ENV_FILE="$ENV_FILE" /usr/local/bin/facelessforge-upload-backup.py "$REDIS_TGZ" "$REDIS_KEY" || fail "R2 upload redis failed"
else
  fail "upload helper missing"
fi

# 6. freshness marker (only after all uploads verified)
date -u +"%Y-%m-%dT%H:%M:%SZ" > "$ROOT/last-backup.ok"
echo "${LOG_PREFIX} backup complete; mongo=$MONGO_TGZ redis=$REDIS_TGZ"
