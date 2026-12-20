"""PC worker autonomy adapters (checkpoints, persistent terminals, background processes, system/OS tools)."""

from .checkpoints import WorkerCheckpointManager
from .processes import BackgroundProcessManager
from .system import LocalSystemAutonomyAdapter
from .terminal import PersistentTerminalManager

__all__ = [
    "BackgroundProcessManager",
    "LocalSystemAutonomyAdapter",
    "PersistentTerminalManager",
    "WorkerCheckpointManager",
]
