"""Phase 4: monthly LlamaParse credit counter (D-036 budget guard).

Credits are reserved here before each LlamaParse call; stage 2 stops calling at 80 % of the
monthly allowance. Additive, plus a one-time re-queue: PDFs parsed before the fallback existed
that have blank pages go back to `metadata_extracted` with their `parse` job queued again, so
the fallback OCRs them (their deduplicated copies follow).

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-01
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE llamaparse_usage (
            month       date PRIMARY KEY,
            credits     integer NOT NULL DEFAULT 0 CHECK (credits >= 0),
            pages       integer NOT NULL DEFAULT 0 CHECK (pages >= 0),
            calls       integer NOT NULL DEFAULT 0 CHECK (calls >= 0),
            updated_at  timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        WITH todo AS (
            SELECT DISTINCT v.doc_id, v.version
            FROM document_versions v
            JOIN documents d ON d.doc_id = v.doc_id
            JOIN units u ON u.doc_id = v.doc_id AND u.version = v.version
            WHERE v.status = 'parsed' AND v.dedup_of_doc_id IS NULL AND d.deleted_at IS NULL
              AND u.kind = 'page' AND (u.meta ->> 'is_blank')::boolean
        ), versions AS (
            UPDATE document_versions v SET status = 'metadata_extracted', status_at = now()
            FROM todo
            WHERE ((v.doc_id = todo.doc_id AND v.version = todo.version)
                   OR (v.dedup_of_doc_id = todo.doc_id AND v.dedup_of_version = todo.version))
              AND v.status = 'parsed'
            RETURNING 1
        )
        UPDATE ingestion_jobs j
        SET status = 'queued', attempts = 0, run_after = now(), last_error = NULL,
            locked_by = NULL, locked_at = NULL, updated_at = now()
        FROM todo
        WHERE j.doc_id = todo.doc_id AND j.version = todo.version AND j.stage = 'parse'
          AND j.status IN ('done', 'failed')
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS llamaparse_usage")
