#!/bin/sh
set -eu

cd /app/business_matrix_automation

# Wait for PostgreSQL when PGHOST / DATABASE_URL is configured
DB_TARGET_HOST="${PGHOST:-${DB_HOST:-}}"
DB_TARGET_PORT="${PGPORT:-${DB_PORT:-5432}}"

if [ -n "$DB_TARGET_HOST" ] && [ "$DB_TARGET_HOST" != "127.0.0.1" ] && [ "$DB_TARGET_HOST" != "localhost" ]; then
  echo "[entrypoint] Waiting for PostgreSQL at ${DB_TARGET_HOST}:${DB_TARGET_PORT}..."
  python - <<'PY'
import os, socket, sys, time
from urllib.parse import urlparse

db_url = os.getenv("DATABASE_URL", "").strip()
parsed = urlparse(db_url) if db_url else None
host = (os.getenv("PGHOST") or (parsed.hostname if parsed else None) or os.getenv("DB_HOST") or "").strip()
port = int(os.getenv("PGPORT") or (parsed.port if parsed and parsed.port else None) or os.getenv("DB_PORT") or 5432)
deadline = time.time() + 60
while time.time() < deadline:
    try:
        with socket.create_connection((host, port), timeout=3):
            print(f"[entrypoint] PostgreSQL port {host}:{port} is reachable.")
            sys.exit(0)
    except OSError:
        time.sleep(2)
print(f"[entrypoint] Warning: PostgreSQL {host}:{port} not reachable after 60s; continuing startup.", file=sys.stderr)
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
