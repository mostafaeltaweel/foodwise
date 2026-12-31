"""Unit tests for typed startup configuration and .env.example alignment."""

import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings, get_settings

ROOT_DIR = Path(__file__).resolve().parents[2]
ENV_EXAMPLE_PATH = ROOT_DIR / ".env.example"

BASE_ENV = {
    "database_url": "postgresql://postgres:test-pass@localhost:5432/foodwise",
    "supabase_url": "https://example.supabase.co",
    "supabase_anon_key": "anon-test-key",
}


@pytest.fixture(autouse=True)
def clean_settings_env(monkeypatch: pytest.MonkeyPatch):
    """Isolate tests from host env vars and lru_cache state."""
    for field_name in Settings.model_fields:
        monkeypatch.delenv(field_name.upper(), raising=False)
    monkeypatch.delenv("VITE_SUPABASE_URL", raising=False)
    monkeypatch.delenv("VITE_SUPABASE_ANON_KEY", raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_settings_loads_valid_defaults_and_masks_secrets() -> None:
    settings = Settings(_env_file=None, **BASE_ENV)

    assert settings.app_env == "development"
    assert settings.default_timezone == "Africa/Cairo"
    assert settings.db_pool_min_size == 1
    assert settings.db_pool_max_size == 10
    assert settings.supabase_service_role_key is None
    assert settings.gemini_api_key is None
    assert str(settings.database_url) == "**********"
    assert str(settings.supabase_anon_key) == "**********"
    assert settings.database_url.get_secret_value() == BASE_ENV["database_url"]


def test_settings_accepts_and_trims_optional_secrets() -> None:
    settings = Settings(
        _env_file=None,
        **BASE_ENV,
        supabase_service_role_key="  srv-secret-key  ",
        gemini_api_key="  gem-secret-key  ",
    )

    assert settings.supabase_service_role_key is not None
    assert settings.gemini_api_key is not None
    assert str(settings.supabase_service_role_key) == "**********"
    assert str(settings.gemini_api_key) == "**********"
    assert settings.supabase_service_role_key.get_secret_value() == "srv-secret-key"
    assert settings.gemini_api_key.get_secret_value() == "gem-secret-key"


@pytest.mark.parametrize("missing_key", ["database_url", "supabase_url", "supabase_anon_key"])
def test_settings_rejects_missing_required_fields(missing_key: str) -> None:
    payload = {k: v for k, v in BASE_ENV.items() if k != missing_key}
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **payload)


@pytest.mark.parametrize(
    "overrides",
    [
        {"database_url": "http://not-postgres"},
        {"database_url": "   "},
        {"supabase_anon_key": "   "},
        {"supabase_service_role_key": "   "},
        {"gemini_api_key": "   "},
        {"default_timezone": "Mars/Olympus"},
        {"db_pool_min_size": 10, "db_pool_max_size": 2},
    ],
)
def test_settings_rejects_invalid_values(overrides: dict) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{**BASE_ENV, **overrides})


def test_settings_accepts_vite_supabase_env_aliases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", BASE_ENV["database_url"])
    monkeypatch.setenv("VITE_SUPABASE_URL", "https://vite-fallback.supabase.co")
    monkeypatch.setenv("VITE_SUPABASE_ANON_KEY", "vite-anon-key")

    fallback = Settings(_env_file=None)
    assert str(fallback.supabase_url) == "https://vite-fallback.supabase.co/"
    assert fallback.supabase_anon_key.get_secret_value() == "vite-anon-key"

    # Explicit SUPABASE_* always takes precedence over VITE_SUPABASE_*
    monkeypatch.setenv("SUPABASE_URL", "https://primary.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "primary-anon-key")
    primary = Settings(_env_file=None)
    assert str(primary.supabase_url) == "https://primary.supabase.co/"
    assert primary.supabase_anon_key.get_secret_value() == "primary-anon-key"


def test_env_example_matches_settings_schema() -> None:
    assert ENV_EXAMPLE_PATH.is_file()
    settings = Settings(_env_file=ENV_EXAMPLE_PATH)

    assert settings.app_env == "development"
    assert settings.default_timezone == "Africa/Cairo"
    assert settings.supabase_service_role_key is None
    assert settings.gemini_api_key is None

    text = ENV_EXAMPLE_PATH.read_text(encoding="utf-8")
    found_keys = re.findall(r"^\s*#?\s*([A-Z][A-Z0-9_]*)=", text, flags=re.MULTILINE)
    assert found_keys
    unknown_keys = [k for k in found_keys if k.lower() not in Settings.model_fields]
    assert unknown_keys == []
