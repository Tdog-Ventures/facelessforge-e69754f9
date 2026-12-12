# FacelessForge BACKUP — Daily

**Host:** `ubuntu-8gb-nbg1-1` (Hetzner) — `150G` disk, `76%` used — `mongodb://localhost:27017/facelessforge` + `postgres` (optional) + `ethinx-redis` `127.0.0.1:6379` + R2 `facelessforge-prod` via `https://9d1310958fd8...r2.cloudflarestorage.com` → `https://videos.ethinx.solutions`

## 1. What to backup daily (no excuses after 2026-09-06 restore point loss)

| What | Path / Command | Why | Retention |
|------|----------------|-----|-----------|
| **Host env (primary)** | `/opt/facelessforge/deploy/backend/.env` (640 root:www-data, `SECRET_KEY`, `JWT_SECRET`, `ELEVENLABS_API_KEY`, `PEXELS_API_KEY`, `STORAGE_*`, `PADDLE_*`, `DODO_*`, `OLLAMA_*`) | Systemd `EnvironmentFile` — lose it = lose `SECRET_KEY`/`JWT_SECRET` rotate, all JWT invalid, Paddle `LIVE` price IDs lost | 30d |
| **Docker env** | `/opt/facelessforge/deploy/.env.facelessforge` (diff: `MONGO_URL=mongodb://facelessforge-mongo:27017`, `NEXTAUTH_*`, `STORAGE_*` duplicate) | `docker-compose.facelessforge.yml:15 env_file` — Docker mounts renders/audio volumes | 30d |
| **Caddy TLS** | `/etc/caddy/certs/ethinx.solutions.crt/.key` + `/etc/letsencrypt/cloudflare.ini` | DNS-01 `acme.sh --dns dns_cf` — Cloudflare token | 90d |
| **Frontend build** | `/opt/facelessforge/deploy/frontend/build/` + `/opt/facelessforge/releases/.../frontend/build/` + `backend/static/frontend/` | `main.370e5cc9.js` — lose it = `/ph` 404 until next `yarn build` | 7d |
| **Mongo** | `mongodump --uri="mongodb://localhost:27017/facelessforge" --out=/var/backups/mongo/{date}` | `projects`, `scripts`, `scenes`, `assets` (77 thumbnail_concept migrated 2026-09-09), `render_jobs`, `users`, `waitlist`, `subscriptions`, `ff_credits` | 30d daily + 90d weekly |
| **Postgres** (if used) | `pg_dump -Fc -h 127.0.0.1 -U postgres facelessforge > /var/backups/pg/{date}.dump` | Alternative tenant store (currently Mongo primary) | 30d |
| **Redis tenant credits** (finite, not `ff_credits`) | `redis-cli --rdb /var/backups/redis/dump.rdb && cp /var/lib/redis/dump.rdb /var/backups/redis/` + `redis-cli --raw HGETALL "tenant:{id}"` audit list `tenant:*:billing_audit` | `Dodo/PayPal` grant `hincrby tenant:{tenant_id} credits` — lose it = double-spend / lost credits | 7d (RDB) + audit `LPUSH` capped 999, `EXPIRE audit:transaction:{id} 2592000` |
| **R2** | **Not dumped locally** — R2 is source of truth (`STORAGE_BUCKET=facelessforge-prod`). Verify via `aws s3 sync --endpoint-url https://9d131...r2.cloudflarestorage.com s3://facelessforge-prod /var/backups/r2-mirror --dryrun` | `renders/{project}/{job}.mp4` 1.4M + `audio/{project}/*.mp3` + `thumbs/{project}/*.svg` | Versioned, 30d |
| **Vault secrets** | `/opt/ethinx/deployment/secrets-vault/facelessforge-genny-vid-vertex.json` (`GOOGLE_APPLICATION_CREDENTIALS`) | Vertex `genny-vid` QA | 90d |

## 2. Cron script — install once, run daily 03:00

