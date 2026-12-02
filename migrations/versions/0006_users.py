"""Mid-phase 5a: `users` (who may use Deephold, their role and private workspace) and
`user_events` (append-only audit of admissions and admin changes). Replaces the D-021 env
allowlist (D-043). Additive only: existing files stay in workspace `default`, which belongs to the
owner (`OWNER_USER_ID`), whose row is created on their first sign-in.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-02
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE users (
            user_id         text PRIMARY KEY,
            workspace_id    text NOT NULL UNIQUE,
            role            text NOT NULL CHECK (role IN ('writer', 'reader')),
            status          text NOT NULL CHECK (status IN ('active', 'waiting', 'removed')),
            admitted_by     text NOT NULL,
            email           text,
            created_at      timestamptz NOT NULL DEFAULT now(),
            updated_at      timestamptz NOT NULL DEFAULT now(),
            last_seen_at    timestamptz
        )
        """
    )
    op.execute("CREATE INDEX users_status_idx ON users (status)")
    op.execute(
        """
        CREATE TABLE user_events (
            id              bigserial PRIMARY KEY,
            at              timestamptz NOT NULL DEFAULT now(),
            actor           text NOT NULL,
            user_id         text NOT NULL,
            action          text NOT NULL,
            detail          jsonb NOT NULL DEFAULT '{}'::jsonb
        )
        """
    )
    op.execute("CREATE INDEX user_events_user_idx ON user_events (user_id, at)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS user_events")
    op.execute("DROP TABLE IF EXISTS users")
