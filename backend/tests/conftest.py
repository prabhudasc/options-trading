from __future__ import annotations

import pytest

from app.config import get_settings


@pytest.fixture(autouse=True)
def _isolate_test_env_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent host backend/.env API_AUTH_KEY / REQUIRE_API_AUTH from leaking into unit tests.

    Tests that verify authentication pass explicit Settings(api_auth_key=...) or call
    monkeypatch.setenv(...) directly, which overrides these defaults.
    """
    monkeypatch.setenv("API_AUTH_KEY", "")
    monkeypatch.setenv("REQUIRE_API_AUTH", "false")
    monkeypatch.setenv("API_HOST", "127.0.0.1")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
