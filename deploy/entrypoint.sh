#!/bin/sh
set -e
# Apply migrations on every start (idempotent). Seeding is a separate, explicit step (see deploy/README.md).
if [ "${RUN_MIGRATIONS:-1}" = "1" ]; then
  alembic upgrade head
fi
# One worker: all state is in Postgres and the order-status ticker runs in-process.
# Only Caddy can reach this port (it isn't published), so trusting forwarded headers from any peer is safe.
exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1 \
  --proxy-headers --forwarded-allow-ips='*' --timeout-graceful-shutdown 10
