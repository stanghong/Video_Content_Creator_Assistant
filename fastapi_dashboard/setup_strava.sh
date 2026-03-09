#!/bin/bash
set -euo pipefail

cd "$(dirname "$0")"

if [ -f ".env" ]; then
    set -a
    source .env
    set +a
fi

echo "Strava local setup"
echo ""

DEFAULT_CLIENT_ID="${STRAVA_CLIENT_ID:-}"
DEFAULT_REDIRECT_URI="${STRAVA_REDIRECT_URI:-http://localhost:8000/strava/callback}"

read -rp "Strava Client ID [${DEFAULT_CLIENT_ID}]: " INPUT_CLIENT_ID
CLIENT_ID="${INPUT_CLIENT_ID:-$DEFAULT_CLIENT_ID}"

if [ -z "$CLIENT_ID" ]; then
    echo "STRAVA_CLIENT_ID is required."
    exit 1
fi

read -sp "Strava Client Secret: " CLIENT_SECRET
echo ""

if [ -z "$CLIENT_SECRET" ]; then
    echo "STRAVA_CLIENT_SECRET is required."
    exit 1
fi

read -rp "Strava Redirect URI [${DEFAULT_REDIRECT_URI}]: " INPUT_REDIRECT_URI
REDIRECT_URI="${INPUT_REDIRECT_URI:-$DEFAULT_REDIRECT_URI}"

export STRAVA_ENABLED=true
export STRAVA_CLIENT_ID="$CLIENT_ID"
export STRAVA_CLIENT_SECRET="$CLIENT_SECRET"
export STRAVA_REDIRECT_URI="$REDIRECT_URI"

PORT="${PORT:-8000}"

echo ""
echo "Environment configured for local Strava OAuth."
echo "Callback domain must match your Strava app settings."
echo "Serving on http://localhost:${PORT}"
python3 -m uvicorn backend.main:app --host 0.0.0.0 --port "$PORT" --reload
