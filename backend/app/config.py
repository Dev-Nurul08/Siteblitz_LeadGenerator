"""
Application configuration using Pydantic Settings.

Loads from environment variables and .env file.
"""

from functools import lru_cache
from typing import Optional

from pydantic import field_validator
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    # === Application ===
    APP_NAME: str = "SiteBlitz Lead Intelligence OS"
    APP_VERSION: str = "0.1.0"
    API_HOST: str = "0.0.0.0"
    API_PORT: int = 8000
    API_DEBUG: bool = False
    SECRET_KEY: str = "change-me-in-production"

    # === Database ===
    # Zero-config local default is a SQLite file in the folder the app starts from (README).
    # Docker / production set DATABASE_URL to PostgreSQL explicitly (docker-compose.yml).
    # A PostgreSQL default made every API call fail with 500 on a fresh checkout without Postgres.
    DATABASE_URL: str = "sqlite+aiosqlite:///./siteblitz_leads.db"
    DATABASE_URL_SYNC: str = "sqlite:///./siteblitz_leads.db"
    DB_ECHO: bool = False
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20

    # === Redis ===
    REDIS_URL: str = "redis://localhost:6379/0"

    # === CORS ===
    CORS_ORIGINS: list[str] = ["http://localhost:5173", "http://localhost:3000"]

    # === Dashboard sign-in (backend/app/auth.py) ===
    # On by default: every /api/ route needs the owner's session. Only the test suite turns it off
    # (backend/tests/conftest.py); the dashboard launcher (scripts/serve_dashboard.py) forces it on.
    AUTH_REQUIRED: bool = True
    # Folder of owner.json (ID + argon2 hash + cookie secret). Default %LOCALAPPDATA%\SiteBlitzLeadGen, outside the repo.
    AUTH_DIR: Optional[str] = None
    AUTH_SESSION_DAYS: int = 30
    # The tailnet address is plain HTTP (WireGuard encrypts it), and browsers drop Secure cookies on HTTP.
    AUTH_COOKIE_SECURE: bool = False
    # Built frontend (frontend/dist) served at / by the API itself; unset = API only (Vite dev server setup).
    FRONTEND_DIST: Optional[str] = None
    # India places (scripts/load_india_places.py): its own SQLite file; default
    # %LOCALAPPDATA%\SiteBlitzLeadGen\data\india_places.db (SSD, outside the repo).
    PLACES_DB: Optional[str] = None

    # === Source API Keys ===
    HUNTER_API_KEY: Optional[str] = None
    GOOGLE_PAGESPEED_API_KEY: Optional[str] = None

    # === Email verifier (email engine v2, E1) ===
    # Bouncer real-time API key (https://docs.usebouncer.com). Without it every address stays UNVERIFIED
    # (HOLD NOT_VERIFIED): the app never pretends an address was verified.
    BOUNCER_API_KEY: Optional[str] = None

    # === AI outreach writer (docs/spec/outreach-engine.md) ===
    ANTHROPIC_API_KEY: Optional[str] = None
    # Kept in .env, not in git: they appear in every signature and the postal address is personal.
    SITEBLITZ_SENDER_NAME: Optional[str] = None
    SITEBLITZ_REPLY_EMAIL: Optional[str] = None
    SITEBLITZ_POSTAL_ADDRESS: Optional[str] = None

    # === Email sending core (email engine v2, E2; contract: docs/spec/email-engine-v2-contracts.md) ===
    # Shared with the SiteBlitz website. A value shorter than 32 characters (after trimming) counts as missing,
    # and the worker then refuses to start. Mailbox passwords are NOT settings: MAILBOX_<SLUG>_PASSWORD is read
    # from the environment / .env by backend/app/engines/sending/smtp.py only when a message is submitted.
    OUTREACH_API_KEY: Optional[str] = None            # Bearer key for /api/outreach/suppressions*
    OUTREACH_SIGNING_SECRET: Optional[str] = None     # HMAC secret for the /u/{token} unsubscribe tokens
    OUTREACH_PUBLIC_BASE_URL: Optional[str] = None    # origin serving /u/ and /api/outreach/ (no trailing slash)

    # === Overture Maps Places ===
    # Dated release folder on s3://overturemaps-us-west-2/release/ (monthly). Newest on
    # 2026-11-08 = 2026-10-21.0; old releases are removed, so update this when reads fail.
    # Release notes: https://docs.overturemaps.org/blog
    OVERTURE_RELEASE: str = "2026-10-21.0"

    # === Rate Limits (requests per minute) ===
    OSM_OVERPASS_RPM: int = 10
    WIKIDATA_RPM: int = 30
    DEFAULT_CRAWL_RPM: int = 20

    # === Logging ===
    LOG_LEVEL: str = "INFO"
    LOG_FORMAT: str = "json"

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def parse_cors_origins(cls, v):
        if isinstance(v, str):
            import json
            try:
                return json.loads(v)
            except json.JSONDecodeError:
                return [origin.strip() for origin in v.split(",")]
        return v

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "case_sensitive": True,
        # E2: .env also holds MAILBOX_<SLUG>_PASSWORD lines, one per sending mailbox, which are deliberately not
        # fields here (never loaded into a settings object that could be logged). pydantic-settings' default
        # extra="forbid" would refuse to start on them, so unknown .env keys are ignored instead.
        "extra": "ignore",
    }


@lru_cache
def get_settings() -> Settings:
    """Get cached application settings."""
    return Settings()
