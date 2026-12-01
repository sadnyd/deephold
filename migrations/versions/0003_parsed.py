"""Phase 4: `units` and `blocks` hold parsed text with locators (D-036).

Additive only. Also queues a `parse` job for every live version already at `metadata_extracted`
(files uploaded before Phase 4), so they are parsed once the worker runs this revision.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-01
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE units (
            doc_id          text NOT NULL,
            version         integer NOT NULL,
            ord             integer NOT NULL CHECK (ord >= 1),
            unit_id         text NOT NULL,
            kind            text NOT NULL CHECK (kind IN ('page', 'slide', 'sheet', 'section')),
            title           text,
            section_label   text,
            block_count     integer NOT NULL,
            char_count      integer NOT NULL,
            token_estimate  integer NOT NULL,
            parser          text NOT NULL,
            ocr             boolean NOT NULL DEFAULT false,
            meta            jsonb NOT NULL DEFAULT '{}'::jsonb,
            PRIMARY KEY (doc_id, version, ord),
            UNIQUE (doc_id, version, unit_id),
            FOREIGN KEY (doc_id, version) REFERENCES document_versions (doc_id, version)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE blocks (
            doc_id          text NOT NULL,
            version         integer NOT NULL,
            unit_ord        integer NOT NULL,
            block_no        integer NOT NULL CHECK (block_no >= 1),
            seq             integer NOT NULL CHECK (seq >= 1),
            kind            text NOT NULL CHECK (kind IN
                                ('heading', 'paragraph', 'list_item', 'table', 'notes',
                                 'caption', 'code')),
            level           smallint,
            section_seq     integer,
            section_label   text,
            text            text NOT NULL,
            cells           jsonb,
            token_estimate  integer NOT NULL,
            PRIMARY KEY (doc_id, version, unit_ord, block_no),
            UNIQUE (doc_id, version, seq),
            FOREIGN KEY (doc_id, version, unit_ord) REFERENCES units (doc_id, version, ord)
                ON DELETE CASCADE
        )
        """
    )
    op.execute(
        """
        INSERT INTO ingestion_jobs (doc_id, version, stage)
        SELECT v.doc_id, v.version, 'parse'
        FROM document_versions v JOIN documents d ON d.doc_id = v.doc_id
        WHERE v.status = 'metadata_extracted' AND v.dedup_of_doc_id IS NULL
          AND d.deleted_at IS NULL
        ON CONFLICT (doc_id, version, stage) DO NOTHING
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM ingestion_jobs WHERE stage = 'parse'")
    op.execute("DROP TABLE IF EXISTS blocks")
    op.execute("DROP TABLE IF EXISTS units")
