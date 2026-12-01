"""Phase 3 catalog: documents, document_versions, ingestion_jobs; pg_trgm for filename search.

Additive only. Status values follow design.md ("Upload and async ingestion pipeline"):
`pending_upload` (URL issued, bytes not confirmed) is the one addition, needed because uploads go
straight to B2 through a presigned PUT (D-027).

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-01
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

VERSION_STATUSES = (
    "pending_upload",
    "uploaded",
    "metadata_extracted",
    "parsed",
    "tagged",
    "chunked",
    "indexed",
    "failed",
)
JOB_STATUSES = ("queued", "running", "done", "failed")


def _in(values: Sequence[str]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    # One row per logical file (a path in a workspace). Versions hang off it.
    op.execute(
        """
        CREATE TABLE documents (
            doc_id          text PRIMARY KEY,
            workspace_id    text NOT NULL DEFAULT 'default',
            path            text NOT NULL CHECK (path LIKE '/%'),
            name            text NOT NULL,
            name_norm       text NOT NULL,
            latest_version  integer NOT NULL DEFAULT 0,
            created_by      text NOT NULL,
            created_at      timestamptz NOT NULL DEFAULT now(),
            updated_at      timestamptz NOT NULL DEFAULT now(),
            deleted_at      timestamptz,
            deleted_by      text
        )
        """
    )
    # A live path is unique per workspace; soft-deleted rows keep their path for restore.
    op.execute(
        "CREATE UNIQUE INDEX documents_live_path_uq ON documents (workspace_id, path) "
        "WHERE deleted_at IS NULL"
    )
    op.execute(
        "CREATE INDEX documents_path_prefix_idx ON documents (workspace_id, path text_pattern_ops)"
    )
    op.execute(
        "CREATE INDEX documents_name_trgm_idx ON documents USING gin (name_norm gin_trgm_ops)"
    )
    op.execute("CREATE INDEX documents_path_trgm_idx ON documents USING gin (path gin_trgm_ops)")

    op.execute(
        f"""
        CREATE TABLE document_versions (
            doc_id          text NOT NULL REFERENCES documents (doc_id),
            version         integer NOT NULL CHECK (version >= 1),
            sha256          char(64) NOT NULL CHECK (sha256 ~ '^[0-9a-f]{{64}}$'),
            size_bytes      bigint NOT NULL CHECK (size_bytes >= 0),
            mime_declared   text,
            mime_detected   text,
            blob_key        text NOT NULL,
            dedup_of_doc_id text,
            dedup_of_version integer,
            status          text NOT NULL CHECK (status IN ({_in(VERSION_STATUSES)})),
            failed_stage    text,
            error           text,
            file_meta       jsonb NOT NULL DEFAULT '{{}}'::jsonb,
            uploaded_by     text NOT NULL,
            uploaded_at     timestamptz NOT NULL DEFAULT now(),
            confirmed_at    timestamptz,
            status_at       timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (doc_id, version),
            FOREIGN KEY (dedup_of_doc_id, dedup_of_version)
                REFERENCES document_versions (doc_id, version)
        )
        """
    )
    op.execute("CREATE INDEX document_versions_sha256_idx ON document_versions (sha256)")
    op.execute("CREATE INDEX document_versions_status_idx ON document_versions (status)")

    # Jobs are keyed by (doc_id, version, stage): enqueuing twice is a no-op (idempotent stages).
    op.execute(
        f"""
        CREATE TABLE ingestion_jobs (
            job_id        bigserial PRIMARY KEY,
            doc_id        text NOT NULL,
            version       integer NOT NULL,
            stage         text NOT NULL,
            status        text NOT NULL DEFAULT 'queued'
                          CHECK (status IN ({_in(JOB_STATUSES)})),
            attempts      integer NOT NULL DEFAULT 0,
            max_attempts  integer NOT NULL DEFAULT 3,
            run_after     timestamptz NOT NULL DEFAULT now(),
            locked_by     text,
            locked_at     timestamptz,
            last_error    text,
            created_at    timestamptz NOT NULL DEFAULT now(),
            updated_at    timestamptz NOT NULL DEFAULT now(),
            UNIQUE (doc_id, version, stage),
            FOREIGN KEY (doc_id, version) REFERENCES document_versions (doc_id, version)
        )
        """
    )
    op.execute(
        "CREATE INDEX ingestion_jobs_claim_idx ON ingestion_jobs (run_after) "
        "WHERE status = 'queued'"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS ingestion_jobs")
    op.execute("DROP TABLE IF EXISTS document_versions")
    op.execute("DROP TABLE IF EXISTS documents")
    # pg_trgm is left installed: other objects may use it.
