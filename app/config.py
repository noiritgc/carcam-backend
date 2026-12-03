"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from functools import lru_cache
from pydantic import BaseModel, Field


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str | None, default: int) -> int:
    if value is None or value.strip() == "":
        return default
    return int(value)


def _parse_float(value: str | None, default: float) -> float:
    if value is None or value.strip() == "":
        return default
    return float(value)


class Settings(BaseModel):
    """Runtime settings sourced from environment variables."""

    app_env: str = Field(default="development")
    log_level: str = Field(default="INFO")
    port: int = Field(default=8000)

    # Supabase Postgres & Storage
    database_url: str | None = Field(default=None)
    supabase_url: str | None = Field(default=None)
    supabase_service_role_key: str | None = Field(default=None)
    supabase_storage_bucket: str = Field(default="carcam-media")

    # Google Gemini AI Provider (disabled by default per setup preference)
    gemini_enabled: bool = Field(default=False)
    gemini_api_key: str | None = Field(default=None)
    gemini_model: str = Field(default="gemini-2.5-flash")

    # Authentication (Supabase JWT HS256)
    auth_required: bool = Field(default=False)
    supabase_jwt_secret: str | None = Field(default=None)

    # Media upload and processing limits (Spec Section 7)
    max_photo_size_bytes: int = Field(default=15 * 1024 * 1024)
    max_video_size_bytes: int = Field(default=100 * 1024 * 1024)
    max_video_duration_seconds: float = Field(default=120.0)
    max_media_per_analysis: int = Field(default=10)
    video_frame_count: int = Field(default=6)

    # Rate limiting (Spec Section 10)
    rate_limit_requests_per_minute: int = Field(default=60)

    @classmethod
    def from_env(cls) -> Settings:
        """Build Settings from process environment variables."""
        return cls(
            app_env=os.getenv("APP_ENV", "development"),
            log_level=os.getenv("LOG_LEVEL", "INFO"),
            port=_parse_int(os.getenv("PORT"), 8000),
            database_url=os.getenv("DATABASE_URL") or None,
            supabase_url=os.getenv("SUPABASE_URL") or None,
            supabase_service_role_key=os.getenv("SUPABASE_SERVICE_ROLE_KEY") or None,
            supabase_storage_bucket=os.getenv("SUPABASE_STORAGE_BUCKET", "carcam-media"),
            gemini_enabled=_parse_bool(os.getenv("GEMINI_ENABLED"), False),
            gemini_api_key=os.getenv("GEMINI_API_KEY") or None,
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
            auth_required=_parse_bool(os.getenv("AUTH_REQUIRED"), False),
            supabase_jwt_secret=os.getenv("SUPABASE_JWT_SECRET") or None,
            max_photo_size_bytes=_parse_int(os.getenv("MAX_PHOTO_SIZE_BYTES"), 15 * 1024 * 1024),
            max_video_size_bytes=_parse_int(os.getenv("MAX_VIDEO_SIZE_BYTES"), 100 * 1024 * 1024),
            max_video_duration_seconds=_parse_float(os.getenv("MAX_VIDEO_DURATION_SECONDS"), 120.0),
            max_media_per_analysis=_parse_int(os.getenv("MAX_MEDIA_PER_ANALYSIS"), 10),
            video_frame_count=_parse_int(os.getenv("VIDEO_FRAME_COUNT"), 6),
            rate_limit_requests_per_minute=_parse_int(
                os.getenv("RATE_LIMIT_REQUESTS_PER_MINUTE"), 60
            ),
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached runtime settings."""
    return Settings.from_env()
