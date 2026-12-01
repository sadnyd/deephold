"""Job queue on Neon (D-015) and the stage runner.

Jobs live in `ingestion_jobs`, keyed by (doc_id, version, stage). The worker claims one at a time
with `FOR UPDATE SKIP LOCKED`, holds a lease (`locked_at`), and either finishes it, schedules a
retry with backoff, or fails it. A job whose lease is older than `LEASE` is claimable again, so a
worker killed mid-job (Render free services stop when idle) loses nothing.

Stage 1 (`metadata`): download the stored bytes to a temp file, check the SHA-256 the client sent
(D-027), extract file metadata, set the version to `metadata_extracted`.
"""

import hashlib
import logging
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shared.config import Settings
from shared.db import transaction
from shared.health import scrub
from shared.uploads import METADATA_STAGE
from workers.stage1 import UnreadableFile, extract

log = logging.getLogger("workers.jobs")

LEASE_S = 600
LEASE_EXHAUSTED = "the worker stopped while processing this file on every attempt"
BACKOFF_S = 30
MAX_JOBS_PER_RUN = 50
MAX_RUN_S = 600
ERROR_CHARS = 500


class PermanentError(Exception):
    """Retrying cannot help (bad bytes, hash mismatch); the version is failed at once."""


@dataclass(frozen=True)
class Job:
    job_id: int
    doc_id: str
    version: int
    stage: str
    attempts: int
    max_attempts: int


@dataclass(frozen=True)
class VersionToProcess:
    doc_id: str
    version: int
    name: str
    sha256: str
    size_bytes: int
    blob_key: str
    status: str


class JobQueue:
    def __init__(self, database_url: str, worker_id: str) -> None:
        self._url = database_url
        self.worker_id = worker_id

    @contextmanager
    def _tx(self) -> Iterator[Any]:
        with transaction(self._url, 10000) as cur:
            yield cur

    def claim(self) -> Job | None:
        with self._tx() as cur:
            # A job whose lease expired after its last attempt crashed or hung the worker every
            # time: fail it (and its version) instead of handing it out again forever.
            cur.execute(
                """
                WITH dead AS (
                    UPDATE ingestion_jobs
                    SET status = 'failed', last_error = %(why)s, locked_by = NULL,
                        locked_at = NULL, updated_at = now()
                    WHERE status = 'running' AND attempts >= max_attempts
                      AND locked_at < now() - make_interval(secs => %(lease)s)
                    RETURNING doc_id, version, stage
                )
                UPDATE document_versions v
                SET status = 'failed', failed_stage = dead.stage, error = %(why)s,
                    status_at = now()
                FROM dead
                WHERE v.doc_id = dead.doc_id AND v.version = dead.version
                  AND v.status = 'uploaded'
                """,
                {"why": LEASE_EXHAUSTED, "lease": LEASE_S},
            )
            cur.execute(
                """
                UPDATE ingestion_jobs j
                SET status = 'running', locked_by = %(me)s, locked_at = now(),
                    attempts = j.attempts + 1, updated_at = now()
                WHERE j.job_id = (
                    SELECT job_id FROM ingestion_jobs
                    WHERE (status = 'queued' AND run_after <= now())
                       OR (status = 'running' AND attempts < max_attempts
                           AND locked_at < now() - make_interval(secs => %(lease)s))
                    ORDER BY run_after
                    FOR UPDATE SKIP LOCKED
                    LIMIT 1
                )
                RETURNING j.job_id, j.doc_id, j.version, j.stage, j.attempts, j.max_attempts
                """,
                {"me": self.worker_id, "lease": LEASE_S},
            )
            row = cur.fetchone()
        return Job(**row) if row else None

    def version(self, job: Job) -> VersionToProcess | None:
        with self._tx() as cur:
            cur.execute(
                """
                SELECT v.doc_id, v.version, d.name, v.sha256, v.size_bytes, v.blob_key, v.status
                FROM document_versions v JOIN documents d ON d.doc_id = v.doc_id
                WHERE v.doc_id = %(doc_id)s AND v.version = %(version)s
                """,
                {"doc_id": job.doc_id, "version": job.version},
            )
            row = cur.fetchone()
        return VersionToProcess(**row) if row else None

    def finish_metadata(self, job: Job, mime: str, meta: dict[str, Any]) -> None:
        from psycopg.types.json import Jsonb

        with self._tx() as cur:
            # Only advance from `uploaded`: a retry after success, or a later stage, is untouched.
            cur.execute(
                """
                UPDATE document_versions
                SET status = 'metadata_extracted', mime_detected = %(mime)s,
                    file_meta = %(meta)s, status_at = now(), failed_stage = NULL, error = NULL
                WHERE doc_id = %(doc_id)s AND version = %(version)s AND status = 'uploaded'
                """,
                {"mime": mime, "meta": Jsonb(meta), "doc_id": job.doc_id, "version": job.version},
            )
            self._close(cur, job, "done", None, self.worker_id)

    def retry_or_fail(self, job: Job, error: str, permanent: bool) -> bool:
        """Schedule a retry, or fail the job and its version. Returns True if failed for good."""
        final = permanent or job.attempts >= job.max_attempts
        with self._tx() as cur:
            if not final:
                cur.execute(
                    """
                    UPDATE ingestion_jobs
                    SET status = 'queued', locked_by = NULL, locked_at = NULL,
                        last_error = %(error)s, updated_at = now(),
                        run_after = now() + make_interval(secs => %(delay)s)
                    WHERE job_id = %(job_id)s AND locked_by = %(me)s
                    """,
                    {
                        "error": error,
                        "delay": BACKOFF_S * 2 ** (job.attempts - 1),
                        "job_id": job.job_id,
                        "me": self.worker_id,
                    },
                )
                return False
            cur.execute(
                """
                UPDATE document_versions
                SET status = 'failed', failed_stage = %(stage)s, error = %(error)s,
                    status_at = now()
                WHERE doc_id = %(doc_id)s AND version = %(version)s AND status = 'uploaded'
                  AND EXISTS (SELECT 1 FROM ingestion_jobs
                              WHERE job_id = %(job_id)s AND locked_by = %(me)s)
                """,
                {
                    "job_id": job.job_id,
                    "me": self.worker_id,
                    "stage": job.stage,
                    "error": error,
                    "doc_id": job.doc_id,
                    "version": job.version,
                },
            )
            self._close(cur, job, "failed", error, self.worker_id)
        return True

    @staticmethod
    def _close(cur: Any, job: Job, status: str, error: str | None, me: str) -> None:
        """Close the job only while this worker still holds its lease."""
        cur.execute(
            """
            UPDATE ingestion_jobs
            SET status = %(status)s, last_error = %(error)s, locked_by = NULL, locked_at = NULL,
                updated_at = now()
            WHERE job_id = %(job_id)s AND locked_by = %(me)s
            """,
            {"status": status, "error": error, "job_id": job.job_id, "me": me},
        )


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run_metadata_stage(
    version: VersionToProcess, download: Callable[[str, Path], None]
) -> tuple[str, dict[str, Any]]:
    """Download, verify the hash, extract. Raises PermanentError for bad bytes."""
    with tempfile.TemporaryDirectory(prefix="stage1-") as tmp:
        local = Path(tmp) / "blob"
        download(version.blob_key, local)
        size = local.stat().st_size
        if size != version.size_bytes:
            raise PermanentError(f"stored size {size} does not match declared {version.size_bytes}")
        actual = sha256_file(local)
        if actual != version.sha256:
            raise PermanentError("stored bytes do not match the SHA-256 given at upload")
        try:
            return extract(local, version.name)
        except UnreadableFile as exc:
            raise PermanentError(str(exc)) from exc


