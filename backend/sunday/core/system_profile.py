"""Host System & Runtime Profiler for Sunday Self-Awareness.

Collects real-time hardware, OS, display, storage, runtime, and installed coding CLI
capabilities with dual-tier thread-safe caching (300s static, 15s dynamic) and strict
timeouts so it never blocks chat or cognitive turns.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

logger = logging.getLogger("sunday.core.system_profile")

_RUNTIME_PROBES = (
    "git",
    "node",
    "npm",
    "docker",
    "ollama",
    "ffmpeg",
    "python",
    "pwsh",
    "powershell",
)


class GpuInfo(BaseModel):
    name: str
    vram_total_mb: Optional[int] = None
    vram_free_mb: Optional[int] = None
    driver_version: Optional[str] = None


class DiskInfo(BaseModel):
    mount: str
    total_gb: float
    free_gb: float
    used_percent: float


class DisplayInfo(BaseModel):
    index: int
    width: int
    height: int


class HostSystemProfile(BaseModel):
    os_name: str
    os_release: str = ""
    os_version: str = ""
    architecture: str = ""
    hostname: str = ""
    python_version: str = ""
    cpu_name: str = ""
    cpu_cores_physical: int = 0
    cpu_cores_logical: int = 0
    cpu_percent: Optional[float] = None
    ram_total_gb: float = 0.0
    ram_available_gb: float = 0.0
    ram_used_percent: float = 0.0
    gpus: List[GpuInfo] = Field(default_factory=list)
    disks: List[DiskInfo] = Field(default_factory=list)
    displays: List[DisplayInfo] = Field(default_factory=list)
    battery_percent: Optional[float] = None
    power_plugged: Optional[bool] = None
    installed_runtimes: Dict[str, str] = Field(default_factory=dict)
    installed_coding_clis: List[str] = Field(default_factory=list)
    paired_devices: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    collected_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    def compact_summary(self) -> str:
        """Concise 2-4 line summary of host hardware, OS, and detected runtimes."""
        os_str = f"{self.os_name} {self.os_release}".strip()
        if self.architecture:
            os_str = f"{os_str} ({self.architecture})"
        cpu_str = self.cpu_name or "Unknown CPU"
        cores_str = f"{self.cpu_cores_physical}C/{self.cpu_cores_logical}T" if self.cpu_cores_logical else ""
        if cores_str:
            cpu_str = f"{cpu_str} [{cores_str}]"
        ram_str = f"{self.ram_available_gb:.1f}/{self.ram_total_gb:.1f} GB RAM free"

        gpu_parts: List[str] = []
        for g in self.gpus[:2]:
            if g.vram_total_mb is not None:
                vram_s = f"{g.vram_free_mb}/{g.vram_total_mb} MB VRAM free" if g.vram_free_mb is not None else f"{g.vram_total_mb} MB VRAM"
                gpu_parts.append(f"{g.name} ({vram_s})")
            else:
                gpu_parts.append(g.name)
        gpu_str = ", ".join(gpu_parts) if gpu_parts else "No dedicated GPU detected"

        disk_str = ""
        if self.disks:
            d0 = self.disks[0]
            disk_str = f" | Disk {d0.mount}: {d0.free_gb:.1f}/{d0.total_gb:.1f} GB free"

        disp_str = ""
        if self.displays:
            res_list = ", ".join(f"{d.width}x{d.height}" for d in self.displays[:3])
            disp_str = f" | Displays ({len(self.displays)}): {res_list}"

        lines = [
            f"Host: {os_str} | CPU: {cpu_str} | {ram_str}",
            f"GPU: {gpu_str}{disk_str}{disp_str}",
        ]
        runtimes = sorted(self.installed_runtimes.keys())
        if runtimes or self.installed_coding_clis:
            rt_s = ", ".join(runtimes) if runtimes else "none"
            cli_s = ", ".join(self.installed_coding_clis) if self.installed_coding_clis else "none"
            lines.append(f"Runtimes: {rt_s} | Coding CLIs: {cli_s}")
        return "\n".join(lines)

    def detailed_summary(self) -> str:
        """Clean multi-line markdown breakdown for IntrospectionEngine answers."""
        lines = [
            f"- **OS:** {self.os_name} {self.os_release} ({self.architecture}) — Hostname: `{self.hostname or 'unknown'}`",
            f"- **Python:** {self.python_version}",
            f"- **CPU:** {self.cpu_name or 'Unknown'} ({self.cpu_cores_physical} physical / {self.cpu_cores_logical} logical cores"
            + (f", {self.cpu_percent:.0f}% load)" if self.cpu_percent is not None else ")"),
            f"- **Memory (RAM):** {self.ram_available_gb:.1f} GB available / {self.ram_total_gb:.1f} GB total ({self.ram_used_percent:.0f}% used)",
        ]
        if self.gpus:
            for idx, g in enumerate(self.gpus, start=1):
                vram_info = ""
                if g.vram_total_mb is not None:
                    vram_info = (
                        f" — {g.vram_free_mb} MB free / {g.vram_total_mb} MB total VRAM"
                        if g.vram_free_mb is not None
                        else f" — {g.vram_total_mb} MB VRAM"
                    )
                drv = f" (driver {g.driver_version})" if g.driver_version else ""
                lines.append(f"- **GPU {idx}:** {g.name}{vram_info}{drv}")
        else:
            lines.append("- **GPU:** No dedicated GPU detected")

        if self.disks:
            disk_items = [f"`{d.mount}` {d.free_gb:.1f}/{d.total_gb:.1f} GB free ({d.used_percent:.0f}% used)" for d in self.disks[:6]]
            lines.append(f"- **Storage:** {', '.join(disk_items)}")

        if self.displays:
            disp_items = [f"#{d.index} {d.width}x{d.height}" for d in self.displays[:6]]
            lines.append(f"- **Displays:** {', '.join(disp_items)}")

        if self.battery_percent is not None:
            plug_str = "plugged in" if self.power_plugged else "on battery"
            lines.append(f"- **Power:** {self.battery_percent:.0f}% ({plug_str})")

        lines.append(
            f"- **Installed Runtimes:** {', '.join(sorted(self.installed_runtimes.keys())) or 'none'}"
        )
        lines.append(
            f"- **Installed Coding CLIs:** {', '.join(self.installed_coding_clis) or 'none'}"
        )
        if self.paired_devices:
            lines.append(f"- **Paired Worker Environments:** {len(self.paired_devices)} connected")
        return "\n".join(lines)


def _probe_cpu_name() -> str:
    if platform.system() == "Windows":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            ) as key:
                val, _ = winreg.QueryValueEx(key, "ProcessorNameString")
                if isinstance(val, str) and val.strip():
                    return " ".join(val.split())
        except Exception as exc:
            logger.debug("Ignored error in _probe_cpu_name: %s", exc)
    proc = platform.processor() or ""
    if proc.strip():
        return " ".join(proc.split())
    return platform.machine() or "Unknown CPU"


def _probe_nvidia_gpus() -> List[GpuInfo]:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return []
    try:
        kwargs: Dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "timeout": 1.5,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            [
                exe,
                "--query-gpu=name,memory.total,memory.free,driver_version",
                "--format=csv,noheader,nounits",
            ],
            **kwargs,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return []
        gpus: List[GpuInfo] = []
        for raw_line in proc.stdout.strip().splitlines():
            parts = [p.strip() for p in raw_line.split(",")]
            if not parts or not parts[0]:
                continue
            name = parts[0]
            total_mb = int(float(parts[1])) if len(parts) > 1 and parts[1].replace(".", "", 1).isdigit() else None
            free_mb = int(float(parts[2])) if len(parts) > 2 and parts[2].replace(".", "", 1).isdigit() else None
            drv = parts[3] if len(parts) > 3 and parts[3] else None
            gpus.append(
                GpuInfo(
                    name=name,
                    vram_total_mb=total_mb,
                    vram_free_mb=free_mb,
                    driver_version=drv,
                )
            )
        return gpus
    except Exception:
        return []


def _probe_windows_cim_gpus() -> List[GpuInfo]:
    if platform.system() != "Windows":
        return []
    ps_exe = shutil.which("powershell") or shutil.which("pwsh")
    if not ps_exe:
        return []
    try:
        proc = subprocess.run(
            [
                ps_exe,
                "-NoProfile",
                "-Command",
                "Get-CimInstance Win32_VideoController | Select-Object Name,AdapterRAM | ConvertTo-Json -Compress",
            ],
            capture_output=True,
            text=True,
            timeout=2.0,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return []
        raw = json.loads(proc.stdout.strip())
        items = raw if isinstance(raw, list) else [raw]
        gpus: List[GpuInfo] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("Name") or "").strip()
            if not name:
                continue
            adapter_ram = item.get("AdapterRAM")
            vram_mb: Optional[int] = None
            if isinstance(adapter_ram, (int, float)) and adapter_ram > 0:
                vram_mb = int(adapter_ram // (1024 * 1024))
            gpus.append(GpuInfo(name=name, vram_total_mb=vram_mb))
        return gpus
    except Exception:
        return []


def _probe_displays() -> List[DisplayInfo]:
    try:
        import mss

        sct_cls = getattr(mss, "MSS", mss.mss)
        with sct_cls() as sct:
            monitors = list(getattr(sct, "monitors", []) or [])
        out: List[DisplayInfo] = []
        for idx, mon in enumerate(monitors[1:], start=1):
            w = int(mon.get("width") or 0)
            h = int(mon.get("height") or 0)
            if w > 0 and h > 0:
                out.append(DisplayInfo(index=idx, width=w, height=h))
        return out
    except Exception:
        return []


def _probe_runtimes() -> Dict[str, str]:
    found: Dict[str, str] = {}
    for tool in _RUNTIME_PROBES:
        path = shutil.which(tool)
        if path:
            found[tool] = path
    if "python" not in found and sys.executable:
        found["python"] = sys.executable
    return found


def _probe_coding_clis() -> List[str]:
    try:
        from sunday.coding_orchestrator.orchestrator import _KNOWN_CLIS, _resolve_cli_executable

        installed: List[str] = []
        for cli_id, label, exe in _KNOWN_CLIS:
            if _resolve_cli_executable(cli_id, exe):
                installed.append(f"{label} ({cli_id})")
        return installed
    except Exception:
        return []


def _probe_disks() -> List[DiskInfo]:
    try:
        import psutil

        disks: List[DiskInfo] = []
        seen_mounts: set[str] = set()
        for part in psutil.disk_partitions(all=False):
            mount = part.mountpoint
            if not mount or mount in seen_mounts:
                continue
            if os.name != "nt" and part.fstype in {"squashfs", "tmpfs", "devtmpfs", "overlay"}:
                continue
            try:
                usage = psutil.disk_usage(mount)
                seen_mounts.add(mount)
                disks.append(
                    DiskInfo(
                        mount=mount,
                        total_gb=round(usage.total / (1024 ** 3), 2),
                        free_gb=round(usage.free / (1024 ** 3), 2),
                        used_percent=round(float(usage.percent), 1),
                    )
                )
            except Exception:
                continue
        return disks
    except Exception:
        return []


class SystemProfiler:
    """Thread-safe dual-tier host system profiler."""

    def __init__(
        self,
        *,
        static_ttl_seconds: float = 300.0,
        dynamic_ttl_seconds: float = 15.0,
    ) -> None:
        self.static_ttl_seconds = float(static_ttl_seconds)
        self.dynamic_ttl_seconds = float(dynamic_ttl_seconds)
        self._lock = threading.RLock()
        self._static_cache: Optional[Dict[str, Any]] = None
        self._static_at: float = 0.0
        self._dynamic_cache: Optional[Dict[str, Any]] = None
        self._dynamic_at: float = 0.0
        self._last_profile: Optional[HostSystemProfile] = None

    def _collect_static(self) -> Dict[str, Any]:
        phys = 0
        logi = os.cpu_count() or 0
        try:
            import psutil

            phys = psutil.cpu_count(logical=False) or 0
            logi = psutil.cpu_count(logical=True) or logi
        except Exception as exc:
            logger.debug("Ignored error in _collect_static: %s", exc)

        cim_gpus: List[GpuInfo] = []
        if not shutil.which("nvidia-smi"):
            cim_gpus = _probe_windows_cim_gpus()

        return {
            "os_name": platform.system() or os.name,
            "os_release": platform.release(),
            "os_version": platform.version(),
            "architecture": platform.machine(),
            "hostname": platform.node(),
            "python_version": platform.python_version(),
            "cpu_name": _probe_cpu_name(),
            "cpu_cores_physical": phys,
            "cpu_cores_logical": logi,
            "displays": _probe_displays(),
            "installed_runtimes": _probe_runtimes(),
            "installed_coding_clis": _probe_coding_clis(),
            "fallback_gpus": cim_gpus,
        }

    def _collect_dynamic(self, fallback_gpus: List[GpuInfo]) -> Dict[str, Any]:
        cpu_pct: Optional[float] = None
        ram_total = 0.0
        ram_avail = 0.0
        ram_pct = 0.0
        battery_pct: Optional[float] = None
        power_plugged: Optional[bool] = None

        try:
            import psutil

            cpu_pct = float(psutil.cpu_percent(interval=None))
            vm = psutil.virtual_memory()
            ram_total = round(vm.total / (1024 ** 3), 2)
            ram_avail = round(vm.available / (1024 ** 3), 2)
            ram_pct = round(float(vm.percent), 1)
            if hasattr(psutil, "sensors_battery"):
                bat = psutil.sensors_battery()
                if bat is not None:
                    battery_pct = round(float(bat.percent), 1)
                    power_plugged = bool(bat.power_plugged)
        except Exception as exc:
            logger.debug("Ignored error in _collect_dynamic: %s", exc)

        gpus = _probe_nvidia_gpus()
        if not gpus:
            gpus = list(fallback_gpus)

        return {
            "cpu_percent": cpu_pct,
            "ram_total_gb": ram_total,
            "ram_available_gb": ram_avail,
            "ram_used_percent": ram_pct,
            "gpus": gpus,
            "disks": _probe_disks(),
            "battery_percent": battery_pct,
            "power_plugged": power_plugged,
        }

    def get_profile(
        self,
        *,
        force_refresh: bool = False,
        device_environments: Optional[Dict[str, Any]] = None,
    ) -> HostSystemProfile:
        now_mono = time.monotonic()
        with self._lock:
            static_stale = (
                force_refresh
                or self._static_cache is None
                or (now_mono - self._static_at) >= self.static_ttl_seconds
            )
            dynamic_stale = (
                force_refresh
                or self._dynamic_cache is None
                or (now_mono - self._dynamic_at) >= self.dynamic_ttl_seconds
            )

            if static_stale:
                self._static_cache = self._collect_static()
                self._static_at = now_mono

            if dynamic_stale or static_stale:
                fallback_gpus = list((self._static_cache or {}).get("fallback_gpus") or [])
                self._dynamic_cache = self._collect_dynamic(fallback_gpus)
                self._dynamic_at = now_mono

            if (
                not static_stale
                and not dynamic_stale
                and self._last_profile is not None
                and device_environments is None
            ):
                return self._last_profile

            st = dict(self._static_cache or {})
            st.pop("fallback_gpus", None)
            dy = dict(self._dynamic_cache or {})
            paired = {str(k): v for k, v in (device_environments or {}).items() if isinstance(v, dict)}

            profile = HostSystemProfile(
                **st,
                **dy,
                paired_devices=paired,
                collected_at=datetime.now(timezone.utc),
            )
            if device_environments is None:
                self._last_profile = profile
            return profile


_default_profiler: Optional[SystemProfiler] = None


def get_system_profiler() -> SystemProfiler:
    global _default_profiler
    if _default_profiler is None:
        _default_profiler = SystemProfiler()
    return _default_profiler


def reset_system_profiler() -> None:
    global _default_profiler
    _default_profiler = None
