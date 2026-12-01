"""Upload page: static files with security headers, CIMD document, sign-in config and the
code → token exchange (no network; fake AuthKit)."""

from html import unescape
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.main
from api.mcp_server import McpConfig
from api.upload_page import CSP, client_metadata, upload_page_router
from tests.unit.test_mcp import BASE, ISSUER, RESOURCE, mcp_settings

CONFIG = McpConfig(issuer=ISSUER, resource_url=RESOURCE)
AS_METADATA = {
    "issuer": ISSUER,
    "authorization_endpoint": f"{ISSUER}/oauth2/authorize",
    "token_endpoint": f"{ISSUER}/oauth2/token",
}
VERIFIER = "v" * 43


class FakeAuthKit:
    def __init__(self, status: int = 200, body: Any = None, fail: bool = False) -> None:
        self.status, self.fail = status, fail
        self.body = (
            body
            if body is not None
            else {"access_token": "at", "refresh_token": "rt", "id_token": "it", "expires_in": 300}
        )
        self.calls: list[tuple[str, dict[str, str]]] = []

    def post(self, url: str, *, data: dict[str, str], **_: Any) -> httpx.Response:
        self.calls.append((url, data))
        if self.fail:
            raise httpx.ConnectError("down")
        return httpx.Response(self.status, json=self.body, request=httpx.Request("POST", url))


def client(authkit: FakeAuthKit | None = None, metadata: Any = None) -> TestClient:
    app = FastAPI()
    app.include_router(
        upload_page_router(
            CONFIG,
            metadata or (lambda: AS_METADATA),
            (authkit or FakeAuthKit()).post,
        )
    )
    return TestClient(app)


@pytest.mark.parametrize(
    ("path", "media"),
    [
        ("/upload", "text/html"),
        ("/upload/app.js", "text/javascript"),
        ("/upload/app.css", "text/css"),
    ],
)
def test_static_files_have_security_headers(path: str, media: str) -> None:
    response = client().get(path)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith(media)
    assert response.headers["content-security-policy"] == CSP
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "'unsafe-inline'" not in CSP


def test_page_has_no_inline_script_or_style() -> None:
    html = client().get("/upload").text
    assert "<script>" not in html and "<style" not in html and "onclick" not in html


def test_page_is_the_shared_web_app_filled_for_this_origin() -> None:
    html = client().get("/upload").text
    assert "__" not in html
    assert '<meta name="deephold-api" content="">' in html
    assert f'<meta name="deephold-client-id" content="{BASE}/upload/client-metadata.json">' in html
    assert f'<meta name="deephold-redirect-uri" content="{BASE}/upload">' in html
    assert 'src="/upload/app.js"' in html and 'href="/upload/app.css"' in html
    assert 'id="files-table"' in html  # the stored-files list, same as the hosted app
    # The <meta> CSP repeats the header's policy minus frame-ancestors (not allowed in <meta>).
    meta_csp = html.split('http-equiv="Content-Security-Policy" content="')[1].split('"')[0]
    assert unescape(meta_csp) + "; frame-ancestors 'none'" == CSP
    assert "frame-ancestors" not in html


def test_client_metadata_document() -> None:
    body = client().get("/upload/client-metadata.json").json()
    assert body == client_metadata(CONFIG)
    assert body["client_id"] == f"{BASE}/upload/client-metadata.json"
    assert body["redirect_uris"] == [f"{BASE}/upload"]
    assert body["token_endpoint_auth_method"] == "none"


def test_page_config() -> None:
    body = client().get("/upload/config.json").json()
    assert body == {
        "authorization_endpoint": f"{ISSUER}/oauth2/authorize",
        "client_id": f"{BASE}/upload/client-metadata.json",
        "redirect_uri": f"{BASE}/upload",
        "resource": RESOURCE,
    }


def test_page_config_when_authkit_unreachable() -> None:
    def broken() -> dict[str, Any]:
        raise httpx.ConnectError("down")

    assert client(metadata=broken).get("/upload/config.json").status_code == 502


def test_token_exchange_forwards_fixed_values_and_returns_access_token_only() -> None:
    authkit = FakeAuthKit()
    response = client(authkit).post(
        "/upload/oauth/token", json={"code": "abc123", "code_verifier": VERIFIER}
    )
    assert response.status_code == 200
    assert response.json() == {"access_token": "at", "expires_in": 300}
    url, data = authkit.calls[0]
    assert url == f"{ISSUER}/oauth2/token"
    assert data == {
        "grant_type": "authorization_code",
        "code": "abc123",
        "code_verifier": VERIFIER,
        "client_id": f"{BASE}/upload/client-metadata.json",
        "redirect_uri": f"{BASE}/upload",
        "resource": RESOURCE,
    }


@pytest.mark.parametrize(
    "body",
    [
        {"code": "abc", "code_verifier": "short"},
        {"code": "a b", "code_verifier": VERIFIER},
        {"code": "abc", "code_verifier": "v" * 42 + "!"},
    ],
)
def test_token_exchange_rejects_bad_input_without_calling_authkit(body: dict[str, str]) -> None:
    authkit = FakeAuthKit()
    assert client(authkit).post("/upload/oauth/token", json=body).status_code == 400
    assert authkit.calls == []


@pytest.mark.parametrize(
    ("authkit", "status", "error"),
    [
        (
            FakeAuthKit(400, {"error": "invalid_grant", "error_description": "secret"}),
            400,
            "invalid_grant",
        ),
        (FakeAuthKit(400, {"error": "<script>"}), 400, "invalid_grant"),
        (FakeAuthKit(fail=True), 502, "sign-in is unavailable"),
    ],
)
def test_token_exchange_failures(authkit: FakeAuthKit, status: int, error: str) -> None:
    response = client(authkit).post(
        "/upload/oauth/token", json={"code": "abc", "code_verifier": VERIFIER}
    )
    assert response.status_code == status
    assert response.json() == {"error": error}


def test_page_is_mounted_in_the_api() -> None:
    with TestClient(api.main.create_app(mcp_settings())) as app_client:
        assert app_client.get("/upload").status_code == 200
        assert app_client.get("/upload/client-metadata.json").status_code == 200
