"""
FastAPI backend for swimming workout dashboard.
"""

import logging
import os
import sys
import uuid
from pathlib import Path
from typing import List, Optional

import numpy as np
import pandas as pd
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.requests import Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

# Add backend directory to path
sys.path.insert(0, str(Path(__file__).parent))

from pmc_calculator import calculate_pmc
from analysis_engine import analyze_workout
from comparison_engine import analyze_multiple_workouts
from running_analysis import analyze_running_strengths_gaps

# Configure app logging once at startup.
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
logging.basicConfig(
    level=LOG_LEVEL,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)

# Runtime environment configuration
ENV = os.getenv("ENV", "production").strip().lower()
IS_DEV_ENV = ENV in {"dev", "development", "local"}
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", str(10 * 1024 * 1024)))


def parse_cors_origins() -> List[str]:
    """Parse comma-separated CORS origins from env."""
    raw_origins = os.getenv("CORS_ORIGINS", "").strip()
    if not raw_origins:
        return ["*"] if IS_DEV_ENV else []

    return [origin.strip() for origin in raw_origins.split(",") if origin.strip()]


def make_serializable(obj):
    """Convert NumPy/Pandas values to JSON-serializable Python primitives."""
    if isinstance(obj, (np.integer, np.int64, np.int32, np.int16, np.int8)):
        return int(obj)
    if isinstance(obj, (np.floating, np.float64, np.float32, np.float16)):
        return float(obj)
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, dict):
        return {k: make_serializable(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [make_serializable(item) for item in obj]
    if pd.isna(obj):
        return None
    return obj


# Import database dependencies
try:
    from db import Base, SessionLocal, engine, test_db_connection
    DB_AVAILABLE = engine is not None
    
    # Import models to register them with Base.metadata (if models exist)
    # This is optional - if models don't exist, Base.metadata will be empty
    try:
        from models import Activity, StravaToken, User  # noqa: F401
        logger.info("Database models imported")
    except ImportError:
        logger.info("Database models not found - Base.metadata will be empty")
    
    # Auto-create database tables if DB_AUTO_CREATE is set to true
    if DB_AVAILABLE:
        db_auto_create = os.getenv("DB_AUTO_CREATE", "false").lower() in ("true", "1", "yes", "on")
        if db_auto_create:
            try:
                Base.metadata.create_all(bind=engine)
                logger.info("Database tables auto-created")
                
                # Run migration to add new columns if they don't exist
                try:
                    from migrate_add_athlete_info import migrate_add_athlete_info
                    migrate_add_athlete_info()
                except ImportError:
                    logger.info("Migration script not found, skipping column migration")
                except Exception as e:
                    logger.warning("Migration failed (this may be expected): %s", e)
            except Exception as e:
                logger.warning("Failed to auto-create database tables: %s", e)
                logger.warning("Database features may not work correctly.")
        else:
            logger.info("DB_AUTO_CREATE not set to true. Skipping automatic table creation.")
    else:
        logger.warning("DATABASE_URL not set. Database features will be disabled.")
except ImportError:
    DB_AVAILABLE = False
    SessionLocal = None
    logger.warning("Database module not available. Database features disabled.")

app = FastAPI(
    title="Swimming Workout Dashboard",
    version="1.0.0",
    docs_url="/docs" if IS_DEV_ENV else None,
    redoc_url="/redoc" if IS_DEV_ENV else None,
)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """Avoid leaking internals while preserving details in server logs."""
    logger.exception("Unhandled exception on path %s", request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})

# Add CORS middleware
cors_origins = parse_cors_origins()
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=bool(cors_origins and cors_origins != ["*"]),
    allow_methods=["*"],
    allow_headers=["*"],
)
logger.info("CORS configured for %d origin(s)", len(cors_origins))

# Setup directories
# Get the fastapi_dashboard directory (parent of backend)
BACKEND_DIR = Path(__file__).parent
BASE_DIR = BACKEND_DIR.parent
UPLOAD_DIR = BASE_DIR / "uploads"
STATIC_DIR = BASE_DIR / "static"
TEMPLATES_DIR = BASE_DIR / "templates"

