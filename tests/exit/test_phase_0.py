"""Phase 0 exit test: run against the deployed system, not locally.

Passes when:
  1. GET {API_BASE_URL}/health returns status "ok" from the public Cloud Run URL.
  2. The deployed Modal function `ping` answers from the chosen Modal environment.

Run by .github/workflows/exit-tests.yml with:
  API_BASE_URL, MODAL_TOKEN_ID, MODAL_TOKEN_SECRET, MODAL_ENVIRONMENT
"""

import os

import httpx
import pytest

pytestmark = pytest.mark.exit

API_BASE_URL = os.getenv("API_BASE_URL", "").rstrip("/")
MODAL_ENVIRONMENT = os.getenv("MODAL_ENVIRONMENT", "dev")


@pytest.mark.skipif(not API_BASE_URL, reason="API_BASE_URL not set")
def test_cloud_run_health_is_ok() -> None:
    response = httpx.get(f"{API_BASE_URL}/health", timeout=30)

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


@pytest.mark.skipif(not os.getenv("MODAL_TOKEN_ID"), reason="Modal credentials not set")
def test_modal_ping_answers() -> None:
    modal = pytest.importorskip("modal")

    ping = modal.Function.from_name(
        "deephold-workers", "ping", environment_name=MODAL_ENVIRONMENT
    )

    assert ping.remote() == {"status": "ok", "service": "workers"}
