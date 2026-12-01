from fastapi.testclient import TestClient

from api.main import create_app
from shared.config import Settings


def test_health_returns_ok() -> None:
    client = TestClient(create_app(Settings(app_env="dev", git_sha="abc123")))

    response = client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "api"
    assert body["env"] == "dev"
    assert body["commit"] == "abc123"


def test_health_needs_no_external_services() -> None:
    # /health must work with default settings and no credentials at all.
    client = TestClient(create_app(Settings()))
    assert client.get("/health").status_code == 200
