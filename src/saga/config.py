from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SAGA_", env_file=".env", extra="ignore")

    pg_dsn: str = "postgresql://ledger:ledger@127.0.0.1:5432/saga"
    crash_step: str = ""
    crash_phase: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
