"""MCP server at `/mcp` (Phase 2): official MCP Python SDK, streamable HTTP, WorkOS AuthKit OAuth.

- AuthKit is the authorization server. Agents discover it from our protected-resource metadata
  (`/.well-known/oauth-protected-resource/mcp`, served by the SDK) and sign in in the browser.
- We are the resource server: every request needs a bearer JWT that AuthKit signed (JWKS), with
  our issuer, our `/mcp` URL as audience (RFC 8707 resource indicator) and an unexpired `exp`.
- Access is an allowlist (D-021): a valid AuthKit token is not enough; its `sub` must be listed in
  MCP_READER_SUBJECTS or MCP_WRITER_SUBJECTS. Empty lists refuse everyone (fail closed).
- Scopes are granted here, not by AuthKit, which has no custom OAuth scopes (D-020): readers get
  `read`; writers get `read`, `write` and `metadata:write`.
- Stateless HTTP with JSON responses: no session state, so Render restarts and sleep are harmless.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import anyio
import jwt
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette

from api.file_tools import (
    register_delete_tools,
    register_download_tool,
    register_file_tools,
    register_upload_tool,
)
from api.search_tools import register_search_tools
from shared import __version__
from shared.config import Settings

log = logging.getLogger("mcp.auth")

READ, WRITE, METADATA_WRITE = "read", "write", "metadata:write"
ALL_SCOPES = [READ, WRITE, METADATA_WRITE]


def parse_subjects(value: str) -> frozenset[str]:
    return frozenset(s.strip() for s in value.split(",") if s.strip())


def scopes_for(
    subject: str, reader_subjects: frozenset[str], writer_subjects: frozenset[str]
) -> list[str] | None:
    """Scopes for a verified subject, or None if the subject is not on the allowlist."""
    if subject in writer_subjects:
        return list(ALL_SCOPES)
    if subject in reader_subjects:
        return [READ]
    return None


class WorkOSTokenVerifier:
    """Verifies AuthKit access tokens (RS256 JWTs) against AuthKit's JWKS."""

    def __init__(
        self,
        issuer: str,
        audience: str,
        reader_subjects: frozenset[str],
        writer_subjects: frozenset[str],
        jwks_client: jwt.PyJWKClient | None = None,
    ) -> None:
        self.issuer = issuer
        self.audience = audience
        self.reader_subjects = reader_subjects
        self.writer_subjects = writer_subjects
        self._jwks = jwks_client or jwt.PyJWKClient(
            f"{issuer}/oauth2/jwks", cache_keys=True, lifespan=3600, timeout=10
        )

    def _decode(self, token: str) -> dict[str, Any]:
        key = self._jwks.get_signing_key_from_jwt(token)
        claims: dict[str, Any] = jwt.decode(
            token,
            key.key,
            algorithms=["RS256"],
            issuer=self.issuer,
            audience=self.audience,
            options={"require": ["exp", "iss", "sub", "aud"]},
            leeway=30,
        )
        return claims

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            claims = await anyio.to_thread.run_sync(self._decode, token)
        except Exception as exc:  # invalid signature, issuer, audience, expiry, JWKS fetch …
            log.warning("token rejected", extra={"fields": {"reason": type(exc).__name__}})
            return None
        # WorkOS marks tokens minted for AI-agent identities; the docs say resource servers
        # should not accept them as user tokens.
        if claims.get("sub_profile") == "ai_agent":
            log.warning("token rejected", extra={"fields": {"reason": "ai_agent_subject"}})
            return None
        subject = str(claims["sub"])
        scopes = scopes_for(subject, self.reader_subjects, self.writer_subjects)
        if scopes is None:
            log.warning("token rejected", extra={"fields": {"reason": "subject_not_allowed"}})
            return None
        return AccessToken(
            token=token,
            client_id=str(claims.get("client_id") or claims.get("azp") or "unknown"),
            scopes=scopes,
            expires_at=int(claims["exp"]),
            resource=self.audience,
            subject=subject,
        )


