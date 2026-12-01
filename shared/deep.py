"""Builds the `/health/deep` response shared by the API and the worker."""

from collections.abc import Callable, Mapping

from fastapi.responses import JSONResponse

from shared import __version__
from shared.config import Settings
from shared.health import run_checks
from shared.logs import request_id_var


def deep_health_response(
    service: str, settings: Settings, checks: Mapping[str, Callable[[], str]]
) -> JSONResponse:
    results = run_checks(checks, settings.secret_values())
    ok = all(r.ok for r in results)
    body = {
        "status": "ok" if ok else "fail",
        "service": service,
        "env": settings.app_env,
        "version": __version__,
        "commit": settings.git_sha,
        "request_id": request_id_var.get(),
        "checks": [r.model_dump() for r in results],
    }
    return JSONResponse(body, status_code=200 if ok else 503)
