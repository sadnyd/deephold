"""FastAPI entry point for the API (served on Render; see `render.yaml`).

Phase 0: public `/health` (liveness, no external calls).
Phase 1: `/health/deep` (token-protected) — one round trip to each service the API uses (B2, Neon,
Qdrant; Voyage from Phase 5, D-018), plus an API → worker call that writes to B2 and Neon,
with the request_id forwarded.
Phase 2: MCP server at `/mcp` (WorkOS AuthKit OAuth; see `api/mcp_server.py`).
Phase 3: upload API at `/v1/uploads` and soft delete/restore at `/v1/files` (same AuthKit tokens,
`write` scope; `api/uploads_api.py`, `api/files_api.py`), and the upload page at `/upload`
(`api/upload_page.py`, D-026).
Hosted web app (D-035): CORS for exactly `WEB_APP_URL`'s origin (bearer tokens, no cookies),
`GET /v1/files` to list the catalog, and its code exchange through `/upload/oauth/token`.
Users (D-043): `/internal/users` (internal token) to list, add, approve, restore, re-role and
remove users; every other route works in the caller's own workspace.
"""

import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from api.body_limit import BodyLimitMiddleware, mcp_body_limit
from api.files_api import files_router
from api.mcp_server import McpConfig, build_mcp, make_users, make_verifier, mcp_config
from api.upload_page import upload_page_router, web_client
from api.upload_service import wake_worker
from api.uploads_api import upload_router
from api.users_api import users_router
from shared import __version__
from shared.auth import make_internal_token_check
from shared.config import Settings, get_settings
from shared.deep import deep_health_response
from shared.health import API_SERVICES, NotConfiguredError, service_checks
from shared.logs import add_request_id_middleware, configure_logging, request_id_var
from shared.reprocess import ReprocessError, ReprocessRequest, reprocess

SERVICE = "api"
WORKER_TIMEOUT_S = 150.0  # the worker may be waking from sleep (up to ~1 min) before it runs checks


def check_worker_roundtrip(settings: Settings) -> str:
    """Ask the worker to write to B2 and Neon; proves API → worker reachability and auth."""
    if not settings.worker_base_url or settings.internal_api_token is None:
        missing = [
            name
            for name, value in (
                ("WORKER_BASE_URL", settings.worker_base_url),
                ("INTERNAL_API_TOKEN", settings.internal_api_token),
            )
            if not value
        ]
        raise NotConfiguredError("not configured: " + ", ".join(missing))
    response = httpx.post(
        f"{settings.worker_base_url.rstrip('/')}/internal/roundtrip",
        headers={
            "Authorization": f"Bearer {settings.internal_api_token.get_secret_value()}",
            "X-Request-ID": request_id_var.get(),
        },
        timeout=WORKER_TIMEOUT_S,
    )
    try:
        body = response.json()
    except ValueError:
        raise RuntimeError(f"worker HTTP {response.status_code}, non-JSON reply") from None
    if response.status_code != 200 or body.get("status") != "ok":
        failed = [f"{c['name']}: {c['detail']}" for c in body.get("checks", []) if not c["ok"]]
        raise RuntimeError(f"worker HTTP {response.status_code}; " + "; ".join(failed))
    if body.get("request_id") != request_id_var.get():
        raise RuntimeError("worker did not receive this request_id")
    return f"worker wrote to B2 and Neon (request_id forwarded, commit {body['commit'][:7]})"


def api_checks(settings: Settings) -> dict[str, Callable[[], str]]:
    checks = {k: v for k, v in service_checks(settings).items() if k in API_SERVICES}
    checks["worker_roundtrip"] = lambda: check_worker_roundtrip(settings)
    return checks


class _AuthServerMetadataCache:
    """AuthKit's OAuth metadata, re-served at our origin for clients that look for it there."""

    def __init__(self, issuer: str) -> None:
        self.issuer = issuer
        self._value: dict[str, Any] | None = None
        self._fetched_at = 0.0

    def get(self) -> dict[str, Any]:
        if self._value is None or time.monotonic() - self._fetched_at > 3600:
            response = httpx.get(
                f"{self.issuer}/.well-known/oauth-authorization-server", timeout=10
            )
            response.raise_for_status()
            value = response.json()  # ValueError on non-JSON, handled by the route
            if not isinstance(value, dict) or value.get("issuer") != self.issuer:
                raise ValueError("authorization server metadata has an unexpected issuer")
            self._value = value
            self._fetched_at = time.monotonic()
        return self._value


