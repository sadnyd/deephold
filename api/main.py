"""FastAPI entry point for the API (served on Render; see `render.yaml`).

Phase 0: public `/health` (liveness, no external calls).
Phase 1: `/health/deep` (token-protected) — one round trip to each service the API uses (B2, Neon,
Qdrant; Voyage from Phase 5, D-018), plus an API → worker call that writes to B2 and Neon,
with the request_id forwarded.
Later phases mount `/mcp` (P2) and the upload routes (P3) here.
"""

from collections.abc import Callable

import httpx
from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse

from shared import __version__
from shared.auth import make_internal_token_check
from shared.config import Settings, get_settings
from shared.deep import deep_health_response
from shared.health import API_SERVICES, NotConfiguredError, service_checks
from shared.logs import add_request_id_middleware, configure_logging, request_id_var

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


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(SERVICE, settings.log_level)
    app = FastAPI(title="Deephold API", version=__version__)
    add_request_id_middleware(app)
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

    return app


app = create_app()
