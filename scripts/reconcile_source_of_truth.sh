#!/usr/bin/env bash
# AUD-07 source-of-truth audit & reconciliation helper (read-only by default).
# Checks:
#   1. Git HEAD parity against origin/main
#   2. Stale port-8081 facelessforge.service systemd status
#   3. Caddyfile syntax validation & upstream port verification (must target 127.0.0.1:7001)
set -euo pipefail

DEPLOY_DIR="${FACELESSFORGE_DEPLOY_DIR:-/opt/facelessforge/deploy}"
CADDYFILE="${CADDYFILE:-/etc/caddy/Caddyfile}"
FAIL=0

echo "=== 1. Git Source-of-Truth Parity ==="
if [[ -d "${DEPLOY_DIR}/.git" ]]; then
  LOCAL_SHA="$(git -C "$DEPLOY_DIR" rev-parse --short HEAD)"
  BRANCH="$(git -C "$DEPLOY_DIR" rev-parse --abbrev-ref HEAD)"
  DIRTY_COUNT="$(git -C "$DEPLOY_DIR" status --porcelain | wc -l | tr -d ' ')"
  echo "Deploy repo: branch=${BRANCH} sha=${LOCAL_SHA} dirty_files=${DIRTY_COUNT}"
  if git -C "$DEPLOY_DIR" rev-parse --verify origin/main >/dev/null 2>&1; then
    MAIN_SHA="$(git -C "$DEPLOY_DIR" rev-parse --short origin/main)"
    BEHIND="$(git -C "$DEPLOY_DIR" rev-list --count HEAD..origin/main)"
    AHEAD="$(git -C "$DEPLOY_DIR" rev-list --count origin/main..HEAD)"
    echo "origin/main=${MAIN_SHA} (ahead=${AHEAD}, behind=${BEHIND})"
    if [[ "$AHEAD" -gt 0 || "$BEHIND" -gt 0 || "$DIRTY_COUNT" -gt 0 ]]; then
      echo "[DRIFT] Live deploy tree diverges from origin/main — reconcile via PR/merge before next release."
      FAIL=1
    fi
  fi
else
  echo "[DRIFT] ${DEPLOY_DIR} has no .git metadata."
  FAIL=1
fi

echo "=== 2. Legacy Port-8081 Systemd Unit ==="
if command -v systemctl >/dev/null 2>&1; then
  STATE="$(systemctl is-active facelessforge.service 2>/dev/null || true)"
  ENABLED="$(systemctl is-enabled facelessforge.service 2>/dev/null || true)"
  echo "facelessforge.service: active=${STATE:-unknown} enabled=${ENABLED:-unknown}"
  if [[ "$STATE" == "active" || "$ENABLED" == "enabled" ]]; then
    echo "[STALE] Legacy systemd unit (8081) is still active/enabled; retire with: deploy.sh --retire-legacy-systemd"
    FAIL=1
  fi
fi

echo "=== 3. Caddyfile Validation ==="
if command -v caddy >/dev/null 2>&1 && [[ -f "$CADDYFILE" ]]; then
  if caddy validate --config "$CADDYFILE" --adapter caddyfile; then
    echo "Caddyfile syntax OK."
  else
    echo "[ERROR] Caddyfile failed validation — fix before reloading Caddy."
    FAIL=1
  fi
  if grep -qE "127\.0\.0\.1:8081|localhost:8081" "$CADDYFILE"; then
    echo "[DRIFT] Caddyfile still references retired port 8081; point reverse_proxy to 127.0.0.1:7001."
    FAIL=1
  fi
else
  echo "Skipping Caddy check (caddy binary or $CADDYFILE not present locally)."
fi

exit "$FAIL"
