"""Runtime configuration, loaded once from environment variables.

Values come from Render environment variables (API and worker services) or GitHub secrets (CI).
Secrets are `SecretStr` so they never appear in reprs or logs. Empty strings count as unset.
Never hard-code secrets here.
"""

from functools import lru_cache
from typing import Literal
from urllib.parse import unquote, urlsplit

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    app_env: Literal["dev", "prod"] = "dev"
    git_sha: str = "unknown"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # Shared secret: protects /health/deep and authenticates API → worker calls.
    internal_api_token: SecretStr | None = None
    # Public URL of the worker service, used by the API (not a secret).
    worker_base_url: str | None = None

    # MCP + WorkOS AuthKit (Phase 2, none are secrets). PUBLIC_BASE_URL is this API's own URL;
    # the MCP resource is PUBLIC_BASE_URL + "/mcp".
    authkit_domain: str | None = None
    public_base_url: str | None = None
    # Who may use Deephold (D-043): the Neon `users` table. OWNER_USER_ID (a WorkOS user id, not
    # a secret) owns workspace `default` and is always a writer. The first AUTO_ADMIT_LIMIT other
    # people to sign in are admitted automatically as NEW_USER_ROLE, each with a private
    # workspace; after that, sign-ins wait until added by hand (`/internal/users`). MAX_USERS caps
    # active users, owner included, for free-tier quotas.
    owner_user_id: str | None = None
    auto_admit_limit: int = Field(default=15, ge=0, le=50)
    max_users: int = Field(default=20, ge=1, le=50)
    new_user_role: Literal["writer", "reader"] = "writer"
    # Hosted upload web app (D-035), e.g. https://deephold.vercel.app. Its origin is the only one
    # allowed cross-origin (CORS) and its `/` the only extra OAuth redirect the token pass-through
    # accepts. Unset: no CORS, only the API's own `/upload` page can sign in.
    web_app_url: str | None = None

    # Backblaze B2 (S3 API).
    b2_endpoint: str | None = None
    b2_bucket: str | None = None
    b2_key_id: str | None = None
    b2_application_key: SecretStr | None = None

    # Uploads (Phase 3): largest file accepted through the upload API, and through MCP
    # `upload_file` (base64, D-028).
    upload_max_bytes: int = 100 * 1024 * 1024
    mcp_upload_max_bytes: int = 10 * 1024 * 1024

    # Neon Postgres (dev branch connection string, pooled).
    database_url: SecretStr | None = None

    # Qdrant Cloud.
    qdrant_url: str | None = None
    qdrant_api_key: SecretStr | None = None

    # Voyage AI (embeddings) and Groq (tagging LLM).
    voyage_api_key: SecretStr | None = None
    voyage_model: str = "voyage-4-lite"
    voyage_rpm: int = 3  # no-card account limits; raise when the account allows (D-040)
    voyage_tpm: int = 10_000
    groq_api_key: SecretStr | None = None
    groq_model: str = "openai/gpt-oss-120b"

    # LlamaParse (LlamaCloud): parse fallback for scans and hard layouts (D-014), worker only.
    llama_cloud_api_key: SecretStr | None = None
    llamaparse_tier: Literal["fast", "cost_effective", "agentic", "agentic_plus"] = "cost_effective"
    llamaparse_monthly_credits: int = 10_000  # free allowance; stage 2 stops at 80 %

    def secret_values(self) -> list[str]:
        """Every configured secret value, so error messages can be scrubbed before returning."""
        secrets = [
            self.internal_api_token,
            self.b2_application_key,
            self.database_url,
            self.qdrant_api_key,
            self.voyage_api_key,
            self.groq_api_key,
            self.llama_cloud_api_key,
        ]
        values = [s.get_secret_value() for s in secrets if s is not None]
        if self.database_url is not None:
            # Also the bare password, in case an error echoes part of a malformed URL.
            try:
                password = urlsplit(self.database_url.get_secret_value()).password
            except ValueError:
                password = None
            if password:
                values += [password, unquote(password)]
        return [v for v in values if len(v) >= 6]


@lru_cache
def get_settings() -> Settings:
    return Settings()
