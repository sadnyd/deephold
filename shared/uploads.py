"""Upload flow (Phase 3): begin → client PUTs to B2 → confirm → stage 1 job.

design.md "Synchronous upload path", amended by D-027 (the client sends the SHA-256):

1. `begin`: validate the path; lock or create the document at that path.
   - Same path whose latest version already has this hash → nothing to do (idempotent).
   - Same hash and size already stored in the workspace → a new version that references the
     existing bytes (`dedup_of_*`), copying its status and file metadata; no upload.
   - Otherwise → a `pending_upload` version and a presigned PUT URL.
2. `confirm`: the object must exist in B2 with the declared size; the version becomes `uploaded`,
   becomes the document's latest, and a stage 1 (`metadata`) job is queued. Repeat calls are no-ops.

Stage 1 re-hashes the stored bytes and fails the version on a mismatch (D-027).
"""

import re
import secrets
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Protocol

from pydantic import BaseModel, Field, StringConstraints

from shared.blobstore import PresignedPut, raw_key
from shared.db import statement, transaction
from shared.scope import normalize_name

METADATA_STAGE = "metadata"
MAX_PATH_LEN = 1024
MAX_SEGMENT_LEN = 255
DEFAULT_MIME = "application/octet-stream"

Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-fA-F]{64}$")]
MimeType = Annotated[
    str, StringConstraints(max_length=200, pattern=r"^[\w.+-]+/[\w.+-]+(;[ \w.+=-]*)*$")
]


