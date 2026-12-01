"""Alembic environment: reads DATABASE_URL (Neon dev branch) via shared.config.

If DATABASE_URL is not set, migrations are skipped with a warning so the worker can still start
and report "alembic not run" in /health/deep.
"""

import logging

from alembic import context
from sqlalchemy import create_engine, pool

from shared.config import Settings

log = logging.getLogger("alembic.env")


def _url() -> str | None:
    secret = Settings().database_url
    if secret is None:
        return None
    url = secret.get_secret_value()
    # Use the psycopg 3 driver.
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix) :]
    return url


def run_migrations_offline(url: str) -> None:
    context.configure(url=url, target_metadata=None, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online(url: str) -> None:
    # NullPool + no prepared statements: Neon's pooled endpoint is PgBouncer.
    engine = create_engine(
        url,
        poolclass=pool.NullPool,
        connect_args={"prepare_threshold": None, "connect_timeout": 10},
    )
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=None)
        with context.begin_transaction():
            context.run_migrations()


url = _url()
if url is None:
    log.warning("DATABASE_URL not set; skipping migrations")
elif context.is_offline_mode():
    run_migrations_offline(url)
else:
    run_migrations_online(url)
