"""Phase 0 exit test: run against the deployed system, not locally.

Passes when:
  1. GET {API_BASE_URL}/health returns status "ok" from the public API URL (Render).
  2. GET {WORKER_BASE_URL}/health returns status "ok" from the worker service (Render, D-015).

Run by .github/workflows/exit-tests.yml with API_BASE_URL and WORKER_BASE_URL.
Timeouts allow for a Render free service waking from sleep (up to ~1 minute).
"""

import os

import httpx
import pytest

pytestmark = pytest.mark.exit

API_BASE_URL = os.getenv("API_BASE_URL", "").rstrip("/")
WORKER_BASE_URL = os.getenv("WORKER_BASE_URL", "").rstrip("/")


@pytest.mark.skipif(not API_BASE_URL, reason="API_BASE_URL not set")
def test_api_health_is_ok() -> None:
    response = httpx.get(f"{API_BASE_URL}/health", timeout=120)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "api"


@pytest.mark.skipif(not WORKER_BASE_URL, reason="WORKER_BASE_URL not set")
def test_worker_health_is_ok() -> None:
    response = httpx.get(f"{WORKER_BASE_URL}/health", timeout=120)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "workers"
