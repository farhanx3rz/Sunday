"""Model catalog, capability, and health tracking."""

import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
import logging
logger = logging.getLogger(__name__)


class ModelCapability(str, Enum):
    TEXT_GENERATION = "text_generation"
    STREAMING = "streaming"
    EMBEDDING = "embedding"
    CODE = "code"
    VISION = "vision"
    TOOL_CALLING = "tool_calling"
    STRUCTURED_OUTPUT = "structured_output"


class ModelHealth(str, Enum):
    """Simple health state for backward compatibility."""
    HEALTHY = "healthy"
    UNHEALTHY = "unhealthy"
    UNKNOWN = "unknown"


class HealthStatus(str, Enum):
    """Detailed health status for providers and models."""
    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"
    DEGRADED = "degraded"
    AUTHENTICATION_FAILURE = "authentication_failure"
    RATE_LIMITED = "rate_limited"
    CONFIGURATION_ERROR = "configuration_error"
    LOCAL_POLICY_BLOCKED = "local_policy_blocked"
    UNKNOWN = "unknown"


@dataclass
class ModelEntry:
    """A catalogued model entry describing identity, capabilities, and hardware bounds."""

    id: str
    name: str
    provider: str
    capabilities: List[ModelCapability] = field(default_factory=list)
    is_local: bool = False
    health: ModelHealth = ModelHealth.UNKNOWN
    health_status: HealthStatus = HealthStatus.UNKNOWN
    context_window: Optional[int] = None
    input_modalities: List[str] = field(default_factory=lambda: ["text"])
    output_modalities: List[str] = field(default_factory=lambda: ["text"])
    estimated_vram_mb: Optional[int] = None
    metadata_source: str = "provider"  # "provider", "configured", "manual"
    last_verified_at: Optional[datetime] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    enabled: bool = True

    def supports(self, capability: ModelCapability) -> bool:
        return capability in self.capabilities

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "provider": self.provider,
            "capabilities": [c.value for c in self.capabilities],
            "is_local": self.is_local,
            "health": self.health.value,
            "health_status": self.health_status.value,
            "context_window": self.context_window,
            "input_modalities": self.input_modalities,
            "output_modalities": self.output_modalities,
            "estimated_vram_mb": self.estimated_vram_mb,
            "metadata_source": self.metadata_source,
            "last_verified_at": self.last_verified_at.isoformat() if self.last_verified_at else None,
            "metadata": self.metadata,
            "enabled": self.enabled,
        }


def _disabled_models_path() -> Path:
    override = os.environ.get("SUNDAY_DISABLED_MODELS_FILE", "").strip()
    if override:
        return Path(override)
    return Path.home() / ".sunday" / "disabled_models.json"


class ModelCatalog:
    """Sunday-owned model catalog.

    Tracks available models, their capabilities, and health. No specific
    model is hardcoded as Sunday's permanent intelligence.
    """

    def __init__(self) -> None:
        self._models: Dict[str, ModelEntry] = {}
        self._disabled_models: Set[str] = self._load_disabled_models()

    @staticmethod
    def _load_disabled_models() -> Set[str]:
        path = _disabled_models_path()
        try:
            if path.exists():
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return {str(item) for item in data if isinstance(item, str)}
        except Exception as exc:
            logger.debug("Ignored error in _load_disabled_models: %s", exc)
        return set()

    def _save_disabled_models(self) -> None:
        path = _disabled_models_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(sorted(self._disabled_models), indent=2), encoding="utf-8")
        except Exception as exc:
            logger.debug("Ignored error in _save_disabled_models: %s", exc)

    def is_disabled(self, entry: ModelEntry) -> bool:
        return entry.id in self._disabled_models or entry.name in self._disabled_models

    def register(self, entry: ModelEntry) -> None:
        if self.is_disabled(entry):
            entry.enabled = False
        self._models[entry.id] = entry

    def set_enabled(self, model_id_or_name: str, enabled: bool) -> Optional[ModelEntry]:
        target: Optional[ModelEntry] = None
        for entry in self._models.values():
            if entry.id == model_id_or_name or entry.name == model_id_or_name:
                target = entry
                break
        if target is None:
            return None
        target.enabled = enabled
        if enabled:
            self._disabled_models.discard(target.id)
            self._disabled_models.discard(target.name)
        else:
            self._disabled_models.add(target.id)
            self._disabled_models.add(target.name)
        self._save_disabled_models()
        return target

    def list_enabled(self) -> List[ModelEntry]:
        return [m for m in self._models.values() if m.enabled]

    def get(self, model_id: str) -> Optional[ModelEntry]:
        return self._models.get(model_id)

    def list(self) -> List[ModelEntry]:
        return list(self._models.values())

    def list_local(self) -> List[ModelEntry]:
        return [m for m in self._models.values() if m.is_local]

    def list_cloud(self) -> List[ModelEntry]:
        return [m for m in self._models.values() if not m.is_local]

    def list_by_provider(self, provider: str) -> List[ModelEntry]:
        return [m for m in self._models.values() if m.provider == provider]

    def find(self, capability: ModelCapability, local_only: bool = False) -> List[ModelEntry]:
        results = [
            m for m in self._models.values() if m.supports(capability)
        ]
        if local_only:
            results = [m for m in results if m.is_local]
        return results

    def update_health(
        self,
        model_id: str,
        health: ModelHealth,
        health_status: Optional[HealthStatus] = None,
    ) -> None:
        entry = self._models.get(model_id)
        if entry:
            entry.health = health
            if health_status:
                entry.health_status = health_status
            elif health == ModelHealth.HEALTHY:
                entry.health_status = HealthStatus.AVAILABLE
            elif health == ModelHealth.UNHEALTHY:
                entry.health_status = HealthStatus.UNAVAILABLE
            else:
                entry.health_status = HealthStatus.UNKNOWN

    def remove(self, model_id: str) -> bool:
        if model_id in self._models:
            del self._models[model_id]
            return True
        return False

    def clear(self) -> None:
        self._models.clear()
