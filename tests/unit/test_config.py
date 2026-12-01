import pytest
from pydantic import ValidationError

from shared.config import Settings


def test_env_vars_are_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("GIT_SHA", "deadbeef")

    settings = Settings()

    assert settings.app_env == "prod"
    assert settings.git_sha == "deadbeef"


def test_unknown_env_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "staging")
    with pytest.raises(ValidationError):
        Settings()
