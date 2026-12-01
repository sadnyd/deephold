"""REST upload API (Phase 3): `POST /v1/uploads` and `POST /v1/uploads/{doc_id}/{version}/confirm`.

Auth: the same WorkOS AuthKit bearer tokens, allowlist and scopes as `/mcp` (D-020, D-021, D-026);
both routes need `write`. The browser upload page (D-026) and scripts use these routes; agents use
MCP `upload_file`.
"""

import logging
from collections.abc import Callable
from typing import Annotated

import anyio
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Path, Request
from fastapi.responses import JSONResponse
from mcp.server.auth.provider import AccessToken

from api.mcp_server import WRITE, McpConfig, WorkOSTokenVerifier
from api.upload_service import make_upload_service, wake_worker
from shared.config import Settings
from shared.uploads import BeginUpload, UploadError, UploadResult, UploadService

log = logging.getLogger("api.uploads")


def bearer_writer(verifier: WorkOSTokenVerifier, config: McpConfig) -> Callable[..., object]:
    return bearer_scope(verifier, config, WRITE)


def bearer_scope(
    verifier: WorkOSTokenVerifier, config: McpConfig, scope: str
) -> Callable[..., object]:
    """FastAPI dependency: a valid AuthKit bearer token whose subject has `scope` (D-021)."""
    challenge = (
        f'Bearer resource_metadata="{config.resource_url.removesuffix("/mcp")}'
        '/.well-known/oauth-protected-resource/mcp"'
    )

    async def dependency(request: Request) -> AccessToken:
        header = request.headers.get("authorization", "")
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(401, "bearer token required", {"WWW-Authenticate": challenge})
        access = await verifier.verify_token(token.strip())
        if access is None:
            raise HTTPException(401, "invalid token", {"WWW-Authenticate": challenge})
        if scope not in access.scopes:
            raise HTTPException(403, f"this needs the '{scope}' scope")
        return access

    return dependency


def upload_router(
    settings: Settings,
    verifier: WorkOSTokenVerifier,
    config: McpConfig,
    service_factory: Callable[[Settings], UploadService] | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/v1/uploads", tags=["uploads"])
    writer = Depends(bearer_writer(verifier, config))

    def service() -> UploadService:
        return (service_factory or make_upload_service)(settings)

    async def run(fn: Callable[[], UploadResult]) -> UploadResult | JSONResponse:
        try:
            return await anyio.to_thread.run_sync(fn)
        except UploadError as exc:
            return JSONResponse({"error": exc.message}, status_code=exc.status)
        except Exception as exc:
            log.error("upload failed", extra={"fields": {"error": type(exc).__name__}})
            return JSONResponse({"error": "upload service unavailable"}, status_code=503)

    @router.post("", status_code=201, response_model=UploadResult)
    async def begin_upload(
        body: BeginUpload,
        access: Annotated[AccessToken, writer],
        background: BackgroundTasks,
    ) -> UploadResult | JSONResponse:
        """Start an upload. Returns a presigned PUT URL, or no URL when the bytes are already
        stored (`duplicate`) or the path already holds this exact file (`unchanged`)."""
        actor = access.subject or "unknown"
        result = await run(lambda: service().begin(body, actor))
        if isinstance(result, UploadResult) and result.outcome == "duplicate":
            background.add_task(wake_worker, settings)  # it may have queued a stage 1 job
        return result

    @router.post("/{doc_id}/{version}/confirm", response_model=UploadResult)
    async def confirm_upload(
        doc_id: Annotated[str, Path(pattern=r"^d_[0-9a-f]{16}$")],
        version: Annotated[int, Path(ge=1)],
        _: Annotated[AccessToken, writer],
        background: BackgroundTasks,
    ) -> UploadResult | JSONResponse:
        """Call after the PUT succeeds. Checks the stored size, marks the version `uploaded`
        and queues file-metadata extraction."""
        result = await run(lambda: service().confirm(doc_id, version))
        if isinstance(result, UploadResult):
            background.add_task(wake_worker, settings)
        return result

    return router
