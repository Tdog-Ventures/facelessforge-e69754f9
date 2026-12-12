#!/usr/bin/env bash
# AUD-03 operator remediation script: lock down vault permissions and shred
# plaintext password backups and stale duplicate .env files.
#
# Dry-run by default. Pass --apply only AFTER verifying the single vault file
# and encrypted rollback archive per patches/AUD-03-runbook.md.
set -euo pipefail

APPLY=0
if [[ "${1:-}" == "--apply" ]]; then
  APPLY=1
fi

VAULT_ENV="${FACELESSFORGE_ENV_FILE:-/opt/ethinx/deployment/secrets-vault/facelessforge-deploy.env}"
ROOT_DIR="${FACELESSFORGE_ROOT:-/opt/facelessforge}"

shred_or_plan() {
  local target="$1"
  if [[ ! -e "$target" ]]; then
    return 0
  fi
  if [[ "$APPLY" -eq 1 ]]; then
    if command -v shred >/dev/null 2>&1; then
      shred -u -z -n 3 "$target"
    else
      rm -f "$target"
    fi
    echo "[DELETED] $target"
  else
    echo "[DRY-RUN] would shred and remove: $target"
  fi
}

if [[ -f "$VAULT_ENV" ]]; then
  if [[ "$APPLY" -eq 1 ]]; then
    chown root:root "$VAULT_ENV"
    chmod 600 "$VAULT_ENV"
    echo "[LOCKED] $VAULT_ENV (root:root 0600)"
  else
    echo "[DRY-RUN] would enforce root:root 0600 on: $VAULT_ENV"
  fi
else
  echo "[WARN] Authoritative vault file not found: $VAULT_ENV" >&2
fi

# 1. Remove plaintext beta-test password backup files (AUD-03)
shopt -s nullglob
for pw_file in "$ROOT_DIR"/backup/beta-test*-password.txt; do
  shred_or_plan "$pw_file"
done

# 2. Remove stale duplicate plaintext .env / .save / .backup files
for stale in \
  "$ROOT_DIR/.env.facelessforge" \
  "$ROOT_DIR/.env.facelessforge.save" \
  "$ROOT_DIR/deploy/.env.facelessforge" \
  "$ROOT_DIR/deploy/.env.facelessforge.save" \
  "$ROOT_DIR/deploy/backend/.env" \
  "$ROOT_DIR"/deploy/.env.facelessforge.backup* \
  "$ROOT_DIR"/releases/*/backend/.env; do
  shred_or_plan "$stale"
done
shopt -u nullglob

if [[ "$APPLY" -eq 0 ]]; then
  echo "Dry-run complete. Re-run with --apply after confirming container uses $VAULT_ENV."
fi