@dataclass(frozen=True)
class McpConfig:
    issuer: str
    resource_url: str


def mcp_config(settings: Settings) -> McpConfig | None:
    """None when AuthKit or the public URL is not configured; `/mcp` then answers 503."""
    if not settings.authkit_domain or not settings.public_base_url:
        return None
    domain = settings.authkit_domain.removeprefix("https://").rstrip("/")
    return McpConfig(
        issuer=f"https://{domain}",
        resource_url=f"{settings.public_base_url.rstrip('/')}/mcp",
    )


def require_scope(scope: str) -> AccessToken:
    token = get_access_token()
    if token is None or scope not in token.scopes:
        raise PermissionError(f"this tool needs the '{scope}' scope")
    return token


def make_verifier(settings: Settings, config: McpConfig) -> WorkOSTokenVerifier:
    """One verifier for `/mcp` and the REST upload API (same tokens, allowlist and scopes)."""
    return WorkOSTokenVerifier(
        config.issuer,
        config.resource_url,
        parse_subjects(settings.mcp_reader_subjects),
        parse_subjects(settings.mcp_writer_subjects),
    )


def build_mcp(
    settings: Settings, config: McpConfig, verifier: WorkOSTokenVerifier | None = None
) -> tuple[MCPServer[Any], Starlette]:
    verifier = verifier or make_verifier(settings, config)
    server: MCPServer[Any] = MCPServer(
        name="deephold",
        title="Deephold data layer",
        instructions=(
            "Deephold stores the user's files and gives agents precise tools to find and read "
            "them. Search inside files with `semantic_search` (by meaning: hybrid dense + BM25 "
            "by default, or `mode` dense / sparse) and `keyword_search` (`bm25`, or `exact`, "
            "`phrase`, `regex` for IDs and codes); narrow either with `scope`. Every hit has a "
            "`locator`: pass it to `read` for the exact text, and quote with the locator. Use "
            "`list_files` to browse, `find_files` to look a file up by name (exact, prefix, "
            "glob, regex or fuzzy) and `get_file` for metadata, status and the outline of a "
            "file. A file is searchable once its status is `indexed`. `download_file` gives a "
            "short-lived link to a file's original bytes. Writers add files with "
            "`upload_file` and soft-delete or restore them with `delete_file` / `restore_file`."
        ),
        version=__version__,
        token_verifier=verifier,
        auth=AuthSettings(
            issuer_url=config.issuer,  # type: ignore[arg-type]
            resource_server_url=config.resource_url,  # type: ignore[arg-type]
            validate_token_resource=True,
            # No required_scopes: AuthKit has no custom scopes, so advertising them would make
            # clients request scopes AuthKit rejects. Scopes are enforced per tool (D-020).
        ),
    )

    @server.tool(
        name="ping",
        title="Ping",
        description=(
            "Check the connection to Deephold. Returns who you are signed in as, your scopes, "
            "and the server's status. Safe to call any time; changes nothing."
        ),
    )
    def ping() -> dict[str, Any]:
        token = require_scope(READ)
        return {
            "caller": {
                "user_id": token.subject,
                "client_id": token.client_id,
                "scopes": token.scopes,
            },
            "server": {
                "status": "ok",
                "service": "api",
                "env": settings.app_env,
                "version": __version__,
                "commit": settings.git_sha,
                "time": datetime.now(UTC).isoformat(timespec="seconds"),
            },
        }

    register_file_tools(server, settings, lambda: require_scope(READ))
    register_upload_tool(server, settings, lambda: require_scope(WRITE))
    register_delete_tools(server, settings, lambda: require_scope(WRITE))
    register_search_tools(server, settings, lambda: require_scope(READ))
    register_download_tool(server, settings, lambda: require_scope(READ))

    app = server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        # DNS-rebinding protection is for servers on localhost; this is a public HTTPS server
        # where every request must carry a valid bearer token.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        host="0.0.0.0",  # noqa: S104 - informational for the SDK; Render binds the socket
    )
    return server, app
