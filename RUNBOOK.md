# FacelessForge Deploy Runbook

## Critical Rules

1. **Always use the correct compose file:**
   ```bash
   docker compose -f /opt/facelessforge/deploy/docker-compose.facelessforge.yml <command>
   ```
   Never run bare `docker compose` in this directory.

2. **Never use `--force-recreate` on mongo.** Use `--no-deps` when recreating the app:
   ```bash
   docker compose -f /opt/facelessforge/deploy/docker-compose.facelessforge.yml up -d --force-recreate --no-deps facelessforge-app
   ```

3. **Single source of truth (AUD-07):**
   - **Code:** All production builds must come from a clean commit on `Tdog-Ventures/Faceless-Forge` `main` (run `scripts/reconcile_source_of_truth.sh` before deploying). Never patch inside the running container without committing back to `main`.
   - **Runtime:** Docker container `facelessforge-app` on `127.0.0.1:7001` is the sole authoritative runtime. Legacy host `facelessforge.service` (port `8081`) is retired and must remain disabled/masked (`deploy.sh --retire-legacy-systemd`).
   - **Env file:** Use the single vault file `/opt/ethinx/deployment/secrets-vault/facelessforge-deploy.env` (`root:root`, `0600`) via `FACELESSFORGE_ENV_FILE`.
   - **Caddy reload:** Always validate first with `caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile` before running `caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile` (or `deploy.sh --reload-caddy`).

4. **Secret rotation:** After updating the vault env file, recreate `facelessforge-app` with `--no-deps` (see `patches/AUD-03-runbook.md`).

5. **Rollback:** If app is unhealthy after recreate, restore `.env.facelessforge.pre-fix` and recreate app only.

6. **Code rollback (scoped, preserves later work):** never use `git reset --hard`.
   ```bash
   cd /opt/facelessforge/deploy
   git log --oneline -5                       # identify the bad commit
   git revert <bad-commit-sha>                # newest first if several
   docker compose -f docker-compose.facelessforge.yml up -d --build --no-deps facelessforge-app
   docker inspect facelessforge-app --format '{{.State.Health.Status}}'
   curl -s http://127.0.0.1:7001/api/health
   ```
   File-level priors for recent slices live under `/root/ffbackups/<timestamp>-<slice>/`
   (each with `changed-files.txt`, `PRIOR_SHA.txt`, `rollback.txt`). Confirm zero
   active renders in the last 90 minutes before any rebuild (see SWARM_STATE.md).

