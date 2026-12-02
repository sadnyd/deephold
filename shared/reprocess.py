"""Reprocess: re-run the pipeline for one version from a given stage (design.md "A reprocess
endpoint re-runs from that stage"; D-036).

The version goes back to the status before that stage and the stage's job is queued again
(attempts reset). Later stages follow on their own as each stage queues the next. Refused for
deleted files, deduplicated copies (reprocess the source; copies follow it), versions whose
bytes were never confirmed, and while a job for the version is running.
"""

from typing import Literal

from pydantic import BaseModel, Field

from shared.db import transaction
from shared.uploads import METADATA_STAGE

PARSE_STAGE = "parse"
CHUNK_STAGE = "chunk"
INDEX_STAGE = "index"
# The status a version must be at for a stage to run (and to apply its result). Until tagging
# exists (Phase 6) chunking follows parsing directly (D-040).
STAGE_FROM = {
    METADATA_STAGE: "uploaded",
    PARSE_STAGE: "metadata_extracted",
    CHUNK_STAGE: "parsed",
    INDEX_STAGE: "chunked",
}
STAGE_TO = {
    METADATA_STAGE: "metadata_extracted",
    PARSE_STAGE: "parsed",
    CHUNK_STAGE: "chunked",
    INDEX_STAGE: "indexed",
}
NEXT_STAGE = {METADATA_STAGE: PARSE_STAGE, PARSE_STAGE: CHUNK_STAGE, CHUNK_STAGE: INDEX_STAGE}
STAGE_ORDER = [METADATA_STAGE, PARSE_STAGE, CHUNK_STAGE, INDEX_STAGE]
# Statuses from which each stage may be re-run: the stage before it must have finished.
_DONE_BEFORE = {
    METADATA_STAGE: {"uploaded", "metadata_extracted", "parsed", "tagged", "chunked", "indexed"},
    PARSE_STAGE: {"metadata_extracted", "parsed", "tagged", "chunked", "indexed"},
    CHUNK_STAGE: {"parsed", "tagged", "chunked", "indexed"},
    INDEX_STAGE: {"chunked", "indexed"},
}

Stage = Literal["metadata", "parse", "chunk", "index"]


class ReprocessError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class ReprocessRequest(BaseModel):
    doc_id: str = Field(pattern=r"^d_[0-9a-f]{16}$")
    version: int | None = Field(default=None, ge=1, le=2**31 - 1)  # latest when omitted
    from_stage: Stage = "parse"
    # The owner's workspace unless given (D-043); a doc in another workspace is "not found".
    workspace: str = Field(default="default", pattern=r"^(default|w_[0-9a-f]{12})$")


class ReprocessResult(BaseModel):
    doc_id: str
    version: int
    from_stage: Stage
    status: str
    copies: int  # deduplicated copies reset with it


def reprocess(database_url: str, workspace: str, req: ReprocessRequest) -> ReprocessResult:
    with transaction(database_url, 10000) as cur:
        cur.execute(
            """
            SELECT d.doc_id, v.version, v.status, v.failed_stage, d.deleted_at,
                   v.dedup_of_doc_id, v.dedup_of_version
            FROM documents d JOIN document_versions v
              ON v.doc_id = d.doc_id AND v.version = coalesce(%(version)s, d.latest_version)
            WHERE d.workspace_id = %(ws)s AND d.doc_id = %(doc_id)s
            FOR UPDATE OF v
            """,
            {"ws": workspace, "doc_id": req.doc_id, "version": req.version},
        )
        row = cur.fetchone()
        if row is None:
            raise ReprocessError(404, "no such file or version")
        if row["deleted_at"] is not None:
            raise ReprocessError(409, "the file is deleted; restore it first")
        if row["dedup_of_doc_id"] is not None:
            raise ReprocessError(
                409,
                f"this version is a copy of {row['dedup_of_doc_id']}@{row['dedup_of_version']};"
                " reprocess that one (its copies follow it)",
            )
        status, stage = row["status"], req.from_stage
        failed_before = (
            status == "failed"
            and row["failed_stage"] in STAGE_ORDER
            and STAGE_ORDER.index(row["failed_stage"]) < STAGE_ORDER.index(stage)
        )
        if (status != "failed" and status not in _DONE_BEFORE[stage]) or failed_before:
            raise ReprocessError(
                409, f"cannot re-run {stage} from status {status}; an earlier stage must finish"
            )
        key = {"doc_id": row["doc_id"], "version": row["version"]}
        cur.execute(
            "SELECT 1 FROM ingestion_jobs WHERE doc_id = %(doc_id)s AND version = %(version)s"
            " AND status = 'running' LIMIT 1",
            key,
        )
        if cur.fetchone() is not None:
            raise ReprocessError(409, "a job for this version is running; try again shortly")
        cur.execute(
            """
            UPDATE document_versions
            SET status = %(to)s, failed_stage = NULL, error = NULL, status_at = now()
            WHERE (doc_id = %(doc_id)s AND version = %(version)s)
               OR (dedup_of_doc_id = %(doc_id)s AND dedup_of_version = %(version)s)
            """,
            {**key, "to": STAGE_FROM[stage]},
        )
        copies = max(cur.rowcount - 1, 0)
        cur.execute(
            """
            INSERT INTO ingestion_jobs (doc_id, version, stage)
            VALUES (%(doc_id)s, %(version)s, %(stage)s)
            ON CONFLICT (doc_id, version, stage) DO UPDATE
            SET status = 'queued', attempts = 0, run_after = now(), last_error = NULL,
                locked_by = NULL, locked_at = NULL, updated_at = now()
            WHERE ingestion_jobs.status <> 'running'
            RETURNING 1
            """,
            {**key, "stage": stage},
        )
        if cur.fetchone() is None:  # claimed since the check above: undo everything
            raise ReprocessError(409, "a job for this version is running; try again shortly")
    return ReprocessResult(
        doc_id=row["doc_id"],
        version=row["version"],
        from_stage=stage,
        status=STAGE_FROM[stage],
        copies=copies,
    )
