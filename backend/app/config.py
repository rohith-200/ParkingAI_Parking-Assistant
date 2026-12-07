"""Central settings, loaded from backend/.env via pydantic-settings."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "mysql+pymysql://parking:parking@127.0.0.1:3306/parking"

    datasf_domain: str = "data.sf.gov"  # data.sfgov.org now 302-redirects here
    datasf_app_token: str | None = None

    nebius_api_key: str | None = None
    nebius_base_url: str = "https://api.tokenfactory.nebius.com/v1/"
    nebius_vlm_model: str = "google/gemma-3-27b-it"
    nebius_llm_model: str = "Qwen/Qwen3-235B-A22B-Instruct-2507"
    # tried in order when the main model fails (403/404, timeout, no valid JSON); comma-separated
    nebius_vlm_fallback_models: str = ""
    nebius_llm_fallback_models: str = "Qwen/Qwen3-30B-A3B-Instruct-2507"
    nebius_timeout_seconds: float = 30.0

    jwt_secret: str = "change-me"
    jwt_expire_minutes: int = 60 * 24 * 7

    timezone: str = "America/Los_Angeles"
    upload_dir: str = "uploads"
    street_window_minutes: int = 20     # street spots are shown if uploaded / seen free in the last N minutes
    admin_emails: str = ""              # comma-separated emails that may approve seller applications

    # daily DataSF -> MySQL import (app/scheduler.py)
    enable_scheduler: bool = True
    ingest_hour: int = 3
    ingest_minute: int = 20
    ingest_on_startup_if_empty: bool = True


@lru_cache
def get_settings() -> Settings:
    return Settings()
