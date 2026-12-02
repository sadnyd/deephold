"""MCP server: token verification, scopes, discovery metadata and the ping tool (no network)."""

import asyncio
import time
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from mcp.server.auth.provider import AccessToken
from pydantic import SecretStr

import api.caller
import api.main
import api.mcp_server
from api.caller import CallerToken, require_caller
from api.mcp_server import READ, WorkOSTokenVerifier, require_scope, scopes_for
from shared.config import Settings
from shared.users import User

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


class FakeUsers:
    """In-memory user directory: `rows` maps user_id to a User; unknown users are waitlisted."""

    def __init__(self, *users: User) -> None:
        self.rows = {u.user_id: u for u in users}
        self.calls: list[tuple[str, str | None]] = []

    def resolve(self, user_id: str, email: str | None) -> User:
        self.calls.append((user_id, email))
        return self.rows.get(user_id) or User(user_id, "w_aaaaaaaaaaaa", "writer", "waiting", "x")


READER = User("user_123", "w_0123456789ab", "reader", "active", "auto")
WRITER = User("user_123", "w_0123456789ab", "writer", "active", "auto")


def verifier(users: Any = None) -> WorkOSTokenVerifier:
    users = FakeUsers(READER) if users is None else users
    return WorkOSTokenVerifier(ISSUER, RESOURCE, users, jwks_client=FakeJWKS())  # type: ignore[arg-type]


def verify(token: str, users: Any = None) -> CallerToken | None:
    return asyncio.run(verifier(users).verify_token(token))


# --- token verification ------------------------------------------------------------------------


def test_valid_token_gets_read_scope_only() -> None:
    access = verify(make_token())
    assert access is not None
    assert access.subject == "user_123"
    assert access.client_id == "client_abc"
    assert access.scopes == [READ]
    assert access.resource == RESOURCE
    assert access.workspace == "w_0123456789ab"
    assert access.access == "active"


def test_writer_gets_all_scopes() -> None:
    access = verify(make_token(), FakeUsers(WRITER))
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
    users = FakeUsers(READER)
    assert verify(make_token(**overrides), users) is None
    assert users.calls == []  # no admission for a token that failed verification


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
    assert scopes_for(READER) == ["read"]
    assert scopes_for(WRITER) == ["read", "write", "metadata:write"]
    for status in ("waiting", "removed"):
        assert scopes_for(User("u", "w", "writer", status, "auto")) == []  # type: ignore[arg-type]


def test_waiting_user_is_signed_in_without_scopes_or_workspace() -> None:
    # A real AuthKit user with no seat (D-043): accepted, so `ping` can explain, but no access.
    access = verify(make_token(sub="user_stranger"))
    assert access is not None
    assert access.access == "waiting"
    assert access.scopes == []
    assert access.workspace == ""


def test_removed_user_is_rejected() -> None:
    removed = User("user_123", "w_0123456789ab", "writer", "removed", "auto")
    assert verify(make_token(), FakeUsers(removed)) is None


def test_no_user_directory_refuses_everyone() -> None:
    v = WorkOSTokenVerifier(ISSUER, RESOURCE, None, jwks_client=FakeJWKS())  # type: ignore[arg-type]
    assert asyncio.run(v.verify_token(make_token())) is None


def test_user_directory_error_is_not_a_401() -> None:
    class Broken:
        def resolve(self, user_id: str, email: str | None) -> User:
            raise ConnectionError("neon down")

    with pytest.raises(ConnectionError):
        verify(make_token(), Broken())


def test_email_claim_is_passed_on() -> None:
    users = FakeUsers(READER)
    verify(make_token(email="a@example.com"), users)
    verify(make_token(email=5), users)
    assert users.calls == [("user_123", "a@example.com"), ("user_123", None)]


def test_alg_none_token_is_rejected() -> None:
    unsigned = jwt.encode(
        {"iss": ISSUER, "aud": RESOURCE, "sub": "user_123", "exp": int(time.time()) + 60},
        key=None,
        algorithm="none",
    )
    assert verify(unsigned) is None