# Create directories if they don't exist
UPLOAD_DIR.mkdir(exist_ok=True)
STATIC_DIR.mkdir(exist_ok=True)
TEMPLATES_DIR.mkdir(exist_ok=True)

# Mount static files
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# Templates
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

# Feature flags from environment variables
# Handle various formats: "true", "True", "TRUE", "1", etc.
_strava_enabled_raw = os.getenv("STRAVA_ENABLED", "false").strip().lower()
STRAVA_ENABLED = _strava_enabled_raw in ("true", "1", "yes", "on")
logger.info("STRAVA_ENABLED=%s (env=%s)", STRAVA_ENABLED, os.getenv("STRAVA_ENABLED", "NOT SET"))


@app.get("/", response_class=HTMLResponse)
async def root(request: Request):
    """Serve the main dashboard page."""
    return templates.TemplateResponse("index.html", {
        "request": request,
        "strava_enabled": STRAVA_ENABLED
    })


@app.get("/api/config")
async def get_config():
    """
    Get application configuration including feature flags and database status.
    
    Returns:
        {
            "strava_enabled": bool,
            "db_connected": bool,
            "strava_token_stored": bool,
            "debug": {...}
        }
    """
    config = {
        "strava_enabled": STRAVA_ENABLED,
        "db_connected": False,
        "strava_token_stored": False,
    }
    if IS_DEV_ENV:
        config["debug"] = {
            "STRAVA_ENABLED_raw": os.getenv("STRAVA_ENABLED", "NOT_SET"),
            "STRAVA_ENABLED_parsed": STRAVA_ENABLED,
        }
    
    # Check database connection
    if DB_AVAILABLE:
        try:
            from sqlalchemy import text
            with engine.connect() as conn:
                result = conn.execute(text("SELECT 1"))
                result.fetchone()
            config["db_connected"] = True
        except Exception:
            config["db_connected"] = False
    
    # Check if Strava token exists (for MVP, we'll check if any token exists)
    # In a multi-user system, this would check for the current user's token
    if config["db_connected"] and STRAVA_ENABLED:
        try:
            from models import StravaToken

            with SessionLocal() as db:
                # Check if any Strava token exists
                token_count = db.query(StravaToken).count()
                config["strava_token_stored"] = token_count > 0
        except Exception:
            logger.exception("Failed to check Strava token availability")
            # If we can't check, assume false
            config["strava_token_stored"] = False
    
    return config


@app.get("/debug/strava-athlete")
async def debug_strava_athlete(athlete_id: Optional[int] = None):
    """
    Debug endpoint to check which Strava athlete we're connected as.
    Calls Strava GET /api/v3/athlete and returns athlete info.
    
    Args:
        athlete_id: Strava athlete ID (query parameter, optional)
        
    Returns:
        {
            "id": int,
            "username": str,
            "firstname": str,
            "lastname": str
        }
    """
    if not IS_DEV_ENV:
        raise HTTPException(status_code=404, detail="Not found")

    # Import here to avoid circular dependencies
    if not STRAVA_ENABLED:
        return JSONResponse(
            status_code=503,
            content={"error": "Strava integration not enabled"}
        )
    
    try:
        import httpx
        from models import User, StravaToken
        from strava_store import ensure_valid_access_token
        
        if not DB_AVAILABLE:
            return JSONResponse(
                status_code=503,
                content={"error": "Database not available. Athlete check requires database."}
            )
        
        with SessionLocal() as db:
            # If athlete_id not provided, get the most recent token
            if not athlete_id:
                token = db.query(StravaToken).join(User).order_by(StravaToken.updated_at.desc()).first()
                if token and token.user:
                    athlete_id = token.user.strava_athlete_id
                else:
                    return JSONResponse(
                        status_code=401,
                        content={"error": "Not connected to Strava"}
                    )
            
            # Ensure we have a valid access token
            access_token = await ensure_valid_access_token(db, athlete_id)
            
            if not access_token:
                return JSONResponse(
                    status_code=401,
                    content={"error": "Not connected to Strava. No valid token found or refresh failed."}
                )
            
            # Call Strava API to get athlete info
            async with httpx.AsyncClient() as client:
                athlete_response = await client.get(
                    "https://www.strava.com/api/v3/athlete",
                    headers={"Authorization": f"Bearer {access_token}"},
                    timeout=10.0
                )
                
                if athlete_response.status_code == 401 or athlete_response.status_code == 403:
                    error_detail = athlete_response.text
                    try:
                        error_json = athlete_response.json()
                        error_detail = str(error_json)
                    except:
                        pass
                    return JSONResponse(
                        status_code=athlete_response.status_code,
                        content={
                            "error": "strava_error",
                            "details": error_detail
                        }
                    )
                
                athlete_response.raise_for_status()
                athlete_data = athlete_response.json()
                
                return {
                    "id": athlete_data.get("id"),
                    "username": athlete_data.get("username"),
                    "firstname": athlete_data.get("firstname"),
                    "lastname": athlete_data.get("lastname")
                }
    except ImportError as e:
        return JSONResponse(
            status_code=503,
            content={"error": "Strava integration not available", "details": str(e)}
        )
    except Exception as e:
        logger.exception("Exception in /debug/strava-athlete")
        return JSONResponse(
            status_code=500,
            content={"error": "Error checking Strava athlete"}
        )


