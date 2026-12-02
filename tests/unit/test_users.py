"""Users and private workspaces (D-043): admission rule, cache, admin routes, and that every tool
and REST route works in the caller's workspace only (no network)."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

import api.file_tools
import api.main
import api.mcp_server
import api.search_tools
import api.uploads_api
from api.caller import CallerToken
from api.file_tools import ToolError
from api.mcp_server import WorkOSTokenVerifier
from shared.users import (
    CACHE_TTL_S,
    MAX_WAITING,
    PostgresUsers,
    Seats,
    User,
    UserError,
    admission,
    new_workspace_id,
)
from tests.unit.helpers import WS
from tests.unit.test_mcp import RESOURCE, _rpc, caller, mcp_settings

OWNER = "user_01OWNER0000000000000000000"
AUTH = {"Authorization": "Bearer good"}
INTERNAL = {"Authorization": "Bearer test-token-123456"}  # mcp_settings' internal token
STRANGER = "user_01STRANGER00000000000000000"


def seats(active: int = 0, waiting: int = 0, auto: int = 0) -> Seats:
    return Seats(active, waiting, 0, auto, auto_admit_limit=5, max_users=10)


# --- admission rule ------------------------------------------------------------------------------


def test_owner_is_always_admitted_to_default() -> None:
    assert admission(OWNER, OWNER, seats(active=10, auto=5)) == "owner"


def test_first_five_are_admitted_automatically() -> None:
    assert admission(STRANGER, OWNER, seats(active=1, auto=0)) == "auto"
    assert admission(STRANGER, OWNER, seats(active=5, auto=4)) == "auto"
    assert admission(STRANGER, OWNER, seats(active=6, auto=5)) == "waitlist"


def test_freed_seat_does_not_reopen_auto_admission() -> None:
    # Q1: five were auto-admitted, two later removed: only manual adds from now on.
    assert admission(STRANGER, OWNER, seats(active=4, auto=5)) == "waitlist"


def test_auto_admission_respects_max_users() -> None:
    # The owner added people by hand up to the ceiling before five auto-admissions were used.
    assert admission(STRANGER, OWNER, seats(active=10, auto=2)) == "waitlist"


def test_full_waitlist_refuses_without_storing() -> None:
    assert admission(STRANGER, OWNER, seats(active=6, auto=5, waiting=MAX_WAITING)) == "refuse"


def test_no_owner_configured_means_no_owner_match() -> None:
    assert admission(STRANGER, None, seats()) == "auto"
    assert admission("", None, seats(auto=5)) == "waitlist"


def test_workspace_ids_are_random_and_well_formed() -> None:
    ids = {new_workspace_id() for _ in range(50)}
    assert len(ids) == 50
    assert all(len(i) == 14 and i.startswith("w_") for i in ids)


def test_table_prefix_is_checked() -> None:
    with pytest.raises(ValueError):
        PostgresUsers("postgresql://unused", None, 5, 10, "writer", table_prefix="x; drop")
    PostgresUsers("postgresql://unused", None, 5, 10, "writer", table_prefix="t_abc_")


def test_cache_expires_and_skips_unstored_users() -> None:
    now = [100.0]
    users = PostgresUsers("postgresql://unused", None, 5, 10, "writer", clock=lambda: now[0])
    stored = User("user_a", "w_0123456789ab", "writer", "active", "auto", created_at="t")
    users._remember(stored)
    assert users._cached("user_a") is stored
    now[0] += CACHE_TTL_S + 1
    assert users._cached("user_a") is None
    users._remember(User("user_b", "", "writer", "waiting", "none"))  # waitlist full, no row
    assert users._cached("user_b") is None
    users._remember(stored)
    users.clear_cache()
    assert users._cached("user_a") is None


# --- admin routes --------------------------------------------------------------------------------


class FakeStore(PostgresUsers):
    def __init__(self) -> None:
        super().__init__("postgresql://unused", OWNER, 5, 10, "writer")
        self.calls: list[tuple[Any, ...]] = []

    def list(self) -> tuple[list[User], Seats]:  # type: ignore[override]
        return [User(OWNER, "default", "writer", "active", "seed")], seats(active=1)

    def add(self, user_id: str, role: Any, actor: str) -> User:
        self.calls.append(("add", user_id, role, actor))
        if user_id == STRANGER:
            raise UserError(409, "all 10 seats are in use; remove someone first")
        return User(user_id, "w_0123456789ab", role or "writer", "active", "admin")

    def set_role(self, user_id: str, role: Any, actor: str) -> User:
        self.calls.append(("role", user_id, role))
        return User(user_id, "w_0123456789ab", role, "active", "admin")

    def remove(self, user_id: str, actor: str) -> User:
        self.calls.append(("remove", user_id))
        if user_id == OWNER:
            raise UserError(409, "the owner cannot be removed")
        return User(user_id, "w_0123456789ab", "writer", "removed", "auto")


@pytest.fixture
def admin(monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, FakeStore]:
    store = FakeStore()
    monkeypatch.setattr(api.main, "make_users", lambda _s: store)
    return TestClient(api.main.create_app(mcp_settings())), store


def test_admin_routes_need_the_internal_token(admin: tuple[TestClient, FakeStore]) -> None:
    client, store = admin
    with client:
        assert client.get("/internal/users").status_code == 401
        assert client.get("/internal/users", headers=AUTH).status_code == 401  # a user token
        assert client.post("/internal/users/user_01ABCDEFGHIJ").status_code == 401
        assert client.delete("/internal/users/user_01ABCDEFGHIJ").status_code == 401
    assert store.calls == []


def test_admin_list_add_role_remove(admin: tuple[TestClient, FakeStore]) -> None:
    client, store = admin
    uid = "user_01ABCDEFGHIJ"
    with client:
        listing = client.get("/internal/users", headers=INTERNAL).json()
        assert listing["seats"]["active"] == 1 and listing["users"][0]["user_id"] == OWNER
        added = client.post(f"/internal/users/{uid}", headers=INTERNAL, json={"role": "reader"})
        assert added.status_code == 200 and added.json()["role"] == "reader"
        assert client.post(f"/internal/users/{uid}", headers=INTERNAL).status_code == 200
        role = client.patch(f"/internal/users/{uid}", headers=INTERNAL, json={"role": "writer"})
        assert role.json()["role"] == "writer"
        removed = client.delete(f"/internal/users/{uid}", headers=INTERNAL)
        assert removed.json()["status"] == "removed"
        full = client.post(f"/internal/users/{STRANGER}", headers=INTERNAL)
        assert full.status_code == 409 and "seats" in full.json()["error"]
        owner = client.delete(f"/internal/users/{OWNER}", headers=INTERNAL)
        assert owner.status_code == 409
        bad_id = client.post("/internal/users/not-a-user", headers=INTERNAL)
        assert bad_id.status_code == 422
        bad_role = client.patch(f"/internal/users/{uid}", headers=INTERNAL, json={"role": "god"})
        assert bad_role.status_code == 422
    assert store.calls[:2] == [("add", uid, "reader", "internal"), ("add", uid, None, "internal")]


def test_admin_routes_without_database(monkeypatch: pytest.MonkeyPatch) -> None:
    with TestClient(api.main.create_app(mcp_settings())) as client:
        assert client.get("/internal/users", headers=INTERNAL).status_code == 503


# --- every route works in the caller's workspace -------------------------------------------------


class Recorded(ToolError):
    pass


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Every store factory records the workspace it was asked for, then stops the call."""
    seen: list[tuple[str, str]] = []

    def record(kind: str, ws: str) -> Any:
        seen.append((kind, ws))
        raise Recorded("recorded")

    async def accept(self: WorkOSTokenVerifier, token: str) -> CallerToken | None:
        if token != "good":
            return None
        return caller(
            token=token,
            scopes=["read", "write", "metadata:write"],
            role="writer",
            workspace=WS,
            resource=RESOURCE,
        )

    class Reader:
        def __init__(self, url: str, ws: str) -> None:
            record("reader", ws)

    monkeypatch.setattr(api.mcp_server.WorkOSTokenVerifier, "verify_token", accept)
    monkeypatch.setattr(
        api.file_tools, "make_catalog_factory", lambda _s: lambda ws: record("catalog", ws)
    )
    monkeypatch.setattr(api.file_tools, "make_upload_service", lambda _s, ws: record("upload", ws))
    monkeypatch.setattr(api.uploads_api, "make_upload_service", lambda _s, ws: record("upload", ws))
    monkeypatch.setattr(
        api.file_tools, "make_download", lambda _s: lambda ws, d, v: record("download", ws)
    )
    monkeypatch.setattr(
        api.search_tools, "make_search_factory", lambda _s: lambda ws: record("search", ws)
    )
    monkeypatch.setattr(api.file_tools, "ParsedReader", Reader)
    monkeypatch.setattr(api.file_tools.Locator, "parse", staticmethod(lambda loc: loc))
    return seen


