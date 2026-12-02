"""Owner's user admin (D-043): `/internal/users`, guarded by the internal token.

The owner adds, approves, restores, re-roles and removes users from `scripts/users.py` or the
`manage-users` GitHub workflow; no OAuth admin role exists yet (an admin page is parked). Changes
clear this process's user cache at once; other processes pick them up within the cache TTL.
"""

import logging
from collections.abc import Callable
from dataclasses import asdict
from typing import Annotated, Any

import anyio
from fastapi import APIRouter, Depends, Path
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from shared.users import USER_ID_PATTERN, PostgresUsers, Role, UserError

log = logging.getLogger("api.users")

UserIdPath = Annotated[str, Path(pattern=USER_ID_PATTERN)]
ACTOR = "internal"


class AddUser(BaseModel):
    role: Role | None = None


class SetRole(BaseModel):
    role: Role


def users_router(users: PostgresUsers | None, require_token: Callable[..., None]) -> APIRouter:
    router = APIRouter(
        prefix="/internal/users", tags=["internal"], dependencies=[Depends(require_token)]
    )

    async def run(fn: Callable[[PostgresUsers], Any]) -> Any:
        if users is None:
            return JSONResponse({"error": "user directory not configured"}, status_code=503)
        store = users
        try:
            return await anyio.to_thread.run_sync(lambda: fn(store))
        except UserError as exc:
            return JSONResponse({"error": exc.message}, status_code=exc.status)
        except Exception as exc:
            log.error("user admin failed", extra={"fields": {"error": type(exc).__name__}})
            return JSONResponse({"error": "user directory unavailable"}, status_code=503)

    @router.get("")
    async def list_users() -> Any:
        """Every user (active, waiting, removed) and the seat counts."""

        def go(store: PostgresUsers) -> dict[str, Any]:
            rows, seats = store.list()
            return {"seats": asdict(seats), "users": [asdict(u) for u in rows]}

        return await run(go)

    @router.post("/{user_id}")
    async def add_user(user_id: UserIdPath, body: AddUser | None = None) -> Any:
        """Give access: add a new user, approve a waiting one or restore a removed one."""
        role = body.role if body else None
        return await run(lambda s: asdict(s.add(user_id, role, ACTOR)))

    @router.patch("/{user_id}")
    async def set_role(user_id: UserIdPath, body: SetRole) -> Any:
        return await run(lambda s: asdict(s.set_role(user_id, body.role, ACTOR)))

    @router.delete("/{user_id}")
    async def remove_user(user_id: UserIdPath) -> Any:
        """Remove access (soft): the user's files stay; restore with POST."""
        return await run(lambda s: asdict(s.remove(user_id, ACTOR)))

    return router
