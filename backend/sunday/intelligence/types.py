"""Provider-independent inference response objects."""

from dataclasses import dataclass, field
from typing import Any, Dict, Optional
from uuid import uuid4


@dataclass
class StreamChunk:
    """A single chunk of a streaming generation."""

    text: str
    done: bool = False
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class GenerationResult:
    """A complete generation result from a provider."""

    text: str
    model: str
    provider: str
    usage: Dict[str, Any] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)
    id: str = field(default_factory=lambda: str(uuid4()))
