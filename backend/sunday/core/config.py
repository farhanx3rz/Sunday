"""Application configuration with security settings separated from regular settings."""

import json
import secrets
from functools import lru_cache
from pathlib import Path
from typing import Any, List, Set, Union

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Non-sensitive application settings."""

    app_name: str = Field(
        default="sunday",
        validation_alias=AliasChoices("SUNDAY_APP_NAME", "APP_NAME", "app_name"),
    )
    debug: bool = Field(
        default=False,
        validation_alias=AliasChoices("SUNDAY_DEBUG", "DEBUG", "debug"),
    )
    environment: str = Field(
        default="development",
        validation_alias=AliasChoices("SUNDAY_ENV", "ENVIRONMENT", "environment"),
    )
    database_url: str = Field(
        default="postgresql+asyncpg://sunday:sunday@127.0.0.1:5432/sunday",
        validation_alias=AliasChoices("SUNDAY_DATABASE_URL", "DATABASE_URL", "database_url"),
    )
    api_host: str = Field(
        default="127.0.0.1",
        validation_alias=AliasChoices("SUNDAY_API_HOST", "API_HOST", "api_host"),
    )
    api_port: int = Field(
        default=8000,
        validation_alias=AliasChoices("SUNDAY_API_PORT", "API_PORT", "api_port"),
    )
    operating_mode: str = Field(
        default="local",
        validation_alias=AliasChoices("SUNDAY_OPERATING_MODE", "OPERATING_MODE", "operating_mode"),
    )
    autonomy_mode: str = Field(
        default="restricted",
        validation_alias=AliasChoices("SUNDAY_AUTONOMY_MODE", "AUTONOMY_MODE", "autonomy_mode"),
    )
    offline_lock: str = Field(
        default="unlocked",
        validation_alias=AliasChoices("SUNDAY_OFFLINE_LOCK", "OFFLINE_LOCK", "offline_lock"),
    )
    allow_local_browser_egress: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "SUNDAY_ALLOW_LOCAL_BROWSER_EGRESS",
            "ALLOW_LOCAL_BROWSER_EGRESS",
            "allow_local_browser_egress",
        ),
    )
    document_markitdown_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "SUNDAY_DOCUMENT_MARKITDOWN_ENABLED",
            "DOCUMENT_MARKITDOWN_ENABLED",
            "document_markitdown_enabled",
        ),
    )
    document_allow_network_conversion: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "SUNDAY_DOCUMENT_ALLOW_NETWORK_CONVERSION",
            "DOCUMENT_ALLOW_NETWORK_CONVERSION",
            "document_allow_network_conversion",
        ),
    )
    document_allow_ocr: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "SUNDAY_DOCUMENT_ALLOW_OCR",
            "DOCUMENT_ALLOW_OCR",
            "document_allow_ocr",
        ),
    )
    document_allow_audio_transcription: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "SUNDAY_DOCUMENT_ALLOW_AUDIO_TRANSCRIPTION",
            "DOCUMENT_ALLOW_AUDIO_TRANSCRIPTION",
            "document_allow_audio_transcription",
        ),
    )
    document_allow_markitdown_plugins: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "SUNDAY_DOCUMENT_ALLOW_MARKITDOWN_PLUGINS",
            "DOCUMENT_ALLOW_MARKITDOWN_PLUGINS",
            "document_allow_markitdown_plugins",
        ),
    )
    ollama_base_url: str = Field(
        default="http://127.0.0.1:11434",
        validation_alias=AliasChoices("SUNDAY_OLLAMA_BASE_URL", "OLLAMA_BASE_URL", "ollama_base_url"),
    )
    omniroute_base_url: str = Field(
        default="http://host.docker.internal:20128/v1",
        validation_alias=AliasChoices("SUNDAY_OMNIROUTE_BASE_URL", "OMNIROUTE_BASE_URL", "omniroute_base_url"),
    )
    omniroute_model: str = Field(
        default="auto/gpt",
        validation_alias=AliasChoices("SUNDAY_OMNIROUTE_MODEL", "OMNIROUTE_MODEL", "omniroute_model"),
    )
    gemini_base_url: str = Field(
        default="https://generativelanguage.googleapis.com/v1beta/openai",
        validation_alias=AliasChoices("SUNDAY_GEMINI_BASE_URL", "GEMINI_BASE_URL", "gemini_base_url"),
    )
    gemini_model: str = Field(
        default="gemini-2.5-flash",
        validation_alias=AliasChoices("SUNDAY_GEMINI_MODEL", "GEMINI_MODEL", "gemini_model"),
    )
    allowed_hosts: Union[Set[str], str] = Field(
        default_factory=set,
        validation_alias=AliasChoices("SUNDAY_ALLOWED_HOSTS", "ALLOWED_HOSTS", "allowed_hosts"),
    )
    cors_allowed_origins: Union[List[str], str] = Field(
        default_factory=lambda: [
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "http://127.0.0.1:5174",
            "http://localhost:5174",
            "http://localhost",
            "https://localhost",
            "capacitor://localhost",
            "tauri://localhost",
            "http://tauri.localhost",
            "https://tauri.localhost",
        ],
        validation_alias=AliasChoices(
            "SUNDAY_ALLOWED_ORIGINS",
            "SUNDAY_CORS_ALLOWED_ORIGINS",
            "CORS_ALLOWED_ORIGINS",
            "cors_allowed_origins",
        ),
    )

    model_config = SettingsConfigDict(
        env_file=(".env", str(Path(__file__).resolve().parents[3] / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @field_validator("allowed_hosts", mode="before")
    @classmethod
    def _parse_allowed_hosts(cls, v: Any) -> Set[str]:
        if v is None:
            return set()
        if isinstance(v, set):
            return v
        if isinstance(v, (list, tuple)):
            return set(v)
        if isinstance(v, str):
            s = v.strip()
            if not s:
                return set()
            if s.startswith("[") and s.endswith("]"):
                try:
                    loaded = json.loads(s)
                    return set(loaded) if isinstance(loaded, list) else {str(loaded)}
                except Exception:
                    pass
            return {item.strip() for item in s.split(",") if item.strip()}
        return set()

    @field_validator("cors_allowed_origins", mode="before")
    @classmethod
    def _parse_cors_allowed_origins(cls, v: Any) -> List[str]:
        if v is None:
            return []
        if isinstance(v, list):
            return v
        if isinstance(v, (set, tuple)):
            return list(v)
        if isinstance(v, str):
            s = v.strip()
            if not s:
                return []
            if s.startswith("[") and s.endswith("]"):
                try:
                    loaded = json.loads(s)
                    return list(loaded) if isinstance(loaded, list) else [str(loaded)]
                except Exception:
                    pass
            return [item.strip() for item in s.split(",") if item.strip()]
        return []


def _get_or_create_local_secret_key() -> str:
    """Generate and persist a random local secret key on first run (never ship a static dev secret)."""
    import os

    env_val = (os.environ.get("SUNDAY_SECRET_KEY") or os.environ.get("SECRET_KEY") or "").strip()
    if env_val:
        return env_val
    secret_path = Path.home() / ".sunday" / "secret_key"
    try:
        if secret_path.exists():
            stored = secret_path.read_text(encoding="utf-8").strip()
            if len(stored) >= 32:
                return stored
        secret_path.parent.mkdir(parents=True, exist_ok=True)
        generated = secrets.token_hex(32)
        secret_path.write_text(generated, encoding="utf-8")
        try:
            os.chmod(secret_path, 0o600)
        except OSError:
            pass
        return generated
    except OSError:
        return secrets.token_hex(32)


class SecretSettings(BaseSettings):
    """Sensitive settings that should never be logged or exposed in diagnostics."""

    secret_key: str = Field(
        default_factory=_get_or_create_local_secret_key,
        validation_alias=AliasChoices("SUNDAY_SECRET_KEY", "SECRET_KEY", "secret_key"),
    )
    auth_token_ttl_seconds: int = Field(
        default=0,
        validation_alias=AliasChoices("SUNDAY_AUTH_TOKEN_TTL_SECONDS", "AUTH_TOKEN_TTL_SECONDS", "auth_token_ttl_seconds"),
        description="Token TTL in seconds. 0 = no expiry. Default 0 for desktop app persistence.",
    )
    auth_rate_limit_max_failures: int = Field(
        default=5,
        validation_alias=AliasChoices("SUNDAY_AUTH_RATE_LIMIT_MAX_FAILURES", "AUTH_RATE_LIMIT_MAX_FAILURES", "auth_rate_limit_max_failures"),
        description="Maximum failed authentication attempts before temporary lockout.",
    )
    auth_rate_limit_window_seconds: int = Field(
        default=60,
        validation_alias=AliasChoices("SUNDAY_AUTH_RATE_LIMIT_WINDOW_SECONDS", "AUTH_RATE_LIMIT_WINDOW_SECONDS", "auth_rate_limit_window_seconds"),
        description="Sliding window in seconds for tracking failed authentication attempts.",
    )
    auth_rate_limit_lockout_seconds: int = Field(
        default=60,
        validation_alias=AliasChoices("SUNDAY_AUTH_RATE_LIMIT_LOCKOUT_SECONDS", "AUTH_RATE_LIMIT_LOCKOUT_SECONDS", "auth_rate_limit_lockout_seconds"),
        description="Duration in seconds of rate limit lockout after exceeding max failures.",
    )
    ollama_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("SUNDAY_OLLAMA_API_KEY", "OLLAMA_API_KEY", "ollama_api_key"),
    )
    openai_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("SUNDAY_OPENAI_API_KEY", "OPENAI_API_KEY", "openai_api_key"),
    )
    anthropic_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("SUNDAY_ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY", "anthropic_api_key"),
    )
    grok_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("SUNDAY_GROK_API_KEY", "GROK_API_KEY", "XAI_API_KEY", "grok_api_key"),
    )
    deepseek_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("SUNDAY_DEEPSEEK_API_KEY", "DEEPSEEK_API_KEY", "deepseek_api_key"),
    )
    omniroute_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("SUNDAY_OMNIROUTE_API_KEY", "OMNIROUTE_API_KEY", "omniroute_api_key"),
    )
    gemini_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("SUNDAY_GEMINI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "gemini_api_key"),
    )
    nvidia_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("SUNDAY_NVIDIA_API_KEY", "NVIDIA_API_KEY", "NVAPI_KEY", "nvidia_api_key"),
    )

    model_config = SettingsConfigDict(
        env_file=(".env", str(Path(__file__).resolve().parents[3] / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()


@lru_cache
def get_secret_settings() -> SecretSettings:
    return SecretSettings()


def reset_settings() -> None:
    get_settings.cache_clear()
    get_secret_settings.cache_clear()
    global settings, secret_settings
    settings = get_settings()
    secret_settings = get_secret_settings()


def resolve_environment(current_settings: Settings | None = None) -> str:
    """Canonical environment resolution checking SUNDAY_ENV, ENVIRONMENT, settings, and SUNDAY_PROFILE."""
    import os

    s = current_settings or settings
    env = (os.environ.get("SUNDAY_ENV") or os.environ.get("ENVIRONMENT") or s.environment or "development").strip().lower()
    return env or "development"


def is_production_env(current_settings: Settings | None = None) -> bool:
    """Return True when running in production or Cloud Core profile."""
    import os

    env = resolve_environment(current_settings)
    profile = os.environ.get("SUNDAY_PROFILE", "").strip().lower()
    return env in {"prod", "production"} or profile == "cloud"


def validate_production_config(
    current_settings: Settings | None = None,
    current_secrets: SecretSettings | None = None,
    *,
    strict: bool = False,
) -> list[str]:
    """Validate Cloud Core production security invariants without mutating state."""
    s = current_settings or settings
    sec = current_secrets or secret_settings
    issues: list[str] = []
    if is_production_env(s):
        if sec.secret_key == "dev-secret-change-in-production" or len(sec.secret_key) < 32:
            issues.append("SUNDAY_SECRET_KEY must be replaced with a >=32-character secret in production")
        if any(origin.strip() == "*" for origin in s.cors_allowed_origins):
            issues.append("CORS wildcard '*' is forbidden in production")
        if "sunday:sunday@" in s.database_url:
            issues.append("Default database password must not be used in production")
        if s.debug:
            issues.append("SUNDAY_DEBUG must be false in production")
    if strict and issues:
        raise RuntimeError("Production configuration validation failed: " + "; ".join(issues))
    return issues


settings = get_settings()
secret_settings = get_secret_settings()
