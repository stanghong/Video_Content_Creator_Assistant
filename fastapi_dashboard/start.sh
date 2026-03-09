#!/bin/bash
set -euo pipefail

cd "$(dirname "$0")"

echo "Starting Coros Fit dashboard..."

if [ -d "venv" ]; then
    source venv/bin/activate
fi

if [ -f ".env" ]; then
    set -a
    source .env
    set +a
fi

if ! python3 -c "import fastapi" >/dev/null 2>&1; then
    echo "Installing dependencies..."
    pip install -r requirements.txt
fi

PORT="${PORT:-8000}"

echo "Serving on http://localhost:${PORT}"
python3 -m uvicorn backend.main:app --host 0.0.0.0 --port "$PORT" --reload
