# ruff: noqa: S608 - only fixed table names (checked prefix) and columns are interpolated;
# every value is a bound parameter.
"""Who may use Deephold (D-043): the Neon `users` table, admission and the owner's admin actions.

- Every verified AuthKit sign-in is resolved to a row here. The owner (`OWNER_USER_ID`) owns
  workspace `default` (every file stored before D-043) and is always an active writer.
- The first `AUTO_ADMIT_LIMIT` other people ever to sign in are admitted automatically, each with
  a new private workspace. The limit counts every automatic admission ever made, so removing
  someone does not reopen it: after that, new sign-ins are `waiting` (signed in, no access) until
  the owner adds them. Active users, owner included, never exceed `MAX_USERS`.
- Removed users are never re-admitted automatically. Removal is soft: access only, data kept.
  `admitted_by` never changes after insert, so removing and restoring an automatically admitted
  user keeps counting against the automatic limit.
- Admission runs under a transaction-scoped advisory lock, so two first sign-ins at once cannot
  both take the last automatic seat.
- Rows are cached in-process for `CACHE_TTL_S`; admin changes clear the cache of this process, so
  a removal takes effect at once here and within `CACHE_TTL_S` in any other process.
- Every admission and admin change is written to `user_events`. Emails are never logged.
"""

import logging
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from shared.catalog import DEFAULT_WORKSPACE, STATEMENT_TIMEOUT_MS
from shared.db import transaction

log = logging.getLogger("users")

Role = Literal["writer", "reader"]
Status = Literal["active", "waiting", "removed"]

OWNER_WORKSPACE = DEFAULT_WORKSPACE
CACHE_TTL_S = 30.0
MAX_WAITING = 100  # beyond this, extra sign-ins are refused without storing a row
ADMISSION_LOCK = 0x5D_0043  # pg_advisory_xact_lock key for admission and admin changes
USER_ID_PATTERN = r"^user_[0-9A-Za-z]{10,40}$"


@dataclass(frozen=True)
class User:
    user_id: str
    workspace: str
    role: Role
    status: Status
    admitted_by: str
    email: str | None = None
    created_at: str | None = None
    last_seen_at: str | None = None


@dataclass(frozen=True)
class Seats:
    active: int
    waiting: int
    removed: int
    auto_admitted: int
    auto_admit_limit: int
    max_users: int


class UserError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class UserDirectory(Protocol):
    def resolve(self, user_id: str, email: str | None) -> User: ...


def admission(
    user_id: str, owner: str | None, seats: Seats
) -> Literal["owner", "auto", "waitlist", "refuse"]:
    """What happens to a first sign-in (no row yet). Pure, so the rule is unit-tested."""
    if owner and user_id == owner:
        return "owner"
    if seats.auto_admitted < seats.auto_admit_limit and seats.active < seats.max_users:
        return "auto"
    if seats.waiting >= MAX_WAITING:
        return "refuse"  # waitlist full: no row is stored
    return "waitlist"


def new_workspace_id() -> str:
    """Random, never derived from the WorkOS id (workspace ids appear in B2 keys and Qdrant)."""
    return f"w_{secrets.token_hex(6)}"


def _user(row: dict[str, Any]) -> User:
    return User(
        user_id=row["user_id"],
        workspace=row["workspace_id"],
        role=row["role"],
        status=row["status"],
        admitted_by=row["admitted_by"],
        email=row.get("email"),
        created_at=row["created_at"].isoformat() if row.get("created_at") else None,
        last_seen_at=row["last_seen_at"].isoformat() if row.get("last_seen_at") else None,
    )


_COLUMNS = "user_id, workspace_id, role, status, admitted_by, email, created_at, last_seen_at"