class UploadError(Exception):
    """Caller-facing error with an HTTP status."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class BeginUpload(BaseModel):
    path: Annotated[str, Field(min_length=2, max_length=MAX_PATH_LEN)]
    size_bytes: Annotated[int, Field(ge=0)]
    sha256: Sha256
    mime_type: MimeType | None = None


class UploadTicket(BaseModel):
    method: Literal["PUT"] = "PUT"
    url: str
    headers: dict[str, str]
    expires_in: int


class UploadResult(BaseModel):
    doc_id: str
    version: int
    path: str
    status: str
    outcome: Literal["upload_required", "duplicate", "unchanged", "confirmed"]
    duplicate_of: str | None = None
    upload: UploadTicket | None = None


def validate_path(path: str) -> str:
    """Normalised absolute file path, or UploadError(400).

    Rules: starts with `/`; no empty, `.` or `..` segments; no backslashes or control characters;
    not a folder (no trailing `/`); each segment ≤ 255 characters.
    """
    path = unicodedata.normalize("NFC", path.strip())
    if not path.startswith("/") or path.endswith("/"):
        raise UploadError(400, "path must start with '/' and name a file, e.g. /finance/q1.pdf")
    if "\\" in path or re.search(r"[\x00-\x1f\x7f]", path):
        raise UploadError(400, "path must not contain backslashes or control characters")
    segments = path[1:].split("/")
    if any(s in {"", ".", ".."} for s in segments):
        raise UploadError(400, "path must not contain empty, '.' or '..' segments")
    if any(len(s) > MAX_SEGMENT_LEN for s in segments) or len(path) > MAX_PATH_LEN:
        raise UploadError(400, "path or one of its segments is too long")
    return path


def new_doc_id() -> str:
    return "d_" + secrets.token_hex(8)


@dataclass(frozen=True)
class Reserved:
    """What `begin` decided inside its transaction."""

    doc_id: str
    version: int
    status: str
    outcome: Literal["upload_required", "duplicate", "unchanged"]
    blob_key: str | None = None
    duplicate_of: str | None = None


@dataclass(frozen=True)
class PendingVersion:
    doc_id: str
    version: int
    path: str
    status: str
    size_bytes: int
    blob_key: str


class UploadDB(Protocol):
    def begin(
        self,
        *,
        workspace: str,
        path: str,
        sha256: str,
        size_bytes: int,
        mime_type: str,
        actor: str,
        key_for: Callable[[str, int], str],
    ) -> Reserved: ...

    def get_version(self, workspace: str, doc_id: str, version: int) -> PendingVersion | None: ...

    def mark_uploaded(self, doc_id: str, version: int) -> str: ...


class BlobPort(Protocol):
    def presign_put(self, key: str, content_type: str, size: int) -> PresignedPut: ...

    def head_size(self, key: str) -> int | None: ...

    def put(self, key: str, body: bytes, content_type: str) -> None: ...


class UploadService:
    def __init__(
        self,
        db: UploadDB,
        blobs: BlobPort,
        *,
        env: str,
        workspace: str,
        max_bytes: int,
        wake_worker: Callable[[], None] = lambda: None,
    ) -> None:
        self.db, self.blobs = db, blobs
        self.env, self.workspace, self.max_bytes = env, workspace, max_bytes
        self.wake_worker = wake_worker

    def begin(self, req: BeginUpload, actor: str) -> UploadResult:
        path = validate_path(req.path)
        if req.size_bytes > self.max_bytes:
            raise UploadError(413, f"file is larger than the {self.max_bytes} byte limit")
        mime = req.mime_type or DEFAULT_MIME
        name = path.rsplit("/", 1)[1]
        reserved = self.db.begin(
            workspace=self.workspace,
            path=path,
            sha256=req.sha256.lower(),
            size_bytes=req.size_bytes,
            mime_type=mime,
            actor=actor,
            key_for=lambda doc_id, v: raw_key(self.env, self.workspace, doc_id, v, name),
        )
        ticket = None
        if reserved.outcome == "upload_required":
            assert reserved.blob_key is not None
            p = self.blobs.presign_put(reserved.blob_key, mime, req.size_bytes)
            ticket = UploadTicket(url=p.url, headers=p.headers, expires_in=p.expires_in)
        return UploadResult(
            doc_id=reserved.doc_id,
            version=reserved.version,
            path=path,
            status=reserved.status,
            outcome=reserved.outcome,
            duplicate_of=reserved.duplicate_of,
            upload=ticket,
        )

    def confirm(self, doc_id: str, version: int) -> UploadResult:
        pending = self.db.get_version(self.workspace, doc_id, version)
        if pending is None:
            raise UploadError(404, "no such upload")
        if pending.status == "pending_upload":
            stored = self.blobs.head_size(pending.blob_key)
            if stored is None:
                raise UploadError(409, "the file has not been uploaded to the URL yet")
            if stored != pending.size_bytes:
                raise UploadError(
                    409, f"uploaded size {stored} does not match declared {pending.size_bytes}"
                )
            status = self.db.mark_uploaded(doc_id, version)
            self.wake_worker()
        else:
            status = pending.status
        return UploadResult(
            doc_id=doc_id, version=version, path=pending.path, status=status, outcome="confirmed"
        )

    def upload_bytes(
        self, path: str, body: bytes, mime_type: str | None, actor: str
    ) -> UploadResult:
        """Begin, store and confirm in one call (MCP `upload_file`, D-028)."""
        import hashlib

        req = BeginUpload(
            path=path,
            size_bytes=len(body),
            sha256=hashlib.sha256(body).hexdigest(),
            mime_type=mime_type,
        )
        started = self.begin(req, actor)
        if started.outcome != "upload_required":
            return started
        pending = self.db.get_version(self.workspace, started.doc_id, started.version)
        assert pending is not None
        self.blobs.put(pending.blob_key, body, req.mime_type or DEFAULT_MIME)
        return self.confirm(started.doc_id, started.version)


# --- Postgres -----------------------------------------------------------------------------------


class PostgresUploadDB:
    """`UploadDB` on Neon, written for few round trips (see `shared/db.py`).

    `begin` is one pipelined transaction: create-if-missing, lock and look up go out together
    (one round trip), the inserts go with the commit (a second). `get_version` and
    `mark_uploaded` are single autocommit statements (one round trip each).
    """

    def __init__(self, database_url: str) -> None:
        self._url = database_url

    @contextmanager
    def _tx(self) -> Iterator[Any]:
        with transaction(self._url, 5000) as cur:
            yield cur

    def begin(
        self,
        *,
        workspace: str,
        path: str,
        sha256: str,
        size_bytes: int,
        mime_type: str,
        actor: str,
        key_for: Callable[[str, int], str],
    ) -> Reserved:
        name = path.rsplit("/", 1)[1]
        params = {
            "new_doc_id": new_doc_id(),
            "ws": workspace,
            "path": path,
            "name": name,
            "norm": normalize_name(name),
            "actor": actor,
            "sha": sha256,
            "size": size_bytes,
        }
        with self._tx() as cur:
            # 1. Create the document at this path if there is none.
            cur.execute(
                """
                INSERT INTO documents (doc_id, workspace_id, path, name, name_norm, created_by)
                VALUES (%(new_doc_id)s, %(ws)s, %(path)s, %(name)s, %(norm)s, %(actor)s)
                ON CONFLICT (workspace_id, path) WHERE deleted_at IS NULL DO NOTHING
                """,
                params,
            )
            # 2. Lock it, so concurrent uploads to one path get consecutive version numbers.
            cur.execute(
                "SELECT 1 FROM documents WHERE workspace_id = %(ws)s AND path = %(path)s"
                " AND deleted_at IS NULL FOR UPDATE",
                params,
            )
            # 3. Everything the decision needs, read after the lock (a new snapshot per
            #    statement under READ COMMITTED): latest version, a pending retry, the next
            #    version number and a stored copy of the same bytes.
            cur.execute(
                """
                SELECT d.doc_id, d.latest_version, v.sha256 AS latest_sha,
                       v.status AS latest_status,
                       (SELECT coalesce(max(version), 0) + 1 FROM document_versions
                         WHERE doc_id = d.doc_id) AS next_version,
                       r.version AS retry_version, r.blob_key AS retry_key,
                       s.doc_id AS src_doc, s.version AS src_version, s.blob_key AS src_key,
                       s.status AS src_status, s.mime_detected AS src_mime,
                       s.file_meta AS src_meta
                FROM documents d
                LEFT JOIN document_versions v
                       ON v.doc_id = d.doc_id AND v.version = d.latest_version
                LEFT JOIN LATERAL (
                    SELECT version, blob_key FROM document_versions
                    WHERE doc_id = d.doc_id AND sha256 = %(sha)s AND size_bytes = %(size)s
                      AND status = 'pending_upload'
                    ORDER BY version DESC LIMIT 1
                ) r ON true
                LEFT JOIN LATERAL (
                    SELECT v2.doc_id, v2.version, v2.blob_key, v2.status, v2.mime_detected,
                           v2.file_meta
                    FROM document_versions v2 JOIN documents d2 ON d2.doc_id = v2.doc_id
                    WHERE d2.workspace_id = %(ws)s AND v2.sha256 = %(sha)s
                      AND v2.size_bytes = %(size)s
                      -- only bytes stage 1 has hash-checked (an `uploaded` source may not
                      -- hold the bytes its uploader declared)
                      AND v2.status NOT IN ('pending_upload', 'uploaded', 'failed')
                      AND v2.dedup_of_doc_id IS NULL
                    ORDER BY v2.confirmed_at LIMIT 1
                ) s ON true
                WHERE d.workspace_id = %(ws)s AND d.path = %(path)s AND d.deleted_at IS NULL
                """,
                params,
            )
            row = cur.fetchone()
            doc_id: str = row["doc_id"]

            # A failed latest version is not "unchanged": the same bytes may be uploaded again.
            if (
                row["latest_version"] > 0
                and row["latest_sha"] == sha256
                and row["latest_status"] != "failed"
            ):
                return Reserved(doc_id, row["latest_version"], row["latest_status"], "unchanged")
            if row["retry_version"] is not None:
                # A retry before the PUT: hand out a fresh URL for the same pending version.
                return Reserved(
                    doc_id,
                    row["retry_version"],
                    "pending_upload",
                    "upload_required",
                    row["retry_key"],
                )

            version: int = row["next_version"]
            common = {
                "doc_id": doc_id,
                "version": version,
                "sha": sha256,
                "size": size_bytes,
                "mime": mime_type,
                "actor": actor,
            }
            if row["src_doc"] is not None:
                # Same bytes already stored and processed in this workspace: reference them.
                cur.execute(
                    """
                    INSERT INTO document_versions
                        (doc_id, version, sha256, size_bytes, mime_declared, mime_detected,
                         blob_key, dedup_of_doc_id, dedup_of_version, status, file_meta,
                         uploaded_by, confirmed_at)
                    VALUES (%(doc_id)s, %(version)s, %(sha)s, %(size)s, %(mime)s,
                            %(mime_detected)s, %(blob_key)s, %(src_doc)s, %(src_version)s,
                            %(status)s, %(file_meta)s, %(actor)s, now())
                    """,
                    {
                        **common,
                        "mime_detected": row["src_mime"],
                        "blob_key": row["src_key"],
                        "src_doc": row["src_doc"],
                        "src_version": row["src_version"],
                        "status": row["src_status"],
                        "file_meta": _jsonb(row["src_meta"]),
                    },
                )
                cur.execute(
                    "UPDATE documents SET latest_version = %(version)s, updated_at = now()"
                    " WHERE doc_id = %(doc_id)s",
                    common,
                )
                if row["src_status"] == "indexed":
                    # The source's points exist already: index the copy (vectors are reused).
                    cur.execute(
                        "INSERT INTO ingestion_jobs (doc_id, version, stage)"
                        " VALUES (%(doc_id)s, %(version)s, 'index')"
                        " ON CONFLICT (doc_id, version, stage) DO NOTHING",
                        common,
                    )
                return Reserved(
                    doc_id,
                    version,
                    row["src_status"],
                    "duplicate",
                    duplicate_of=f"{row['src_doc']}@{row['src_version']}",
                )

            blob_key = key_for(doc_id, version)
            cur.execute(
                """
                INSERT INTO document_versions
                    (doc_id, version, sha256, size_bytes, mime_declared, blob_key, status,
                     uploaded_by)
                VALUES (%(doc_id)s, %(version)s, %(sha)s, %(size)s, %(mime)s, %(blob_key)s,
                        'pending_upload', %(actor)s)
                """,
                {**common, "blob_key": blob_key},
            )
            return Reserved(doc_id, version, "pending_upload", "upload_required", blob_key)

    def get_version(self, workspace: str, doc_id: str, version: int) -> PendingVersion | None:
        with statement(self._url) as cur:
            cur.execute(
                """
                SELECT v.doc_id, v.version, d.path, v.status, v.size_bytes, v.blob_key
                FROM document_versions v JOIN documents d ON d.doc_id = v.doc_id
                WHERE d.workspace_id = %(ws)s AND v.doc_id = %(doc_id)s
                  AND v.version = %(version)s AND d.deleted_at IS NULL
                """,
                {"ws": workspace, "doc_id": doc_id, "version": version},
            )
            row = cur.fetchone()
        return PendingVersion(**row) if row else None

    def mark_uploaded(self, doc_id: str, version: int) -> str:
        """One atomic statement: mark the version uploaded, make it the latest, queue stage 1.
        A repeat call changes nothing and returns the current status."""
        with statement(self._url) as cur:
            cur.execute(
                """
                WITH u AS (
                    UPDATE document_versions
                    SET status = 'uploaded', confirmed_at = now(), status_at = now()
                    WHERE doc_id = %(doc_id)s AND version = %(version)s
                      AND status = 'pending_upload'
                    RETURNING doc_id, version, status
                ), d AS (
                    UPDATE documents
                    SET latest_version = greatest(documents.latest_version, u.version),
                        updated_at = now()
                    FROM u WHERE documents.doc_id = u.doc_id
                    RETURNING 1
                ), j AS (
                    INSERT INTO ingestion_jobs (doc_id, version, stage)
                    SELECT doc_id, version, %(stage)s FROM u
                    ON CONFLICT (doc_id, version, stage) DO NOTHING
                    RETURNING 1
                )
                SELECT coalesce(
                    (SELECT status FROM u),
                    (SELECT status FROM document_versions
                      WHERE doc_id = %(doc_id)s AND version = %(version)s)
                ) AS status
                """,
                {"doc_id": doc_id, "version": version, "stage": METADATA_STAGE},
            )
            status: str = cur.fetchone()["status"]
        return status


def _jsonb(value: Any) -> Any:
    from psycopg.types.json import Jsonb

    return Jsonb(value or {})