Authoritative script is version-controlled at `scripts/facelessforge-backup.sh`. Key AUD-06 safeguards:
- `umask 077` and exact `"*.$DATE"` permission enforcement (`chmod 600`), eliminating the broken `*.DATE` literal typo.
- Safe `-type f -mtime +N -delete` prune executed **before** dumping, plus a pre-flight free-disk guard (`BACKUP_MIN_FREE_KB`, default `10 GiB`) to protect `/dev/sda1` under disk pressure.
- Non-blocking Redis `BGSAVE` / `--rdb` and `redis-cli --scan --pattern "tenant:*"` (replacing blocking `SAVE` and `KEYS`).

```bash
install -o root -g root -m 750 /opt/facelessforge/deploy/scripts/facelessforge-backup.sh /usr/local/bin/facelessforge-backup.sh
(crontab -l 2>/dev/null | grep -v facelessforge-backup; echo "0 3 * * * /usr/local/bin/facelessforge-backup.sh >>/var/log/facelessforge-backup.log 2>&1") | crontab -
# verify
/usr/local/bin/facelessforge-backup.sh && ls -lh /var/backups/facelessforge/env/ | tail -n 5 && ls -lh /var/backups/facelessforge/mongo-*.tgz | tail -n 5
```

### Disk Pressure Relief Checklist (when `/dev/sda1` exceeds 80%)

1. Reclaim stale Docker build cache & dangling images: `docker system df && docker builder prune --filter "until=168h" -f && docker image prune -f`
2. Prune ephemeral local render/audio cache already synced to R2 (`>7d` old): `find /opt/facelessforge/deploy/backend/static/renders /opt/facelessforge/deploy/backend/static/audio -type f -mtime +7 -delete`
3. Archive/prune superseded `/opt/facelessforge/backups/*` snapshots older than 14 days after verifying offsite R2 copy.

## 3. Restore drills (do not skip after 2026-09-06 loss)

* **Env loss:** `cp /var/backups/facelessforge/env/backend.env.{latest} /opt/facelessforge/deploy/backend/.env && cp /var/backups/facelessforge/env/docker.env.{latest} /opt/facelessforge/deploy/.env.facelessforge && chmod 640 ... && chown root:www-data ... && cp /opt/facelessforge/deploy/backend/.env /opt/facelessforge/releases/.../backend/.env && systemctl daemon-reload && systemctl restart facelessforge && docker compose -f /opt/facelessforge/deploy/docker-compose.facelessforge.yml restart`.
* **Mongo loss:** `mongorestore --uri="mongodb://localhost:27017/facelessforge" /var/backups/facelessforge/mongo/{date}/facelessforge --drop`.
* **Redis loss (credits):** `redis-cli --pipe < /var/backups/facelessforge/redis/dump-{date}.rdb` or `redis-cli FLUSHDB && for h in tenant:*; do HSET...` from `keys-*.txt` audit `tenant:*:billing_audit` LPUSH.
* **R2 loss:** R2 is versioned; if bucket deleted, `aws s3 sync /var/backups/r2-mirror s3://facelessforge-prod --endpoint-url ...`.
* **Frontend build loss:** `cd /opt/facelessforge/deploy/frontend && yarn run build && cp -r build/* backend/static/frontend/ && cp -r build/* releases/.../frontend/build/ && docker cp build/. facelessforge-app:/app/frontend/build/ && systemctl restart facelessforge`.

## 4. What is NOT backed up (and why)

* `/opt/facelessforge/deploy/backend/static/renders/*` (449M per project like `a0d4a4fc...` scenes) — ephemeral, source is R2; local is cache.
* `frontend/node_modules` — reinstall via `yarn`.
* Overlay `150G` docker layers — rebuild via `docker compose build`.

## 5. Verification (add to RUNBOOK §8)

```bash
ls -lh /var/backups/facelessforge/env/ | tail
ls -lh /var/backups/facelessforge/mongo-*.tgz | tail
redis-cli INFO persistence | grep rdb
aws s3 ls s3://facelessforge-prod --endpoint-url https://9d1310958fd8b19bb31d13f6ebe66581.r2.cloudflarestorage.com | head
```

Store offsite: `rclone sync /var/backups/facelessforge r2:facelessforge-backups --config /etc/rclone/rclone.conf` (add after first local week).
