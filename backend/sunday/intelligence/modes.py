"""Operating mode foundation.

LOCAL / ONLINE / AUTO with a separate OFFLINE LOCK.

Hard policy checks enforced in the gateway, not merely prompt instructions.
"""

from dataclasses import dataclass, field
from enum import Enum
import os
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Set


class OperatingMode(str, Enum):
    LOCAL = "local"
    ONLINE = "online"
    AUTO = "auto"


class OfflineLock(str, Enum):
    UNLOCKED = "unlocked"
    LOCKED = "locked"


class AutonomyMode(str, Enum):
    RESTRICTED = "restricted"
    FULL_AUTONOMY = "full_autonomy"


LOCAL_PROVIDERS: frozenset[str] = frozenset({"ollama", "sensenova", "llamacpp", "vllm", "sglang", "bonsai_local"})


def is_local_provider(provider: Optional[str]) -> bool:
    """Return True when the provider identifier denotes a local inference engine."""
    return bool(provider and str(provider).strip().lower() in LOCAL_PROVIDERS)


def get_all_system_roots(
    workspace_root: Optional[str] = None,
    device_environment: Optional[Mapping[str, Any]] = None,
) -> List[str]:
    """Return filesystem roots prioritizing paired device drives/home when provided, else host roots."""
    candidates: List[str] = []
    has_device_roots = False
    if isinstance(device_environment, Mapping):
        for key in ("user_home", "desktop", "downloads", "documents", "cwd"):
            val = device_environment.get(key)
            if isinstance(val, str) and val.strip():
                candidates.append(val.strip())
                has_device_roots = True
        drives = device_environment.get("drives")
        if isinstance(drives, (list, tuple, set)):
            for drv in drives:
                if isinstance(drv, str) and drv.strip():
                    candidates.append(drv.strip())
                    has_device_roots = True

    is_cloud_profile = os.environ.get("SUNDAY_PROFILE", "").strip().lower() == "cloud"
    if not (has_device_roots and is_cloud_profile):
        candidates.extend([workspace_root or os.getcwd(), str(Path.home())])
        if os.name == "nt":
            for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
                drive = f"{letter}:\\"
                if os.path.exists(drive):
                    candidates.append(drive)
        else:
            candidates.append("/")

    unique: List[str] = []
    seen: Set[str] = set()
    for item in candidates:
        norm = item.strip().rstrip("\\/").lower() if ":" in item else os.path.normcase(os.path.abspath(item))
        if item.endswith(":\\") or item.endswith(":/"):
            norm = item[:2].lower() + "\\"
        elif item == "/":
            norm = "/"
        if norm not in seen:
            seen.add(norm)
            unique.append(item)
    return unique


@dataclass
class ModeConfig:
    mode: OperatingMode = OperatingMode.LOCAL
    offline_lock: OfflineLock = OfflineLock.UNLOCKED
    autonomy_mode: AutonomyMode = AutonomyMode.RESTRICTED
    allowed_providers: Set[str] = field(default_factory=lambda: set(LOCAL_PROVIDERS))
    allowed_hosts: Set[str] = field(default_factory=set)
    privacy_mode: bool = True
    metadata: Dict[str, Any] = field(default_factory=dict)


class ModeEnforcer:
    """Enforces operating mode and offline lock policy.

    Hard checks: blocks external network calls when offline lock is engaged,
    restricts cloud providers in LOCAL mode, etc.
    """

    def __init__(self, config: ModeConfig) -> None:
        self.config = config

    def set_mode(self, mode: OperatingMode) -> None:
        self.config.mode = mode

    def set_offline_lock(self, locked: OfflineLock) -> None:
        self.config.offline_lock = locked

    def provider_allowed(self, provider: str, is_local: Optional[bool] = None) -> bool:
        """Check if a provider is permitted under current mode and offline lock."""
        # Default is_local via extensible LOCAL_PROVIDERS set
        local_flag = is_local if is_local is not None else is_local_provider(provider)

        # OFFLINE LOCK strictly blocks all non-local providers
        if self.config.offline_lock == OfflineLock.LOCKED:
            return local_flag

        # LOCAL mode strictly blocks non-local providers
        if self.config.mode == OperatingMode.LOCAL:
            return local_flag

        # ONLINE mode allows local and explicitly configured cloud providers
        if self.config.mode == OperatingMode.ONLINE:
            return local_flag or provider in self.config.allowed_providers

        # AUTO mode permits local and configured cloud providers subject to routing
        if self.config.mode == OperatingMode.AUTO:
            return local_flag or provider in self.config.allowed_providers

        return False

    def host_allowed(self, host: str) -> bool:
        if self.config.offline_lock == OfflineLock.LOCKED:
            return host in {"127.0.0.1", "localhost", "::1"} or host in self.config.allowed_hosts
        return host in self.config.allowed_hosts or host in {"127.0.0.1", "localhost", "::1"}

    def external_communication_allowed(self) -> bool:
        return self.config.offline_lock == OfflineLock.UNLOCKED

    def can_use_cloud(self) -> bool:
        return (
            self.config.offline_lock == OfflineLock.UNLOCKED
            and self.config.mode != OperatingMode.LOCAL
        )
