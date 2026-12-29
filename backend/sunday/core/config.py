"""Application configuration with security settings separated from regular settings."""

import json
import secrets
from functools import lru_cache
from pathlib import Path
from typing import Any, List, Set, Union

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
import logging
logger = logging.getLogger(__name__)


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
    tool_calling_loop_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "SUNDAY_TOOL_CALLING_LOOP_ENABLED",
            "TOOL_CALLING_LOOP_ENABLED",
            "tool_calling_loop_enabled",
        ),
    )
    tool_calling_loop_model: str = Field(
        default="deepseek-flash",
        validation_alias=AliasChoices(
            "SUNDAY_TOOL_CALLING_LOOP_MODEL",
            "TOOL_CALLING_LOOP_MODEL",
            "tool_calling_loop_model",
        ),
    )
    tool_calling_loop_max_steps: int = Field(
        default=12,
        validation_alias=AliasChoices(
            "SUNDAY_TOOL_CALLING_LOOP_MAX_STEPS",
            "TOOL_CALLING_LOOP_MAX_STEPS",
            "tool_calling_loop_max_steps",
        ),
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
                except Exception as exc:
                    logger.debug("Ignored error in _parse_allowed_hosts: %s", exc)
            return {item.strip() for item in s.split(",") if item.strip()}
        return set()

    @field_validator("cors_allowed_origins", mode="before")
    @classmethod
    def _parse_cors_allowed_origins(cls, v: Any) -> List[str]:
        origins: List[str] = []
        if v is None:
            origins = []
        elif isinstance(v, list):
            origins = [str(item).strip() for item in v if str(item).strip()]
        elif isinstance(v, (set, tuple)):
            origins = [str(item).strip() for item in v if str(item).strip()]
        elif isinstance(v, str):
            s = v.strip()
            if not s:
                origins = []
            elif s.startswith("[") and s.endswith("]"):
                try:
                    loaded = json.loads(s)
                    if isinstance(loaded, list):
                        origins = [str(item).strip() for item in loaded if str(item).strip()]
                    else:
                        origins = [str(loaded).strip()]
                except Exception:
                    origins = [item.strip() for item in s.split(",") if item.strip()]
            else:
                origins = [item.strip() for item in s.split(",") if item.strip()]
        if any(o.rstrip("/").lower() == "tauri://localhost" for o in origins):
            lowered = {o.rstrip("/").lower() for o in origins}
            for tauri_origin in ("http://tauri.localhost", "https://tauri.localhost"):
                if tauri_origin not in lowered:
                    origins.append(tauri_origin)
                    lowered.add(tauri_origin)
        return origins


_SECRET_KEY_SOURCE: str = "unset"


def get_secret_key_source() -> str:
    """Return where the local secret key was resolved from ('env', 'os_keyring', 'file', 'ephemeral', 'unset')."""
    return _SECRET_KEY_SOURCE


def _try_os_keystore_secret(target: str, account: str, *, create: bool = True) -> str | None:
    """Read (or create) a secret in the platform OS keystore (Credential Manager / Keychain / Secret Service)."""
    import os
    import sys

    if os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    if os.environ.get("SUNDAY_VAULT_USE_KEYRING", "1").strip().lower() in {"0", "false", "no"}:
        return None

    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class FILETIME(ctypes.Structure):
                _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

            class CREDENTIALW(ctypes.Structure):
                _fields_ = [
                    ("Flags", wintypes.DWORD),
                    ("Type", wintypes.DWORD),
                    ("TargetName", wintypes.LPWSTR),
                    ("Comment", wintypes.LPWSTR),
                    ("LastWritten", FILETIME),
                    ("CredentialBlobSize", wintypes.DWORD),
                    ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                    ("Persist", wintypes.DWORD),
                    ("AttributeCount", wintypes.DWORD),
                    ("Attributes", ctypes.c_void_p),
                    ("TargetAlias", wintypes.LPWSTR),
                    ("UserName", wintypes.LPWSTR),
                ]

            advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
            advapi32.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(CREDENTIALW))]
            advapi32.CredReadW.restype = wintypes.BOOL
            advapi32.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIALW), wintypes.DWORD]
            advapi32.CredWriteW.restype = wintypes.BOOL
            advapi32.CredFree.argtypes = [ctypes.c_void_p]
            advapi32.CredFree.restype = None

            pcred = ctypes.POINTER(CREDENTIALW)()
            if advapi32.CredReadW(target, 1, 0, ctypes.byref(pcred)):
                try:
                    cred = pcred.contents
                    if cred.CredentialBlobSize > 0 and cred.CredentialBlob:
                        return bytes(cred.CredentialBlob[: cred.CredentialBlobSize]).decode("utf-8")
                finally:
                    advapi32.CredFree(pcred)
            if not create:
                return None
            generated = secrets.token_hex(32)
            raw_bytes = generated.encode("utf-8")
            blob = (ctypes.c_ubyte * len(raw_bytes)).from_buffer_copy(raw_bytes)
            cred_obj = CREDENTIALW(
                Flags=0,
                Type=1,
                TargetName=target,
                Comment="Sunday Keystore Secret",
                CredentialBlobSize=len(raw_bytes),
                CredentialBlob=blob,
                Persist=2,
                AttributeCount=0,
                Attributes=None,
                TargetAlias=None,
                UserName=account,
            )
            if advapi32.CredWriteW(ctypes.byref(cred_obj), 0):
                return generated
        except Exception:
            return None
        return None

    if sys.platform == "darwin":
        import subprocess

        try:
            res = subprocess.run(
                ["security", "find-generic-password", "-s", target, "-a", account, "-w"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()
            if not create:
                return None
            generated = secrets.token_hex(32)
            add = subprocess.run(
                ["security", "add-generic-password", "-U", "-s", target, "-a", account, "-w", generated],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if add.returncode == 0:
                return generated
        except Exception:
            return None
        return None

    # Linux / POSIX: python keyring (non-plaintext/non-fail backend) or secret-tool (libsecret)
    try:
        import keyring

        backend = keyring.get_keyring()
        bname = type(backend).__name__.lower()
        if not any(bad in bname for bad in ("fail", "null", "plaintext", "unencrypted")):
            existing = keyring.get_password(target, account)
            if existing:
                return existing
            if create:
                generated = secrets.token_hex(32)
                keyring.set_password(target, account, generated)
                return generated
    except Exception as exc:
        logger.debug("Ignored error in _try_os_keystore_secret: %s", exc)
    import shutil
    import subprocess

    if shutil.which("secret-tool"):
        try:
            res = subprocess.run(
                ["secret-tool", "lookup", "service", target, "account", account],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()
            if create:
                generated = secrets.token_hex(32)
                add = subprocess.run(
                    ["secret-tool", "store", "--label", target, "service", target, "account", account],
                    input=generated,
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                if add.returncode == 0:
                    return generated
        except Exception as exc:
            logger.debug("Ignored error in _try_os_keystore_secret: %s", exc)
    return None


def _get_or_create_local_secret_key() -> str:
    """Resolve app secret key from env or OS keystore (never ship a static dev secret)."""
    global _SECRET_KEY_SOURCE
    import os

    env_val = (os.environ.get("SUNDAY_SECRET_KEY") or os.environ.get("SECRET_KEY") or "").strip()
    if env_val:
        _SECRET_KEY_SOURCE = "env"
        return env_val
    if os.environ.get("PYTEST_CURRENT_TEST"):
        _SECRET_KEY_SOURCE = "ephemeral"
        return secrets.token_hex(32)
    ks_val = _try_os_keystore_secret("Sunday/AppSecretKey", "sunday-app", create=True)
    if ks_val and len(ks_val) >= 32:
        _SECRET_KEY_SOURCE = "os_keyring"
        return ks_val
    secret_path = Path.home() / ".sunday" / "secret_key"
    try:
        if secret_path.exists():
            stored = secret_path.read_text(encoding="utf-8").strip()
            if len(stored) >= 32:
                _SECRET_KEY_SOURCE = "file"
                return stored
        secret_path.parent.mkdir(parents=True, exist_ok=True)
        generated = secrets.token_hex(32)
        secret_path.write_text(generated, encoding="utf-8")
        try:
            os.chmod(secret_path, 0o600)
        except OSError:
            pass
        _SECRET_KEY_SOURCE = "file"
        return generated
    except OSError:
        _SECRET_KEY_SOURCE = "ephemeral"
        return secrets.token_hex(32)


class SecretSettings(BaseSettings):
    """Sensitive settings that should never be logged or exposed in diagnostics."""

    secret_key: str = Field(
        default_factory=_get_or_create_local_secret_key,
        validation_alias=AliasChoices("SUNDAY_SECRET_KEY", "SECRET_KEY", "secret_key"),
    )

    @field_validator("secret_key", mode="after")
    @classmethod
    def _sync_secret_key_source(cls, v: str) -> str:
        global _SECRET_KEY_SOURCE
        import os

        env_val = (os.environ.get("SUNDAY_SECRET_KEY") or os.environ.get("SECRET_KEY") or "").strip()
        if env_val and v == env_val:
            _SECRET_KEY_SOURCE = "env"
        elif v and v.strip() and _SECRET_KEY_SOURCE == "unset":
            # Loaded from .env via pydantic-settings rather than default_factory file fallback.
            _SECRET_KEY_SOURCE = "env"
        return v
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
    my_gpu_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("SUNDAY_MY_GPU_API_KEY", "MY_GPU_API_KEY", "my_gpu_api_key"),
    )
    my_gpu_base_url: str = Field(
        default="",
        validation_alias=AliasChoices("SUNDAY_MY_GPU_BASE_URL", "MY_GPU_BASE_URL", "my_gpu_base_url"),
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
