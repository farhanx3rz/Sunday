"""Tool availability, platform compatibility, and device capability health checks."""

from __future__ import annotations

import platform
from typing import Any, Dict, List, Optional

from .contracts import ExecutionLocation, OfflineBehavior, ToolContract


def _current_platform() -> str:
    sys_name = platform.system().lower()
    if "windows" in sys_name:
        return "windows"
    if "darwin" in sys_name:
        return "darwin"
    return "linux"


class ToolHealthChecker:
    """Evaluates whether a registered tool is currently runnable without silent fallback."""

    @staticmethod
    def check(
        contract: ToolContract,
        *,
        operating_mode: str = "local",
        offline_lock: str = "unlocked",
        online_device_capabilities: Optional[List[str]] = None,
        device_online: bool = False,
    ) -> Dict[str, Any]:
        reasons: List[str] = []
        plat = _current_platform()

        if not contract.enabled:
            reasons.append("tool is centrally disabled")

        if plat not in {p.lower() for p in contract.platforms}:
            reasons.append(f"platform '{plat}' not supported")

        if operating_mode.lower() not in {m.lower() for m in contract.supported_operating_modes}:
            reasons.append(f"operating_mode '{operating_mode}' not supported")

        if offline_lock.lower() == "locked" and contract.offline_behavior == OfflineBehavior.BLOCKED:
            reasons.append("blocked by OFFLINE LOCK")

        if contract.execution_location == ExecutionLocation.PAIRED_DEVICE:
            if not device_online:
                reasons.append("paired device offline; silent cloud fallback forbidden")
            elif contract.required_device_capabilities:
                caps = set(online_device_capabilities or [])
                missing = [c for c in contract.required_device_capabilities if c not in caps]
                if missing:
                    reasons.append(f"device missing required capabilities: {missing}")

        return {
            "tool_id": contract.tool_id,
            "version": contract.version,
            "healthy": len(reasons) == 0,
            "execution_location": contract.execution_location.value,
            "reasons": reasons,
        }
