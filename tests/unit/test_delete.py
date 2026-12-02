"""Soft delete and restore over MCP and REST (no network; fake catalog)."""

import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

import api.file_tools
import api.main
import api.mcp_server
from api.caller import CallerToken
from api.mcp_server import ALL_SCOPES, READ, WorkOSTokenVerifier
from shared.catalog import Catalog, FileNotFound, PathInUse
from shared.models import FileCard, Page
from tests.unit.helpers import WS
from tests.unit.test_mcp import RESOURCE, _rpc, mcp_settings

DOC = "d_0123456789abcdef"
OTHER = "d_00000000000000ff"
TAKEN = "d_000000000000abcd"


class FakeCatalog(Catalog):
    def __init__(self) -> None:
        self.deleted: dict[str, bool] = {DOC: False, TAKEN: True}
        self.calls: list[tuple[str, str, bool]] = []
        self.list_include_deleted: list[bool] = []

    def set_deleted(self, doc_id: str, actor: str, deleted: bool) -> FileCard:
        self.calls.append((doc_id, actor, deleted))
        if doc_id not in self.deleted:
            raise FileNotFound(f"no file with doc_id {doc_id}")
        if doc_id == TAKEN and not deleted:
            raise PathInUse("another file now uses this path; delete it first")
        self.deleted[doc_id] = deleted
        now = datetime(2026, 12, 1, tzinfo=UTC)
        return FileCard(
            doc_id=doc_id,
            path="/a.txt",
            name="a.txt",
            type="txt",
            version=1,
            status="uploaded",
            size_bytes=1,
            uploaded_at=now,
            updated_at=now,
            deleted=deleted,
        )

    def list_files(self, *args: Any, **_: Any) -> Page:  # type: ignore[override]
        self.list_include_deleted.append(args[5])
        return Page(items=[])


def _accept(scopes: list[str]) -> Callable[..., Any]:
    async def accept(self: WorkOSTokenVerifier, token: str) -> CallerToken | None:
        if token != "good":
            return None
        return CallerToken(
            token=token,
            client_id="c",
            scopes=scopes,
            expires_at=int(time.time()) + 300,
            resource=RESOURCE,
            subject="user_123",
            workspace=WS,
            role="writer",
            access="active",
        )

    return accept


@pytest.fixture
def make_client(
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[[list[str]], tuple[TestClient, FakeCatalog]]:
    def make(scopes: list[str]) -> tuple[TestClient, FakeCatalog]:
        fake = FakeCatalog()
        monkeypatch.setattr(api.mcp_server.WorkOSTokenVerifier, "verify_token", _accept(scopes))
        monkeypatch.setattr(api.file_tools, "make_catalog_factory", lambda _s: lambda _ws: fake)
        return TestClient(api.main.create_app(mcp_settings())), fake

    return make


def _tool(client: TestClient, name: str, args: dict[str, Any]) -> dict[str, Any]:
    _rpc(
        client,
        "good",
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "t", "version": "0"},
        },
        1,
    )
    result: dict[str, Any] = _rpc(
        client, "good", "tools/call", {"name": name, "arguments": args}, 2
    )
    return result


# --- MCP ---------------------------------------------------------------------------------------


def test_delete_and_restore_tools(make_client: Any) -> None:
    client, fake = make_client(list(ALL_SCOPES))
    with client:
        deleted = _tool(client, "delete_file", {"doc_id": DOC})
        restored = _tool(client, "restore_file", {"doc_id": DOC})
    assert deleted["structuredContent"]["deleted"] is True
    assert restored["structuredContent"]["deleted"] is False
    assert fake.calls == [(DOC, "user_123", True), (DOC, "user_123", False)]


@pytest.mark.parametrize(
    ("scopes", "name", "doc_id", "message"),
    [
        ([READ], "delete_file", DOC, ""),
        (list(ALL_SCOPES), "delete_file", OTHER, "no file"),
        (list(ALL_SCOPES), "restore_file", TAKEN, "another file now uses this path"),
    ],
)
def test_delete_tool_refusals(
    make_client: Any, scopes: list[str], name: str, doc_id: str, message: str
) -> None:
    client, fake = make_client(scopes)
    with client:
        result = _tool(client, name, {"doc_id": doc_id})
    assert result.get("isError") and message in result["content"][0]["text"]
    if scopes == [READ]:
        assert fake.calls == []


def test_list_files_passes_include_deleted(make_client: Any) -> None:
    client, fake = make_client([READ])
    with client:
        _tool(client, "list_files", {})
        _tool(client, "list_files", {"include_deleted": True})
    assert fake.list_include_deleted == [False, True]


# --- REST --------------------------------------------------------------------------------------

AUTH = {"Authorization": "Bearer good"}


def test_rest_delete_and_restore(make_client: Any) -> None:
    client, fake = make_client(list(ALL_SCOPES))
    assert fake.deleted[DOC] is False
    with client:
        assert client.delete(f"/v1/files/{DOC}", headers=AUTH).json()["deleted"] is True
        assert client.post(f"/v1/files/{DOC}/restore", headers=AUTH).json()["deleted"] is False
        assert client.delete(f"/v1/files/{OTHER}", headers=AUTH).status_code == 404
        assert client.post(f"/v1/files/{TAKEN}/restore", headers=AUTH).status_code == 409
        assert client.delete("/v1/files/not-an-id", headers=AUTH).status_code == 422


def test_rest_delete_needs_write(make_client: Any) -> None:
    client, fake = make_client([READ])
    with client:
        assert client.delete(f"/v1/files/{DOC}").status_code == 401
        assert client.delete(f"/v1/files/{DOC}", headers=AUTH).status_code == 403
    assert fake.calls == []