def caller(**overrides: Any) -> CallerToken:
    values: dict[str, Any] = {
        "token": "t",
        "client_id": "c",
        "scopes": [READ],
        "subject": "user_123",
        "workspace": "w_0123456789ab",
        "role": "reader",
        "access": "active",
    }
    values.update(overrides)
    return CallerToken(**values)


def test_require_scope_denies_missing_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    reader = caller()
    monkeypatch.setattr(api.caller, "get_access_token", lambda: reader)
    assert require_scope(READ) is reader
    with pytest.raises(PermissionError, match="write"):
        require_scope("write")
    monkeypatch.setattr(api.caller, "get_access_token", lambda: None)
    with pytest.raises(PermissionError):
        require_scope(READ)


@pytest.mark.parametrize(
    "token",
    [
        AccessToken(token="t", client_id="c", scopes=[READ], subject="user_123"),  # no workspace
        caller(workspace=""),
        caller(access="waiting"),
    ],
)
def test_require_caller_fails_closed(token: AccessToken) -> None:
    with pytest.raises(PermissionError):
        require_caller(token, READ)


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


@pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
def test_invalid_bearer_token_is_refused_for_every_method(method: str) -> None:
    with TestClient(api.main.create_app(mcp_settings())) as client:
        response = client.request(method, "/mcp", headers={"Authorization": "Bearer not-a-jwt"})
    assert response.status_code == 401


@pytest.mark.parametrize(
    ("payload", "status"),
    [
        ({"issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/oauth2/authorize"}, 200),
        ({"issuer": "https://evil.example"}, 502),
    ],
)
def test_authorization_server_metadata_proxy_checks_issuer(
    monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any], status: int
) -> None:
    def fake_get(url: str, **_: Any) -> httpx.Response:
        assert url == f"{ISSUER}/.well-known/oauth-authorization-server"
        return httpx.Response(200, json=payload, request=httpx.Request("GET", url))

    monkeypatch.setattr(api.main.httpx, "get", fake_get)
    with TestClient(api.main.create_app(mcp_settings())) as client:
        assert client.get("/.well-known/oauth-authorization-server").status_code == status


def test_authorization_server_metadata_proxy_handles_non_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_get(url: str, **_: Any) -> httpx.Response:
        return httpx.Response(200, text="<html>", request=httpx.Request("GET", url))

    monkeypatch.setattr(api.main.httpx, "get", fake_get)
    with TestClient(api.main.create_app(mcp_settings())) as client:
        assert client.get("/.well-known/oauth-authorization-server").status_code == 502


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
    async def accept(self: WorkOSTokenVerifier, token: str) -> CallerToken | None:
        return caller(token=token, client_id="client_abc", resource=RESOURCE)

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
        assert {t["name"] for t in tools["tools"]} == {
            "ping",
            "list_files",
            "find_files",
            "get_file",
            "upload_file",
            "delete_file",
            "restore_file",
            "read",
            "semantic_search",
            "keyword_search",
            "download_file",
        }
        result = _rpc(client, "good", "tools/call", {"name": "ping", "arguments": {}}, 3)

    payload = result.get("structuredContent") or {}
    assert payload["caller"]["user_id"] == "user_123"
    assert payload["caller"]["scopes"] == ["read"]
    assert payload["caller"]["access"] == "active" and payload["caller"]["role"] == "reader"
    assert payload["server"]["commit"] == "abc123"


def test_ping_tells_a_waiting_user(monkeypatch: pytest.MonkeyPatch) -> None:
    async def waiting(self: WorkOSTokenVerifier, token: str) -> CallerToken | None:
        return caller(token=token, scopes=[], workspace="", access="waiting", resource=RESOURCE)

    monkeypatch.setattr(api.mcp_server.WorkOSTokenVerifier, "verify_token", waiting)
    with TestClient(api.main.create_app(mcp_settings())) as client:
        init = {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        }
        _rpc(client, "good", "initialize", init, 1)
        ping = _rpc(client, "good", "tools/call", {"name": "ping", "arguments": {}}, 2)
        listing = _rpc(client, "good", "tools/call", {"name": "list_files", "arguments": {}}, 3)
    payload = ping.get("structuredContent") or {}
    assert payload["caller"]["access"] == "waiting"
    assert "owner" in payload["caller"]["note"]
    assert listing.get("isError") is True