# Import Strava OAuth routes if enabled
if STRAVA_ENABLED:
    try:
        # Try relative import first (when running as module)
        try:
            from .strava_oauth import router as strava_router
        except ImportError:
            # Fall back to absolute import (when running directly)
            from strava_oauth import router as strava_router
        
        app.include_router(strava_router)
        logger.info("Strava OAuth routes loaded successfully")
    except ImportError as e:
        logger.warning("Could not import Strava OAuth routes: %s", e)
        logger.warning("Strava features will be disabled.")
        STRAVA_ENABLED = False
    except Exception as e:
        logger.exception("Unexpected error while loading Strava OAuth routes: %s", e)
        logger.warning("Strava features will be disabled.")
        STRAVA_ENABLED = False
else:
    logger.info("Strava integration is disabled via STRAVA_ENABLED environment variable.")

# Import dev routes only when ENV=dev
if ENV == "dev":
    try:
        try:
            from .dev_routes import router as dev_router
        except ImportError:
            from dev_routes import router as dev_router
        
        app.include_router(dev_router)
        logger.info("Dev routes loaded. Available at /dev/*")
    except ImportError as e:
        logger.warning("Could not import dev routes: %s", e)
    except Exception as e:
        logger.warning("Error loading dev routes: %s", e)
else:
    logger.info("Dev routes disabled (ENV=%s, not 'dev')", ENV)


@app.post("/api/analyze")
async def analyze_workout_file(file: UploadFile = File(...)):
    """
    Analyze uploaded CSV workout file.
    
    Returns:
        JSON with analysis results including:
        - metadata (date, distance, time, etc.)
        - metrics (scores, CV, etc.)
        - grade (A/B/C/D)
        - sub_scores
        - pros/cons
        - prescription
    """
    if not file.filename or not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="File must be a CSV file")
    
    # Save uploaded file
    file_id = str(uuid.uuid4())
    file_path = UPLOAD_DIR / f"{file_id}.csv"
    
    try:
        # Read and save file with size guard to avoid memory abuse.
        contents = await file.read(MAX_UPLOAD_BYTES + 1)
        if len(contents) > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"File too large. Max upload size is {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.",
            )
        with open(file_path, "wb") as f:
            f.write(contents)
        
        # Load CSV
        df = pd.read_csv(file_path)
        
        if df.empty:
            raise HTTPException(status_code=400, detail="CSV file is empty")
        
        # Analyze workout
        analysis = analyze_workout(df)
        
        file_path.unlink(missing_ok=True)
        
        return JSONResponse(content=make_serializable(analysis))
    
    except pd.errors.EmptyDataError:
        file_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="CSV file is empty or invalid")
    except HTTPException:
        file_path.unlink(missing_ok=True)
        raise
    except Exception as e:
        file_path.unlink(missing_ok=True)
        logger.exception("Error analyzing upload '%s'", file.filename)
        raise HTTPException(status_code=500, detail="Error analyzing file")


