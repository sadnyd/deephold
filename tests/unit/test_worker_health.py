from fastapi.testclient import TestClient

from shared.config import Settings
from workers.app import create_app


def test_worker_health_returns_ok() -> None:
    client = TestClient(create_app(Settings(app_env="dev", git_sha="abc123")))

    response = client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "workers"
    assert body["commit"] == "abc123"