DOC = "d_0000000000000001"
TOOLS: list[tuple[str, dict[str, Any], str]] = [
    ("list_files", {}, "catalog"),
    ("find_files", {"query": "q"}, "catalog"),
    ("get_file", {"doc_id": DOC}, "catalog"),
    ("read", {"locator": f"{DOC}@1/page:1"}, "reader"),
    ("semantic_search", {"query": "q"}, "search"),
    ("keyword_search", {"query": "q"}, "search"),
    ("download_file", {"doc_id": DOC}, "download"),
    ("upload_file", {"path": "/a.txt", "content_base64": "aGk="}, "upload"),
    ("delete_file", {"doc_id": DOC}, "catalog"),
    ("restore_file", {"doc_id": DOC}, "catalog"),
]


def test_every_mcp_tool_uses_the_callers_workspace(recorder: list[tuple[str, str]]) -> None:
    settings = mcp_settings(database_url=SecretStr("postgresql://unused"))
    with TestClient(api.main.create_app(settings)) as client:
        init = {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        }
        _rpc(client, "good", "initialize", init, 1)
        tools = _rpc(client, "good", "tools/list", {}, 2)["tools"]
        # A new tool must be added to TOOLS (and so to this check) before it can ship.
        assert {t["name"] for t in tools} - {"ping"} == {name for name, _, _ in TOOLS}
        for i, (name, args, _) in enumerate(TOOLS, start=3):
            _rpc(client, "good", "tools/call", {"name": name, "arguments": args}, i)
    assert recorder == [(kind, WS) for _, _, kind in TOOLS]


