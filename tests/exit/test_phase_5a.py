"""Mid-phase 5a exit test (D-043): users, seats and private workspaces, on the dev cloud.

1. HTTP: `/internal/users` is refused without the internal token and answers with it (the
   deployed API has the users table).
2. The real admission SQL on scratch tables (`t5a_<run>_users`), so the real `users` table and
   its seat counts are never touched: owner seed, 5 automatic seats, waitlist, Q1 (a freed seat
   does not reopen automatic admission), manual add up to MAX_USERS, remove / restore, and a
   concurrent burst of first sign-ins that must not over-admit.
3. Isolation on the real stores: the same bytes at the same path in two exit-test workspaces stay
   two separate files; neither workspace can list, find, get, delete, download, read or search
   the other's file.
"""

import os
import threading
import time
import uuid
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from shared.blobstore import BlobStore
from shared.catalog import Catalog, FileNotFound
from shared.config import Settings
from shared.db import statement
from shared.downloads import DownloadError, find_download
from shared.locator import Locator
from shared.models import Scope
from shared.parsed import ParsedReader, ReadError
from shared.search import SearchService
from shared.uploads import PostgresUploadDB, UploadService
from shared.users import OWNER_WORKSPACE, PostgresUsers, UserError

pytestmark = pytest.mark.exit

API_BASE_URL = os.getenv("API_BASE_URL", "").rstrip("/")
WORKER_BASE_URL = os.getenv("WORKER_BASE_URL", "").rstrip("/")
INTERNAL_API_TOKEN = os.getenv("INTERNAL_API_TOKEN", "")
SETTINGS = Settings()
DB_URL = SETTINGS.database_url.get_secret_value() if SETTINGS.database_url else ""

needs_api = pytest.mark.skipif(
    not (API_BASE_URL and INTERNAL_API_TOKEN), reason="API_BASE_URL, INTERNAL_API_TOKEN required"
)
needs_db = pytest.mark.skipif(not DB_URL, reason="DATABASE_URL required")
needs_all = pytest.mark.skipif(
    not (DB_URL and SETTINGS.b2_application_key and WORKER_BASE_URL and INTERNAL_API_TOKEN),
    reason="DATABASE_URL, B2_*, WORKER_BASE_URL and INTERNAL_API_TOKEN are required",
)

# Fixed exit-test workspaces (never given to a user: user workspaces are random).
WS_A, WS_B = "w_e5a0000000a1", "w_e5a0000000b2"
PARSE_TIMEOUT_S = 300
PARSED_OR_LATER = {"parsed", "tagged", "chunked", "indexed"}


# --- 1. HTTP -------------------------------------------------------------------------------------


@needs_api
def test_internal_users_needs_the_token() -> None:
    assert httpx.get(f"{API_BASE_URL}/internal/users", timeout=150).status_code == 401
    ok = httpx.get(
        f"{API_BASE_URL}/internal/users",
        headers={"Authorization": f"Bearer {INTERNAL_API_TOKEN}"},
        timeout=150,
    )
    assert ok.status_code == 200, ok.text[:200]
    assert {"active", "waiting", "auto_admitted", "max_users"} <= set(ok.json()["seats"])


# --- 2. admission SQL on scratch tables ----------------------------------------------------------


@pytest.fixture
def prefix() -> Iterator[str]:
    p = f"t5a_{uuid.uuid4().hex[:8]}_"
    with statement(DB_URL) as cur:
        cur.execute(
            f"""
            CREATE TABLE {p}users (
                user_id text PRIMARY KEY, workspace_id text NOT NULL UNIQUE,
                role text NOT NULL CHECK (role IN ('writer', 'reader')),
                status text NOT NULL CHECK (status IN ('active', 'waiting', 'removed')),
                admitted_by text NOT NULL, email text,
                created_at timestamptz NOT NULL DEFAULT now(),
                updated_at timestamptz NOT NULL DEFAULT now(), last_seen_at timestamptz)
            """
        )
        cur.execute(
            f"""
            CREATE TABLE {p}user_events (
                id bigserial PRIMARY KEY, at timestamptz NOT NULL DEFAULT now(),
                actor text NOT NULL, user_id text NOT NULL, action text NOT NULL,
                detail jsonb NOT NULL DEFAULT '{{}}'::jsonb)
            """
        )
    try:
        yield p
    finally:
        with statement(DB_URL) as cur:
            cur.execute(f"DROP TABLE IF EXISTS {p}user_events")
            cur.execute(f"DROP TABLE IF EXISTS {p}users")


