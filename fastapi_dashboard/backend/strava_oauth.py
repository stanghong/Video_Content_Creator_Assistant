"""
Strava OAuth integration for importing workouts.
"""

import logging
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse, HTMLResponse
import os
import time
from typing import Optional
from urllib.parse import urlencode

from settings import get_settings

SETTINGS = get_settings()
logger = logging.getLogger(__name__)

try:
    import httpx
except ImportError:
    httpx = None
    logger.warning("httpx not installed. Strava features will not work.")

# Import database dependencies
try:
    from db import engine, get_db
    from models import User, StravaToken
    from strava_store import get_or_create_user, upsert_strava_token, ensure_valid_access_token, get_token_for_athlete, upsert_activity
    DB_AVAILABLE = engine is not None
except ImportError:
    DB_AVAILABLE = False
    logger.warning("Database not available. Token persistence will not work.")

router = APIRouter(prefix="/strava", tags=["strava"])

# Strava OAuth configuration
STRAVA_CLIENT_ID = SETTINGS.strava_client_id
STRAVA_CLIENT_SECRET = SETTINGS.strava_client_secret
STRAVA_REDIRECT_URI = SETTINGS.strava_redirect_uri
STRAVA_SCOPE = SETTINGS.strava_scope

# In-memory token storage (in production, use database or secure storage)
# Key: user_id (for now, using session or simple identifier)
strava_tokens = {}


def get_in_memory_access_token(athlete_id: Optional[int] = None) -> Optional[str]:
    """Return the in-memory token for the current local user, if it matches the athlete."""
    user_id = "default_user"
    tokens = strava_tokens.get(user_id)
    if not tokens:
        return None

    athlete = tokens.get("athlete", {})
    stored_athlete_id = athlete.get("id")
    if athlete_id and stored_athlete_id and stored_athlete_id != athlete_id:
        return None

    return tokens.get("access_token")


@router.get("/login")
async def strava_login():
    """
    Redirect user to Strava OAuth authorization page.
    """
    if httpx is None:
        raise HTTPException(
            status_code=500,
            detail="httpx library not installed. Please install dependencies: pip install httpx"
        )
    
    if not STRAVA_CLIENT_ID or not STRAVA_REDIRECT_URI:
        raise HTTPException(
            status_code=500,
            detail="Strava OAuth not configured. Please set STRAVA_CLIENT_ID and STRAVA_REDIRECT_URI."
        )
    
    auth_url = "https://www.strava.com/oauth/authorize?" + urlencode(
        {
            "client_id": STRAVA_CLIENT_ID,
            "redirect_uri": STRAVA_REDIRECT_URI,
            "response_type": "code",
            "scope": STRAVA_SCOPE,
        }
    )
    
    return RedirectResponse(url=auth_url)


