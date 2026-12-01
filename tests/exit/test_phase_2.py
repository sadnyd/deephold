"""Phase 2 exit test (automated part): the MCP server refuses unauthenticated requests and
publishes OAuth discovery that points at WorkOS AuthKit.

The other part of the exit test — two agent tools sign in, list tools and call `ping` — is done
by the user in the browser and recorded in docs/phases/phase-2.md.
"""

import os

import httpx
import pytest

pytestmark = pytest.mark.exit

API_BASE_URL = os.getenv("API_BASE_URL", "").rstrip("/")
needs_api = pytest.mark.skipif(not API_BASE_URL, reason="API_BASE_URL not set")


@needs_api
def test_unauthenticated_mcp_request_is_refused() -> None:
    response = httpx.post(
        f"{API_BASE_URL}/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"Accept": "application/json, text/event-stream"},
        timeout=120,
    )
    assert response.status_code == 401
    expected = f'resource_metadata="{API_BASE_URL}/.well-known/oauth-protected-resource/mcp"'
    assert expected in response.headers["www-authenticate"]


@needs_api
def test_oauth_discovery_points_at_authkit() -> None:
    resource = httpx.get(
        f"{API_BASE_URL}/.well-known/oauth-protected-resource/mcp", timeout=120
    ).json()
    assert resource["resource"] == f"{API_BASE_URL}/mcp"
    [issuer] = resource["authorization_servers"]
    assert issuer.startswith("https://") and issuer.endswith(".authkit.app")

    server = httpx.get(f"{API_BASE_URL}/.well-known/oauth-authorization-server", timeout=60).json()
    assert server["issuer"] == issuer
    assert server["authorization_endpoint"].startswith(issuer)
    assert server["token_endpoint"].startswith(issuer)
    # Agents can register: Client ID Metadata Documents and/or Dynamic Client Registration.
    assert server.get("client_id_metadata_document_supported") or server.get(
        "registration_endpoint"
    )

    jwks = httpx.get(f"{issuer}/oauth2/jwks", timeout=60).json()
    assert jwks["keys"], "AuthKit JWKS is empty"
