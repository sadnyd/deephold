"""Phase 5: `chunks` (no text; rebuilt from `blocks`), a trigram index on `blocks.text` for
exact / phrase / regex search, a query-embedding cache, and `chunk` jobs for every live version
already `parsed` (D-040). Additive only.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-01
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE chunks (
            chunk_id        text PRIMARY KEY,
            doc_id          text NOT NULL,
            version         integer NOT NULL,
            ord             integer NOT NULL CHECK (ord >= 1),
            unit_ord        integer NOT NULL,
            block_from      integer NOT NULL,
            block_to        integer NOT NULL,
            seq_from        integer NOT NULL,
            seq_to          integer NOT NULL,
            char_from       integer,        -- a piece of one long block: [char_from, char_to)
            char_to         integer,
            context_header  text NOT NULL,
            tokens          integer NOT NULL,
            text_hash       text NOT NULL,
            UNIQUE (doc_id, version, ord),
            FOREIGN KEY (doc_id, version, unit_ord) REFERENCES units (doc_id, version, ord)
                ON DELETE CASCADE,
            CHECK (block_from <= block_to AND seq_from <= seq_to)
        )
        """
    )
    op.execute("CREATE INDEX blocks_text_trgm_idx ON blocks USING gin (text gin_trgm_ops)")
    op.execute(
        """
        CREATE TABLE embedding_cache (
            model       text NOT NULL,
            dims        integer NOT NULL,
            input_type  text NOT NULL,
            text_sha256 text NOT NULL,
            vector      real[] NOT NULL,
            created_at  timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (model, dims, input_type, text_sha256)
        )
        """
    )
    op.execute(
        """
        INSERT INTO ingestion_jobs (doc_id, version, stage)
        SELECT v.doc_id, v.version, 'chunk'
        FROM document_versions v JOIN documents d ON d.doc_id = v.doc_id
        WHERE v.status = 'parsed' AND v.dedup_of_doc_id IS NULL AND d.deleted_at IS NULL
          AND v.version = d.latest_version
        ON CONFLICT (doc_id, version, stage) DO NOTHING
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM ingestion_jobs WHERE stage IN ('chunk', 'index')")
    op.execute("DROP TABLE IF EXISTS embedding_cache")
    op.execute("DROP INDEX IF EXISTS blocks_text_trgm_idx")
    op.execute("DROP TABLE IF EXISTS chunks")
