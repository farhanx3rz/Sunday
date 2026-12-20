"""Worker configuration. Cloud URLs must be WSS outside explicit loopback development."""
from dataclasses import dataclass, field
import os
from pathlib import Path
from urllib.parse import urlparse


def default_worker_cache_path(device_id: str | None = None) -> Path:
    explicit = os.environ.get("SUNDAY_WORKER_CACHE_PATH")
    if explicit:
        return Path(explicit)
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Sunday"
    if device_id:
        safe_id = "".join(c for c in device_id if c.isalnum() or c in {"-", "_"})
        return base / f"worker_cache_{safe_id}.enc"
    return base / "worker_result_cache.enc"


@dataclass(frozen=True)
class WorkerConfig:
    cloud_url: str
    device_id: str
    credential_epoch: int
    worker_version: str = "0.2.0"
    tls_ca_file: str | None = None
    cache_path: Path | None = None
    cache_key_target: str = field(
        default_factory=lambda: os.environ.get("SUNDAY_WORKER_CACHE_KEY_TARGET", "Sunday/WorkerCacheKey")
    )
    execution_timeout_seconds: float = 30.0
    approved_roots: tuple[str, ...] = field(default_factory=tuple)
    max_concurrent_tasks: int = 8
    ws_max_message_size: int = 1024 * 1024

    def resolved_cache_path(self) -> Path:
        return self.cache_path if self.cache_path is not None else default_worker_cache_path(self.device_id)

    def validate(self) -> None:
        parsed = urlparse(self.cloud_url)
        local_dev = parsed.scheme == "ws" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        if parsed.scheme != "wss" and not local_dev:
            raise ValueError("worker cloud URL must use WSS outside loopback development")
        if not self.device_id or self.credential_epoch < 1:
            raise ValueError("invalid device configuration")
