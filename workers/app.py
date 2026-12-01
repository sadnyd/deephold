"""Worker service: a second Render free web service, separate from the API (D-015).

Phase 0: `/health` (liveness).
Phase 1: `/health/deep` (token-protected) runs the same service checks from inside the worker, and
`POST /internal/roundtrip` lets the API prove it can reach the worker, which writes to B2 and Neon.
From Phase 3 it runs the ingestion stages; parsing (Xberg + LlamaParse fallback, D-014) in Phase 4.
Run:  uvicorn workers.app:app   (Render does this; see render.yaml)
"""

from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse

from shared import __version__
from shared.auth import make_internal_token_check
from shared.config import Settings, get_settings
from shared.deep import deep_health_response
from shared.health import check_b2, check_neon, service_checks
from shared.logs import add_request_id_middleware, configure_logging

SERVICE = "workers"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(SERVICE, settings.log_level)
    app = FastAPI(title="Deephold Worker", version=__version__)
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
        """The same service checks as the API, run from inside the worker."""
        return deep_health_response(SERVICE, settings, service_checks(settings))

    @app.post("/internal/roundtrip", dependencies=[Depends(require_token)])
    def roundtrip() -> JSONResponse:
        """Called by the API: write to B2 and Neon, echo the forwarded request_id."""
        checks = {"b2": lambda: check_b2(settings), "neon": lambda: check_neon(settings)}
        return deep_health_response(SERVICE, settings, checks)

    return app


app = create_app()
