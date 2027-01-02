"""Typed environment configuration for FoodWise AI (loads secrets safely from .env)."""

from functools import lru_cache
import json
from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AliasChoices, AnyHttpUrl, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_ROOT_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Application settings validated fail-fast at startup via Pydantic v2."""

    model_config = SettingsConfigDict(
        env_file=(_ROOT_DIR / ".env", _BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: Literal["development", "staging", "production"] = "development"
    default_timezone: str = "Africa/Cairo"

    # PostgreSQL direct connection for psycopg + RLS transactions (server-side only)
    database_url: SecretStr
    db_pool_min_size: int = Field(default=1, ge=1, le=20)
    db_pool_max_size: int = Field(default=10, ge=1, le=50)

    # Supabase credentials (SecretStr masks secrets in logs and stack traces)
    supabase_url: AnyHttpUrl = Field(
        validation_alias=AliasChoices("supabase_url", "vite_supabase_url")
    )
    supabase_anon_key: SecretStr = Field(
        validation_alias=AliasChoices("supabase_anon_key", "vite_supabase_anon_key")
    )
    # Strictly server-side; optional until privileged admin/worker flows need it
    supabase_service_role_key: SecretStr | None = None
    # Optional Vercel Deploy Hook URL for Admin Hard Server Redeploy (server-side only)
    vercel_deploy_hook_url: SecretStr | None = None

    # Gemini API credentials & models (optional in MVP 1A; required for MVP 1B+ AI calls)
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-2.5-flash"
    gemini_embedding_model: str = "gemini-embedding-001"
    embedding_dimensions: int = Field(default=768, gt=0)

    # External product & nutrition data sources (Open Food Facts + USDA FDC)
    open_food_facts_base_url: AnyHttpUrl = AnyHttpUrl("https://world.openfoodfacts.org")
    usda_fdc_api_key: SecretStr | None = None
    http_timeout_seconds: float = Field(default=10.0, gt=0, le=60.0)

    # Browser origins allowed to call FastAPI (comma-separated string or JSON list in env)
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:5173"]
    )

    @field_validator("default_timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Invalid IANA timezone: {value!r}") from exc
        return value

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value().strip()
        if not raw.startswith(("postgresql://", "postgres://")):
            raise ValueError("database_url must start with 'postgresql://' or 'postgres://'")
        return SecretStr(raw)

    @field_validator(
        "supabase_anon_key",
        "supabase_service_role_key",
        "gemini_api_key",
        "usda_fdc_api_key",
        "vercel_deploy_hook_url",
    )
    @classmethod
    def validate_non_empty_secret(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        raw = value.get_secret_value().strip()
        if not raw:
            raise ValueError("Secret value cannot be empty or whitespace")
        return SecretStr(raw)

    @field_validator("vercel_deploy_hook_url")
    @classmethod
    def validate_vercel_deploy_hook_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        raw = value.get_secret_value().strip()
        if not raw.startswith("https://api.vercel.com/"):
            raise ValueError("vercel_deploy_hook_url must start with 'https://api.vercel.com/'")
        return SecretStr(raw)

    @field_validator("cors_origins", mode="before")
    @classmethod
    def validate_cors_origins(cls, value: object) -> list[str]:
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                raise ValueError("cors_origins must contain at least one valid http(s) origin")
            if raw.startswith("["):
                try:
                    parsed = json.loads(raw)
                except ValueError as exc:
                    raise ValueError("cors_origins JSON value is invalid") from exc
                if not isinstance(parsed, list):
                    raise ValueError("cors_origins JSON value must be a list of origins")
                items: list[object] = parsed
            else:
                items = [part for part in raw.split(",")]
        elif isinstance(value, (list, tuple)):
            items = list(value)
        else:
            raise ValueError("cors_origins must be a comma-separated string or list of origins")

        cleaned: list[str] = []
        seen: set[str] = set()
        for item in items:
            if not isinstance(item, str):
                raise ValueError("Each cors_origins entry must be a string")
            origin = item.strip().rstrip("/")
            if not origin:
                continue
            if origin == "*" or " " in origin or not origin.startswith(("http://", "https://")) or origin in {"http://", "https://"}:
                raise ValueError(f"Invalid CORS origin: {item!r}")
            if origin not in seen:
                seen.add(origin)
                cleaned.append(origin)

        if not cleaned:
            raise ValueError("cors_origins must contain at least one valid http(s) origin")
        return cleaned

    @model_validator(mode="after")
    def validate_pool_bounds(self) -> "Settings":
        if self.db_pool_max_size < self.db_pool_min_size:
            raise ValueError("db_pool_max_size must be >= db_pool_min_size")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached Settings instance; call get_settings.cache_clear() in tests."""
    return Settings()
