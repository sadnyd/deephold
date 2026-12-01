"""Neon connections: one small pool per database URL, per process, with few round trips.

Opening a Postgres connection to Neon costs a TCP + TLS handshake and authentication; the Phase 3
exit test measured 3-5 s per upload with a fresh connection per call. Pooled connections are
reused across requests and threads.

Round trips matter as much: from a client ~80 ms away, every wait for the server costs that much
(the exit test saw a steady ~1.5 s per upload with ~18 round trips). So:

- a pooled connection is tested before reuse only if it sat idle for more than `CHECK_AFTER_S`
  (Neon may drop idle connections while its compute sleeps); busy traffic skips the test;
- `transaction()` runs in pipeline mode: `BEGIN`, `SET LOCAL` and statements whose results are
  not read go out together with the next query that is read;
- `statement()` runs one statement in autocommit (one round trip; the statement is atomic).

Neon's pooled endpoint is PgBouncer in transaction mode: no prepared statements
(`prepare_threshold=None`) and nothing session-scoped (`SET LOCAL` only, inside a transaction).
"""

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

MAX_SIZE = 4
MAX_IDLE_S = 120.0
CHECK_AFTER_S = 20.0
CHECKOUT_TIMEOUT_S = 15.0

_pools: dict[str, Any] = {}
_last_used: dict[int, float] = {}
_lock = threading.Lock()


def _check_if_idle(conn: Any) -> None:
    """Pool `check`: test the connection only when it has been idle a while."""
    if time.monotonic() - _last_used.get(id(conn), 0.0) > CHECK_AFTER_S:
        from psycopg_pool import ConnectionPool

        ConnectionPool.check_connection(conn)


def _mark_returned(conn: Any) -> None:
    """Pool `reset`: remember when the connection went back to the pool."""
    _last_used[id(conn)] = time.monotonic()


def _pool(url: str) -> Any:
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    with _lock:
        pool = _pools.get(url)
        if pool is None:
            pool = ConnectionPool(
                url,
                min_size=0,
                max_size=MAX_SIZE,
                max_idle=MAX_IDLE_S,
                timeout=CHECKOUT_TIMEOUT_S,
                kwargs={"connect_timeout": 10, "prepare_threshold": None, "row_factory": dict_row},
                check=_check_if_idle,
                reset=_mark_returned,
                name="neon",
                open=True,
            )
            _pools[url] = pool
        return pool


@contextmanager
def transaction(url: str, statement_timeout_ms: int) -> Iterator[Any]:
    """A dict-row cursor inside one pipelined transaction on a pooled connection.

    Reading a result (`fetchone`, `fetchall`, `rowcount`) waits for the server; executing does
    not. Errors surface at the next read or at commit.
    """
    with (
        _pool(url).connection() as conn,
        conn.pipeline(),
        conn.transaction(),
        conn.cursor() as cur,
    ):
        cur.execute(f"SET LOCAL statement_timeout = {int(statement_timeout_ms)}")
        yield cur


@contextmanager
def statement(url: str) -> Iterator[Any]:
    """A dict-row cursor in autocommit mode: each statement is its own transaction (one round
    trip). For single, bounded, atomic statements."""
    with _pool(url).connection() as conn:
        conn.autocommit = True
        try:
            with conn.cursor() as cur:
                yield cur
        finally:
            conn.autocommit = False


def close_all() -> None:
    """Close every pool (tests and shutdown)."""
    with _lock:
        for pool in _pools.values():
            pool.close()
        _pools.clear()
        _last_used.clear()
