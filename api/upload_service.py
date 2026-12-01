"""Upload service wiring shared by the REST upload API and MCP `upload_file`.

Kept apart from both so neither imports the other (the MCP server registers `upload_file`).
"""

import logging

import httpx

from shared.blobstore import BlobStore
from shared.catalog import DEFAULT_WORKSPACE
from shared.config import Settings
from shared.logs import request_id_var
from shared.uploads import PostgresUploadDB, UploadError, UploadService

log = logging.getLogger("api.uploads")
WAKE_TIMEOUT_S = 5.0


def wake_worker(settings: Settings) -> None:
    """Nudge the worker to claim queued jobs. Best effort: a sleeping worker still wakes on the
    request even if we stop waiting, and the scheduled sweep claims anything missed."""
    if not settings.worker_base_url or settings.internal_api_token is None:
        return
    try:
        httpx.post(
            f"{settings.worker_base_url.rstrip('/')}/internal/jobs/wake",
            headers={
                "Authorization": f"Bearer {settings.internal_api_token.get_secret_value()}",
                "X-Request-ID": request_id_var.get(),
            },
            timeout=WAKE_TIMEOUT_S,
        )
    except httpx.HTTPError as exc:
        log.info("worker wake not acknowledged", extra={"fields": {"error": type(exc).__name__}})


_blob_stores: dict[int, BlobStore] = {}


def _blob_store(settings: Settings) -> BlobStore:
    """One boto3 client per Settings object (per process in production): creating a client and
    its connection pool on every request adds hundreds of milliseconds."""
    store = _blob_stores.get(id(settings))
    if store is None:
        store = _blob_stores.setdefault(id(settings), BlobStore(settings))
    return store


def make_upload_service(settings: Settings) -> UploadService:
    if settings.database_url is None:
        raise UploadError(503, "uploads are not configured on this server")
    try:
        blobs = _blob_store(settings)
    except RuntimeError as exc:
        raise UploadError(503, "uploads are not configured on this server") from exc
    return UploadService(
        PostgresUploadDB(settings.database_url.get_secret_value()),
        blobs,
        env=settings.app_env,
        workspace=DEFAULT_WORKSPACE,
        max_bytes=settings.upload_max_bytes,
    )