def users(prefix: str, auto: int = 5, max_users: int = 10) -> PostgresUsers:
    return PostgresUsers(DB_URL, "user_owner", auto, max_users, "writer", table_prefix=prefix)


def uid(n: int) -> str:
    return f"user_exit{n:08d}"


@needs_db
def test_admission_rules(prefix: str) -> None:
    store = users(prefix)
    owner = store.resolve("user_owner", None)
    assert (owner.status, owner.role, owner.workspace) == ("active", "writer", OWNER_WORKSPACE)

    admitted = [store.resolve(uid(i), None) for i in range(5)]
    assert all(u.status == "active" and u.admitted_by == "auto" for u in admitted)
    assert len({u.workspace for u in admitted} | {OWNER_WORKSPACE}) == 6  # all private

    sixth = store.resolve(uid(5), "six@example.com")
    assert sixth.status == "waiting" and sixth.email == "six@example.com"

    # Q1: removing an automatically admitted user does not reopen automatic admission,
    # and a removed user stays removed when they sign in again.
    store.remove(uid(0), "exit-test")
    store.clear_cache()
    assert store.resolve(uid(7), None).status == "waiting"
    assert store.resolve(uid(0), None).status == "removed"

    # Manual: approve a waiting user, restore a removed one (same workspace as before).
    assert store.add(uid(5), None, "exit-test").status == "active"
    restored = store.add(uid(0), "reader", "exit-test")
    assert (restored.status, restored.role, restored.workspace) == (
        "active",
        "reader",
        admitted[0].workspace,
    )
    _, seats = store.list()
    assert (seats.active, seats.auto_admitted) == (7, 5)  # owner + 5 auto + 1 approved

    with pytest.raises(UserError) as already:
        store.add(uid(1), None, "exit-test")
    assert already.value.status == 409
    with pytest.raises(UserError):
        store.remove("user_owner", "exit-test")
    with pytest.raises(UserError):
        store.set_role("user_owner", "reader", "exit-test")
    with pytest.raises(UserError) as missing:
        store.remove(uid(99), "exit-test")
    assert missing.value.status == 404

    with statement(DB_URL) as cur:
        cur.execute(f"SELECT action FROM {prefix}user_events ORDER BY id")
        actions = [r["action"] for r in cur.fetchall()]
    assert actions.count("auto_admit") == 5 and "owner_seeded" in actions
    assert {"waitlisted", "removed", "approved", "restored"} <= set(actions)


@needs_db
def test_manual_adds_stop_at_max_users(prefix: str) -> None:
    store = users(prefix, auto=1, max_users=3)
    store.resolve("user_owner", None)
    store.resolve(uid(1), None)  # auto
    assert store.resolve(uid(2), None).status == "waiting"
    assert store.add(uid(2), None, "exit-test").status == "active"  # 3 of 3
    with pytest.raises(UserError) as full:
        store.add(uid(3), None, "exit-test")
    assert full.value.status == 409


@needs_db
def test_concurrent_first_sign_ins_do_not_over_admit(prefix: str) -> None:
    store = users(prefix, auto=3, max_users=10)
    results: list[str] = []
    errors: list[BaseException] = []

    def sign_in(n: int) -> None:
        try:
            results.append(store.resolve(uid(100 + n), None).status)
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=sign_in, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    assert not errors, errors
    assert sorted(results) == ["active"] * 3 + ["waiting"] * 5


