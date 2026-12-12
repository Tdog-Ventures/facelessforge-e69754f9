#!/usr/bin/env bash
# Single-source-of-truth production deploy script for FacelessForge (AUD-07).
# Authoritative runtime: Docker container facelessforge-app on 127.0.0.1:7001 -> 8080.
# Retires legacy host systemd unit (port 8081) and validates Caddy before reload.
set -euo pipefail

DEPLOY_DIR="${FACELESSFORGE_DEPLOY_DIR:-/opt/facelessforge/deploy}"
COMPOSE_FILE="${DEPLOY_DIR}/docker-compose.facelessforge.yml"
CADDYFILE="${CADDYFILE:-/etc/caddy/Caddyfile}"
HEALTH_URL="${FACELESSFORGE_HEALTH_URL:-http://127.0.0.1:7001/api/health}"
ALLOW_DIRTY=0
RETIRE_SYSTEMD=0
RELOAD_CADDY=0

for arg in "$@"; do
  case "$arg" in
    --allow-dirty) ALLOW_DIRTY=1 ;;
    --retire-legacy-systemd) RETIRE_SYSTEMD=1 ;;
    --reload-caddy) RELOAD_CADDY=1 ;;
    *)
      echo "Unknown option: $arg" >&2
      echo "Usage: $0 [--allow-dirty] [--retire-legacy-systemd] [--reload-caddy]" >&2
      exit 2
      ;;
  esac
done

cd "$DEPLOY_DIR"

# 1. Enforce Git source-of-truth parity (prevent untracked live container drift)
if [[ -d .git ]]; then
  GIT_SHA="$(git rev-parse --short HEAD)"
  if [[ "$ALLOW_DIRTY" -eq 0 && -n "$(git status --porcelain)" ]]; then
    echo "[DEPLOY][ERROR] Working tree has uncommitted changes; commit to GitHub main or pass --allow-dirty." >&2
    exit 1
  fi
else
  echo "[DEPLOY][ERROR] $DEPLOY_DIR is not a git repository; reconcile with Tdog-Ventures/Faceless-Forge first." >&2
  exit 1
fi

# 2. Verify frontend build exists
if [[ ! -f "${DEPLOY_DIR}/frontend/build/index.html" ]]; then
  echo "[DEPLOY][ERROR] frontend/build/index.html missing — build frontend before deploying." >&2
  exit 1
fi

# 3. Optionally retire stale host systemd release on port 8081
if [[ "$RETIRE_SYSTEMD" -eq 1 ]] && command -v systemctl >/dev/null 2>&1; then
  if systemctl is-active --quiet facelessforge.service 2>/dev/null || systemctl is-enabled --quiet facelessforge.service 2>/dev/null; then
    echo "[DEPLOY] Retiring stale host systemd unit facelessforge.service (port 8081)..."
    systemctl disable --now facelessforge.service
    systemctl mask facelessforge.service
  fi
fi

# 4. Build and recreate only facelessforge-app (never touch mongo)
export RELEASE_SHA="$GIT_SHA"
echo "[DEPLOY] Building and deploying facelessforge-app release=${GIT_SHA}..."
docker compose -f "$COMPOSE_FILE" build facelessforge-app
docker compose -f "$COMPOSE_FILE" up -d --force-recreate --no-deps facelessforge-app

# 5. Wait for live health on 127.0.0.1:7001
for attempt in $(seq 1 20); do
  if curl -fsS "$HEALTH_URL" >/dev/null 2>&1; then
    echo "[DEPLOY] Health check OK on ${HEALTH_URL} (release=${GIT_SHA})"
    break
  fi
  if [[ "$attempt" -eq 20 ]]; then
    echo "[DEPLOY][ERROR] Health check failed on ${HEALTH_URL}" >&2
    docker logs --tail 80 facelessforge-app >&2 || true
    exit 1
  fi
  sleep 2
done

# 6. Validate Caddyfile before any reload (fixes silent/broken Caddy reload)
if [[ "$RELOAD_CADDY" -eq 1 ]]; then
  if [[ ! -f "$CADDYFILE" ]]; then
    echo "[DEPLOY][ERROR] Caddyfile not found: $CADDYFILE" >&2
    exit 1
  fi
  caddy validate --config "$CADDYFILE" --adapter caddyfile
  if ! caddy reload --config "$CADDYFILE" --adapter caddyfile; then
    echo "[DEPLOY][WARN] caddy reload via admin API failed; falling back to systemctl reload caddy" >&2
    systemctl reload caddy
  fi
  echo "[DEPLOY] Caddy validated and reloaded cleanly."
fi