def _protected_resource_metadata(config: McpConfig) -> dict[str, Any]:
    return {
        "resource": config.resource_url,
        "authorization_servers": [config.issuer],
        "bearer_methods_supported": ["header"],
    }


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(SERVICE, settings.log_level)
    config = mcp_config(settings)
    # One user directory for the verifier and the admin routes, so admin changes clear its cache.
    users = make_users(settings)
    verifier = make_verifier(settings, config, users) if config else None
    mcp = build_mcp(settings, config, verifier) if config else None

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if mcp is None:
            yield
            return
        async with mcp[0].session_manager.run():
            yield

    app = FastAPI(title="Deephold API", version=__version__, lifespan=lifespan)
    add_request_id_middleware(app)
    # Refuse oversized bodies before auth or parsing; `/mcp` allows one base64 `upload_file`.
    app.add_middleware(
        BodyLimitMiddleware,
        limits={"/mcp": mcp_body_limit(settings.mcp_upload_max_bytes)},
    )
    web = web_client(settings.web_app_url)
    if web is not None:
        # Added last, so outermost of ours: preflights and handled errors (401/403/422) get
        # CORS headers. An unhandled 500 does not (Starlette's ServerErrorMiddleware is outside);
        # routes the web app calls catch their own errors and return JSON instead.
        app.add_middleware(
            CORSMiddleware,
            allow_origins=[web.origin],
            allow_methods=["GET", "POST", "DELETE"],
            allow_headers=["Authorization", "Content-Type"],
            allow_credentials=False,
            max_age=600,
        )
    require_token = make_internal_token_check(settings)

    @app.get("/health")
    def health() -> dict[str, str]:
        """Liveness check. Touches no external service."""
        return {
            "status": "ok",
            "service": SERVICE,
            "env": settings.app_env,
            "version": __version__,
            "commit": settings.git_sha,
        }

    @app.get("/health/deep", dependencies=[Depends(require_token)])
    def health_deep() -> JSONResponse:
        """One real round trip per external service, plus API → worker. 503 if any fails."""
        return deep_health_response(SERVICE, settings, api_checks(settings))

    @app.post("/internal/reprocess", dependencies=[Depends(require_token)])
    def internal_reprocess(req: ReprocessRequest) -> JSONResponse:
        """Re-run one version from a stage (internal token only; no MCP tool, D-036)."""
        if settings.database_url is None:
            return JSONResponse({"error": "catalog not configured"}, status_code=503)
        try:
            result = reprocess(settings.database_url.get_secret_value(), req.workspace, req)
        except ReprocessError as exc:
            return JSONResponse({"error": str(exc)}, status_code=exc.status)
        wake_worker(settings)
        return JSONResponse(result.model_dump(), status_code=202)

    app.include_router(users_router(users, require_token))

    if config is None or mcp is None:

        @app.api_route("/mcp", methods=["GET", "POST", "DELETE"], include_in_schema=False)
        def mcp_not_configured() -> JSONResponse:
            return JSONResponse(
                {"error": "MCP not configured: set AUTHKIT_DOMAIN and PUBLIC_BASE_URL"},
                status_code=503,
            )

        return app

    auth_server_metadata = _AuthServerMetadataCache(config.issuer)

    @app.get("/.well-known/oauth-protected-resource", include_in_schema=False)
    def protected_resource_root() -> dict[str, Any]:
        """Same as the SDK's /.well-known/oauth-protected-resource/mcp, for clients that
        look at the origin root."""
        return _protected_resource_metadata(config)

    @app.get("/.well-known/oauth-authorization-server", include_in_schema=False)
    def authorization_server_metadata() -> JSONResponse:
        """AuthKit's metadata, unchanged, for clients that skip protected-resource discovery."""
        try:
            return JSONResponse(auth_server_metadata.get())
        except (httpx.HTTPError, ValueError):
            return JSONResponse({"error": "authorization server unavailable"}, status_code=502)

    assert verifier is not None
    app.include_router(upload_router(settings, verifier, config))
    app.include_router(files_router(settings, verifier, config))
    app.include_router(upload_page_router(config, auth_server_metadata.get, web=web))

    # Last: the MCP app serves /mcp and /.well-known/oauth-protected-resource/mcp; the routes
    # above take precedence.
    app.mount("/", mcp[1])
    return app


app = create_app()
