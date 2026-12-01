"""Original-file downloads (D-042): a short-lived presigned GET link to the stored bytes in B2.

The link is a bearer capability: anyone holding it can download that one file version until it
expires (`DOWNLOAD_TTL_S`). It is never logged. Downloads are forced to `attachment` so HTML or
SVG never renders on the storage domain. Deleted files are refused (restore first); a version whose
bytes failed the hash check at stage 1 is refused. `verified` is true only when stage 1 checked
the bytes *and* the upload link has expired (no link is issued after confirmation, so the bytes
can no longer change); otherwise the agent gets `verified: false` and the SHA-256 to check.
A link cannot be revoked: it keeps working until it expires, even if the file is deleted.
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

from pydantic import BaseModel

from shared.blobstore import PRESIGN_TTL_S
from shared.db import statement

DOWNLOAD_TTL_S = 600
DEFAULT_MIME = "application/octet-stream"


class DownloadError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class DownloadTarget:
    doc_id: str
    version: int
    path: str
    name: str
    size_bytes: int
    sha256: str
    mime_type: str
    blob_key: str
    verified: bool


class DownloadLink(BaseModel):
    doc_id: str
    version: int
    path: str
    name: str
    size_bytes: int
    mime_type: str
    sha256: str
    verified: bool  # False: stage 1 has not checked the stored bytes against the SHA-256 yet
    url: str
    expires_in: int
    expires_at: datetime


def check_downloadable(
    row: dict[str, Any] | None, doc_id: str, version: int | None, now: datetime | None = None
) -> DownloadTarget:
    """The rules, separate from the query so they are unit-tested."""
    if row is None or row["status"] == "pending_upload":
        what = f"{doc_id}@{version}" if version is not None else doc_id
        raise DownloadError(404, f"no stored file {what}")
    if row["deleted"]:
        raise DownloadError(409, f"{doc_id} is deleted; restore_file it to download it")
    if row["status"] == "failed" and row["failed_stage"] == "metadata":
        raise DownloadError(
            409, "the stored bytes failed the integrity check; upload the file again"
        )
    return DownloadTarget(
        doc_id=row["doc_id"],
        version=row["version"],
        path=row["path"],
        name=row["name"],
        size_bytes=row["size_bytes"],
        sha256=row["sha256"],
        mime_type=row["mime_type"] or DEFAULT_MIME,
        blob_key=row["blob_key"],
        verified=row["status"] != "uploaded"
        and row["confirmed_at"] is not None
        and (now or datetime.now(UTC)) - row["confirmed_at"] > timedelta(seconds=PRESIGN_TTL_S),
    )


def find_download(
    database_url: str, workspace: str, doc_id: str, version: int | None
) -> DownloadTarget:
    with statement(database_url) as cur:
        cur.execute(
            """
            SELECT d.doc_id, v.version, d.path, d.name, d.deleted_at IS NOT NULL AS deleted,
                   v.status, v.failed_stage, v.size_bytes, v.sha256, v.blob_key,
                   coalesce(v.mime_detected, v.mime_declared) AS mime_type,
                   -- a copy's bytes are its source's: their upload link is what counts
                   coalesce(s.confirmed_at, v.confirmed_at) AS confirmed_at
            FROM documents d JOIN document_versions v
              ON v.doc_id = d.doc_id AND v.version = coalesce(%(version)s, d.latest_version)
            LEFT JOIN document_versions s
              ON s.doc_id = v.dedup_of_doc_id AND s.version = v.dedup_of_version
            WHERE d.workspace_id = %(ws)s AND d.doc_id = %(doc_id)s
            """,
            {"ws": workspace, "doc_id": doc_id, "version": version},
        )
        row = cur.fetchone()
    return check_downloadable(row, doc_id, version)


def content_disposition(name: str) -> str:
    """`attachment` with an ASCII fallback and the exact UTF-8 name (RFC 6266 / 5987)."""
    ascii_name = re.sub(r"[^A-Za-z0-9._ -]+", "_", name).strip() or "file"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name, safe='')}"


def make_link(
    presign_get: Any, target: DownloadTarget, now: datetime | None = None
) -> DownloadLink:
    """`presign_get(key, content_disposition, content_type, ttl)` -> URL."""
    url = presign_get(
        target.blob_key, content_disposition(target.name), target.mime_type, DOWNLOAD_TTL_S
    )
    issued = now or datetime.now(UTC)
    return DownloadLink(
        doc_id=target.doc_id,
        version=target.version,
        path=target.path,
        name=target.name,
        size_bytes=target.size_bytes,
        mime_type=target.mime_type,
        sha256=target.sha256,
        verified=target.verified,
        url=str(url),
        expires_in=DOWNLOAD_TTL_S,
        expires_at=issued + timedelta(seconds=DOWNLOAD_TTL_S),
    )