class Runner:
    """Claims and runs jobs on one background thread; `wake()` starts it if idle."""

    def __init__(
        self,
        queue: JobQueue,
        download: Callable[[str, Path], None],
        secrets: Callable[[], list[str]],
    ) -> None:
        self.queue, self.download, self.secrets = queue, download, secrets
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def wake(self) -> bool:
        """Start a run unless one is in progress. Returns True if a new run started."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._thread = threading.Thread(target=self.run, name="job-runner", daemon=True)
            self._thread.start()
            return True

    def run(self) -> int:
        """Process jobs until none are due, or the per-run limits are hit. Returns jobs run."""
        started, done = time.monotonic(), 0
        while done < MAX_JOBS_PER_RUN and time.monotonic() - started < MAX_RUN_S:
            try:
                job = self.queue.claim()
            except Exception as exc:
                log.error("claim failed", extra={"fields": {"error": type(exc).__name__}})
                break
            if job is None:
                break
            self.process(job)
            done += 1
        return done

    def process(self, job: Job) -> None:
        fields = {"doc_id": job.doc_id, "version": job.version, "stage": job.stage}
        try:
            if job.stage != METADATA_STAGE:
                raise PermanentError(f"unknown stage {job.stage!r}")
            version = self.queue.version(job)
            if version is None:
                raise PermanentError("version not found")
            mime, meta = run_metadata_stage(version, self.download)
            self.queue.finish_metadata(job, mime, meta)
            log.info("stage done", extra={"fields": fields})
        except Exception as exc:
            permanent = isinstance(exc, PermanentError)
            # Transient errors can carry internal detail (hosts, SQL): store only their type.
            message = str(exc) if permanent else f"temporary error ({type(exc).__name__})"
            error = scrub(message, self.secrets())[:ERROR_CHARS]
            try:
                failed = self.queue.retry_or_fail(job, error, permanent)
            except Exception as db_exc:  # the lease expiry will hand the job out again
                log.error(
                    "could not record failure",
                    extra={"fields": {**fields, "error": type(db_exc).__name__}},
                )
                return
            log.warning(
                "stage failed" if failed else "stage will retry",
                extra={"fields": {**fields, "error": type(exc).__name__}},
            )


def make_runner(settings: Settings) -> Runner | None:
    """None when Neon or B2 are not configured (the wake endpoint then answers 503)."""
    if settings.database_url is None:
        return None
    from shared.blobstore import BlobStore

    try:
        blobs = BlobStore(settings)
    except RuntimeError:
        return None
    import socket

    queue = JobQueue(settings.database_url.get_secret_value(), f"{socket.gethostname()}")
    return Runner(queue, blobs.download_to, settings.secret_values)