class PostgresUsers:
    def __init__(
        self,
        database_url: str,
        owner_user_id: str | None,
        auto_admit_limit: int,
        max_users: int,
        new_user_role: Role,
        clock: Callable[[], float] = time.monotonic,
        table_prefix: str = "",
    ) -> None:
        # Tests run the real SQL on scratch tables (`table_prefix`) in the dev database.
        if not re.fullmatch(r"[a-z0-9_]{0,30}", table_prefix):
            raise ValueError("invalid table prefix")
        self._users = f"{table_prefix}users"
        self._events = f"{table_prefix}user_events"
        self._url = database_url
        self.owner = owner_user_id or None
        self.auto_admit_limit = auto_admit_limit
        self.max_users = max_users
        self.new_user_role: Role = new_user_role
        self._clock = clock
        self._cache: dict[str, tuple[float, User]] = {}
        self._lock = threading.Lock()

    # --- cache -------------------------------------------------------------------------------

    def _cached(self, user_id: str) -> User | None:
        with self._lock:
            hit = self._cache.get(user_id)
            if hit is None or hit[0] < self._clock():
                return None
            return hit[1]

    def _remember(self, user: User) -> None:
        if user.status == "waiting" and user.created_at is None:
            return  # not stored (waitlist full): look it up again next time
        with self._lock:
            self._cache[user.user_id] = (self._clock() + CACHE_TTL_S, user)

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()

    # --- sign-in -----------------------------------------------------------------------------

    def resolve(self, user_id: str, email: str | None) -> User:
        """The caller's row, admitting them first if they are new (see module docstring)."""
        cached = self._cached(user_id)
        if cached is not None:
            return cached
        with transaction(self._url, STATEMENT_TIMEOUT_MS) as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM {self._users} WHERE user_id = %(id)s", {"id": user_id}
            )
            row = cur.fetchone()
            if row is not None:
                if user_id == self.owner and row["workspace_id"] != OWNER_WORKSPACE:
                    # OWNER_USER_ID changed or was unset at first sign-in: repair by hand
                    # (docs/runbooks/manage-users.md). Never move workspaces automatically.
                    log.error("owner row is not in workspace default")
                # At most one write a minute per user.
                cur.execute(
                    f"UPDATE {self._users} SET last_seen_at = now() WHERE user_id = %(id)s"
                    " AND (last_seen_at IS NULL OR last_seen_at < now() - interval '1 minute')",
                    {"id": user_id},
                )
                user = _user(row)
            else:
                user = self._admit(cur, user_id, email)
        self._remember(user)
        return user

    def _admit(self, cur: Any, user_id: str, email: str | None) -> User:
        cur.execute("SELECT pg_advisory_xact_lock(%(k)s)", {"k": ADMISSION_LOCK})
        cur.execute(f"SELECT {_COLUMNS} FROM {self._users} WHERE user_id = %(id)s", {"id": user_id})
        row = cur.fetchone()
        if row is not None:  # admitted by a concurrent request while we waited for the lock
            return _user(row)
        decision = admission(user_id, self.owner, self._seats(cur))
        if decision == "owner":
            return self._insert(
                cur, user_id, OWNER_WORKSPACE, "writer", "active", "seed", email, "owner_seeded"
            )
        if decision == "auto":
            return self._insert(
                cur,
                user_id,
                new_workspace_id(),
                self.new_user_role,
                "active",
                "auto",
                email,
                "auto_admit",
            )
        if decision == "refuse":
            log.warning("sign-in refused: waitlist full")
            return User(user_id, "", self.new_user_role, "waiting", "none")
        return self._insert(
            cur,
            user_id,
            new_workspace_id(),
            self.new_user_role,
            "waiting",
            "waitlist",
            email,
            "waitlisted",
        )

    def _insert(
        self,
        cur: Any,
        user_id: str,
        workspace: str,
        role: Role,
        status: Status,
        admitted_by: str,
        email: str | None,
        action: str,
        actor: str = "system",
    ) -> User:
        cur.execute(
            f"""
            INSERT INTO {self._users} (user_id, workspace_id, role, status, admitted_by, email)
            VALUES (%(id)s, %(ws)s, %(role)s, %(status)s, %(by)s, %(email)s)
            RETURNING {_COLUMNS}
            """,
            {
                "id": user_id,
                "ws": workspace,
                "role": role,
                "status": status,
                "by": admitted_by,
                "email": email,
            },
        )
        user = _user(cur.fetchone())
        self._event(cur, actor, user_id, action, {"role": role, "status": status})
        log.info(
            "user admitted" if status == "active" else "user waitlisted",
            extra={"fields": {"action": action}},
        )
        return user

    def _event(
        self, cur: Any, actor: str, user_id: str, action: str, detail: dict[str, Any]
    ) -> None:
        from psycopg.types.json import Jsonb

        cur.execute(
            f"INSERT INTO {self._events} (actor, user_id, action, detail)"
            " VALUES (%(actor)s, %(id)s, %(action)s, %(detail)s)",
            {"actor": actor, "id": user_id, "action": action, "detail": Jsonb(detail)},
        )

    def _seats(self, cur: Any) -> Seats:
        cur.execute(
            f"""
            SELECT count(*) FILTER (WHERE status = 'active') AS active,
                   count(*) FILTER (WHERE status = 'waiting') AS waiting,
                   count(*) FILTER (WHERE status = 'removed') AS removed,
                   count(*) FILTER (WHERE admitted_by = 'auto') AS auto
            FROM {self._users}
            """
        )
        r = cur.fetchone()
        return Seats(
            r["active"],
            r["waiting"],
            r["removed"],
            r["auto"],
            self.auto_admit_limit,
            self.max_users,
        )

    # --- admin (owner, via the internal token) -----------------------------------------------

    def list(self) -> tuple[list[User], Seats]:
        with transaction(self._url, STATEMENT_TIMEOUT_MS) as cur:
            cur.execute(f"SELECT {_COLUMNS} FROM {self._users} ORDER BY created_at")
            users = [_user(r) for r in cur.fetchall()]
            seats = self._seats(cur)
        return users, seats

    def add(self, user_id: str, role: Role | None, actor: str) -> User:
        """Give access: a new user, a waiting one (approve) or a removed one (restore)."""
        with transaction(self._url, STATEMENT_TIMEOUT_MS) as cur:
            cur.execute("SELECT pg_advisory_xact_lock(%(k)s)", {"k": ADMISSION_LOCK})
            cur.execute(
                f"SELECT {_COLUMNS} FROM {self._users} WHERE user_id = %(id)s FOR UPDATE",
                {"id": user_id},
            )
            row = cur.fetchone()
            if row is not None and row["status"] == "active":
                raise UserError(409, "this user already has access")
            if self._seats(cur).active >= self.max_users:
                raise UserError(409, f"all {self.max_users} seats are in use; remove someone first")
            if user_id == self.owner:
                role = "writer"
            if row is None:
                workspace = OWNER_WORKSPACE if user_id == self.owner else new_workspace_id()
                user = self._insert(
                    cur,
                    user_id,
                    workspace,
                    role or self.new_user_role,
                    "active",
                    "admin",
                    None,
                    "added",
                    actor,
                )
            else:
                user = self._update(
                    cur,
                    user_id,
                    actor,
                    "approved" if row["status"] == "waiting" else "restored",
                    status="active",
                    role=role or row["role"],
                )
        self.clear_cache()
        return user

    def set_role(self, user_id: str, role: Role, actor: str) -> User:
        if user_id == self.owner and role != "writer":
            raise UserError(409, "the owner is always a writer")
        with transaction(self._url, STATEMENT_TIMEOUT_MS) as cur:
            self._require(cur, user_id)
            user = self._update(cur, user_id, actor, "role_changed", role=role)
        self.clear_cache()
        return user

    def remove(self, user_id: str, actor: str) -> User:
        if user_id == self.owner:
            raise UserError(409, "the owner cannot be removed")
        with transaction(self._url, STATEMENT_TIMEOUT_MS) as cur:
            row = self._require(cur, user_id)
            if row["status"] == "removed":
                raise UserError(409, "this user is already removed")
            user = self._update(cur, user_id, actor, "removed", status="removed")
        self.clear_cache()
        return user

    def _require(self, cur: Any, user_id: str) -> dict[str, Any]:
        cur.execute(
            f"SELECT {_COLUMNS} FROM {self._users} WHERE user_id = %(id)s FOR UPDATE",
            {"id": user_id},
        )
        row: dict[str, Any] | None = cur.fetchone()
        if row is None:
            raise UserError(404, "no such user")
        return row

    def _update(
        self,
        cur: Any,
        user_id: str,
        actor: str,
        action: str,
        status: Status | None = None,
        role: Role | None = None,
    ) -> User:
        cur.execute(
            f"""
            UPDATE {self._users} SET status = coalesce(%(status)s, status),
                             role = coalesce(%(role)s, role),
                             updated_at = now()
            WHERE user_id = %(id)s
            RETURNING {_COLUMNS}
            """,
            {"id": user_id, "status": status, "role": role},
        )
        user = _user(cur.fetchone())
        self._event(cur, actor, user_id, action, {"role": user.role, "status": user.status})
        log.info("user changed", extra={"fields": {"action": action}})
        return user