@router.get("/callback")
async def strava_callback(
    request: Request,
    code: Optional[str] = None,
    error: Optional[str] = None
):
    """
    Handle Strava OAuth callback and exchange code for access token.
    Persists tokens to database if available.
    """
    if error:
        raise HTTPException(status_code=400, detail=f"Strava authorization error: {error}")
    
    if not code:
        raise HTTPException(status_code=400, detail="No authorization code received from Strava")
    
    if not STRAVA_CLIENT_ID or not STRAVA_CLIENT_SECRET or not STRAVA_REDIRECT_URI:
        raise HTTPException(
            status_code=500,
            detail="Strava OAuth not configured. Please set STRAVA_CLIENT_ID, STRAVA_CLIENT_SECRET, and STRAVA_REDIRECT_URI."
        )
    
    if httpx is None:
        raise HTTPException(
            status_code=500,
            detail="httpx library not installed. Please install dependencies: pip install httpx"
        )
    
    # Exchange authorization code for access token
    # IMPORTANT: The redirect_uri must match EXACTLY what was used in the authorization request
    # Also, authorization codes can only be used once and expire quickly
    try:
        logger.info(
            "Exchanging Strava OAuth code using redirect_uri=%s for client_id=%s",
            STRAVA_REDIRECT_URI,
            STRAVA_CLIENT_ID,
        )
        
        async with httpx.AsyncClient() as client:
            token_response = await client.post(
                "https://www.strava.com/oauth/token",
                data={
                    "client_id": STRAVA_CLIENT_ID,
                    "client_secret": STRAVA_CLIENT_SECRET,
                    "code": code,
                    "grant_type": "authorization_code",
                    "redirect_uri": STRAVA_REDIRECT_URI  # Must match authorization request exactly
                },
                timeout=10.0
            )
            
            # Check for errors in response
            if token_response.status_code != 200:
                error_detail = token_response.text
                try:
                    error_json = token_response.json()
                    error_detail = str(error_json)
                except:
                    pass
                raise HTTPException(
                    status_code=token_response.status_code,
                    detail=f"Strava token exchange failed: {error_detail}"
                )
            
            token_data = token_response.json()
            
            # Extract athlete ID and token information
            athlete = token_data.get("athlete", {})
            athlete_id = athlete.get("id")
            
            if not athlete_id:
                raise HTTPException(
                    status_code=500,
                    detail="No athlete ID in Strava response"
                )
            
            # Get fresh athlete info from Strava API using the new access token
            access_token = token_data.get("access_token")
            athlete_info = None
            if access_token and httpx:
                try:
                    async with httpx.AsyncClient() as client:
                        athlete_response = await client.get(
                            "https://www.strava.com/api/v3/athlete",
                            headers={"Authorization": f"Bearer {access_token}"},
                            timeout=10.0
                        )
                        if athlete_response.status_code == 200:
                            athlete_info = athlete_response.json()
                            logger.info(
                                "Fetched Strava athlete info id=%s username=%s firstname=%s lastname=%s",
                                athlete_info.get("id"),
                                athlete_info.get("username"),
                                athlete_info.get("firstname"),
                                athlete_info.get("lastname"),
                            )
                        else:
                            logger.warning(
                                "Failed to fetch athlete info from Strava: status=%s",
                                athlete_response.status_code,
                            )
                except Exception as e:
                    logger.warning("Exception fetching athlete info: %s", e)
            
            # Persist tokens to database if available
            if DB_AVAILABLE:
                try:
                    # Get database session
                    db_gen = get_db()
                    db = next(db_gen)
                    
                    try:
                        # Prepare athlete info dict for user creation/update
                        athlete_info_dict = None
                        if athlete_info:
                            athlete_info_dict = {
                                "username": athlete_info.get("username"),
                                "firstname": athlete_info.get("firstname"),
                                "lastname": athlete_info.get("lastname")
                            }
                        
                        # Get or create user for this athlete (with athlete info)
                        user = get_or_create_user(db, athlete_id, athlete_info_dict)
                        
                        # Prepare token payload
                        token_payload = {
                            "access_token": token_data.get("access_token"),
                            "refresh_token": token_data.get("refresh_token"),
                            "expires_at": token_data.get("expires_at"),
                            "scope": token_data.get("scope")
                        }
                        
                        # Upsert token
                        upsert_strava_token(db, user.id, token_payload)
                        
                        logger.info(
                            "Strava tokens persisted for athlete_id=%s user_id=%s username=%s name=%s %s",
                            athlete_id,
                            user.id,
                            user.strava_username,
                            user.strava_firstname,
                            user.strava_lastname,
                        )
                    finally:
                        db.close()
                except Exception as e:
                    # Log error but don't fail the OAuth flow
                    logger.warning("Failed to persist tokens to database: %s", e)
                    # Fall back to in-memory storage
                    user_id = "default_user"
                    strava_tokens[user_id] = {
                        "access_token": token_data.get("access_token"),
                        "refresh_token": token_data.get("refresh_token"),
                        "expires_at": token_data.get("expires_at"),
                        "athlete": athlete
                    }
            else:
                # Fall back to in-memory storage if database not available
                logger.warning("Database not available, storing tokens in-memory only")
                user_id = "default_user"
                strava_tokens[user_id] = {
                    "access_token": token_data.get("access_token"),
                    "refresh_token": token_data.get("refresh_token"),
                    "expires_at": token_data.get("expires_at"),
                    "athlete": athlete
                }
            
            # Return simple HTML success page with auto-redirect
            return HTMLResponse(content=f"""
            <!DOCTYPE html>
            <html>
            <head>
                <title>Strava Connected</title>
                <meta http-equiv="refresh" content="3;url=/?strava_connected=true">
                <style>
                    body {{
                        font-family: Arial, sans-serif;
                        display: flex;
                        justify-content: center;
                        align-items: center;
                        height: 100vh;
                        margin: 0;
                        background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
                    }}
                    .container {{
                        text-align: center;
                        background: white;
                        padding: 40px;
                        border-radius: 10px;
                        box-shadow: 0 4px 6px rgba(0, 0, 0, 0.1);
                    }}
                    h1 {{
                        color: #667eea;
                        margin-bottom: 20px;
                    }}
                    p {{
                        color: #666;
                        margin-bottom: 30px;
                    }}
                    a {{
                        display: inline-block;
                        padding: 12px 24px;
                        background: #667eea;
                        color: white;
                        text-decoration: none;
                        border-radius: 5px;
                        transition: background 0.3s;
                    }}
                    a:hover {{
                        background: #5568d3;
                    }}
                    .countdown {{
                        color: #999;
                        font-size: 0.9em;
                        margin-top: 20px;
                    }}
                </style>
            </head>
            <body>
                <div class="container">
                    <h1>✅ Strava Connected</h1>
                    <p>Your Strava account has been successfully connected!</p>
                    <a href="/?strava_connected=true">Go to Dashboard</a>
                    <p class="countdown">Redirecting automatically in 3 seconds...</p>
                </div>
                <script>
                    // Suppress browser extension errors (they're harmless)
                    window.addEventListener('error', function(e) {{
                        if (e.message && e.message.includes('message channel closed')) {{
                            e.preventDefault();
                            return false;
                        }}
                    }}, true);
                    
                    // Auto-redirect after 3 seconds
                    setTimeout(function() {{
                        window.location.href = '/?strava_connected=true';
                    }}, 3000);
                </script>
            </body>
            </html>
            """)
    
    except HTTPException:
        # Re-raise HTTPException as-is (don't wrap it)
        raise
    except httpx.HTTPStatusError:
        logger.exception("Failed to exchange Strava auth code for token")
        raise HTTPException(
            status_code=500,
            detail="Failed to exchange code for token"
        )
    except Exception:
        logger.exception("Unexpected error during Strava OAuth callback")
        raise HTTPException(
            status_code=500,
            detail="Error during Strava OAuth"
        )


