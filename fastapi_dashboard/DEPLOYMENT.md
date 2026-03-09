# Render Deployment Guide

This is the canonical deployment guide for Coros Fit on Render.

## Deployment Model

The repository root contains the Render Blueprint file:

- `render.yaml`

That blueprint deploys the web service from:

- `fastapi_dashboard/`

Health check endpoint:

- `/api/health`

## Render Setup

### 1. Create the service from the repo root

In Render:

1. Choose `New +`.
2. Select `Blueprint`.
3. Connect this repository.
4. Confirm Render reads the root `render.yaml`.

### 2. Confirm build and start commands

The blueprint uses:

```bash
pip install --upgrade pip && pip install -r requirements.txt
```

and

```bash
python -m uvicorn backend.main:app --host 0.0.0.0 --port $PORT
```

## Environment Variables

### Required for a production deploy with persistent Strava features

- `DATABASE_URL`
- `ENV=production`
- `LOG_LEVEL=INFO`
- `CORS_ORIGINS=https://your-render-domain.onrender.com`

### Required for Strava OAuth

- `STRAVA_ENABLED=true`
- `STRAVA_CLIENT_ID`
- `STRAVA_CLIENT_SECRET`
- `STRAVA_REDIRECT_URI=https://your-render-domain.onrender.com/strava/callback`

### Optional

- `STRAVA_SCOPE=activity:read_all`
- `MAX_UPLOAD_BYTES=10485760`
- `BACKGROUND_SYNC_ENABLED=false`

## Database Guidance

Use a PostgreSQL connection string. Example shape:

```bash
DATABASE_URL=postgresql://postgres:YOUR_URL_ENCODED_PASSWORD@db.YOUR_PROJECT.supabase.co:5432/postgres?sslmode=require
```

Notes:
- URL-encode special characters in passwords.
- If `sslmode=require` is missing, the app adds it automatically.
- Without `DATABASE_URL`, the app still boots, but persistent Strava tokens and several analytics features are degraded.

## Strava Callback Setup

In your Strava app settings:

- Authorization Callback Domain: your Render hostname only
- Redirect URI: must match `STRAVA_REDIRECT_URI` exactly

Example:

```text
https://your-render-domain.onrender.com/strava/callback
```

## First Deploy Checklist

- [ ] Render deployed from the repo root
- [ ] Health check passes at `/api/health`
- [ ] `ENV=production`
- [ ] `CORS_ORIGINS` set to the correct browser origin
- [ ] `DATABASE_URL` set
- [ ] Strava callback matches your live Render URL exactly
- [ ] `STRAVA_CLIENT_ID` and `STRAVA_CLIENT_SECRET` set if Strava is enabled

## Post-Deploy Smoke Tests

Run these against the live Render URL:

```bash
curl https://your-render-domain.onrender.com/api/health
curl https://your-render-domain.onrender.com/api/config
```

Expected outcomes:
- `/api/health` returns success
- `/api/config` returns the feature flags you expect

If Strava is enabled, test:
- connect flow
- callback redirect
- activity import
- single activity analysis

## Common Failure Modes

### Build succeeds but app behavior is wrong

Usually caused by missing environment variables.

Check:
- `DATABASE_URL`
- `STRAVA_ENABLED`
- `STRAVA_CLIENT_ID`
- `STRAVA_CLIENT_SECRET`
- `STRAVA_REDIRECT_URI`
- `CORS_ORIGINS`

### Strava login succeeds but callback/import fails

Most often one of these:
- redirect URI mismatch
- missing client secret
- token persistence unavailable because `DATABASE_URL` is missing

### Browser cannot call the API

Check `CORS_ORIGINS`. In production it should be explicit, not `*`.

## Local Verification Before Deploy

```bash
cd fastapi_dashboard
cp .env.example .env
./start.sh
```

If you need Strava locally:

```bash
./setup_strava.sh
```
