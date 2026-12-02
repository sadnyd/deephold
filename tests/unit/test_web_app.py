"""Hosted web app support (D-035): `WEB_APP_URL` parsing, CORS for that origin only, the second
OAuth client in the token pass-through, and `GET /v1/files` (no network; fakes)."""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

import api.file_tools
import api.main
import api.mcp_server
from api.mcp_server import READ
from api.upload_page import WebClient, upload_page_router, web_client
from shared.catalog import Catalog
from shared.models import FileCard, Page
from shared.scope import ScopeError
from tests.unit.test_delete import _accept
from tests.unit.test_mcp import BASE, mcp_settings
from tests.unit.test_upload_page import AS_METADATA, CONFIG, VERIFIER, FakeAuthKit

WEB = "https://deephold.vercel.app"
AUTH = {"Authorization": "Bearer good"}
NOW = datetime(2026, 12, 1, tzinfo=UTC)
CARD = FileCard(
    doc_id="d_0123456789abcdef",
    path="/a.txt",
    name="a.txt",
    type="txt",
    version=2,
    status="metadata_extracted",
    size_bytes=10,
    uploaded_at=NOW,
    updated_at=NOW,
)


# --- WEB_APP_URL ---------------------------------------------------------------------------------


@pytest.mark.parametrize("value", [WEB, WEB + "/", "https://Deephold.Vercel.App"])
def test_web_client_from_origin(value: str) -> None:
    assert web_client(value) == WebClient(WEB, f"{WEB}/client-metadata.json", f"{WEB}/")


def test_web_client_unset() -> None:
    assert web_client(None) is None and web_client("") is None


@pytest.mark.parametrize(
    "value",
    [
        "http://deephold.vercel.app",
        f"{WEB}/app",
        f"{WEB}/?x=1",
        f"{WEB}/#x",
        "https://user:pw@deephold.vercel.app",
        "deephold.vercel.app",
        "javascript:alert(1)",
        "https://deephold.vercel.app:443",
        "https://dé.app",
    ],
)
def test_web_client_rejects_anything_but_an_https_origin(value: str) -> None:
    with pytest.raises(ValueError):
        web_client(value)


# --- token exchange ------------------------------------------------------------------------------


def exchange_client(authkit: FakeAuthKit, web: WebClient | None) -> TestClient:
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(upload_page_router(CONFIG, lambda: AS_METADATA, authkit.post, web=web))
    return TestClient(app)


def test_web_app_redirect_uses_its_own_client_id() -> None:
    authkit = FakeAuthKit()
    response = exchange_client(authkit, web_client(WEB)).post(
        "/upload/oauth/token",
        json={"code": "abc", "code_verifier": VERIFIER, "redirect_uri": f"{WEB}/"},
    )
    assert response.status_code == 200
    assert response.json() == {"access_token": "at", "expires_in": 300}
    data = authkit.calls[0][1]
    assert data["client_id"] == f"{WEB}/client-metadata.json"
    assert data["redirect_uri"] == f"{WEB}/"


def test_upload_page_redirect_still_works_when_web_app_is_configured() -> None:
    authkit = FakeAuthKit()
    response = exchange_client(authkit, web_client(WEB)).post(
        "/upload/oauth/token",
        json={"code": "abc", "code_verifier": VERIFIER, "redirect_uri": f"{BASE}/upload"},
    )
    assert response.status_code == 200
    assert authkit.calls[0][1]["client_id"] == f"{BASE}/upload/client-metadata.json"


@pytest.mark.parametrize(
    ("web", "redirect_uri"),
    [
        (None, f"{WEB}/"),  # web app not configured
        (web_client(WEB), "https://evil.example/"),
        (web_client(WEB), f"{WEB}/other"),
        (web_client(WEB), f"{WEB}"),  # exact match only
    ],
)
def test_unknown_redirect_is_refused_without_calling_authkit(
    web: WebClient | None, redirect_uri: str
) -> None:
    authkit = FakeAuthKit()
    response = exchange_client(authkit, web).post(
        "/upload/oauth/token",
        json={"code": "abc", "code_verifier": VERIFIER, "redirect_uri": redirect_uri},
    )
    assert response.status_code == 400
    assert response.json() == {"error": "invalid_request"}
    assert authkit.calls == []


# --- GET /v1/files and CORS --------------------------------------------------------------------


