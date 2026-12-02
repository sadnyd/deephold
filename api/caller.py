"""The verified caller (D-043): an MCP `AccessToken` that also carries the caller's workspace.

Kept apart from `api.mcp_server` so the tool modules it registers can import it.
"""

from typing import Literal

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken

READ, WRITE, METADATA_WRITE = "read", "write", "metadata:write"
ALL_SCOPES = [READ, WRITE, METADATA_WRITE]


class CallerToken(AccessToken):
    """`workspace` is the only workspace this caller may touch. `access` is `waiting` for a user
    who signed in but has not been given access: no scopes, and an empty workspace."""

    workspace: str
    role: Literal["writer", "reader"]
    access: Literal["active", "waiting"]


def require_caller(token: AccessToken | None, scope: str) -> CallerToken:
    """Fail closed: refuse any token that is not an active `CallerToken` with `scope`."""
    if (
        not isinstance(token, CallerToken)
        or token.access != "active"
        or not token.workspace
        or scope not in token.scopes
    ):
        raise PermissionError(f"this tool needs the '{scope}' scope")
    return token


def require_scope(scope: str) -> CallerToken:
    return require_caller(get_access_token(), scope)