@app.post("/api/compare")
async def compare_workouts(files: List[UploadFile] = File(...)):
    """
    Compare multiple uploaded CSV workout files.
    
    Returns:
        JSON with comparison analysis including:
        - Individual workout analyses
        - Time series data
        - Trends
        - Coach insights
        - Strengths and weaknesses
        - Training recommendations
    """
    if len(files) < 2:
        raise HTTPException(status_code=400, detail="Please upload at least 2 CSV files for comparison")
    
    if len(files) > 20:
        raise HTTPException(status_code=400, detail="Maximum 20 files allowed for comparison")
    
    workout_dataframes = []
    file_paths = []
    
    try:
        # Process all uploaded files
        for file in files:
            if not file.filename.lower().endswith(".csv"):
                continue
            
            # Save uploaded file
            file_id = str(uuid.uuid4())
            file_path = UPLOAD_DIR / f"{file_id}.csv"
            file_paths.append(file_path)
            
            # Read and save file with size guard to avoid memory abuse.
            contents = await file.read(MAX_UPLOAD_BYTES + 1)
            if len(contents) > MAX_UPLOAD_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail=f"One or more files exceed {MAX_UPLOAD_BYTES // (1024 * 1024)} MB",
                )
            with open(file_path, "wb") as f:
                f.write(contents)
            
            # Load CSV
            df = pd.read_csv(file_path)
            if not df.empty:
                workout_dataframes.append(df)
        
        if len(workout_dataframes) < 2:
            raise HTTPException(status_code=400, detail="Need at least 2 valid CSV files for comparison")
        
        # Analyze multiple workouts
        comparison = analyze_multiple_workouts(workout_dataframes)
        
        # Clean up uploaded files
        for file_path in file_paths:
            if file_path.exists():
                os.remove(file_path)
        
        return JSONResponse(content=make_serializable(comparison))
    
    except HTTPException:
        for file_path in file_paths:
            file_path.unlink(missing_ok=True)
        raise
    except Exception as e:
        for file_path in file_paths:
            file_path.unlink(missing_ok=True)
        logger.exception("Error comparing uploaded workouts")
        raise HTTPException(status_code=500, detail="Error comparing workouts")


@app.get("/api/health")
async def health_check():
    """Health check endpoint."""
    return {"status": "ok", "message": "Swimming Dashboard API is running"}


@app.get("/api/test")
async def test_endpoint():
    """Test endpoint to verify API is working."""
    return {
        "status": "ok",
        "message": "API is working",
        "test_data": {
            "grade": "B",
            "total_score": 75,
            "workout_type": "Endurance"
        }
    }


@app.get("/api/db-test")
async def db_test():
    """
    Test database connection.
    
    Returns:
        {"db_connected": true} if connection successful
        {"db_connected": false, "error": "..."} if connection fails
    """
    if not DB_AVAILABLE:
        return JSONResponse(
            status_code=503,
            content={
                "db_connected": False,
                "error": "Database not configured. Set DATABASE_URL environment variable."
            }
        )
    
    # Use test_db_connection function
    success, error_msg = test_db_connection()
    
    if success:
        return {"db_connected": True}
    else:
        return JSONResponse(
            status_code=500,
            content={
                "db_connected": False,
                "error": error_msg
            }
        )


