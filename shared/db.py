"""Neon connections: one small pool per database URL, per process.

Opening a Postgres connection to Neon costs a TCP + TLS handshake and authentication (hundreds of
milliseconds from Render or CI); the Phase 3 exit test measured 3-5 s per upload with a fresh
connection per call. Pooled connections are reused across requests and threads.

Neon's pooled endpoint is PgBouncer in transaction mode, so: no prepared statements
(`prepare_threshold=None`) and nothing session-scoped outside a transaction (`SET LOCAL` only).
Idle connections are closed after `MAX_IDLE_S` and checked before reuse, because Neon may drop
them while the compute sleeps.
"""

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

MAX_SIZE = 4
MAX_IDLE_S = 120.0
CHECKOUT_TIMEOUT_S = 15.0

_pools: dict[str, Any] = {}
_lock = threading.Lock()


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
                check=ConnectionPool.check_connection,
                name="neon",
                open=True,
            )
            _pools[url] = pool
        return pool


@contextmanager
def transaction(url: str, statement_timeout_ms: int) -> Iterator[Any]:
    """A dict-row cursor inside one transaction on a pooled connection."""
    with _pool(url).connection() as conn, conn.transaction(), conn.cursor() as cur:
        cur.execute(f"SET LOCAL statement_timeout = {int(statement_timeout_ms)}")
        yield cur


def close_all() -> None:
    """Close every pool (tests and shutdown)."""
    with _lock:
        for pool in _pools.values():
            pool.close()
        _pools.clear()
