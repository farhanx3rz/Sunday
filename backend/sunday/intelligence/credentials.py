"""Secure credential resolution and encrypted persistence for model providers.

Resolves API keys and authentication tokens without persisting plaintext in application
tables or leaking credentials in logs, traces, or diagnostic endpoints.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets as _secrets
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from cryptography.fernet import Fernet, InvalidToken

from sunday.core import config
import logging
logger = logging.getLogger(__name__)


def _normalize_provider(provider_name: str) -> str:
    p = provider_name.strip().lower().replace("-", "_")
    if p in {"openai", "openai_compatible"}:
        return "openai"
    if p in {"anthropic", "claude"}:
        return "anthropic"
    if p in {"grok", "xai"}:
        return "grok"
    if p in {"gemini", "google", "google_gemini"}:
        return "gemini"
    if p in {"my_gpu", "mygpu"}:
        return "my_gpu"
    return p


def _mask_raw_key(raw_key: str) -> str:
    """Return a safe masked preview of an API key (never the full secret)."""
    trimmed = raw_key.strip()
    if trimmed.startswith("xai-") and len(trimmed) >= 10:
        return f"xai-\u2022\u2022\u2022\u2022{trimmed[-4:]}"
    if trimmed.startswith("AIza") and len(trimmed) >= 10:
        return f"AIza\u2022\u2022\u2022\u2022{trimmed[-4:]}"
    if trimmed.startswith("sk-") and len(trimmed) >= 10:
        return f"sk-\u2022\u2022\u2022\u2022{trimmed[-4:]}"
    if len(trimmed) >= 8:
        return f"{trimmed[:3]}\u2022\u2022\u2022\u2022{trimmed[-4:]}"
    return "\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022"


class EncryptedCredentialStore:
    """Thread-safe Fernet-encrypted file store for provider API keys (supports stacked keys)."""

    _lock = threading.Lock()
    _LEGACY_SALT = b"sunday-provider-credentials-v1"
    _V2_ITERATIONS = 200_000
    _CRED_TARGET = "Sunday/ProviderVaultMasterKey"
    _fernet_cache: Dict[Tuple[bytes, bytes, int], Fernet] = {}
    _payload_cache: Optional[Tuple[str, bytes, int, int, str]] = None

    @classmethod
    def _credentials_path(cls) -> Path:
        configured = os.environ.get("SUNDAY_CREDENTIALS_FILE")
        if configured:
            return Path(configured)
        return Path.home() / ".sunday" / "provider_credentials.enc"

    @classmethod
    def _legacy_credentials_path(cls) -> Optional[Path]:
        if os.environ.get("SUNDAY_CREDENTIALS_FILE"):
            return None
        return Path(os.getcwd()) / "sunday_provider_credentials.enc"

    @classmethod
    def _should_use_os_keystore(cls) -> bool:
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return False
        if os.environ.get("SUNDAY_VAULT_USE_KEYRING", "1").strip().lower() in {"0", "false", "no"}:
            return False
        return True

    @classmethod
    def _get_or_create_os_keystore_master_key(cls, *, create: bool = True) -> Optional[bytes]:
        if not cls._should_use_os_keystore():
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

                CRED_TYPE_GENERIC = 1
                CRED_PERSIST_LOCAL_MACHINE = 2
                pcred = ctypes.POINTER(CREDENTIALW)()
                if advapi32.CredReadW(cls._CRED_TARGET, CRED_TYPE_GENERIC, 0, ctypes.byref(pcred)):
                    try:
                        cred = pcred.contents
                        if cred.CredentialBlobSize > 0 and cred.CredentialBlob:
                            return bytes(cred.CredentialBlob[: cred.CredentialBlobSize])
                    finally:
                        advapi32.CredFree(pcred)
                if not create:
                    return None

                new_key = base64.urlsafe_b64encode(_secrets.token_bytes(32))
                blob = (ctypes.c_ubyte * len(new_key)).from_buffer_copy(new_key)
                cred_obj = CREDENTIALW(
                    Flags=0,
                    Type=CRED_TYPE_GENERIC,
                    TargetName=cls._CRED_TARGET,
                    Comment="Sunday Provider Vault Master Key",
                    CredentialBlobSize=len(new_key),
                    CredentialBlob=blob,
                    Persist=CRED_PERSIST_LOCAL_MACHINE,
                    AttributeCount=0,
                    Attributes=None,
                    TargetAlias=None,
                    UserName="sunday-vault",
                )
                if advapi32.CredWriteW(ctypes.byref(cred_obj), 0):
                    return new_key
            except Exception:
                return None
            return None

        if sys.platform == "darwin":
            import subprocess

            try:
                res = subprocess.run(
                    ["security", "find-generic-password", "-s", cls._CRED_TARGET, "-a", "sunday-vault", "-w"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                if res.returncode == 0 and res.stdout.strip():
                    return res.stdout.strip().encode("utf-8")
                if not create:
                    return None
                new_key = base64.urlsafe_b64encode(_secrets.token_bytes(32)).decode("utf-8")
                add = subprocess.run(
                    ["security", "add-generic-password", "-U", "-s", cls._CRED_TARGET, "-a", "sunday-vault", "-w", new_key],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                if add.returncode == 0:
                    return new_key.encode("utf-8")
            except Exception:
                return None
            return None

        # Linux / POSIX: non-plaintext keyring or libsecret secret-tool
        try:
            import keyring

            backend = keyring.get_keyring()
            bname = type(backend).__name__.lower()
            if not any(bad in bname for bad in ("fail", "null", "plaintext", "unencrypted")):
                existing = keyring.get_password(cls._CRED_TARGET, "sunday-vault")
                if existing:
                    return existing.encode("utf-8")
                if create:
                    new_key = base64.urlsafe_b64encode(_secrets.token_bytes(32)).decode("utf-8")
                    keyring.set_password(cls._CRED_TARGET, "sunday-vault", new_key)
                    return new_key.encode("utf-8")
        except Exception as exc:
            logger.debug("Ignored error in _get_or_create_os_keystore_master_key: %s", exc)
        import shutil
        import subprocess

        if shutil.which("secret-tool"):
            try:
                res = subprocess.run(
                    ["secret-tool", "lookup", "service", cls._CRED_TARGET, "account", "sunday-vault"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                if res.returncode == 0 and res.stdout.strip():
                    return res.stdout.strip().encode("utf-8")
                if create:
                    new_key = base64.urlsafe_b64encode(_secrets.token_bytes(32)).decode("utf-8")
                    add = subprocess.run(
                        ["secret-tool", "store", "--label", cls._CRED_TARGET, "service", cls._CRED_TARGET, "account", "sunday-vault"],
                        input=new_key,
                        capture_output=True,
                        text=True,
                        timeout=5,
                    )
                    if add.returncode == 0:
                        return new_key.encode("utf-8")
            except Exception as exc:
                logger.debug("Ignored error in _get_or_create_os_keystore_master_key: %s", exc)
        return None

    @classmethod
    def _resolve_master_secret(cls, *, create_wincred: bool = True) -> bytes:
        ks_key = cls._get_or_create_os_keystore_master_key(create=create_wincred)
        if ks_key:
            return ks_key
        env_raw = (
            os.environ.get("SUNDAY_VAULT_KEY")
            or os.environ.get("SUNDAY_SECRET_KEY")
            or os.environ.get("SECRET_KEY")
            or ""
        ).strip()
        if env_raw:
            return env_raw.encode("utf-8")
        if config.get_secret_key_source() in {"env", "os_keyring"}:
            raw = (config.secret_settings.secret_key or "").strip()
            if raw:
                return raw.encode("utf-8")
        if os.environ.get("PYTEST_CURRENT_TEST") and config.get_secret_key_source() != "file":
            raw = (config.secret_settings.secret_key or "").strip()
            if raw:
                return raw.encode("utf-8")
        raise RuntimeError(
            "Credential vault requires an OS keystore or SUNDAY_VAULT_KEY / SUNDAY_SECRET_KEY "
            "environment variable (refusing to derive vault key from a plaintext file)."
        )

    @classmethod
    def _build_fernet_for(cls, raw_secret: bytes, salt: bytes, iterations: int) -> Fernet:
        cache_key = (raw_secret, salt, iterations)
        cached = cls._fernet_cache.get(cache_key)
        if cached is not None:
            return cached
        derived = hashlib.pbkdf2_hmac("sha256", raw_secret, salt, iterations, dklen=32)
        fernet = Fernet(base64.urlsafe_b64encode(derived))
        cls._fernet_cache[cache_key] = fernet
        return fernet

    @classmethod
    def _decrypt_blob(cls, encrypted: bytes) -> Optional[str]:
        if not encrypted.strip():
            return None
        # Try v2 JSON envelope first
        try:
            envelope = json.loads(encrypted.decode("utf-8"))
        except Exception:
            envelope = None

        if isinstance(envelope, dict) and envelope.get("v") == 2 and isinstance(envelope.get("token"), str):
            salt = base64.b64decode(envelope["salt_b64"])
            iterations = int(envelope.get("iterations") or cls._V2_ITERATIONS)
            token_bytes = envelope["token"].encode("utf-8")
            candidates: List[bytes] = [cls._resolve_master_secret(create_wincred=False)]
            fallback_env = (
                os.environ.get("SUNDAY_VAULT_KEY")
                or os.environ.get("SUNDAY_SECRET_KEY")
                or os.environ.get("SECRET_KEY")
                or ""
            ).strip()
            if fallback_env:
                fb_bytes = fallback_env.encode("utf-8")
                if fb_bytes not in candidates:
                    candidates.append(fb_bytes)
            for secret_bytes in candidates:
                try:
                    return cls._build_fernet_for(secret_bytes, salt, iterations).decrypt(token_bytes).decode("utf-8")
                except InvalidToken:
                    continue
            raise InvalidToken("Failed to decrypt v2 credential vault")

        # Legacy raw Fernet format
        legacy_secret = (config.secret_settings.secret_key or "").strip()
        if not legacy_secret:
            raise RuntimeError("SUNDAY_SECRET_KEY must be configured before decrypting legacy credential store")
        return (
            cls._build_fernet_for(legacy_secret.encode("utf-8"), cls._LEGACY_SALT, 100_000)
            .decrypt(encrypted)
            .decode("utf-8")
        )

    @classmethod
    def _load_unlocked(cls) -> Dict[str, Dict[str, str]]:
        path = cls._credentials_path()
        migrating_from_legacy = False
        if not path.exists():
            legacy_path = cls._legacy_credentials_path()
            if legacy_path is not None and legacy_path.exists():
                path = legacy_path
                migrating_from_legacy = True
            else:
                cls._payload_cache = None
                return {"providers": {}}
        try:
            master_secret = cls._resolve_master_secret(create_wincred=False)
            st = path.stat()
            cache = cls._payload_cache
            if (
                not migrating_from_legacy
                and cache is not None
                and cache[0] == str(path)
                and cache[1] == master_secret
                and cache[2] == st.st_mtime_ns
                and cache[3] == st.st_size
            ):
                return json.loads(cache[4])
            encrypted = path.read_bytes()
            payload_text = cls._decrypt_blob(encrypted)
            if not payload_text:
                return {"providers": {}}
            payload = json.loads(payload_text)
            if isinstance(payload, dict) and isinstance(payload.get("providers"), dict):
                if migrating_from_legacy:
                    cls._save_unlocked(payload)
                else:
                    cls._payload_cache = (str(path), master_secret, st.st_mtime_ns, st.st_size, payload_text)
                return payload
        except (InvalidToken, OSError, ValueError, TypeError):
            # Fail safely without exposing secret contents or crashing requests
            cls._payload_cache = None
            return {"providers": {}}
        return {"providers": {}}

    @classmethod
    def _save_unlocked(cls, data: Dict[str, Dict[str, str]]) -> None:
        path = cls._credentials_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        master_secret = cls._resolve_master_secret(create_wincred=True)
        salt = _secrets.token_bytes(16)
        serialized = json.dumps(data, separators=(",", ":")).encode("utf-8")
        token = cls._build_fernet_for(master_secret, salt, cls._V2_ITERATIONS).encrypt(serialized).decode("utf-8")
        envelope = json.dumps(
            {
                "v": 2,
                "salt_b64": base64.b64encode(salt).decode("ascii"),
                "iterations": cls._V2_ITERATIONS,
                "token": token,
            },
            separators=(",", ":"),
        ).encode("utf-8")
        tmp_path = path.with_suffix(path.suffix + ".tmp")
        try:
            with open(tmp_path, "wb") as handle:
                handle.write(envelope)
            if os.name == "posix":
                os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, path)
            if os.name == "posix":
                os.chmod(path, 0o600)
        except Exception:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            raise
        cls._payload_cache = None

    @classmethod
    def _normalize_entry(cls, entry: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(entry, dict):
            return None
        raw_keys = entry.get("keys")
        normalized_keys: List[Dict[str, str]] = []
        if isinstance(raw_keys, list):
            for idx, item in enumerate(raw_keys):
                if isinstance(item, dict) and isinstance(item.get("api_key"), str) and item["api_key"].strip():
                    normalized_keys.append({
                        "id": str(item.get("id") or f"key-{idx + 1}"),
                        "api_key": item["api_key"].strip(),
                        "updated_at": str(item.get("updated_at") or datetime.now(timezone.utc).isoformat()),
                    })
        if not normalized_keys:
            single_key = entry.get("api_key")
            if isinstance(single_key, str) and single_key.strip():
                normalized_keys.append({
                    "id": "key-1",
                    "api_key": single_key.strip(),
                    "updated_at": str(entry.get("updated_at") or datetime.now(timezone.utc).isoformat()),
                })
        if not normalized_keys:
            return None
        raw_idx = entry.get("active_index", 0)
        try:
            active_idx = int(raw_idx)
        except (TypeError, ValueError):
            active_idx = 0
        if active_idx < 0 or active_idx >= len(normalized_keys):
            active_idx = 0
        out: Dict[str, Any] = {
            "api_key": normalized_keys[active_idx]["api_key"],
            "active_index": active_idx,
            "keys": normalized_keys,
            "updated_at": normalized_keys[active_idx]["updated_at"],
        }
        raw_url = entry.get("base_url")
        if isinstance(raw_url, str) and raw_url.strip():
            out["base_url"] = raw_url.strip()
        raw_models = entry.get("models")
        if isinstance(raw_models, list):
            models = [str(m).strip() for m in raw_models if isinstance(m, str) and m.strip()]
            if models:
                out["models"] = models
        return out

    @classmethod
    def get_key(cls, provider_name: str) -> Optional[str]:
        provider = _normalize_provider(provider_name)
        with cls._lock:
            data = cls._load_unlocked()
            norm = cls._normalize_entry(data.get("providers", {}).get(provider))
            if norm:
                return norm["api_key"]
        return None

    @classmethod
    def get_all_keys(cls, provider_name: str) -> List[str]:
        provider = _normalize_provider(provider_name)
        with cls._lock:
            data = cls._load_unlocked()
            norm = cls._normalize_entry(data.get("providers", {}).get(provider))
            if not norm:
                return []
            keys = [k["api_key"] for k in norm["keys"]]
            idx = norm["active_index"]
            return keys[idx:] + keys[:idx]

    @classmethod
    def get_stacked_keys_metadata(cls, provider_name: str) -> List[Dict[str, Any]]:
        provider = _normalize_provider(provider_name)
        with cls._lock:
            data = cls._load_unlocked()
            norm = cls._normalize_entry(data.get("providers", {}).get(provider))
            if not norm:
                return []
            active_idx = norm["active_index"]
            return [
                {
                    "id": k["id"],
                    "masked_key": _mask_raw_key(k["api_key"]),
                    "is_primary": i == active_idx,
                    "index": i,
                }
                for i, k in enumerate(norm["keys"])
            ]

    @classmethod
    def set_key(cls, provider_name: str, api_key: str, append: bool = False) -> None:
        provider = _normalize_provider(provider_name)
        cleaned = api_key.strip()
        if not cleaned:
            raise ValueError("API key must not be empty")
        now_iso = datetime.now(timezone.utc).isoformat()
        with cls._lock:
            data = cls._load_unlocked()
            providers = data.setdefault("providers", {})
            raw_existing = providers.get(provider)
            existing_base_url = (
                raw_existing.get("base_url").strip()
                if isinstance(raw_existing, dict) and isinstance(raw_existing.get("base_url"), str) and raw_existing.get("base_url").strip()
                else None
            )
            existing_models = (
                [str(m).strip() for m in raw_existing.get("models") if isinstance(m, str) and m.strip()]
                if isinstance(raw_existing, dict) and isinstance(raw_existing.get("models"), list)
                else []
            )
            existing = cls._normalize_entry(raw_existing) if append else None
            if existing is not None:
                keys = list(existing["keys"])
                match_idx = next((i for i, item in enumerate(keys) if item["api_key"] == cleaned), None)
                if match_idx is not None:
                    active_idx = match_idx
                    keys[match_idx]["updated_at"] = now_iso
                else:
                    existing_ids = {item["id"] for item in keys}
                    seq = len(keys) + 1
                    new_id = f"key-{seq}"
                    while new_id in existing_ids:
                        seq += 1
                        new_id = f"key-{seq}"
                    keys.append({"id": new_id, "api_key": cleaned, "updated_at": now_iso})
                    active_idx = existing["active_index"]
                new_entry: Dict[str, Any] = {
                    "api_key": keys[active_idx]["api_key"],
                    "active_index": active_idx,
                    "keys": keys,
                    "updated_at": now_iso,
                }
            else:
                prev_norm = cls._normalize_entry(raw_existing)
                if prev_norm and len(prev_norm["keys"]) > 1:
                    keys = list(prev_norm["keys"])
                    active_idx = prev_norm["active_index"]
                    keys[active_idx]["api_key"] = cleaned
                    keys[active_idx]["updated_at"] = now_iso
                    new_entry = {
                        "api_key": cleaned,
                        "active_index": active_idx,
                        "keys": keys,
                        "updated_at": now_iso,
                    }
                else:
                    new_entry = {
                        "api_key": cleaned,
                        "active_index": 0,
                        "keys": [{"id": "key-1", "api_key": cleaned, "updated_at": now_iso}],
                        "updated_at": now_iso,
                    }
            if existing_base_url:
                new_entry["base_url"] = existing_base_url
            if existing_models:
                new_entry["models"] = existing_models
            providers[provider] = new_entry
            cls._save_unlocked(data)

    @classmethod
    def get_base_url(cls, provider_name: str) -> Optional[str]:
        provider = _normalize_provider(provider_name)
        with cls._lock:
            data = cls._load_unlocked()
            raw = data.get("providers", {}).get(provider)
            if isinstance(raw, dict) and isinstance(raw.get("base_url"), str) and raw["base_url"].strip():
                return raw["base_url"].strip()
        return None

    @classmethod
    def set_base_url(cls, provider_name: str, base_url: str) -> None:
        provider = _normalize_provider(provider_name)
        cleaned = base_url.strip()
        if not cleaned:
            raise ValueError("Base URL must not be empty")
        with cls._lock:
            data = cls._load_unlocked()
            providers = data.setdefault("providers", {})
            entry = providers.get(provider)
            if not isinstance(entry, dict):
                entry = {}
            entry["base_url"] = cleaned
            entry["updated_at"] = datetime.now(timezone.utc).isoformat()
            providers[provider] = entry
            cls._save_unlocked(data)

    @classmethod
    def get_models(cls, provider_name: str) -> List[str]:
        provider = _normalize_provider(provider_name)
        with cls._lock:
            data = cls._load_unlocked()
            raw = data.get("providers", {}).get(provider)
            if isinstance(raw, dict) and isinstance(raw.get("models"), list):
                return [str(m).strip() for m in raw["models"] if isinstance(m, str) and m.strip()]
        return []

    @classmethod
    def set_models(cls, provider_name: str, models: List[str]) -> None:
        provider = _normalize_provider(provider_name)
        cleaned = [str(m).strip() for m in models if isinstance(m, str) and m.strip()]
        with cls._lock:
            data = cls._load_unlocked()
            providers = data.setdefault("providers", {})
            entry = providers.get(provider)
            if not isinstance(entry, dict):
                entry = {}
            entry["models"] = cleaned
            entry["updated_at"] = datetime.now(timezone.utc).isoformat()
            providers[provider] = entry
            cls._save_unlocked(data)

    @classmethod
    def set_primary_key(cls, provider_name: str, key_id: str) -> bool:
        provider = _normalize_provider(provider_name)
        with cls._lock:
            data = cls._load_unlocked()
            providers = data.get("providers", {})
            norm = cls._normalize_entry(providers.get(provider))
            if not norm:
                return False
            target_idx = next((i for i, k in enumerate(norm["keys"]) if k["id"] == key_id), None)
            if target_idx is None:
                return False
            norm["active_index"] = target_idx
            norm["api_key"] = norm["keys"][target_idx]["api_key"]
            providers[provider] = norm
            cls._save_unlocked(data)
            return True

    @classmethod
    def rotate_to_next_key(cls, provider_name: str, failed_key: Optional[str] = None) -> Optional[str]:
        provider = _normalize_provider(provider_name)
        with cls._lock:
            data = cls._load_unlocked()
            providers = data.get("providers", {})
            norm = cls._normalize_entry(providers.get(provider))
            if not norm or len(norm["keys"]) <= 1:
                return None
            keys = norm["keys"]
            cur_idx = norm["active_index"]
            if failed_key:
                matched = next((i for i, k in enumerate(keys) if k["api_key"] == failed_key.strip()), None)
                if matched is not None:
                    cur_idx = matched
            next_idx = (cur_idx + 1) % len(keys)
            norm["active_index"] = next_idx
            norm["api_key"] = keys[next_idx]["api_key"]
            providers[provider] = norm
            cls._save_unlocked(data)
            return norm["api_key"]

    @classmethod
    def delete_key(cls, provider_name: str, key_id: Optional[str] = None) -> bool:
        provider = _normalize_provider(provider_name)
        with cls._lock:
            data = cls._load_unlocked()
            providers = data.get("providers", {})
            if provider not in providers:
                return False
            if key_id is None:
                del providers[provider]
                cls._save_unlocked(data)
                return True
            norm = cls._normalize_entry(providers.get(provider))
            if not norm:
                del providers[provider]
                cls._save_unlocked(data)
                return True
            remaining = [k for k in norm["keys"] if k["id"] != key_id]
            if len(remaining) == len(norm["keys"]):
                return False
            if not remaining:
                del providers[provider]
            else:
                new_idx = min(norm["active_index"], len(remaining) - 1)
                providers[provider] = {
                    "api_key": remaining[new_idx]["api_key"],
                    "active_index": new_idx,
                    "keys": remaining,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }
            cls._save_unlocked(data)
            return True


class CredentialResolver:
    """Retrieves provider credentials securely without exposing secrets."""

    PROVIDER_ENV_MAP: Dict[str, tuple[str, ...]] = {
        "ollama": ("SUNDAY_OLLAMA_API_KEY", "OLLAMA_API_KEY"),
        "openai": ("SUNDAY_OPENAI_API_KEY", "OPENAI_API_KEY"),
        "anthropic": ("SUNDAY_ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY"),
        "grok": ("SUNDAY_GROK_API_KEY", "GROK_API_KEY", "XAI_API_KEY"),
        "deepseek": ("SUNDAY_DEEPSEEK_API_KEY", "DEEPSEEK_API_KEY"),
        "omniroute": ("SUNDAY_OMNIROUTE_API_KEY", "OMNIROUTE_API_KEY"),
        "gemini": ("SUNDAY_GEMINI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"),
        "nvidia": ("SUNDAY_NVIDIA_API_KEY", "NVIDIA_API_KEY", "NVAPI_KEY"),
        "my_gpu": ("SUNDAY_MY_GPU_API_KEY", "MY_GPU_API_KEY"),
    }

    @classmethod
    def get_api_key(cls, provider_name: str) -> Optional[str]:
        """Resolve API key for a given provider.

        Checks EncryptedCredentialStore first, then SecretSettings, then environment variables.
        Never logs or exposes the returned key.
        """
        stored = EncryptedCredentialStore.get_key(provider_name)
        if stored:
            return stored

        p = _normalize_provider(provider_name)
        secrets = config.secret_settings

        if p == "openai" and getattr(secrets, "openai_api_key", ""):
            return secrets.openai_api_key or None
        if p == "anthropic" and getattr(secrets, "anthropic_api_key", ""):
            return secrets.anthropic_api_key or None
        if p == "ollama" and getattr(secrets, "ollama_api_key", ""):
            return secrets.ollama_api_key or None
        if p == "grok" and getattr(secrets, "grok_api_key", ""):
            return secrets.grok_api_key or None
        if p == "deepseek" and getattr(secrets, "deepseek_api_key", ""):
            return secrets.deepseek_api_key or None
        if p == "omniroute" and getattr(secrets, "omniroute_api_key", ""):
            return secrets.omniroute_api_key or None
        if p == "gemini" and getattr(secrets, "gemini_api_key", ""):
            return secrets.gemini_api_key or None
        if p == "nvidia" and getattr(secrets, "nvidia_api_key", ""):
            return secrets.nvidia_api_key or None
        if p == "my_gpu" and getattr(secrets, "my_gpu_api_key", ""):
            return secrets.my_gpu_api_key or None

        for env_name in cls.PROVIDER_ENV_MAP.get(p, ()):
            val = os.environ.get(env_name)
            if val and val.strip():
                return val.strip()

        raw_p = provider_name.strip().lower().replace("-", "_")
        env_var_specific = f"SUNDAY_{raw_p.upper()}_API_KEY"
        env_var_generic = f"{raw_p.upper()}_API_KEY"
        val = os.environ.get(env_var_specific) or os.environ.get(env_var_generic)
        return val.strip() if val and val.strip() else None

    @classmethod
    def has_api_key(cls, provider_name: str) -> bool:
        """Check if an API key is available for the given provider without returning it."""
        key = cls.get_api_key(provider_name)
        return bool(key and key.strip())

    @classmethod
    def get_all_api_keys(cls, provider_name: str) -> List[str]:
        """Return all stacked API keys for the provider ordered from active primary key."""
        stored = EncryptedCredentialStore.get_all_keys(provider_name)
        if stored:
            return stored
        single = cls.get_api_key(provider_name)
        return [single] if single else []

    @classmethod
    def get_stacked_keys_metadata(cls, provider_name: str) -> List[Dict[str, Any]]:
        """Return safe masked metadata for all stacked keys of a provider."""
        stored_meta = EncryptedCredentialStore.get_stacked_keys_metadata(provider_name)
        if stored_meta:
            return stored_meta
        single = cls.get_api_key(provider_name)
        if single:
            return [{"id": "env-default", "masked_key": _mask_raw_key(single), "is_primary": True, "index": 0}]
        return []

    @classmethod
    def set_api_key(cls, provider_name: str, api_key: str, append: bool = False) -> None:
        """Persist an API key in the encrypted credential store (optionally stacking it)."""
        EncryptedCredentialStore.set_key(provider_name, api_key, append=append)

    @classmethod
    def set_primary_api_key(cls, provider_name: str, key_id: str) -> bool:
        """Promote a stacked API key to primary active key for the provider."""
        return EncryptedCredentialStore.set_primary_key(provider_name, key_id)

    @classmethod
    def rotate_api_key(cls, provider_name: str, failed_key: Optional[str] = None) -> Optional[str]:
        """Rotate to the next stacked API key for the provider when rate-limited or exhausted."""
        return EncryptedCredentialStore.rotate_to_next_key(provider_name, failed_key=failed_key)

    @classmethod
    def delete_api_key(cls, provider_name: str, key_id: Optional[str] = None) -> bool:
        """Remove a stored API key (or a specific stacked key_id) for the given provider."""
        return EncryptedCredentialStore.delete_key(provider_name, key_id=key_id)

    @classmethod
    def get_masked_key(cls, provider_name: str) -> Optional[str]:
        """Return a safe masked preview of the configured key (never the full secret)."""
        key = cls.get_api_key(provider_name)
        if not key:
            return None
        return _mask_raw_key(key)

    @classmethod
    def get_base_url(cls, provider_name: str) -> Optional[str]:
        """Resolve provider base URL from the encrypted store, SecretSettings, or env vars."""
        stored = EncryptedCredentialStore.get_base_url(provider_name)
        if stored:
            return stored
        p = _normalize_provider(provider_name)
        secrets = config.secret_settings
        if p == "my_gpu" and getattr(secrets, "my_gpu_base_url", ""):
            val = (secrets.my_gpu_base_url or "").strip()
            if val:
                return val
        for env_name in (f"SUNDAY_{p.upper()}_BASE_URL", f"{p.upper()}_BASE_URL"):
            val = os.environ.get(env_name)
            if val and val.strip():
                return val.strip()
        return None

    @classmethod
    def set_base_url(cls, provider_name: str, base_url: str) -> None:
        """Persist a provider base URL in the encrypted credential store."""
        EncryptedCredentialStore.set_base_url(provider_name, base_url)

    @classmethod
    def has_provider_url(cls, provider_name: str) -> bool:
        """Check if a base URL is configured for the given provider."""
        url = cls.get_base_url(provider_name)
        return bool(url and url.strip())

    @classmethod
    def get_cached_models(cls, provider_name: str) -> List[str]:
        """Return cached model IDs persisted in the encrypted credential store."""
        return EncryptedCredentialStore.get_models(provider_name)

    @classmethod
    def set_cached_models(cls, provider_name: str, models: List[str]) -> None:
        """Persist discovered model IDs in the encrypted credential store."""
        EncryptedCredentialStore.set_models(provider_name, models)


