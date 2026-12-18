"""Application configuration using Pydantic Settings."""

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables or .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Slack Archiver"
    environment: str = "development"
    debug: bool = True

    # Database: SQLite by default; PostgreSQL via postgresql+asyncpg://...
    database_url: str = "sqlite+aiosqlite:///./slack_archiver.db"

    # Slack App & OAuth 2.0
    slack_bot_token: str = ""
    slack_client_id: str = ""
    slack_client_secret: str = ""
    slack_redirect_uri: str = "http://localhost:8000/api/v1/auth/slack/callback"
    slack_api_base_url: str = "https://slack.com/api"

    # Required OAuth scopes for archival and owner verification
    slack_required_scopes: tuple[str, ...] = (
        "channels:history",
        "channels:read",
        "users:read",
    )

    # Rate limiting & Ingestion (Slack Tier 4: 50 req/min, up to 1000 msgs/req)
    slack_rate_limit_per_minute: int = 50
    slack_batch_size: int = 1000
    sync_poll_interval_seconds: int = 60
    enable_background_sync: bool = True


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
