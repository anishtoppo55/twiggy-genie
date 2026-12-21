"""Application settings, loaded from environment variables or a `.env` file."""

import os
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]
# Tests set TWIGGY_ENV_FILE to a non-existent path so a developer's .env can't leak into them.
_ENV_FILES = (os.environ["TWIGGY_ENV_FILE"],) if "TWIGGY_ENV_FILE" in os.environ else (str(REPO_ROOT / ".env"), ".env")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_ENV_FILES,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Database
    database_url: str = "postgresql+psycopg://twiggy@127.0.0.1:5433/twiggy"

    # Auth
    jwt_secret: str = "dev-only-change-me-0123456789abcdef0123456789abcdef"
    jwt_algorithm: str = "HS256"
    user_token_ttl_hours: int = 24
    eval_token_ttl_hours: int = 24

    # Public URLs / hosts
    api_base_url: str = "http://localhost:8000"
    mcp_resource_url: str = "http://localhost:8000/mcp"
    public_host: str = "localhost"
    web_origin: str = "http://localhost:3000"
    # Extra browser origins allowed to call /mcp (MCP Inspector's default UI ports).
    mcp_extra_origins: str = "http://localhost:6274,http://127.0.0.1:6274"

    # Commerce policy
    enforce_open_hours: bool = True
    confirmation_ttl_seconds: int = 300
    status_step_seconds: int = 30
    high_value_threshold_inr: int = 2000
    rider_speed_kmh: float = 20.0

    # Time- and weather-aware suggestions (soft ranking signal only)
    suggestions_enabled: bool = True
    weather_enabled: bool = True
    open_meteo_url: str = "https://api.open-meteo.com/v1/forecast"
    weather_timeout_seconds: float = 2.0

    # Rate limits (slowapi syntax)
    rate_limit_enabled: bool = True
    eval_token_rate_limit: str = "120/minute"
    auth_rate_limit: str = "30/minute"

    # Agent / LLM
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    # Tried in order when the primary model is unavailable (404/429/5xx).
    gemini_fallback_models: str = "gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-3.5-flash,gemini-3.6-flash"
    mcp_url: str = "http://127.0.0.1:8000/mcp"
    agent_max_tool_calls: int = 8
    agent_turn_timeout_seconds: float = 60.0


@lru_cache
def get_settings() -> Settings:
    return Settings()
