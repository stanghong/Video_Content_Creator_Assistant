#!/bin/bash
set -euo pipefail

cd "$(dirname "$0")"

if [ -f ".env" ]; then
    set -a
    source .env
    set +a
fi

: "${DATABASE_URL:?Set DATABASE_URL in your shell or fastapi_dashboard/.env before running this script.}"
export DB_AUTO_CREATE="${DB_AUTO_CREATE:-true}"

echo "=== Database Connectivity Test ==="
echo ""

echo "1. Stopping any server on port 8000..."
lsof -ti:8000 | xargs kill 2>/dev/null || echo "   No server running"
sleep 1

echo "2. Testing Python database connection..."
python3 -c "
import sys
sys.path.insert(0, 'backend')
from db import test_db_connection
success, error = test_db_connection()
if success:
    print('   OK: Database connection succeeded')
else:
    print('   ERROR: Database connection failed')
    print(f'   Detail: {error}')
    sys.exit(1)
" || exit 1

echo "3. Starting FastAPI server..."
python3 -m uvicorn backend.main:app --host 0.0.0.0 --port 8000 > /tmp/fastapi_test.log 2>&1 &
SERVER_PID=$!
echo "   Server PID: $SERVER_PID"
sleep 3

echo "4. Testing endpoints..."
echo ""
echo "   /api/db-test:"
curl -s http://localhost:8000/api/db-test | python3 -m json.tool || echo "   ERROR: Failed"
echo ""
echo "   /api/db-status:"
curl -s http://localhost:8000/api/db-status | python3 -m json.tool || echo "   ERROR: Failed"
echo ""
echo "   /api/health:"
curl -s http://localhost:8000/api/health | python3 -m json.tool || echo "   ERROR: Failed"

echo ""
echo "5. Stopping server..."
kill $SERVER_PID 2>/dev/null || true
echo "Server logs saved to: /tmp/fastapi_test.log"
