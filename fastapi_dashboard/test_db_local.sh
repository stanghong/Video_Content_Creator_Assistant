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

echo "=== Local Database Test ==="
echo "DATABASE_URL configured"
echo "DB_AUTO_CREATE: $DB_AUTO_CREATE"
echo ""

echo "1. Testing Python database connection..."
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
"

echo ""
echo "2. Starting FastAPI server on http://localhost:8000"
python3 -m uvicorn backend.main:app --host 0.0.0.0 --port 8000 --reload