class ListingCatalog(Catalog):
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    def list_files(self, *args: Any, **_: Any) -> Page:  # type: ignore[override]
        self.calls.append(("list", args))
        if args[3] == "bad":
            raise ScopeError("invalid cursor")
        return Page(items=[CARD], next_cursor="next")

    def find_files(self, *args: Any, **_: Any) -> Page:  # type: ignore[override]
        self.calls.append(("find", args))
        if args[0] == "boom":
            raise RuntimeError("database down")
        return Page(items=[CARD])


@pytest.fixture
def make_client(
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., tuple[TestClient, ListingCatalog]]:
    def make(scopes: list[str], **settings: Any) -> tuple[TestClient, ListingCatalog]:
        fake = ListingCatalog()
        monkeypatch.setattr(api.mcp_server.WorkOSTokenVerifier, "verify_token", _accept(scopes))
        monkeypatch.setattr(api.file_tools, "make_catalog_factory", lambda _s: lambda _ws: fake)
        return TestClient(api.main.create_app(mcp_settings(**settings))), fake

    return make


def test_list_files_defaults_to_newest_first(make_client: Any) -> None:
    client, fake = make_client([READ])
    with client:
        response = client.get("/v1/files", headers=AUTH)
    assert response.status_code == 200
    body = response.json()
    assert body["items"][0]["path"] == "/a.txt" and body["next_cursor"] == "next"
    kind, args = fake.calls[0]
    assert kind == "list"
    scope, sort, page_size, cursor, _budget, include_deleted = args
    assert (scope, sort, page_size, cursor, include_deleted) == (None, "updated", 50, None, False)


def test_list_files_passes_paging_and_filters(make_client: Any) -> None:
    client, fake = make_client([READ])
    with client:
        client.get("/v1/files?sort=path&page_size=10&cursor=abc&include_deleted=true", headers=AUTH)
    _, args = fake.calls[0]
    assert args[1:4] == ("path", 10, "abc") and args[5] is True


def test_list_files_with_q_is_a_fuzzy_name_search(make_client: Any) -> None:
    client, fake = make_client([READ])
    with client:
        assert client.get("/v1/files?q=reprt", headers=AUTH).status_code == 200
    kind, args = fake.calls[0]
    assert kind == "find" and args[:3] == ("reprt", "fuzzy", "name")


@pytest.mark.parametrize(
    ("query", "status"),
    [
        ("?cursor=bad", 400),
        ("?page_size=0", 422),
        ("?page_size=201", 422),
        ("?sort=size", 422),
        ("?q=" + "x" * 301, 422),
    ],
)
def test_list_files_bad_input(make_client: Any, query: str, status: int) -> None:
    client, _ = make_client([READ])
    with client:
        assert client.get("/v1/files" + query, headers=AUTH).status_code == status


def test_list_files_needs_a_valid_token(make_client: Any) -> None:
    client, fake = make_client([READ])
    with client:
        assert client.get("/v1/files").status_code == 401
        assert client.get("/v1/files", headers={"Authorization": "Bearer bad"}).status_code == 401
    assert fake.calls == []


def test_list_files_needs_read_scope(make_client: Any) -> None:
    client, fake = make_client([])
    with client:
        assert client.get("/v1/files", headers=AUTH).status_code == 403
    assert fake.calls == []


def _preflight(client: TestClient, origin: str) -> Any:
    return client.options(
        "/v1/files",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization",
        },
    )


def test_cors_allows_only_the_web_app_origin(make_client: Any) -> None:
    client, _ = make_client([READ], web_app_url=WEB)
    with client:
        ok = _preflight(client, WEB)
        assert ok.status_code == 200
        assert ok.headers["access-control-allow-origin"] == WEB
        assert "access-control-allow-credentials" not in ok.headers
        other = _preflight(client, "https://evil.example")
        assert other.headers.get("access-control-allow-origin") is None
        # Error responses carry the header too, so the page can read a 401.
        denied = client.get("/v1/files", headers={"Origin": WEB})
        assert denied.status_code == 401
        assert denied.headers["access-control-allow-origin"] == WEB


def test_no_cors_when_web_app_is_not_configured(make_client: Any) -> None:
    client, _ = make_client([READ])
    with client:
        assert _preflight(client, WEB).headers.get("access-control-allow-origin") is None


def test_bad_web_app_url_fails_at_startup() -> None:
    with pytest.raises(ValueError):
        api.main.create_app(mcp_settings(web_app_url="http://deephold.vercel.app"))


def test_unexpected_listing_error_is_a_500_not_a_retryable_503(make_client: Any) -> None:
    client, _ = make_client([READ])
    with client:
        response = client.get("/v1/files?q=boom", headers=AUTH)
    assert response.status_code == 500
    assert response.json() == {"error": "file catalog error"}