@router.get("/import-latest")
async def import_latest_activity(request: Request, athlete_id: Optional[int] = None, limit: int = 10):
    """
    Fetch latest activities from Strava API and cache them in the database.
    
    Args:
        athlete_id: Strava athlete ID (query parameter, required)
        limit: Maximum number of activities to import (default: 10, max: 200)
        
    Returns:
        {
            "status": "success",
            "count": int,
            "activities": [
                {
                    "id": int,
                    "name": str,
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
    
    if limit < 1 or limit > 200:
        raise HTTPException(
            status_code=400,
            detail="limit must be between 1 and 200"
        )
    
    if httpx is None:
        raise HTTPException(
            status_code=500,
            detail="httpx library not installed. Please install dependencies: pip install httpx"
        )
    
    try:
        db = None
        access_token = None

        if DB_AVAILABLE:
            db_gen = get_db()
            db = next(db_gen)

            # Ensure we have a valid access token (refresh if needed)
            access_token = await ensure_valid_access_token(db, athlete_id)

            if not access_token:
                token = get_token_for_athlete(db, athlete_id)
                if token:
                    current_time = int(time.time())
                    logger.warning(
                        "Token exists but refresh failed or token is invalid for athlete_id=%s expires_at=%s current_time=%s expired=%s has_refresh_token=%s",
                        athlete_id,
                        token.expires_at,
                        current_time,
                        token.expires_at <= current_time,
                        bool(token.refresh_token),
                    )
                    raise HTTPException(
                        status_code=401,
                        detail="Strava access token expired or invalid. The token refresh may have failed. Please reconnect your Strava account."
                    )
                raise HTTPException(
                    status_code=401,
                    detail="No valid token found for this athlete_id. Please reconnect Strava."
                )
        else:
            access_token = get_in_memory_access_token(athlete_id)
            if not access_token:
                raise HTTPException(
                    status_code=401,
                    detail="Not connected to Strava. Please reconnect your Strava account."
                )

        activities = None

        if db is not None:
            user = get_or_create_user(db, athlete_id)
            use_sync_service = True
            try:
                from strava_sync import sync_activities
                incremental_param = request.query_params.get("incremental", "false").lower() == "true"

                await sync_activities(
                    db=db,
                    athlete_id=athlete_id,
                    limit=limit,
                    incremental=incremental_param,
                    max_pages=1
                )

                from sqlalchemy import desc
                from models import Activity
                recent_activities = db.query(Activity).filter(
                    Activity.user_id == user.id
                ).order_by(desc(Activity.start_date)).limit(limit).all()

                activities = [act.raw_json for act in recent_activities if act.raw_json]

            except ImportError:
                use_sync_service = False

            if not use_sync_service:
                try:
                    from strava_rate_limiter import check_rate_limit, record_api_call
                    from strava_retry import retry_with_backoff

                    can_proceed, error_msg = check_rate_limit()
                    if not can_proceed:
                        raise HTTPException(status_code=429, detail=error_msg)

                    async with httpx.AsyncClient() as client:
                        async def fetch_activities():
                            record_api_call()
                            return await client.get(
                                "https://www.strava.com/api/v3/athlete/activities",
                                headers={"Authorization": f"Bearer {access_token}"},
                                params={"per_page": limit, "page": 1},
                                timeout=30.0
                            )

                        activities_response = await retry_with_backoff(
                            fetch_activities,
                            description="Fetching Strava activities"
                        )
                        activities_response.raise_for_status()
                        activities = activities_response.json()

                        for activity_data in activities:
                            try:
                                activity_payload = {
                                    "id": activity_data.get("id"),
                                    "sport_type": activity_data.get("sport_type"),
                                    "type": activity_data.get("type"),
                                    "start_date": activity_data.get("start_date"),
                                    "distance": activity_data.get("distance"),
                                    "moving_time": activity_data.get("moving_time"),
                                    "elapsed_time": activity_data.get("elapsed_time"),
                                    "average_heartrate": activity_data.get("average_heartrate"),
                                    "max_heartrate": activity_data.get("max_heartrate"),
                                    "total_elevation_gain": activity_data.get("total_elevation_gain"),
                                    "raw_json": activity_data
                                }
                                upsert_activity(db, user.id, activity_payload)
                            except Exception as e:
                                logger.warning(
                                    "Failed to upsert activity %s: %s",
                                    activity_data.get("id"),
                                    e,
                                )
                                continue
                except ImportError:
                    activities = None

        if activities is None:
            try:
                from strava_rate_limiter import check_rate_limit, record_api_call
                from strava_retry import retry_with_backoff

                can_proceed, error_msg = check_rate_limit()
                if not can_proceed:
                    raise HTTPException(status_code=429, detail=error_msg)

                async with httpx.AsyncClient() as client:
                    async def fetch_activities():
                        record_api_call()
                        return await client.get(
                            "https://www.strava.com/api/v3/athlete/activities",
                            headers={"Authorization": f"Bearer {access_token}"},
                            params={"per_page": limit, "page": 1},
                            timeout=30.0
                        )

                    activities_response = await retry_with_backoff(
                        fetch_activities,
                        description="Fetching Strava activities"
                    )
                    activities_response.raise_for_status()
                    activities = activities_response.json()
            except ImportError:
                async with httpx.AsyncClient() as client:
                    activities_response = await client.get(
                        "https://www.strava.com/api/v3/athlete/activities",
                        headers={"Authorization": f"Bearer {access_token}"},
                        params={"per_page": limit, "page": 1},
                        timeout=30.0
                    )
                    activities_response.raise_for_status()
                    activities = activities_response.json()

        imported_activities = []
        for activity_data in activities:
            imported_activities.append({
                "id": activity_data.get("id"),
                "name": activity_data.get("name", "Untitled"),
                "type": activity_data.get("sport_type") or activity_data.get("type", "Unknown"),
                "sport_type": activity_data.get("sport_type") or activity_data.get("type", "Unknown"),
                "start_date": activity_data.get("start_date"),
                "distance": activity_data.get("distance", 0),
                "moving_time": activity_data.get("moving_time"),
                "elapsed_time": activity_data.get("elapsed_time"),
                "average_heartrate": activity_data.get("average_heartrate"),
                "max_heartrate": activity_data.get("max_heartrate"),
                "total_elevation_gain": activity_data.get("total_elevation_gain"),
            })

        swim_activities = []
        for activity in imported_activities:
            activity_data = None
            for raw_activity in activities:
                if raw_activity.get("id") == activity["id"]:
                    activity_data = raw_activity
                    break

            if activity_data:
                sport_type = (activity_data.get("sport_type") or "").lower()
                activity_type = (activity_data.get("type") or "").lower()
                is_swim = (
                    "swim" in sport_type or
                    "swim" in activity_type or
                    sport_type in ("swim", "openwaterswim") or
                    activity_type == "swim"
                )
            else:
                activity_type = (activity.get("type") or "").lower()
                is_swim = "swim" in activity_type

            activity["is_swim"] = is_swim
            if is_swim:
                swim_activities.append(activity)

        distinct_sport_types = set()
        distinct_types = set()
        for activity_data in activities:
            if activity_data.get("sport_type"):
                distinct_sport_types.add(activity_data.get("sport_type"))
            if activity_data.get("type"):
                distinct_types.add(activity_data.get("type"))

        logger.info(
            "Imported %s activities and found %s swimming activities",
            len(imported_activities),
            len(swim_activities),
        )
        if len(swim_activities) == 0 and len(imported_activities) > 0:
            logger.warning(
                "No swimming activities found in %s imported activities from page 1. sport_types=%s types=%s",
                len(imported_activities),
                sorted(distinct_sport_types),
                sorted(distinct_types),
            )

        return {
            "status": "success",
            "count": len(imported_activities),
            "swim_count": len(swim_activities),
            "pages_fetched": 1,
            "activities": imported_activities,
            "swim_activities": swim_activities,
            "diagnostics": {
                "distinct_sport_types": sorted(list(distinct_sport_types)),
                "distinct_types": sorted(list(distinct_types)),
                "total_scanned": len(imported_activities),
                "cached": db is not None,
            } if len(swim_activities) == 0 else None
        }
    
    except HTTPException:
        raise
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 401:
            # Token expired or invalid - refresh might have failed
            # Check if it's a token issue or something else
            error_text = e.response.text
            if "invalid" in error_text.lower() or "expired" in error_text.lower():
                raise HTTPException(
                    status_code=401,
                    detail="Strava access token expired or invalid. The token refresh may have failed. Please reconnect your Strava account."
                )
            raise HTTPException(
                status_code=401,
                detail="Strava access token expired or invalid. Please reconnect your Strava account."
            )
        logger.exception("Strava activities fetch failed")
        raise HTTPException(
            status_code=500,
            detail="Failed to fetch activities from Strava"
        )
    except Exception:
        logger.exception("Failed to import activities")
        raise HTTPException(
            status_code=500,
            detail="Error importing Strava activities"
        )
    finally:
        if DB_AVAILABLE:
            try:
                db.close()
            except Exception:
                pass


@router.get("/status")
async def strava_status():
    """
    Check if user is connected to Strava.
    Returns connection status and athlete information including athlete_id.
    """
    # Try database first
    if DB_AVAILABLE:
        try:
            db_gen = get_db()
            db = next(db_gen)
            
            try:
                # Get any user with a token (for MVP, get the first one)
                from models import User, StravaToken
                token = db.query(StravaToken).join(User).order_by(StravaToken.updated_at.desc()).first()
                
                if token and token.user:
                    # Get athlete info from raw_json or construct from user
                    athlete_id = token.user.strava_athlete_id
                    logger.info(
                        "/strava/status returning athlete_id=%s for user_id=%s",
                        athlete_id,
                        token.user.id,
                    )
                    return {
                        "connected": True,
                        "athlete_id": athlete_id,
                        "athlete": {
                            "id": athlete_id,
                            "username": token.user.strava_username,
                            "firstname": token.user.strava_firstname or "User",
                            "lastname": token.user.strava_lastname or ""
                        }
                    }
                else:
                    logger.info("/strava/status found no token in database")
            finally:
                db.close()
        except Exception as e:
            logger.warning("Error checking database for Strava status: %s", e)
    
    # Fall back to in-memory storage
    user_id = "default_user"  # TODO: Get from session
    
    is_connected = user_id in strava_tokens and strava_tokens[user_id].get("access_token")
    athlete_data = strava_tokens[user_id].get("athlete", {}) if is_connected else None
    
    return {
        "connected": is_connected,
        "athlete_id": athlete_data.get("id") if athlete_data else None,
        "athlete": athlete_data
    }


@router.get("/debug/strava-athlete")
async def debug_strava_athlete(athlete_id: Optional[int] = None):
    """
    Debug endpoint to check which Strava athlete we're connected as.
    Calls Strava GET /api/v3/athlete and returns athlete info.
    
    Args:
        athlete_id: Strava athlete ID (query parameter, optional - will use most recent if not provided)
        
    Returns:
        {
            "id": int,
            "username": str,
            "firstname": str,
            "lastname": str
        }
    """
    if not DB_AVAILABLE:
        return JSONResponse(
            status_code=503,
            content={"error": "Database not available. Athlete check requires database."}
        )
    
    if httpx is None:
        return JSONResponse(
            status_code=500,
            content={"error": "httpx library not installed"}
        )
    
    try:
        # Get database session
        db_gen = get_db()
        db = next(db_gen)
        
        try:
            # If athlete_id not provided, get the most recent token
            if not athlete_id:
                from models import User, StravaToken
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
        finally:
            db.close()
    except HTTPException:
        raise
    except Exception:
        logger.exception("Exception in debug_strava_athlete")
        return JSONResponse(
            status_code=500,
            content={"error": "Error checking Strava athlete"}
        )


@router.get("/token-check")
async def token_check(athlete_id: Optional[int] = None):
    """
    Check and refresh Strava token if needed.
    
    Args:
        athlete_id: Strava athlete ID (query parameter, required for MVP)
        
    Returns:
        {
            "valid": bool,
            "expires_at": int (Unix timestamp) if valid,
            "error": str if invalid/error,
            "debug": dict with token details (for debugging)
        }
    """
    if not athlete_id:
        raise HTTPException(
            status_code=400,
            detail="athlete_id query parameter is required"
        )
    
    if not DB_AVAILABLE:
        raise HTTPException(
            status_code=503,
            detail="Database not available. Token check requires database."
        )
    
    try:
        # Get database session
        db_gen = get_db()
        db = next(db_gen)
        
        try:
            # Ensure we have a valid access token (refresh if needed)
            access_token = await ensure_valid_access_token(db, athlete_id)
            
            if not access_token:
                return {
                    "valid": False,
                    "error": "No token found for this athlete_id. Please reconnect Strava."
                }
            
            # Get token to check expires_at
            token = get_token_for_athlete(db, athlete_id)
            
            if not token:
                return {
                    "valid": False,
                    "error": "Token record not found"
                }
            
            # Return success with expires_at (but not the token itself)
            return {
                "valid": True,
                "expires_at": token.expires_at
            }
        
        finally:
            db.close()
    
    except HTTPException:
        raise
    except Exception as e:
        # Safe error handling - don't leak internal details
        logger.exception("Token check failed for athlete_id=%s", athlete_id)
        return {
            "valid": False,
            "error": "Failed to check token status"
        }


@router.post("/analyze-activities")
async def analyze_multiple_strava_activities(request: Request, athlete_id: Optional[int] = None):
    """
    Analyze multiple Strava activities and compare them.
    
    Request body: JSON array of activity IDs [123, 456, 789]
    Query parameter: athlete_id (optional, uses database if provided, falls back to in-memory)
    """
    try:
        activity_ids = await request.json()
        if not isinstance(activity_ids, list):
            raise HTTPException(status_code=400, detail="Request body must be a JSON array of activity IDs")
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid request body: {str(e)}")
    
    access_token = None
    
    # Try database first if athlete_id is provided and DB is available
    if athlete_id and DB_AVAILABLE:
        try:
            db_gen = get_db()
            db = next(db_gen)
            try:
                access_token = await ensure_valid_access_token(db, athlete_id)
                if access_token:
                    logger.info("Using database token for athlete_id=%s", athlete_id)
            finally:
                db.close()
        except Exception as e:
            logger.warning("Failed to get token from database for athlete_id=%s, falling back to in-memory: %s", athlete_id, e)
    
    # Fallback to in-memory tokens (backward compatibility)
    if not access_token:
        user_id = "default_user"  # TODO: Get from session
        
        if user_id in strava_tokens:
            tokens = strava_tokens[user_id]
            access_token = tokens.get("access_token")
            if access_token:
                logger.info("Using in-memory token for user_id=%s", user_id)
    
    if not access_token:
        raise HTTPException(
            status_code=401,
            detail="Not connected to Strava. Please connect your Strava account first."
        )
    
    if httpx is None:
        raise HTTPException(
            status_code=500,
            detail="httpx library not installed. Please install dependencies: pip install httpx"
        )
    
    if not activity_ids or len(activity_ids) < 2:
        raise HTTPException(
            status_code=400,
            detail="Please select at least 2 activities to compare"
        )
    
    if len(activity_ids) > 20:
        raise HTTPException(
            status_code=400,
            detail="Maximum 20 activities allowed for comparison"
        )
    
    try:
        import sys
        from pathlib import Path
        backend_dir = Path(__file__).parent
        if str(backend_dir) not in sys.path:
            sys.path.insert(0, str(backend_dir))
        
        from strava_converter import strava_streams_to_dataframe
        from comparison_engine import analyze_multiple_workouts
        
        all_dataframes = []
        
        async with httpx.AsyncClient() as client:
            for activity_id in activity_ids:
                # Fetch activity details
                activity_response = await client.get(
                    f"https://www.strava.com/api/v3/activities/{activity_id}",
                    headers={"Authorization": f"Bearer {access_token}"}
                )
                activity_response.raise_for_status()
                activity = activity_response.json()
                
                # Log activity type for debugging (multi-sport support)
                sport_type = activity.get('sport_type', activity.get('type', 'unknown'))
                logger.info("Processing activity %s for comparison with sport_type=%s", activity_id, sport_type)
                
                # Fetch activity streams
                streams_response = await client.get(
                    f"https://www.strava.com/api/v3/activities/{activity_id}/streams",
                    headers={"Authorization": f"Bearer {access_token}"},
                    params={
                        "keys": "time,distance,velocity_smooth,cadence,heartrate",
                        "key_by_type": "true"
                    }
                )
                
                streams = {}
                if streams_response.status_code == 200:
                    streams_data = streams_response.json()
                    if isinstance(streams_data, dict):
                        streams = streams_data
                    elif isinstance(streams_data, list):
                        for stream in streams_data:
                            if isinstance(stream, dict) and 'type' in stream:
                                streams[stream['type']] = {
                                    'data': stream.get('data', []),
                                    'series_type': stream.get('series_type', 'time')
                                }
                
                # Convert to DataFrame
                df = strava_streams_to_dataframe(activity, streams)
                if not df.empty and len(df) > 0:
                    all_dataframes.append(df)
        
        if len(all_dataframes) < 2:
            raise HTTPException(
                status_code=400,
                detail=f"Not enough valid activities found. Need at least 2, found {len(all_dataframes)}"
            )
        
        # Analyze using comparison engine
        comparison_result = analyze_multiple_workouts(all_dataframes)
        
        return comparison_result
    
    except HTTPException:
        raise
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            raise HTTPException(status_code=404, detail="One or more activities not found")
        logger.exception("Failed to fetch Strava activities for comparison")
        raise HTTPException(
            status_code=500,
            detail="Failed to fetch Strava activities"
        )
    except Exception:
        logger.exception("Error analyzing Strava activities")
        raise HTTPException(
            status_code=500,
            detail="Error analyzing Strava activities"
        )


@router.post("/analyze-activity/{activity_id}")
async def analyze_strava_activity(activity_id: int, athlete_id: Optional[int] = None):
    """
    Fetch Strava activity streams and analyze using workout analysis engine.
    Supports both database-backed tokens (if athlete_id provided) and in-memory tokens (fallback).
    """
    access_token = None
    
    # Try database first if athlete_id is provided and DB is available
    if athlete_id and DB_AVAILABLE:
        try:
            db_gen = get_db()
            db = next(db_gen)
            try:
                access_token = await ensure_valid_access_token(db, athlete_id)
                if access_token:
                    logger.info("Using database token for athlete_id=%s", athlete_id)
            finally:
                db.close()
        except Exception as e:
            logger.warning("Failed to get token from database for athlete_id=%s, falling back to in-memory: %s", athlete_id, e)
    
    # Fallback to in-memory tokens (backward compatibility)
    if not access_token:
        user_id = "default_user"  # TODO: Get from session
        
        if user_id in strava_tokens:
            tokens = strava_tokens[user_id]
            access_token = tokens.get("access_token")
            if access_token:
                logger.info("Using in-memory token for user_id=%s", user_id)
    
    if not access_token:
        raise HTTPException(
            status_code=401,
            detail="Not connected to Strava. Please connect your Strava account first."
        )
    
    if httpx is None:
        raise HTTPException(
            status_code=500,
            detail="httpx library not installed. Please install dependencies: pip install httpx"
        )
    
    try:
        import sys
        from pathlib import Path
        # Add backend directory to path for imports
        backend_dir = Path(__file__).parent
        if str(backend_dir) not in sys.path:
            sys.path.insert(0, str(backend_dir))
        
        from strava_converter import strava_streams_to_dataframe
        from analysis_engine import analyze_workout
        
        async with httpx.AsyncClient() as client:
            # Fetch activity details
            activity_response = await client.get(
                f"https://www.strava.com/api/v3/activities/{activity_id}",
                headers={"Authorization": f"Bearer {access_token}"}
            )
            
            # Handle authorization errors specifically
            if activity_response.status_code == 401 or activity_response.status_code == 403:
                error_detail = activity_response.text
                try:
                    error_json = activity_response.json()
                    error_detail = str(error_json)
                except:
                    pass
                logger.warning(
                    "Strava authorization failed for activity %s detail=%s token_present=%s",
                    activity_id,
                    error_detail,
                    bool(access_token),
                )
                raise HTTPException(
                    status_code=401,
                    detail=f"Strava authorization failed. The access token may be invalid or expired. Please reconnect your Strava account. Error: {error_detail}"
                )
            
            activity_response.raise_for_status()
            activity = activity_response.json()
            
            # Log activity type for debugging (multi-sport support)
            sport_type = activity.get('sport_type', activity.get('type', 'unknown'))
            logger.info("Analyzing activity %s with sport_type=%s", activity_id, sport_type)
            
            # Fetch activity streams (detailed time-series data)
            streams_response = await client.get(
                f"https://www.strava.com/api/v3/activities/{activity_id}/streams",
                headers={"Authorization": f"Bearer {access_token}"},
                params={
                    "keys": "time,distance,velocity_smooth,cadence,heartrate",
                    "key_by_type": "true"
                }
            )
            
            streams = {}
            if streams_response.status_code == 200:
                streams_data = streams_response.json()
                
                # With key_by_type=true, Strava returns a dict keyed by stream type
                # Each value is a dict with 'data' and 'series_type' keys
                if isinstance(streams_data, dict):
                    # Already in the format we need - use as-is
                    streams = streams_data
                elif isinstance(streams_data, list):
                    # Convert list format to dict format
                    for stream in streams_data:
                        if isinstance(stream, dict) and 'type' in stream:
                            streams[stream['type']] = {
                                'data': stream.get('data', []),
                                'series_type': stream.get('series_type', 'time')
                            }
                else:
                    # Unexpected format - log and use empty dict
                    logger.warning("Unexpected streams format: %s", type(streams_data))
                    streams = {}
            
            # Convert Strava data to DataFrame
            df = strava_streams_to_dataframe(activity, streams)
            
            if df.empty or len(df) == 0:
                raise HTTPException(
                    status_code=400,
                    detail="No data available for this activity. Stream data may not be available."
                )
            
            # Analyze using existing analysis engine
            analysis_result = analyze_workout(df)
            
            return analysis_result
    
    except HTTPException:
        raise
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            raise HTTPException(status_code=404, detail="Activity not found")
        elif e.response.status_code == 401 or e.response.status_code == 403:
            error_detail = e.response.text
            try:
                error_json = e.response.json()
                error_detail = str(error_json)
            except:
                pass
            raise HTTPException(
                status_code=401,
                detail=f"Strava authorization failed. Please reconnect your Strava account. Error: {error_detail}"
            )
        logger.exception("Failed to fetch Strava activity")
        raise HTTPException(
            status_code=500,
            detail="Failed to fetch Strava activity"
        )
    except Exception:
        logger.exception("Error analyzing Strava activity")
        raise HTTPException(
            status_code=500,
            detail="Error analyzing Strava activity"
        )


@router.post("/sync")
async def sync_strava_activities(
    athlete_id: Optional[int] = None,
    incremental: bool = True,
    limit: int = 30,
    max_pages: int = 10
):
    """
    Manually trigger sync of Strava activities with retry logic and rate limiting.
    
    Query parameters:
        athlete_id: Strava athlete ID (required)
        incremental: If true, only fetch activities newer than last sync (default: true)
        limit: Number of activities per page (default: 30, max: 200)
        max_pages: Maximum number of pages to fetch (default: 10)
    """
    if not athlete_id:
        raise HTTPException(
            status_code=400,
            detail="athlete_id query parameter is required"
        )
    
    if not DB_AVAILABLE:
        raise HTTPException(
            status_code=503,
            detail="Database not available. Sync requires database."
        )
    
    try:
        from strava_sync import sync_activities
        
        db_gen = get_db()
        db = next(db_gen)
        
        try:
            result = await sync_activities(
                db=db,
                athlete_id=athlete_id,
                limit=min(limit, 200),
                incremental=incremental,
                max_pages=max_pages
            )
            
            return {
                "status": "success",
                "synced_count": result["synced_count"],
                "new_count": result["new_count"],
                "updated_count": result["updated_count"],
                "pages_fetched": result["pages_fetched"],
                "rate_limit_status": result["rate_limit_status"]
            }
        finally:
            db.close()
            
    except ImportError:
        raise HTTPException(
            status_code=500,
            detail="Sync service not available"
        )
    except ValueError as e:
        raise HTTPException(
            status_code=400,
            detail=str(e)
        )
    except Exception:
        logger.exception("Sync failed")
        raise HTTPException(
            status_code=500,
            detail="Sync failed"
        )


@router.get("/rate-limit-status")
async def get_rate_limit_status_endpoint():
    """
    Get current Strava API rate limit status.
    """
    try:
        from strava_rate_limiter import get_rate_limit_status
        return get_rate_limit_status()
    except ImportError:
        return {
            "error": "Rate limiter not available",
            "requests_15min": 0,
            "requests_day": 0,
            "remaining_15min": 200,
            "remaining_day": 2000
        }
