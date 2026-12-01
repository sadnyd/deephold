"""REST soft delete and restore (Phase 3, D-029): `DELETE /v1/files/{doc_id}` and
`POST /v1/files/{doc_id}/restore`. Same AuthKit tokens and `write` scope as the upload API.
"""

import logging
from collections.abc import Callable
from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, Path
from fastapi.responses import JSONResponse
from mcp.server.auth.provider import AccessToken

from api import file_tools
from api.mcp_server import McpConfig, WorkOSTokenVerifier
from api.uploads_api import bearer_writer
from shared.catalog import Catalog, FileNotFound, PathInUse
from shared.config import Settings
from shared.models import FileCard

log = logging.getLogger("api.files")

DocIdPath = Annotated[str, Path(pattern=r"^d_[0-9a-f]{16}$")]


def files_router(
    settings: Settings,
    verifier: WorkOSTokenVerifier,
    config: McpConfig,
    catalog_factory: Callable[[], Catalog] | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/v1/files", tags=["files"])
    writer = Depends(bearer_writer(verifier, config))

    async def change(doc_id: str, actor: str, deleted: bool) -> FileCard | JSONResponse:
        def run() -> FileCard:
            catalog = (catalog_factory or file_tools.make_catalog_factory(settings))()
            return catalog.set_deleted(doc_id, actor, deleted)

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

    @router.delete("/{doc_id}", response_model=FileCard)
    async def delete_file(
        doc_id: DocIdPath, access: Annotated[AccessToken, writer]
    ) -> FileCard | JSONResponse:
        """Soft-delete: hidden from listings and search; versions and bytes are kept."""
        return await change(doc_id, access.subject or "unknown", True)

    @router.post("/{doc_id}/restore", response_model=FileCard)
    async def restore_file(
        doc_id: DocIdPath, access: Annotated[AccessToken, writer]
    ) -> FileCard | JSONResponse:
        """Undo a soft delete. 409 if a live file now uses the same path."""
        return await change(doc_id, access.subject or "unknown", False)

    return router
