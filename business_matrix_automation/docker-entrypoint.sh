#!/bin/sh
set -eu

cd /app/business_matrix_automation

# Wait for MySQL when DB_HOST / MYSQL_HOST is configured
DB_TARGET_HOST="${DB_HOST:-${MYSQL_HOST:-}}"
DB_TARGET_PORT="${DB_PORT:-${MYSQL_PORT:-3306}}"

if [ -n "$DB_TARGET_HOST" ] && [ "$DB_TARGET_HOST" != "127.0.0.1" ] && [ "$DB_TARGET_HOST" != "localhost" ]; then
  echo "[entrypoint] Waiting for MySQL at ${DB_TARGET_HOST}:${DB_TARGET_PORT}..."
  python - <<'PY'
import os, socket, sys, time

host = (os.getenv("DB_HOST") or os.getenv("MYSQL_HOST") or "").strip()
port = int(os.getenv("DB_PORT") or os.getenv("MYSQL_PORT") or 3306)
deadline = time.time() + 60
while time.time() < deadline:
    try:
        with socket.create_connection((host, port), timeout=3):
            print(f"[entrypoint] MySQL port {host}:{port} is reachable.")
            sys.exit(0)
    except OSError:
        time.sleep(2)
print(f"[entrypoint] Warning: MySQL {host}:{port} not reachable after 60s; continuing startup.", file=sys.stderr)
PY
fi

# Initialize schemas idempotently on startup if enabled
if [ "${RUN_DB_INIT_ON_START:-true}" = "true" ]; then
  echo "[entrypoint] Running idempotent database schema initialization..."
  python app.py --init-integrated-db --init-international-db || {
    echo "[entrypoint] Warning: schema initialization returned non-zero; API will retry on /api/health." >&2
  }
fi

# Optionally provision initial Super Admin from env vars (idempotent)
if [ -n "${INITIAL_SUPER_ADMIN_EMAIL:-}" ] && [ -n "${INITIAL_SUPER_ADMIN_PASSWORD:-}" ]; then
  echo "[entrypoint] Ensuring initial Super Admin account (${INITIAL_SUPER_ADMIN_EMAIL})..."
  python app.py --create-super-admin \
    --admin-email "${INITIAL_SUPER_ADMIN_EMAIL}" \
    --admin-name "${INITIAL_SUPER_ADMIN_NAME:-Platform Super Admin}" \
    --admin-password "${INITIAL_SUPER_ADMIN_PASSWORD}" || {
    echo "[entrypoint] Warning: Super Admin provisioning failed or already exists." >&2
  }
fi

exec "$@"
