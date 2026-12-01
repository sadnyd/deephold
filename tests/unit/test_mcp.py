"""MCP server: token verification, scopes, discovery metadata and the ping tool (no network)."""

import asyncio
import time
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from mcp.server.auth.provider import AccessToken
from pydantic import SecretStr

import api.main
import api.mcp_server
from api.mcp_server import READ, WorkOSTokenVerifier, scopes_for
from shared.config import Settings

ISSUER = "https://example.authkit.app"
BASE = "https://api.test"
RESOURCE = f"{BASE}/mcp"

PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FakeJWKS:
    class _Key:
        key = PRIVATE_KEY.public_key()

    def get_signing_key_from_jwt(self, token: str) -> Any:
        return self._Key()


def make_token(**overrides: Any) -> str:
    claims: dict[str, Any] = {
        "iss": ISSUER,
        "aud": RESOURCE,
        "sub": "user_123",
        "client_id": "client_abc",
        "exp": int(time.time()) + 300,
    }
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, PRIVATE_KEY, algorithm="RS256")


def verifier(writers: frozenset[str] = frozenset()) -> WorkOSTokenVerifier:
    return WorkOSTokenVerifier(ISSUER, RESOURCE, writers, jwks_client=FakeJWKS())  # type: ignore[arg-type]


def verify(token: str, writers: frozenset[str] = frozenset()) -> AccessToken | None:
    return asyncio.run(verifier(writers).verify_token(token))


# --- token verification ------------------------------------------------------------------------


def test_valid_token_gets_read_scope_only() -> None:
    access = verify(make_token())
    assert access is not None
    assert access.subject == "user_123"
    assert access.client_id == "client_abc"
    assert access.scopes == [READ]
    assert access.resource == RESOURCE


def test_writer_subject_gets_all_scopes() -> None:
    access = verify(make_token(), writers=frozenset({"user_123"}))
    assert access is not None
    assert access.scopes == ["read", "write", "metadata:write"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"aud": "https://other.example/mcp"},  # token for another resource
        {"iss": "https://evil.authkit.app"},  # wrong issuer
        {"exp": int(time.time()) - 3600},  # expired
        {"aud": None},  # no audience
        {"sub_profile": "ai_agent"},  # agent identity token
    ],
)
def test_bad_tokens_are_rejected(overrides: dict[str, Any]) -> None:
    assert verify(make_token(**overrides)) is None


def test_token_signed_by_another_key_is_rejected() -> None:
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = jwt.encode(
        {"iss": ISSUER, "aud": RESOURCE, "sub": "u", "exp": int(time.time()) + 60},
        other,
        algorithm="RS256",
    )
    assert verify(forged) is None


def test_hs256_token_is_rejected() -> None:
    forged = jwt.encode(
        {"iss": ISSUER, "aud": RESOURCE, "sub": "u", "exp": int(time.time()) + 60},
        "shared-secret-guess-123456789012",
        algorithm="HS256",
    )
    assert verify(forged) is None


def test_scopes_for() -> None:
    assert scopes_for("a", frozenset({"b"})) == ["read"]
    assert scopes_for("b", frozenset({"b"})) == ["read", "write", "metadata:write"]


# --- HTTP surface --------------------------------------------------------------------------------


def mcp_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "app_env": "dev",
        "git_sha": "abc123",
        "internal_api_token": SecretStr("test-token-123456"),
        "authkit_domain": "example.authkit.app",
        "public_base_url": BASE,
    }
    values.update(overrides)
    return Settings(**values)


def test_mcp_not_configured_returns_503() -> None:
    client = TestClient(api.main.create_app(mcp_settings(authkit_domain=None)))
    assert client.post("/mcp", json={}).status_code == 503


def test_unauthenticated_mcp_request_is_refused_with_discovery_hint() -> None:
    with TestClient(api.main.create_app(mcp_settings())) as client:
        response = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})

    assert response.status_code == 401
    challenge = response.headers["www-authenticate"]
    assert challenge.startswith("Bearer")
    assert f'resource_metadata="{BASE}/.well-known/oauth-protected-resource/mcp"' in challenge


def test_invalid_bearer_token_is_refused() -> None:
    with TestClient(api.main.create_app(mcp_settings())) as client:
        response = client.post("/mcp", json={}, headers={"Authorization": "Bearer not-a-jwt"})
    assert response.status_code == 401


@pytest.mark.parametrize(
    "path", ["/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-protected-resource"]
)
def test_protected_resource_metadata(path: str) -> None:
    with TestClient(api.main.create_app(mcp_settings())) as client:
        body = client.get(path).json()
    assert body["resource"] == RESOURCE
    assert body["authorization_servers"] == [ISSUER]


def test_health_still_works_with_mcp_mounted() -> None:
    with TestClient(api.main.create_app(mcp_settings())) as client:
        assert client.get("/health").json()["status"] == "ok"


def _rpc(client: TestClient, token: str, method: str, params: dict[str, Any], rid: int) -> Any:
    response = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": rid, "method": method, "params": params},
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-06-18",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert "error" not in body, body
    return body["result"]


def test_ping_over_mcp_with_valid_token(monkeypatch: pytest.MonkeyPatch) -> None:
    async def accept(self: WorkOSTokenVerifier, token: str) -> AccessToken | None:
        return AccessToken(
            token=token,
            client_id="client_abc",
            scopes=[READ],
            expires_at=int(time.time()) + 300,
            resource=RESOURCE,
            subject="user_123",
        )

    monkeypatch.setattr(api.mcp_server.WorkOSTokenVerifier, "verify_token", accept)
    with TestClient(api.main.create_app(mcp_settings())) as client:
        _rpc(
            client,
            "good",
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "0"},
            },
            1,
        )
        tools = _rpc(client, "good", "tools/list", {}, 2)
        assert [t["name"] for t in tools["tools"]] == ["ping"]
        result = _rpc(client, "good", "tools/call", {"name": "ping", "arguments": {}}, 3)

    payload = result.get("structuredContent") or {}
    assert payload["caller"]["user_id"] == "user_123"
    assert payload["caller"]["scopes"] == ["read"]
    assert payload["server"]["commit"] == "abc123"
