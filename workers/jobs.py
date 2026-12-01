"""Job queue on Neon (D-015) and the stage runner.

Jobs live in `ingestion_jobs`, keyed by (doc_id, version, stage). The worker claims one at a time
with `FOR UPDATE SKIP LOCKED`, holds a lease (`locked_at`), and either finishes it, schedules a
retry with backoff, or fails it. A job whose lease is older than `LEASE` is claimable again, so a
worker killed mid-job (Render free services stop when idle) loses nothing.

Stage 1 (`metadata`): download the stored bytes to a temp file, check the SHA-256 the client sent
(D-027), extract file metadata, set the version to `metadata_extracted` and queue stage 2.

Stage 2 (`parse`, D-036): download and re-check the SHA-256, parse into units and blocks, write
the parsed JSON to B2 `parsed/`, then replace the version's rows in Neon and set it to `parsed`.
Deduplicated copies are never processed themselves: a stage's result (or failure) is applied to
every copy still waiting at the same status.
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
from shared.reprocess import (
    CHUNK_STAGE,
    INDEX_STAGE,
    NEXT_STAGE,
    PARSE_STAGE,
    STAGE_FROM,
    STAGE_TO,
)
from shared.uploads import METADATA_STAGE
from workers.stage1 import UnreadableFile, extract
from workers.stage2 import (
    OcrHook,
    ParsedDocument,
    ParseLimitError,
    UnsupportedForParse,
    parse_file,
    unit_kind_for,
)
from workers.stage4 import Chunk, SrcBlock, SrcUnit, build_chunks
from workers.stage5 import Embedder, IndexInput, Store, run_index

log = logging.getLogger("workers.jobs")

LEASE_S = 900  # > the slowest parse job (Xberg 130 s + LlamaParse ~330 s + B2)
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
    kind: str | None = None
    encrypted: bool = False
    page_count: int | None = None
    dedup_of_doc_id: str | None = None
    dedup_of_version: int | None = None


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
                WHERE ((v.doc_id = dead.doc_id AND v.version = dead.version)
                       OR (v.dedup_of_doc_id = dead.doc_id AND v.dedup_of_version = dead.version))
                  AND v.status = CASE dead.stage WHEN 'metadata' THEN 'uploaded'
                                                 WHEN 'parse' THEN 'metadata_extracted'
                                                 WHEN 'chunk' THEN 'parsed'
                                                 WHEN 'index' THEN 'chunked' END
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
                SELECT v.doc_id, v.version, d.name, v.sha256, v.size_bytes, v.blob_key, v.status,
                       v.file_meta ->> 'kind' AS kind,
                       coalesce((v.file_meta ->> 'encrypted')::boolean, false) AS encrypted,
                       CASE WHEN v.file_meta ->> 'page_count' ~ '^[0-9]{1,6}$'
                            THEN (v.file_meta ->> 'page_count')::integer END AS page_count,
                       v.dedup_of_doc_id, v.dedup_of_version
                FROM document_versions v JOIN documents d ON d.doc_id = v.doc_id
                WHERE v.doc_id = %(doc_id)s AND v.version = %(version)s
                """,
                {"doc_id": job.doc_id, "version": job.version},
            )
            row = cur.fetchone()
        return VersionToProcess(**row) if row else None

    def reserve_ocr(self, credits: int, pages: int, cap: int) -> bool:
        """Count LlamaParse credits for this month before a call; False if `cap` would be
        passed (nothing is counted then). One atomic statement, safe with parallel workers."""
        if credits > cap:
            return False
        with self._tx() as cur:
            cur.execute(
                """
                INSERT INTO llamaparse_usage AS u (month, credits, pages, calls)
                VALUES (date_trunc('month', now())::date, %(credits)s, %(pages)s, 1)
                ON CONFLICT (month) DO UPDATE
                SET credits = u.credits + EXCLUDED.credits, pages = u.pages + EXCLUDED.pages,
                    calls = u.calls + 1, updated_at = now()
                WHERE u.credits + EXCLUDED.credits <= %(cap)s
                RETURNING 1
                """,
                {"credits": credits, "pages": pages, "cap": cap},
            )
            return cur.fetchone() is not None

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
                RETURNING 1
                """,
                {"mime": mime, "meta": Jsonb(meta), "doc_id": job.doc_id, "version": job.version},
            )
            if cur.fetchone() is not None:
                cur.execute(
                    """
                    INSERT INTO ingestion_jobs (doc_id, version, stage)
                    VALUES (%(doc_id)s, %(version)s, %(stage)s)
                    ON CONFLICT (doc_id, version, stage) DO UPDATE
                    SET status = 'queued', attempts = 0, run_after = now(), last_error = NULL,
                        locked_by = NULL, locked_at = NULL, updated_at = now()
                    WHERE ingestion_jobs.status IN ('done', 'failed')
                    """,
                    {"doc_id": job.doc_id, "version": job.version, "stage": PARSE_STAGE},
                )
            self._close(cur, job, "done", None, self.worker_id)

    def finish_parse(self, job: Job, parsed: ParsedDocument | None) -> None:
        """Replace the version's units/blocks and set it (and waiting copies) to `parsed`.
        `parsed=None` (a type we do not parse) only closes the job."""
        from psycopg.types.json import Jsonb

        key = {"doc_id": job.doc_id, "version": job.version}
        with self._tx() as cur:
            if parsed is not None:
                cur.execute(
                    "SELECT 1 FROM ingestion_jobs WHERE job_id = %(job_id)s AND locked_by = %(me)s"
                    " FOR UPDATE",
                    {"job_id": job.job_id, "me": self.worker_id},
                )
                if cur.fetchone() is None:
                    return  # lease lost: another worker owns the job now
                cur.execute(
                    "DELETE FROM units WHERE doc_id = %(doc_id)s AND version = %(version)s", key
                )
                cur.executemany(
                    """
                    INSERT INTO units (doc_id, version, ord, unit_id, kind, title, section_label,
                                       block_count, char_count, token_estimate, parser, ocr, meta)
                    VALUES (%(doc_id)s, %(version)s, %(ord)s, %(unit_id)s, %(kind)s, %(title)s,
                            %(section_label)s, %(block_count)s, %(char_count)s,
                            %(token_estimate)s, %(parser)s, %(ocr)s, %(meta)s)
                    """,
                    [
                        {
                            **key,
                            "ord": u.ord,
                            "unit_id": u.unit_id,
                            "kind": u.kind,
                            "title": u.title,
                            "section_label": u.section_label,
                            "block_count": len(u.blocks),
                            "char_count": u.char_count,
                            "token_estimate": u.token_estimate,
                            "parser": u.parser,
                            "ocr": u.ocr,
                            "meta": Jsonb(u.meta),
                        }
                        for u in parsed.units
                    ],
                )
                rows = [
                    {
                        **key,
                        "unit_ord": u.ord,
                        "block_no": b.block_no,
                        "seq": b.seq,
                        "kind": b.kind,
                        "level": b.level,
                        "section_seq": b.section_seq,
                        "section_label": b.section_label,
                        "text": b.text,
                        "cells": Jsonb(b.cells) if b.cells is not None else None,
                        "token_estimate": b.token_estimate,
                    }
                    for u in parsed.units
                    for b in u.blocks
                ]
                if rows:
                    cur.executemany(
                        """
                        INSERT INTO blocks (doc_id, version, unit_ord, block_no, seq, kind, level,
                                            section_seq, section_label, text, cells,
                                            token_estimate)
                        VALUES (%(doc_id)s, %(version)s, %(unit_ord)s, %(block_no)s, %(seq)s,
                                %(kind)s, %(level)s, %(section_seq)s, %(section_label)s,
                                %(text)s, %(cells)s, %(token_estimate)s)
                        """,
                        rows,
                    )
                self._advance(cur, job)
            self._close(cur, job, "done", None, self.worker_id)

    @staticmethod
    def _advance(cur: Any, job: Job, copies: list[str] | None = None) -> None:
        """Move the version (and copies waiting at the same status; with `copies`, only those)
        to the stage's result and queue the next stage for the version itself."""
        key = {"doc_id": job.doc_id, "version": job.version}
        cur.execute(
            """
            UPDATE document_versions
            SET status = %(to)s, status_at = now(), failed_stage = NULL, error = NULL
            WHERE ((doc_id = %(doc_id)s AND version = %(version)s)
                   OR (dedup_of_doc_id = %(doc_id)s AND dedup_of_version = %(version)s
                       AND (%(copies)s::text[] IS NULL OR doc_id = ANY(%(copies)s::text[]))))
              AND status = %(from)s
            RETURNING doc_id
            """,
            {**key, "from": STAGE_FROM[job.stage], "to": STAGE_TO[job.stage], "copies": copies},
        )
        moved = any(r["doc_id"] == job.doc_id for r in cur.fetchall())
        nxt = NEXT_STAGE.get(job.stage)
        if moved and nxt is not None:
            cur.execute(
                """
                INSERT INTO ingestion_jobs (doc_id, version, stage)
                VALUES (%(doc_id)s, %(version)s, %(stage)s)
                ON CONFLICT (doc_id, version, stage) DO UPDATE
                SET status = 'queued', attempts = 0, run_after = now(), last_error = NULL,
                    locked_by = NULL, locked_at = NULL, updated_at = now()
                WHERE ingestion_jobs.status IN ('done', 'failed')
                """,
                {**key, "stage": nxt},
            )

    def _holds_lease(self, cur: Any, job: Job) -> bool:
        cur.execute(
            "SELECT 1 FROM ingestion_jobs WHERE job_id = %(job_id)s AND locked_by = %(me)s"
            " FOR UPDATE",
            {"job_id": job.job_id, "me": self.worker_id},
        )
        return cur.fetchone() is not None

    def load_parsed(
        self, doc_id: str, version: int
    ) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
        """File title, units and blocks of a parsed version (for chunking and indexing)."""
        key = {"doc_id": doc_id, "version": version}
        with self._tx() as cur:
            cur.execute(
                """
                SELECT coalesce(nullif(v.file_meta ->> 'title', ''), d.name) AS title
                FROM document_versions v JOIN documents d ON d.doc_id = v.doc_id
                WHERE v.doc_id = %(doc_id)s AND v.version = %(version)s
                """,
                key,
            )
            row = cur.fetchone()
            cur.execute(
                "SELECT ord, unit_id, kind, title, meta FROM units"
                " WHERE doc_id = %(doc_id)s AND version = %(version)s ORDER BY ord",
                key,
            )
            units = cur.fetchall()
            cur.execute(
                "SELECT unit_ord, block_no, seq, kind, text, section_label FROM blocks"
                " WHERE doc_id = %(doc_id)s AND version = %(version)s ORDER BY seq",
                key,
            )
            blocks = cur.fetchall()
        return (str(row["title"]) if row else doc_id), units, blocks

    def finish_chunk(self, job: Job, chunks: list[Chunk]) -> None:
        key = {"doc_id": job.doc_id, "version": job.version}
        with self._tx() as cur:
            if not self._holds_lease(cur, job):
                return
            cur.execute(
                "DELETE FROM chunks WHERE doc_id = %(doc_id)s AND version = %(version)s", key
            )
            if chunks:
                cur.executemany(
                    """
                    INSERT INTO chunks (chunk_id, doc_id, version, ord, unit_ord, block_from,
                                        block_to, seq_from, seq_to, char_from, char_to,
                                        context_header, tokens, text_hash)
                    VALUES (%(chunk_id)s, %(doc_id)s, %(version)s, %(ord)s, %(unit_ord)s,
                            %(block_from)s, %(block_to)s, %(seq_from)s, %(seq_to)s,
                            %(char_from)s, %(char_to)s, %(context_header)s, %(tokens)s,
                            %(text_hash)s)
                    """,
                    [
                        {
                            **key,
                            "chunk_id": c.chunk_id,
                            "ord": c.ord,
                            "unit_ord": c.unit_ord,
                            "block_from": c.block_from,
                            "block_to": c.block_to,
                            "seq_from": c.seq_from,
                            "seq_to": c.seq_to,
                            "char_from": c.char_from,
                            "char_to": c.char_to,
                            "context_header": c.context_header,
                            "tokens": c.tokens,
                            "text_hash": c.text_hash,
                        }
                        for c in chunks
                    ],
                )
            self._advance(cur, job)
            self._close(cur, job, "done", None, self.worker_id)

    def load_for_index(self, doc_id: str, version: int, only: str | None = None) -> IndexInput:
        """Chunks, units and blocks of a (source) version, and the files to write points for:
        the version itself and its live copies, or just `only` (one copy)."""
        key = {"doc_id": doc_id, "version": version}
        title, units, blocks = self.load_parsed(doc_id, version)
        with self._tx() as cur:
            cur.execute(
                """
                SELECT c.*, u.unit_id, u.kind AS unit_kind FROM chunks c
                JOIN units u ON u.doc_id = c.doc_id AND u.version = c.version AND u.ord = c.unit_ord
                WHERE c.doc_id = %(doc_id)s AND c.version = %(version)s ORDER BY c.ord
                """,
                key,
            )
            chunks = cur.fetchall()
            cur.execute(
                """
                SELECT d.doc_id, d.workspace_id, d.path, d.name, v.version,
                       v.file_meta ->> 'language' AS language
                FROM documents d JOIN document_versions v
                  ON v.doc_id = d.doc_id AND v.version = d.latest_version
                WHERE d.deleted_at IS NULL
                  AND ((v.doc_id = %(doc_id)s AND v.version = %(version)s)
                       OR (v.dedup_of_doc_id = %(doc_id)s AND v.dedup_of_version = %(version)s))
                  AND (%(only)s::text IS NULL OR d.doc_id = %(only)s)
                """,
                {**key, "only": only},
            )
            files = cur.fetchall()
        return IndexInput(title=title, units=units, blocks=blocks, chunks=chunks, files=files)

    def finish_copy_index(self, job: Job, indexed: list[str]) -> None:
        with self._tx() as cur:
            if not self._holds_lease(cur, job):
                return
            if job.doc_id in indexed:
                cur.execute(
                    "UPDATE document_versions SET status = 'indexed', status_at = now()"
                    " WHERE doc_id = %(doc_id)s AND version = %(version)s"
                    " AND status = 'chunked'",
                    {"doc_id": job.doc_id, "version": job.version},
                )
            self._close(cur, job, "done", None, self.worker_id)

    def finish_index(self, job: Job, indexed: list[str]) -> None:
        """`indexed`: doc_ids whose points were written. Copies made while this job ran are not
        among them: they get their own index job (vectors are reused)."""
        key = {"doc_id": job.doc_id, "version": job.version}
        with self._tx() as cur:
            if not self._holds_lease(cur, job):
                return
            if job.doc_id in indexed:
                self._advance(cur, job, copies=[d for d in indexed if d != job.doc_id])
            cur.execute(
                """
                INSERT INTO ingestion_jobs (doc_id, version, stage)
                SELECT v.doc_id, v.version, 'index' FROM document_versions v
                WHERE v.dedup_of_doc_id = %(doc_id)s AND v.dedup_of_version = %(version)s
                  AND v.status = 'chunked' AND NOT (v.doc_id = ANY(%(indexed)s))
                ON CONFLICT (doc_id, version, stage) DO UPDATE
                SET status = 'queued', attempts = 0, run_after = now(), last_error = NULL,
                    locked_by = NULL, locked_at = NULL, updated_at = now()
                WHERE ingestion_jobs.status IN ('done', 'failed')
                """,
                {**key, "indexed": indexed},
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
                WHERE ((doc_id = %(doc_id)s AND version = %(version)s)
                       OR (dedup_of_doc_id = %(doc_id)s AND dedup_of_version = %(version)s))
                  AND status = %(from_status)s
                  AND EXISTS (SELECT 1 FROM ingestion_jobs
                              WHERE job_id = %(job_id)s AND locked_by = %(me)s)
                """,
                {
                    "job_id": job.job_id,
                    "me": self.worker_id,
                    "stage": job.stage,
                    "from_status": STAGE_FROM.get(job.stage),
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


def _download_verified(
    version: VersionToProcess, download: Callable[[str, Path], None], tmp: str
) -> Path:
    """Download to a temp file and check size and SHA-256 against the catalog."""
    local = Path(tmp) / "blob"
    download(version.blob_key, local)
    size = local.stat().st_size
    if size != version.size_bytes:
        raise PermanentError(f"stored size {size} does not match declared {version.size_bytes}")
    if sha256_file(local) != version.sha256:
        raise PermanentError("stored bytes do not match the SHA-256 given at upload")
    return local


def parsed_key(blob_key: str) -> str:
    """`{env}/raw/{ws}/{doc}/v{n}/{file}` -> `{env}/parsed/{ws}/{doc}/v{n}/parsed.json.gz`."""
    head, _, _ = blob_key.rpartition("/")
    env, raw, rest = head.partition("/raw/")
    if not raw:
        raise PermanentError("unexpected raw object key")
    return f"{env}/parsed/{rest}/parsed.json.gz"


def run_parse_stage(
    version: VersionToProcess,
    download: Callable[[str, Path], None],
    put: Callable[[str, bytes, str], None],
    ocr: OcrHook | None = None,
) -> ParsedDocument | None:
    """Download, re-check the hash, parse, store the parsed JSON. None = type not parsed."""
    if version.kind is None:
        raise PermanentError("file metadata is missing; reprocess from the metadata stage")
    if version.encrypted:
        return None  # no password: leave it at metadata_extracted (stage 1 flagged it)
    try:
        unit_kind_for(version.kind, version.name)  # skip unparsed types before downloading
    except UnsupportedForParse:
        return None
    with tempfile.TemporaryDirectory(prefix="stage2-") as tmp:
        local = _download_verified(version, download, tmp)
        try:
            parsed = parse_file(
                local,
                version.name,
                version.kind,
                version.doc_id,
                version.version,
                version.sha256,
                ocr=ocr,
                page_count=version.page_count,
            )
        except UnsupportedForParse:
            return None
        except ParseLimitError as exc:
            raise PermanentError(str(exc)) from exc
    put(parsed_key(version.blob_key), parsed.to_json_gz(), "application/gzip")
    return parsed


def run_metadata_stage(
    version: VersionToProcess, download: Callable[[str, Path], None]
) -> tuple[str, dict[str, Any]]:
    """Download, verify the hash, extract. Raises PermanentError for bad bytes."""
    with tempfile.TemporaryDirectory(prefix="stage1-") as tmp:
        local = _download_verified(version, download, tmp)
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
        put: Callable[[str, bytes, str], None] | None = None,
        ocr: OcrHook | None = None,
        index: tuple[Embedder, Store] | None = None,
    ) -> None:
        self.queue, self.download, self.secrets = queue, download, secrets
        self.put, self.ocr, self.index = put, ocr, index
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
        fields: dict[str, Any] = {"doc_id": job.doc_id, "version": job.version, "stage": job.stage}
        try:
            if job.stage not in STAGE_FROM:
                raise PermanentError(f"unknown stage {job.stage!r}")
            version = self.queue.version(job)
            if version is None:
                raise PermanentError("version not found")
            copy = version.dedup_of_doc_id is not None and version.dedup_of_version is not None
            if copy and job.stage == INDEX_STAGE:
                # A copy made after its source was indexed: write its points from the source's.
                if self.index is None:
                    raise RuntimeError("search index not configured")
                src_doc, src_ver = str(version.dedup_of_doc_id), int(version.dedup_of_version or 0)
                data = self.queue.load_for_index(src_doc, src_ver, only=job.doc_id)
                embed, store = self.index
                fields["chunks"] = run_index(job.doc_id, job.version, data, embed, store, src_doc)
                self.queue.finish_copy_index(job, [f["doc_id"] for f in data.files])
                log.info("stage done", extra={"fields": fields})
                return
            rerun_index = job.stage == INDEX_STAGE and version.status == "indexed"
            if version.status != STAGE_FROM[job.stage] and not rerun_index:
                # Reprocessed or already advanced since this job was queued: nothing to do.
                self.queue.finish_parse(job, None)
                log.info("stage skipped", extra={"fields": {**fields, "status": version.status}})
                return
            if job.stage == METADATA_STAGE:
                mime, meta = run_metadata_stage(version, self.download)
                self.queue.finish_metadata(job, mime, meta)
            elif job.stage == CHUNK_STAGE:
                title, units, blocks = self.queue.load_parsed(job.doc_id, job.version)
                chunks = build_chunks(
                    job.doc_id,
                    job.version,
                    title,
                    [
                        SrcUnit(u["ord"], u["unit_id"], u["kind"], u["title"], u["meta"] or {})
                        for u in units
                    ],
                    [
                        SrcBlock(
                            b["unit_ord"],
                            b["block_no"],
                            b["seq"],
                            b["kind"],
                            b["text"],
                            b["section_label"],
                        )
                        for b in blocks
                    ],
                )
                self.queue.finish_chunk(job, chunks)
                fields["chunks"] = len(chunks)
            elif job.stage == INDEX_STAGE:
                if self.index is None:
                    raise RuntimeError("search index not configured")
                embed, store = self.index
                data = self.queue.load_for_index(job.doc_id, job.version)
                fields["chunks"] = run_index(job.doc_id, job.version, data, embed, store)
                self.queue.finish_index(job, [f["doc_id"] for f in data.files])
            else:
                if self.put is None:
                    raise RuntimeError("blob store cannot write")
                parsed = run_parse_stage(version, self.download, self.put, self.ocr)
                self.queue.finish_parse(job, parsed)
                fields["units"] = len(parsed.units) if parsed else 0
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
    ocr = None
    if settings.llama_cloud_api_key is not None:
        from workers.llamaparse import BUDGET_SHARE, LlamaParseClient, make_ocr_hook

        cap = int(settings.llamaparse_monthly_credits * BUDGET_SHARE)
        client = LlamaParseClient(
            settings.llama_cloud_api_key.get_secret_value(), settings.llamaparse_tier
        )
        ocr = make_ocr_hook(client, lambda credits, pages: queue.reserve_ocr(credits, pages, cap))
    index = None
    if settings.voyage_api_key is not None and settings.qdrant_url and settings.qdrant_api_key:
        from shared.embeddings import CachedEmbedder, EmbeddingCache, VoyageClient, shared_limiter
        from shared.vectors import VectorStore

        voyage = VoyageClient(
            settings.voyage_api_key.get_secret_value(),
            settings.voyage_model,
            shared_limiter(settings.voyage_rpm, settings.voyage_tpm),
        )
        cache = EmbeddingCache(settings.database_url.get_secret_value())
        index = (CachedEmbedder(voyage, cache), VectorStore(settings))
    return Runner(queue, blobs.download_to, settings.secret_values, blobs.put, ocr, index)