@app.get("/api/db-status")
async def db_status():
    """
    Check database status - whether tables exist and basic query works.
    
    Returns:
        {
            "tables_exist": bool,
            "user_count": int (if tables exist),
            "existing_tables": list (if available),
            "error": str (if error occurred)
        }
    """
    if not DB_AVAILABLE:
        return JSONResponse(
            status_code=503,
            content={
                "tables_exist": False,
                "error": "Database not configured. Set DATABASE_URL environment variable."
            }
        )
    
    try:
        from sqlalchemy import inspect, text
        from sqlalchemy.orm import Session
        
        inspector = inspect(engine)
        table_names = inspector.get_table_names()
        
        # Check if our tables exist
        required_tables = {"users", "strava_tokens", "activities"}
        tables_exist = required_tables.issubset(set(table_names))
        
        if not tables_exist:
            status = {
                "tables_exist": False,
                "existing_tables": table_names,
                "required_tables": list(required_tables),
                "error": f"Missing tables. Found: {table_names}, Required: {list(required_tables)}"
            }
            status_code = 503
        else:
            # If tables exist, try to count users
            with Session(engine) as session:
                result = session.execute(text("SELECT COUNT(*) FROM users"))
                user_count = result.scalar()
            
            status = {
                "tables_exist": True,
                "user_count": user_count,
                "existing_tables": table_names
            }
            status_code = 200
        
        return JSONResponse(status_code=status_code, content=status)
    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={
                "tables_exist": False,
                "error": f"Error checking database status: {str(e)}"
            }
        )


@app.get("/api/activities")
async def get_activities(athlete_id: Optional[int] = None, limit: int = 10):
    """
    Get cached activities from database for a given athlete.
    
    Args:
        athlete_id: Strava athlete ID (query parameter, required)
        limit: Maximum number of activities to return (default: 10, max: 100)
        
    Returns:
        {
            "count": int,
            "activities": [
                {
                    "id": int,
                    "name": str (from raw_json),
                    "type": str,
                    "start_date": str,
                    "distance": float
                }
            ]
        }
    """
    if not athlete_id:
        raise HTTPException(
            status_code=400,
            detail="athlete_id query parameter is required"
        )
    
    if limit < 1 or limit > 100:
        raise HTTPException(
            status_code=400,
            detail="limit must be between 1 and 100"
        )
    
    if not DB_AVAILABLE:
        raise HTTPException(
            status_code=503,
            detail="Database not available. Activity caching requires database."
        )
    
    try:
        with SessionLocal() as db:
            # Find user by athlete_id
            user = db.query(User).filter(User.strava_athlete_id == athlete_id).first()
            
            if not user:
                return {
                    "count": 0,
                    "activities": []
                }
            
            # Query activities sorted by start_date desc
            activities = db.query(Activity).filter(
                Activity.user_id == user.id
            ).order_by(
                Activity.start_date.desc()
            ).limit(limit).all()
            
            # Format activities for response
            formatted_activities = []
            for activity in activities:
                # Get name from raw_json if available
                name = "Untitled"
                if activity.raw_json and isinstance(activity.raw_json, dict):
                    name = activity.raw_json.get("name", "Untitled")
                
                # Format start_date
                start_date_str = None
                if activity.start_date:
                    start_date_str = activity.start_date.isoformat()
                elif activity.raw_json and isinstance(activity.raw_json, dict):
                    start_date_str = activity.raw_json.get("start_date")
                
                formatted_activities.append({
                    "id": activity.id,
                    "name": name,
                    "type": activity.type or "Unknown",
                    "start_date": start_date_str,
                    "distance": activity.distance_m or 0
                })
            
            return {
                "count": len(formatted_activities),
                "activities": formatted_activities
            }
    
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to get activities for athlete_id=%s", athlete_id)
        raise HTTPException(
            status_code=500,
            detail="Error retrieving activities"
        )


