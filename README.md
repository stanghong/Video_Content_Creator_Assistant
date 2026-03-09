# Coros Fit

Coros Fit is a FastAPI-based training dashboard that analyzes uploaded workouts and Strava activities, then turns them into coaching-style feedback, trend views, and fitness insights.

## Canonical App

The deployable application lives in `fastapi_dashboard/`.

- App README: `fastapi_dashboard/README.md`
- Render deployment guide: `fastapi_dashboard/DEPLOYMENT.md`
- Render blueprint: `render.yaml` at the repo root

## Quick Local Start

```bash
cd fastapi_dashboard
cp .env.example .env
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
./start.sh
```

Then open `http://localhost:8000`.

## Render Deployment

This repo is prepared for Render Blueprint deploys.

1. Push the repo to GitHub.
2. In Render, create a new Blueprint and point it at this repo.
3. Render will read the root `render.yaml` and deploy the web service from `fastapi_dashboard/`.
4. Set the required environment variables in Render before the first real production use.

See `fastapi_dashboard/DEPLOYMENT.md` for the exact environment variable list and callback setup.

## Repository Layout

```text
.
├── fastapi_dashboard/   # FastAPI app, templates, scripts, docs
├── render.yaml          # Canonical Render Blueprint config
└── README.md            # Repository overview
```
