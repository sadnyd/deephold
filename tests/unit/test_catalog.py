"""Catalog query builders, paging and the MCP file tools (no network; fake catalog)."""

import time
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

import api.file_tools
import api.main
import api.mcp_server
from api.caller import CallerToken
from api.mcp_server import READ, WorkOSTokenVerifier
from shared.catalog import Catalog, build_find_files, build_list_files, page_from_rows
from shared.models import FileCard, FileDetail, Page, Scope
from shared.scope import ScopeError, decode_cursor, encode_cursor
from tests.unit.helpers import WS
from tests.unit.test_mcp import RESOURCE, _rpc, mcp_settings

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def _row(i: int, path: str | None = None, score: float | None = None) -> dict[str, Any]:
    return {
        "doc_id": f"d_{i:016x}",
        "path": path or f"/docs/file{i:03d}.pdf",
        "name": f"file{i:03d}.pdf",
        "latest_version": 1,
        "status": "uploaded",
        "size_bytes": 100,
        "uploaded_at": NOW,
        "updated_at": NOW,
        "deleted": False,
        "score": score,
    }


# --- query builders ----------------------------------------------------------------------------


def test_list_files_hides_deleted_and_unconfirmed_by_default() -> None:
    q = build_list_files(workspace="w", scope=None, sort="path", page_size=10, cursor=None)
    assert "d.deleted_at IS NULL" in q.sql
    assert "d.latest_version > 0" in q.sql
    assert q.params["ws"] == "w"
    assert q.params["limit"] == 11
    q = build_list_files(
        workspace="w", scope=None, sort="path", page_size=10, cursor=None, include_deleted=True
    )
    assert "deleted_at IS NULL" not in q.sql


def test_list_files_page_size_is_clamped() -> None:
    q = build_list_files(workspace="w", scope=None, sort="path", page_size=10_000, cursor=None)
    assert q.params["limit"] == 201


def test_list_files_keyset_cursor() -> None:
    cursor = encode_cursor({"t": "list:updated", "k": NOW.isoformat(), "id": "d_0000000000000001"})
    q = build_list_files(workspace="w", scope=None, sort="updated", page_size=5, cursor=cursor)
    assert "(d.updated_at, d.doc_id) <" in q.sql
    assert "ORDER BY d.updated_at DESC" in q.sql
    with pytest.raises(ScopeError):  # a cursor from another sort order
        build_list_files(workspace="w", scope=None, sort="path", page_size=5, cursor=cursor)


def test_forged_updated_cursor_is_refused_before_sql() -> None:
    """A non-timestamp key would fail the ::timestamptz cast in Postgres (a 5xx); refuse it."""
    forged = encode_cursor({"t": "list:updated", "k": "not-a-date", "id": "d_0000000000000001"})
    with pytest.raises(ScopeError, match="invalid cursor"):
        build_list_files(workspace="w", scope=None, sort="updated", page_size=5, cursor=forged)


@pytest.mark.parametrize(
    ("match", "field", "query", "fragment", "value"),
    [
        ("exact", "name", "FY25_Finance Review.pptx", "d.name_norm = ", "fy25 finance review pptx"),
        ("prefix", "name", "fy25_fin", "d.name_norm LIKE", "fy25 fin%"),
        ("prefix", "path", "/fin_", "lower(d.path) LIKE", "/fin\\_%"),
        ("glob", "name", "*invoice*", "d.name ~*", "^[^/]*invoice[^/]*$"),
        ("regex", "path", "^/finance/.*2025", "d.path ~*", "^/finance/.*2025"),
        ("fuzzy", "name", "finanse reveiw", "similarity(d.name_norm", "finanse reveiw"),
    ],
)
def test_find_files_modes(match: Any, field: Any, query: str, fragment: str, value: str) -> None:
    q = build_find_files(
        workspace="w", query=query, match=match, field=field, scope=None, page_size=5, cursor=None
    )
    assert fragment in q.sql
    assert q.params["q"] == value
    assert value not in q.sql  # bound, never inlined


def test_find_files_fuzzy_orders_by_score() -> None:
    q = build_find_files(
        workspace="w", query="x", match="fuzzy", field="name", scope=None, page_size=5, cursor=None
    )
    assert "ORDER BY score DESC" in q.sql


def test_find_files_rejects_bad_input() -> None:
    with pytest.raises(ScopeError):
        build_find_files(
            workspace="w",
            query="(",
            match="regex",
            field="name",
            scope=None,
            page_size=5,
            cursor=None,
        )
    with pytest.raises(ScopeError):
        build_find_files(
            workspace="w",
            query="  ",
            match="exact",
            field="name",
            scope=None,
            page_size=5,
            cursor=None,
        )
    other = encode_cursor({"t": "find:fuzzy:name", "q": "other", "o": 5})
    with pytest.raises(ScopeError):
        build_find_files(
            workspace="w",
            query="x",
            match="fuzzy",
            field="name",
            scope=None,
            page_size=5,
            cursor=other,
        )


def test_find_files_scope_is_applied() -> None:
    q = build_find_files(
        workspace="w",
        query="inv",
        match="prefix",
        field="name",
        scope=Scope(paths=["/finance/**"]),
        page_size=5,
        cursor=None,
    )
    assert "d.path ~* ANY(%(scope_paths)s)" in q.sql


