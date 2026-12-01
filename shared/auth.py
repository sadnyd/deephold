"""Shared-token check for internal endpoints (/health/deep, API → worker calls).

Fails closed: if INTERNAL_API_TOKEN is not configured, the endpoint answers 503 instead of
running unauthenticated. Agent-facing auth (WorkOS OAuth) is Phase 2 and separate from this.
"""

import hmac
from collections.abc import Callable

from fastapi import Header, HTTPException, status

from shared.config import Settings


def make_internal_token_check(settings: Settings) -> Callable[[str | None], None]:
    def check(authorization: str | None = Header(default=None)) -> None:
        if settings.internal_api_token is None:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, "INTERNAL_API_TOKEN not configured"
            )
        expected = f"Bearer {settings.internal_api_token.get_secret_value()}".encode()
        # Compare bytes: compare_digest raises on non-ASCII str, which must be a 401, not a 500.
        given = (authorization or "").encode("utf-8", errors="replace")
        if not authorization or not hmac.compare_digest(given, expected):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or missing token")

    return check