def test_every_rest_route_uses_the_callers_workspace(recorder: list[tuple[str, str]]) -> None:
    with TestClient(api.main.create_app(mcp_settings())) as client:
        client.get("/v1/files", headers=AUTH)
        client.get(f"/v1/files/{DOC}/download", headers=AUTH)
        client.delete(f"/v1/files/{DOC}", headers=AUTH)
        client.post(f"/v1/files/{DOC}/restore", headers=AUTH)
        client.post(
            "/v1/uploads",
            headers=AUTH,
            json={"path": "/a.txt", "size_bytes": 2, "sha256": "a" * 64},
        )
        client.post(f"/v1/uploads/{DOC}/1/confirm", headers=AUTH)
    assert recorder == [
        ("catalog", WS),
        ("download", WS),
        ("catalog", WS),
        ("catalog", WS),
        ("upload", WS),
        ("upload", WS),
    ]


def test_waiting_user_gets_403_on_rest(monkeypatch: pytest.MonkeyPatch) -> None:
    async def waiting(self: WorkOSTokenVerifier, token: str) -> CallerToken | None:
        return caller(token=token, scopes=[], workspace="", access="waiting", resource=RESOURCE)

    monkeypatch.setattr(api.mcp_server.WorkOSTokenVerifier, "verify_token", waiting)
    with TestClient(api.main.create_app(mcp_settings())) as client:
        response = client.get("/v1/files", headers=AUTH)
    assert response.status_code == 403 and "owner" in response.json()["detail"]


def test_user_lookup_outage_is_503_on_rest(monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(self: WorkOSTokenVerifier, token: str) -> CallerToken | None:
        raise ConnectionError("neon down")

    monkeypatch.setattr(api.mcp_server.WorkOSTokenVerifier, "verify_token", broken)
    with TestClient(api.main.create_app(mcp_settings())) as client:
        assert client.get("/v1/files", headers=AUTH).status_code == 503


def test_no_owner_configured_refuses_everyone() -> None:
    # Review L2: without OWNER_USER_ID the owner would be auto-admitted into a new workspace.
    from api.mcp_server import make_users

    assert make_users(mcp_settings(database_url=SecretStr("postgresql://unused"))) is None
    with_owner = mcp_settings(database_url=SecretStr("postgresql://unused"), owner_user_id=OWNER)
    assert isinstance(make_users(with_owner), PostgresUsers)


def test_cli_masks_emails_by_default() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("users_cli", "scripts/users.py")
    assert spec and spec.loader
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    assert cli.mask("alice@example.com") == "al***@example.com"
    assert cli.mask(None) == "" and cli.mask("nope") == ""