@app.get("/analytics/pmc")
async def get_pmc_data(athlete_id: Optional[int] = None, days: int = 180, sport: str = "all"):
    """
    Get Performance Management Chart (PMC) data for a Strava athlete.
    
    Calculates TSS, CTL (42-day EMA), ATL (7-day EMA), and TSB (CTL - ATL).
    
    Args:
        athlete_id: Strava athlete ID (query parameter, required)
        days: Number of days to look back (default: 180, max: 365)
        sport: Sport filter - 'all', 'swim', 'run', 'ride' (default: 'all')
        
    Returns:
        JSON array of daily PMC data points:
        [
            {
                "date": "YYYY-MM-DD",
                "tss": float,
                "ctl": float,
                "atl": float,
                "tsb": float
            },
            ...
        ]
    """
    if not athlete_id:
        raise HTTPException(
            status_code=400,
            detail="athlete_id query parameter is required"
        )
    
    if days < 1 or days > 365:
        raise HTTPException(
            status_code=400,
            detail="days must be between 1 and 365"
        )
    
    if not DB_AVAILABLE:
        raise HTTPException(
            status_code=503,
            detail="Database not available. PMC calculation requires database."
        )
    
    try:
        with SessionLocal() as db:
            # Find user by athlete_id
            user = db.query(User).filter(User.strava_athlete_id == athlete_id).first()
            
            if not user:
                # Return empty series if user not found
                return []
            
            # Calculate PMC data
            pmc_data = calculate_pmc(
                db=db,
                user_id=user.id,
                days=days,
                sport_filter=sport
            )
            
            return pmc_data
    
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to calculate PMC for athlete_id=%s", athlete_id)
        raise HTTPException(
            status_code=500,
            detail="Error calculating PMC data"
        )


@app.get("/analytics/running-insights")
async def get_running_insights(athlete_id: Optional[int] = None, days: int = 90):
    """
    Get running-specific analysis with strengths and gaps identification.
    
    Analyzes running activities to provide coach insights on:
    - Pace trends and consistency
    - Training volume and frequency
    - Workout variety
    - Performance gaps
    
    Args:
        athlete_id: Strava athlete ID (query parameter, required)
        days: Number of days to analyze (default: 90, max: 365)
        
    Returns:
        JSON with analysis results:
        {
            "strengths": [...],
            "gaps": [...],
            "metrics": {...},
            "recommendations": [...],
            "total_runs": int,
            "period_days": int
        }
    """
    if not athlete_id:
        raise HTTPException(
            status_code=400,
            detail="athlete_id query parameter is required"
        )
    
    if days < 1 or days > 365:
        raise HTTPException(
            status_code=400,
            detail="days must be between 1 and 365"
        )
    
    if not DB_AVAILABLE:
        raise HTTPException(
            status_code=503,
            detail="Database not available. Running analysis requires database."
        )
    
    try:
        with SessionLocal() as db:
            # Find user by athlete_id
            user = db.query(User).filter(User.strava_athlete_id == athlete_id).first()
            
            if not user:
                return {
                    "strengths": [],
                    "gaps": ["No athlete found. Please connect to Strava first."],
                    "metrics": {},
                    "recommendations": [],
                    "total_runs": 0,
                    "period_days": days
                }
            
            # Analyze running activities
            analysis = analyze_running_strengths_gaps(
                db=db,
                user_id=user.id,
                days=days
            )
            
            return analysis
    
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to analyze running insights for athlete_id=%s", athlete_id)
        raise HTTPException(
            status_code=500,
            detail="Error analyzing running data"
        )


# Background sync job (optional, controlled by env var)
BACKGROUND_SYNC_ENABLED = os.getenv("BACKGROUND_SYNC_ENABLED", "false").lower() in ("true", "1", "yes", "on")

@app.on_event("startup")
async def startup_event():
    """Start background sync job if enabled."""
    if BACKGROUND_SYNC_ENABLED and STRAVA_ENABLED and DB_AVAILABLE:
        try:
            from strava_background_sync import start_background_sync
            start_background_sync()
            logger.info("Background sync job started")
        except ImportError:
            logger.warning("Background sync module not available")
        except Exception as e:
            logger.warning("Failed to start background sync: %s", e)


@app.on_event("shutdown")
async def shutdown_event():
    """Stop background sync job."""
    if BACKGROUND_SYNC_ENABLED:
        try:
            from strava_background_sync import stop_background_sync
            stop_background_sync()
            logger.info("Background sync job stopped")
        except ImportError:
            pass
        except Exception as e:
            logger.warning("Error stopping background sync: %s", e)


if __name__ == "__main__":
    import uvicorn
    import os
    # Use PORT environment variable for Render.com, default to 8000 for local
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run(app, host="0.0.0.0", port=port)
