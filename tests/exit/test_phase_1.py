"""Phase 1 exit test: /health/deep is green from the API and from the worker.

The API's run includes an API → worker call that writes to B2 and Neon with the request_id
forwarded. Run by .github/workflows/exit-tests.yml with API_BASE_URL, WORKER_BASE_URL and
INTERNAL_API_TOKEN. Each run makes 1 Voyage embedding and 1 Groq completion and checks the
LlamaParse key with a credit-free call (worker only).
"""

import os

import httpx
import pytest

pytestmark = pytest.mark.exit

API_BASE_URL = os.getenv("API_BASE_URL", "").rstrip("/")
WORKER_BASE_URL = os.getenv("WORKER_BASE_URL", "").rstrip("/")
TOKEN = os.getenv("INTERNAL_API_TOKEN", "")

WORKER_CHECKS = {"b2", "neon", "qdrant", "voyage", "groq", "llamaparse"}
API_CHECKS = {"b2", "neon", "qdrant", "voyage", "worker_roundtrip"}  # D-018; Voyage from Phase 5


def _deep(base_url: str) -> dict[str, object]:
    response = httpx.get(
        f"{base_url}/health/deep",
        headers={"Authorization": f"Bearer {TOKEN}", "X-Request-ID": "exit-phase-1"},
        timeout=240,  # cold start of the service (and, for the API, of the worker)
    )
    body: dict[str, object] = response.json()
    checks = body.get("checks", [])
    assert isinstance(checks, list)
    failed = [f"{c['name']}: {c['detail']}" for c in checks if not c["ok"]]
    assert response.status_code == 200 and body["status"] == "ok", failed
    assert body["request_id"] == "exit-phase-1"
    return body


@pytest.mark.skipif(
    not (API_BASE_URL and TOKEN), reason="API_BASE_URL or INTERNAL_API_TOKEN not set"
)
def test_api_deep_health_is_green() -> None:
    body = _deep(API_BASE_URL)
    names = {c["name"] for c in body["checks"]}  # type: ignore[attr-defined]
    assert names == API_CHECKS


@pytest.mark.skipif(
    not (WORKER_BASE_URL and TOKEN), reason="WORKER_BASE_URL or INTERNAL_API_TOKEN not set"
)
def test_worker_deep_health_is_green() -> None:
    body = _deep(WORKER_BASE_URL)
    names = {c["name"] for c in body["checks"]}  # type: ignore[attr-defined]
    assert names == WORKER_CHECKS