# --- 3. isolation on the real stores -------------------------------------------------------------


@pytest.fixture(scope="module")
def two() -> Iterator[dict[str, Any]]:
    marker = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    folder = f"/_exit/phase5a/{marker}"
    word = f"isolation{uuid.uuid4().hex[:10]}"
    body = f"Exit test {marker}. Secret code {word}.\n".encode()
    state: dict[str, Any] = {"folder": folder, "word": word, "docs": {}}
    blobs = BlobStore(SETTINGS)
    for ws in (WS_A, WS_B):
        svc = UploadService(
            PostgresUploadDB(DB_URL),
            blobs,
            env=SETTINGS.app_env,
            workspace=ws,
            max_bytes=SETTINGS.upload_max_bytes,
        )
        result = svc.upload_bytes(f"{folder}/same.txt", body, "text/plain", "exit-test")
        # Same bytes, other workspace: a new file, never a reference to the other's bytes.
        assert result.outcome == "confirmed", (ws, result.outcome)
        state["docs"][ws] = result.doc_id
    yield state
    for ws, doc_id in state["docs"].items():
        try:
            Catalog(DB_URL, ws).set_deleted(doc_id, "exit-test", True)
        except Exception as exc:  # cleanup must not hide the real failure
            print(f"cleanup failed for {doc_id}: {type(exc).__name__}")


@needs_all
def test_catalog_is_private(two: dict[str, Any]) -> None:
    a, b = two["docs"][WS_A], two["docs"][WS_B]
    assert a != b
    scope = Scope(paths=[f"{two['folder']}/*"])
    for ws, mine, other in ((WS_A, a, b), (WS_B, b, a)):
        catalog = Catalog(DB_URL, ws)
        listed = [c.doc_id for c in catalog.list_files(scope, "path", 50, None, 4000, True).items]
        found = [
            c.doc_id
            for c in catalog.find_files("same", "fuzzy", "name", scope, 20, None, 4000).items
        ]
        assert listed == [mine] and found == [mine]
        assert catalog.get_file(other) is None
        with pytest.raises(FileNotFound):
            catalog.set_deleted(other, "exit-test", True)
        with pytest.raises(DownloadError) as nope:
            find_download(DB_URL, ws, other, None)
        assert nope.value.status == 404
    # The owner's workspace sees neither.
    assert Catalog(DB_URL, OWNER_WORKSPACE).get_file(a) is None


@needs_all
def test_read_and_search_are_private(two: dict[str, Any]) -> None:
    httpx.post(
        f"{WORKER_BASE_URL}/internal/jobs/wake",
        headers={"Authorization": f"Bearer {INTERNAL_API_TOKEN}"},
        timeout=150,
    )
    deadline = time.monotonic() + PARSE_TIMEOUT_S
    pending = dict(two["docs"])
    while pending and time.monotonic() < deadline:
        for ws, doc_id in list(pending.items()):
            detail = Catalog(DB_URL, ws).get_file(doc_id)
            assert detail is not None
            if detail.file.status in PARSED_OR_LATER | {"failed"}:
                assert detail.file.status in PARSED_OR_LATER, detail.versions[0].error
                del pending[ws]
        if pending:
            time.sleep(5)
    assert not pending, f"not parsed after {PARSE_TIMEOUT_S}s"

    for ws, other_ws in ((WS_A, WS_B), (WS_B, WS_A)):
        mine, other = two["docs"][ws], two["docs"][other_ws]
        reader = ParsedReader(DB_URL, ws)
        own = reader.read(Locator.parse(f"{mine}@1"), "doc", 0, 2000)
        assert own.blocks
        with pytest.raises(ReadError):
            reader.read(Locator.parse(f"{other}@1"), "doc", 0, 2000)
        hits = SearchService(DB_URL, None, None, ws).keyword(two["word"], "exact").hits
        assert {h.doc_id for h in hits} == {mine}, [h.doc_id for h in hits]
