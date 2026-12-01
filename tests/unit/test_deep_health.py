"""/health/deep auth, missing-config reporting, aggregation and request_id handling (no network)."""

from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

import api.main
import workers.app
from shared.config import Settings
from shared.health import CheckResult, run_checks, scrub

TOKEN = "test-token-123456"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def settings(**overrides: object) -> Settings:
    return Settings(
        app_env="dev", git_sha="abc123", internal_api_token=SecretStr(TOKEN), **overrides
    )  # type: ignore[arg-type]


@pytest.mark.parametrize("module", [api.main, workers.app])
def test_deep_health_rejects_missing_or_wrong_token(module: object) -> None:
    client = TestClient(module.create_app(settings()))  # type: ignore[attr-defined]
    assert client.get("/health/deep").status_code == 401
    assert client.get("/health/deep", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_deep_health_fails_closed_without_configured_token() -> None:
    client = TestClient(api.main.create_app(Settings()))
    assert client.get("/health/deep", headers=AUTH).status_code == 503


@pytest.mark.parametrize(
    ("module", "expected"),
    [
        (api.main, {"b2", "neon", "qdrant", "voyage", "groq", "worker_roundtrip"}),
        (workers.app, {"b2", "neon", "qdrant", "voyage", "groq"}),
    ],
)
def test_deep_health_reports_missing_config_by_name(module: object, expected: set[str]) -> None:
    client = TestClient(module.create_app(settings()))  # type: ignore[attr-defined]

    response = client.get("/health/deep", headers=AUTH)

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "fail"
    assert {c["name"] for c in body["checks"]} == expected
    assert all(c["detail"].startswith("not configured:") for c in body["checks"])
    neon = next(c for c in body["checks"] if c["name"] == "neon")
    assert neon["detail"] == "not configured: DATABASE_URL"


def test_deep_health_ok_when_all_checks_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_checks(_: Settings) -> dict[str, Callable[[], str]]:
        return {"b2": lambda: "fine", "neon": lambda: "fine"}

    monkeypatch.setattr(api.main, "api_checks", fake_checks)
    client = TestClient(api.main.create_app(settings()))

    response = client.get("/health/deep", headers={**AUTH, "X-Request-ID": "req-42"})

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["request_id"] == "req-42"
    assert response.headers["X-Request-ID"] == "req-42"


def test_worker_roundtrip_requires_token() -> None:
    client = TestClient(workers.app.create_app(settings()))
    assert client.post("/internal/roundtrip").status_code == 401


def test_invalid_request_id_is_replaced() -> None:
    client = TestClient(api.main.create_app(settings()))
    response = client.get("/health", headers={"X-Request-ID": "bad id with spaces"})
    assert response.headers["X-Request-ID"] != "bad id with spaces"
    assert len(response.headers["X-Request-ID"]) == 32


def test_failures_are_scrubbed_of_secrets() -> None:
    secret = "super-secret-value"

    def boom() -> str:
        raise RuntimeError(f"could not connect with {secret}")

    [result] = run_checks({"x": boom}, [secret])

    assert isinstance(result, CheckResult)
    assert not result.ok
    assert secret not in result.detail
    assert "***" in result.detail
    assert scrub("abc super-secret-value", [secret]) == "abc ***"


def test_secret_values_excludes_unset_and_short() -> None:
    s = Settings(internal_api_token=SecretStr("x"), groq_api_key=SecretStr("gsk-long-enough"))
    assert s.secret_values() == ["gsk-long-enough"]