# --- paging ------------------------------------------------------------------------------------


def _next(card: FileCard, n: int) -> str:
    return encode_cursor({"t": "list:path", "k": card.path, "id": card.doc_id, "n": n})


def test_page_has_cursor_only_when_more_rows() -> None:
    page = page_from_rows([_row(i) for i in range(3)], 5, 4000, _next)
    assert len(page.items) == 3 and page.next_cursor is None and not page.truncated
    page = page_from_rows([_row(i) for i in range(6)], 5, 4000, _next)
    assert len(page.items) == 5 and page.next_cursor is not None
    assert decode_cursor(page.next_cursor, "list:path")["id"] == page.items[-1].doc_id


def test_page_truncated_by_budget_continues_after_last_item() -> None:
    page = page_from_rows([_row(i) for i in range(50)], 50, 300, _next)
    assert page.truncated and 1 <= len(page.items) < 50
    assert page.next_cursor is not None
    assert decode_cursor(page.next_cursor, "list:path")["n"] == len(page.items)


# --- MCP tools over HTTP -----------------------------------------------------------------------


class FakeCatalog(Catalog):
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    def list_files(self, *args: Any, **_: Any) -> Page:  # type: ignore[override]
        self.calls.append(("list_files", args))
        return page_from_rows([_row(1), _row(2)], 50, 4000, _next)

    def find_files(self, *args: Any, **_: Any) -> Page:  # type: ignore[override]
        self.calls.append(("find_files", args))
        if args[1] == "regex" and args[0] == "(":
            raise ScopeError("invalid regex: missing )")
        return page_from_rows([_row(7, score=0.62)], 20, 4000, _next)

    def get_file(self, doc_id: str) -> FileDetail | None:
        self.calls.append(("get_file", (doc_id,)))
        return None


@pytest.fixture
def mcp_client(monkeypatch: pytest.MonkeyPatch) -> Any:
    fake = FakeCatalog()

    async def accept(self: WorkOSTokenVerifier, token: str) -> CallerToken | None:
        return CallerToken(
            token=token,
            client_id="c",
            scopes=[READ],
            expires_at=int(time.time()) + 300,
            resource=RESOURCE,
            subject="user_123",
            workspace=WS,
            role="writer",
            access="active",
        )

    monkeypatch.setattr(api.mcp_server.WorkOSTokenVerifier, "verify_token", accept)
    monkeypatch.setattr(api.file_tools, "make_catalog_factory", lambda _s: lambda _ws: fake)
    with TestClient(api.main.create_app(mcp_settings())) as client:
        _rpc(
            client,
            "t",
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "0"},
            },
            1,
        )
        yield client, fake


def _call(client: TestClient, name: str, args: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = _rpc(client, "t", "tools/call", {"name": name, "arguments": args}, 9)
    return result


def test_list_files_tool(mcp_client: Any) -> None:
    client, fake = mcp_client
    result = _call(client, "list_files", {"scope": {"types": ["pdf"]}, "sort": "updated"})
    assert not result.get("isError")
    items = result["structuredContent"]["items"]
    assert [i["doc_id"] for i in items] == ["d_0000000000000001", "d_0000000000000002"]
    scope, sort = fake.calls[0][1][:2]
    assert scope == Scope(types=["pdf"]) and sort == "updated"


def test_find_files_tool_returns_score(mcp_client: Any) -> None:
    client, _ = mcp_client
    result = _call(client, "find_files", {"query": "fyle007"})
    assert result["structuredContent"]["items"][0]["score"] == 0.62


def test_tool_input_errors_are_reported_not_raised(mcp_client: Any) -> None:
    client, _ = mcp_client
    bad_scope = _call(client, "list_files", {"scope": {"tags": {"all": ["x"]}}})
    assert bad_scope.get("isError")
    bad_regex = _call(client, "find_files", {"query": "(", "match": "regex"})
    assert bad_regex.get("isError")
    assert "invalid regex" in bad_regex["content"][0]["text"]
    missing = _call(client, "get_file", {"doc_id": "d_00000000000000ff"})
    assert missing.get("isError")
    bad_id = _call(client, "get_file", {"doc_id": "../etc"})
    assert bad_id.get("isError")


def test_tools_need_read_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_scopes(self: WorkOSTokenVerifier, token: str) -> CallerToken | None:
        return CallerToken(
            token=token,
            client_id="c",
            scopes=[],
            expires_at=int(time.time()) + 300,
            resource=RESOURCE,
            subject="user_123",
            workspace=WS,
            role="writer",
            access="active",
        )

    monkeypatch.setattr(api.mcp_server.WorkOSTokenVerifier, "verify_token", no_scopes)
    monkeypatch.setattr(
        api.file_tools, "make_catalog_factory", lambda _s: lambda _ws: FakeCatalog()
    )
    with TestClient(api.main.create_app(mcp_settings())) as client:
        result = _rpc(client, "t", "tools/call", {"name": "list_files", "arguments": {}}, 2)
    assert result.get("isError")
