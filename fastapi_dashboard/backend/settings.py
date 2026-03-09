"""Shared runtime settings for local development and Render deployment."""

from dataclasses import dataclass
from functools import lru_cache
import os
from typing import List


TRUE_VALUES = {"1", "true", "yes", "on"}


def get_bool_env(name: str, default: bool = False) -> bool:
    """Parse a boolean environment variable."""
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in TRUE_VALUES


def get_int_env(name: str, default: int) -> int:
    """Parse an integer environment variable with a safe fallback."""
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        return default


def parse_cors_origins(raw_origins: str, is_dev_env: bool) -> List[str]:
    """Parse comma-separated CORS origins from env."""
    cleaned = raw_origins.strip()
    if not cleaned:
        return ["*"] if is_dev_env else []
    return [origin.strip() for origin in cleaned.split(",") if origin.strip()]


@dataclass(frozen=True)
class Settings:
    env: str
    is_dev_env: bool
    log_level: str
    max_upload_bytes: int
    cors_origins: List[str]
    db_auto_create: bool
    strava_enabled: bool
    strava_client_id: str
    strava_client_secret: str
    strava_redirect_uri: str
    strava_scope: str
    background_sync_enabled: bool
    port: int


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load application settings once per process."""
    env = os.getenv("ENV", "production").strip().lower()
    is_dev_env = env in {"dev", "development", "local"}

    return Settings(
        env=env,
        is_dev_env=is_dev_env,
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        max_upload_bytes=get_int_env("MAX_UPLOAD_BYTES", 10 * 1024 * 1024),
        cors_origins=parse_cors_origins(os.getenv("CORS_ORIGINS", ""), is_dev_env),
        db_auto_create=get_bool_env("DB_AUTO_CREATE", False),
        strava_enabled=get_bool_env("STRAVA_ENABLED", False),
        strava_client_id=os.getenv("STRAVA_CLIENT_ID", "").strip(),
        strava_client_secret=os.getenv("STRAVA_CLIENT_SECRET", "").strip(),
        strava_redirect_uri=os.getenv("STRAVA_REDIRECT_URI", "").strip(),
        strava_scope=os.getenv("STRAVA_SCOPE", "activity:read_all").strip() or "activity:read_all",
        background_sync_enabled=get_bool_env("BACKGROUND_SYNC_ENABLED", False),
        port=get_int_env("PORT", 8000),
    )
