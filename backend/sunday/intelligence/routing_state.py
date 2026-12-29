"""Atomic JSON persistence for Sunday runtime operating mode and routing preferences."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import logging
import json
import os
import threading
import time
from typing import Any, Dict, List, Optional
import uuid

logger = logging.getLogger("sunday.routing_state")


@dataclass
class RuntimeRoutingState:
    """Durable snapshot of operating mode, autonomy mode, and router preferences."""

    operating_mode: str = "local"
    autonomy_mode: str = "restricted"
    preferred_provider: Optional[str] = None
    preferred_model: Optional[str] = None
    prefer_local: bool = True
    allow_cloud_fallback: bool = False
    disabled_models: List[str] = field(default_factory=list)
    provider_priority: List[str] = field(default_factory=list)
    deepseek_selected_model: Optional[str] = None
    my_gpu_selected_model: Optional[str] = None
    local_preferred_provider: Optional[str] = "ollama"
    local_preferred_model: Optional[str] = None
    online_preferred_provider: Optional[str] = None
    online_preferred_model: Optional[str] = None
    auto_preferred_provider: Optional[str] = None
    auto_preferred_model: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class RuntimeRoutingStateStore:
    """Thread-safe atomic JSON store for runtime routing & mode state."""

    def __init__(self, state_file_path: Optional[str] = None) -> None:
        self._explicit_path = state_file_path
        self._lock = threading.Lock()

    def _active_path(self) -> Optional[str]:
        configured = os.environ.get("SUNDAY_ROUTING_STATE_FILE", "").strip()
        if configured:
            return configured
        if self._explicit_path:
            return self._explicit_path
        # Stay hermetic under pytest unless explicitly configured for restart tests.
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return None
        return os.path.join(os.getcwd(), "sunday_routing_state.json")

    def exists(self) -> bool:
        path = self._active_path()
        return bool(path and os.path.exists(path))

    def load(self) -> Optional[RuntimeRoutingState]:
        path = self._active_path()
        if not path or not os.path.exists(path):
            return None
        with self._lock:
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    data = json.load(handle)
                if not isinstance(data, dict):
                    return None
                raw_mode = str(data.get("operating_mode") or "local").strip().lower()
                operating_mode = raw_mode if raw_mode in {"local", "online", "auto"} else "local"
                raw_autonomy = str(data.get("autonomy_mode") or "restricted").strip().lower()
                autonomy_mode = raw_autonomy if raw_autonomy in {"restricted", "full_autonomy"} else "restricted"
                raw_disabled = data.get("disabled_models") or []
                disabled_models = [str(m) for m in raw_disabled if isinstance(m, str) and m.strip()]
                raw_priority = data.get("provider_priority") or []
                provider_priority = [str(p).strip().lower() for p in raw_priority if isinstance(p, str) and p.strip()]
                raw_ds = data.get("deepseek_selected_model")
                deepseek_selected_model = str(raw_ds).strip() if isinstance(raw_ds, str) and raw_ds.strip() else None
                raw_mg = data.get("my_gpu_selected_model")
                my_gpu_selected_model = str(raw_mg).strip() if isinstance(raw_mg, str) and raw_mg.strip() else None
                return RuntimeRoutingState(
                    operating_mode=operating_mode,
                    autonomy_mode=autonomy_mode,
                    preferred_provider=data.get("preferred_provider"),
                    preferred_model=data.get("preferred_model"),
                    prefer_local=bool(data.get("prefer_local", operating_mode != "online")),
                    allow_cloud_fallback=bool(data.get("allow_cloud_fallback", operating_mode == "online")),
                    disabled_models=disabled_models,
                    provider_priority=provider_priority,
                    deepseek_selected_model=deepseek_selected_model,
                    my_gpu_selected_model=my_gpu_selected_model,
                    local_preferred_provider=data.get("local_preferred_provider") or "ollama",
                    local_preferred_model=data.get("local_preferred_model"),
                    online_preferred_provider=data.get("online_preferred_provider"),
                    online_preferred_model=data.get("online_preferred_model"),
                    auto_preferred_provider=data.get("auto_preferred_provider"),
                    auto_preferred_model=data.get("auto_preferred_model"),
                )
            except Exception as exc:
                logger.warning("Failed to load runtime routing state from %s: %s", path, exc)
                return None

    def save(self, state: RuntimeRoutingState) -> Optional[str]:
        path = self._active_path()
        if not path:
            return None
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_path = f"{path}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
        with self._lock:
            try:
                with open(tmp_path, "w", encoding="utf-8") as handle:
                    json.dump(state.to_dict(), handle, indent=2)
                for attempt in range(8):
                    try:
                        os.replace(tmp_path, path)
                        break
                    except PermissionError:
                        if attempt >= 7:
                            raise
                        time.sleep(0.015 * (attempt + 1))
                return path
            except Exception as exc:
                logger.warning("Failed to save runtime routing state to %s: %s", path, exc)
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
                return None


runtime_routing_store = RuntimeRoutingStateStore()
