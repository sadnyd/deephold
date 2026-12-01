"""Worker service: a second Render free web service, separate from the API (D-015).

Phase 0: only `/health`, which proves the worker deploys and answers on its own URL.
From Phase 3 it runs the ingestion stages; parsing (stage 2, Xberg + LlamaParse fallback, D-014)
lands here in Phase 4. Keeping it apart from the API means a heavy file cannot slow down or
crash agent tool calls on the 0.1 CPU / 512 MB free instance.
Run:  uvicorn workers.app:app   (Render does this; see render.yaml)
"""

from fastapi import FastAPI

from shared import __version__
from shared.config import Settings, get_settings


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(title="Deephold Worker", version=__version__)

    @app.get("/health")
    def health() -> dict[str, str]:
        """Liveness check. Touches no external service."""
        return {
            "status": "ok",
            "service": "workers",
            "env": settings.app_env,
            "version": __version__,
            "commit": settings.git_sha,
        }

    return app


app = create_app()
