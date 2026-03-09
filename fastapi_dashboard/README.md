# Coros Fit Dashboard

Coros Fit Dashboard is a FastAPI application for workout analysis and Strava-connected coaching insights.

It supports:
- file upload analysis for local workout data
- Strava OAuth and activity import
- single-workout analysis with body-response metrics
- multi-workout comparison
- PMC and running insight views

## What To Use

Use these files as the primary entry points:

- `start.sh`: local development start script
- `.env.example`: local environment template
- `../render.yaml`: canonical Render Blueprint config
- `DEPLOYMENT.md`: Render deployment instructions

The older Render-specific markdown files have been reduced to redirects so the deployment path stays consistent.

## Local Development

### 1. Create local config

```bash
cd fastapi_dashboard
cp .env.example .env
```

Edit `.env` and fill in only the values you need.

### 2. Create a virtual environment and install dependencies

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### 3. Start the app

```bash
./start.sh
```

Open `http://localhost:8000`.

## Environment Variables

### Required in production if you want persistent Strava-backed features

- `DATABASE_URL`
  - PostgreSQL connection string
  - If omitted, the app still runs, but persistent token storage, cached Strava activities, PMC, and database-backed analytics are limited or unavailable.

### Required in production if you want Strava OAuth

- `STRAVA_ENABLED=true`
- `STRAVA_CLIENT_ID`
- `STRAVA_CLIENT_SECRET`
- `STRAVA_REDIRECT_URI`

`STRAVA_REDIRECT_URI` must exactly match the callback configured in your Strava app.

### Recommended in production

- `ENV=production`
- `LOG_LEVEL=INFO`
- `CORS_ORIGINS=https://your-frontend-origin`
- `MAX_UPLOAD_BYTES=10485760`
- `BACKGROUND_SYNC_ENABLED=false`

### Optional Strava scope override

- `STRAVA_SCOPE=activity:read_all`

## Strava Local Setup

For local Strava testing:

```bash
./setup_strava.sh
```

That script prompts for the values it needs and starts the server with Strava enabled.

If you already keep secrets in `.env`, you can also run:

```bash
./start_with_strava.sh
```

## Database Testing

If `DATABASE_URL` is already set in your shell or `.env`:

```bash
./test_db_local.sh
```

or

```bash
./quick_test.sh
```

Neither script contains hardcoded credentials anymore.

## Render Deployment

This repo is configured for Render Blueprint deploys from the repository root.

- Root blueprint file: `../render.yaml`
- Service root directory: `fastapi_dashboard/`
- Health check path: `/api/health`

Follow `DEPLOYMENT.md` for the exact steps.

## Operational Notes

- API docs are disabled unless `ENV` is a dev-like value.
- CORS defaults to open only in local/dev-like environments.
- `start.sh` sources `.env` if present, but the application itself does not auto-load `.env` in production.
- For Render, set environment variables in the Render dashboard instead of relying on `.env` files.

## Current Deploy Command

Render starts the service with:

```bash
python -m uvicorn backend.main:app --host 0.0.0.0 --port $PORT
```

## Related Docs

- `DEPLOYMENT.md`: deployment checklist and Render setup
- `TROUBLESHOOTING.md`: local troubleshooting
- `migrations/README.md`: manual SQL migrations
