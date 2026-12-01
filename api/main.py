"""FastAPI entry point for the API (served on Render; see `render.yaml`).

Phase 0: a single public `/health` endpoint that proves the deploy pipeline works.
Later phases mount `/health/deep` (P1), `/mcp` (P2) and the upload routes (P3) here.
"""

from fastapi import FastAPI

from shared import __version__
from shared.config import Settings, get_settings


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(title="Deephold API", version=__version__)

    @app.get("/health")
    def health() -> dict[str, str]:
        """Liveness check. Touches no external service (that is /health/deep, Phase 1)."""
        return {
            "status": "ok",
            "service": "api",
            "env": settings.app_env,
            "version": __version__,
            "commit": settings.git_sha,
        }

    return app


app = create_app()
