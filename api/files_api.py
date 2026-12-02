"""REST file routes. Listing (D-035): `GET /v1/files` (`read` scope) for the hosted upload web
app, the same catalog query as MCP `list_files` / `find_files` (scope-free, paged, token budget).
Soft delete and restore (Phase 3, D-029): `DELETE /v1/files/{doc_id}` and
`POST /v1/files/{doc_id}/restore`. Same AuthKit tokens as the upload API; these need `write`.
"""

import logging
from collections.abc import Callable
from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, Path, Query
from fastapi.responses import JSONResponse

from api import file_tools
from api.caller import CallerToken
from api.mcp_server import READ, McpConfig, WorkOSTokenVerifier
from api.upload_service import wake_worker
from api.uploads_api import bearer_scope, bearer_writer
from shared.catalog import Catalog, FileNotFound, ListSort, PathInUse
from shared.config import Settings
from shared.downloads import DownloadError, DownloadLink
from shared.models import FileCard, Page
from shared.scope import ScopeError, clamp_budget
from shared.vectors import sync_deleted_flag

log = logging.getLogger("api.files")

DocIdPath = Annotated[str, Path(pattern=r"^d_[0-9a-f]{16}$")]


def files_router(
    settings: Settings,
    verifier: WorkOSTokenVerifier,
    config: McpConfig,
    catalog_factory: Callable[[str], Catalog] | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/v1/files", tags=["files"])
    writer = Depends(bearer_writer(verifier, config))
    reader = Depends(bearer_scope(verifier, config, READ))

    def make_catalog(workspace: str) -> Catalog:
        return (catalog_factory or file_tools.make_catalog_factory(settings))(workspace)

    @router.get("", response_model=Page)
    async def list_files(
        access: Annotated[CallerToken, reader],
        q: Annotated[
            str | None,
            Query(min_length=1, max_length=300, description="Fuzzy name search, best first."),
        ] = None,
        sort: ListSort = "updated",
        page_size: Annotated[int, Query(ge=1, le=200)] = 50,
        cursor: Annotated[str | None, Query(max_length=1000)] = None,
        include_deleted: bool = False,
    ) -> Page | JSONResponse:
        """File cards from the catalog: newest first (or by path), or fuzzy-matched by name
        when `q` is given (`sort` and `include_deleted` do not apply then)."""

        def run() -> Page:
            catalog = make_catalog(access.workspace)
            budget = clamp_budget(None)
            if q is not None:
                return catalog.find_files(q, "fuzzy", "name", None, page_size, cursor, budget)
            return catalog.list_files(None, sort, page_size, cursor, budget, include_deleted)

        try:
            return await anyio.to_thread.run_sync(run)
        except ScopeError as exc:  # e.g. a malformed cursor
            return JSONResponse({"error": str(exc)}, status_code=400)
        except file_tools.ToolError as exc:  # not configured
            return JSONResponse({"error": str(exc)}, status_code=503)
        except Exception as exc:
            log.error("file listing failed", extra={"fields": {"error": type(exc).__name__}})
            # 500, not 503: the web app retries 502/503 as "Render is waking up".
            return JSONResponse({"error": "file catalog error"}, status_code=500)

    async def change(access: CallerToken, doc_id: str, deleted: bool) -> FileCard | JSONResponse:
        def run() -> FileCard:
            actor = access.subject or "unknown"
            card = make_catalog(access.workspace).set_deleted(doc_id, actor, deleted)
            sync_deleted_flag(settings, doc_id, deleted)
            if not deleted:
                wake_worker(settings)  # restore re-queued indexing
            return card

        try:
            return await anyio.to_thread.run_sync(run)
        except FileNotFound as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)
        except PathInUse as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        except file_tools.ToolError as exc:  # not configured
            return JSONResponse({"error": str(exc)}, status_code=503)
        except Exception as exc:
            log.error("file change failed", extra={"fields": {"error": type(exc).__name__}})
            return JSONResponse({"error": "file catalog unavailable"}, status_code=503)

    download_link = file_tools.make_download(settings)

    @router.get("/{doc_id}/download", response_model=DownloadLink)
    async def download(
        doc_id: DocIdPath,
        access: Annotated[CallerToken, reader],
        version: Annotated[int | None, Query(ge=1, le=2**31 - 1)] = None,
    ) -> DownloadLink | JSONResponse:
        """A link to the original bytes, valid for a few minutes (D-042)."""
        try:
            return await anyio.to_thread.run_sync(
                lambda: download_link(access.workspace, doc_id, version)
            )
        except DownloadError as exc:
            return JSONResponse({"error": str(exc)}, status_code=exc.status)
        except file_tools.ToolError as exc:  # not configured
            return JSONResponse({"error": str(exc)}, status_code=503)
        except Exception as exc:
            log.error("download link failed", extra={"fields": {"error": type(exc).__name__}})
            return JSONResponse({"error": "file storage unavailable"}, status_code=503)

    @router.delete("/{doc_id}", response_model=FileCard)
    async def delete_file(
        doc_id: DocIdPath, access: Annotated[CallerToken, writer]
    ) -> FileCard | JSONResponse:
        """Soft-delete: hidden from listings and search; versions and bytes are kept."""
        return await change(access, doc_id, True)

    @router.post("/{doc_id}/restore", response_model=FileCard)
    async def restore_file(
        doc_id: DocIdPath, access: Annotated[CallerToken, writer]
    ) -> FileCard | JSONResponse:
        """Undo a soft delete. 409 if a live file now uses the same path."""
        return await change(access, doc_id, False)

    return router
