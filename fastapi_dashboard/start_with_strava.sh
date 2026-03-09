#!/bin/bash
set -euo pipefail

cd "$(dirname "$0")"

if [ -f ".env" ]; then
    set -a
    source .env
    set +a
fi

export STRAVA_ENABLED="${STRAVA_ENABLED:-true}"
export STRAVA_REDIRECT_URI="${STRAVA_REDIRECT_URI:-http://localhost:8000/strava/callback}"

if [ -z "${STRAVA_CLIENT_ID:-}" ] || [ -z "${STRAVA_CLIENT_SECRET:-}" ]; then
    echo "Set STRAVA_CLIENT_ID and STRAVA_CLIENT_SECRET in fastapi_dashboard/.env or your shell before running this script."
    exit 1
fi

PORT="${PORT:-8000}"

echo "Starting with Strava enabled on http://localhost:${PORT}"
python3 -m uvicorn backend.main:app --host 0.0.0.0 --port "$PORT" --reload
