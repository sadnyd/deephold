"""Modal app for background work.

Phase 0: a placeholder `ping` function that proves `modal deploy` from CI works.
Deploy:  modal deploy --env dev workers/app.py   (CI does this; see .github/workflows)
"""

import modal

APP_NAME = "deephold-workers"

app = modal.App(APP_NAME)
image = modal.Image.debian_slim(python_version="3.12")


@app.function(image=image, timeout=60)
def ping() -> dict[str, str]:
    """Return a fixed payload so the exit test can confirm the worker is reachable."""
    return {"status": "ok", "service": "workers"}
