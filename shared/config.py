"""Runtime configuration, loaded once from environment variables.

Phase 0 only needs the environment name and build metadata. Service credentials
(R2, Neon, Qdrant, Voyage, Groq, WorkOS) are added in Phase 1, read from Secret
Manager / Modal Secrets via environment variables. Never hard-code secrets here.
"""

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: Literal["dev", "prod"] = "dev"
    git_sha: str = "unknown"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
