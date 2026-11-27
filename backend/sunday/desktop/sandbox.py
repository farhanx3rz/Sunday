"""Windows Sandbox (.wsb) configuration generator and UAC elevation boundary checks."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional
from xml.sax.saxutils import escape

from sunday.files.path_safety import check_raw_path_syntax


@dataclass(frozen=True)
class MappedFolder:
    """Host-to-sandbox folder mapping for Windows Sandbox."""

    host_folder: str
    sandbox_folder: Optional[str] = None
    read_only: bool = True


@dataclass
class WindowsSandboxConfig:
    """Declarative Windows Sandbox (.wsb) profile for isolated Windows automation."""

    mapped_folders: List[MappedFolder] = field(default_factory=list)
    networking: bool = False
    vgpu: bool = False
    audio_input: bool = False
    video_input: bool = False
    protected_client: bool = True
    printer_redirection: bool = False
    clipboard_redirection: bool = False
    memory_in_mb: int = 4096
    logon_command: Optional[str] = None


def generate_wsb_xml(
    mapped_folders: List[Dict[str, Any]] | List[MappedFolder],
    *,
    networking: bool = False,
    logon_command: Optional[str] = None,
    memory_mb: int = 4096,
) -> str:
    """Generate a hardened Windows Sandbox .wsb XML configuration after validating paths."""
    mem = max(1024, min(65536, int(memory_mb)))
    lines: List[str] = [
        "<Configuration>",
        f"  <vGPU>Disable</vGPU>",
        f"  <Networking>{'Enable' if networking else 'Disable'}</Networking>",
        f"  <AudioInput>Disable</AudioInput>",
        f"  <VideoInput>Disable</VideoInput>",
        f"  <ProtectedClient>Enable</ProtectedClient>",
        f"  <PrinterRedirection>Disable</PrinterRedirection>",
        f"  <ClipboardRedirection>Disable</ClipboardRedirection>",
        f"  <MemoryInMB>{mem}</MemoryInMB>",
    ]
    if mapped_folders:
        lines.append("  <MappedFolders>")
        for item in mapped_folders:
            if isinstance(item, MappedFolder):
                host = item.host_folder
                sbox = item.sandbox_folder
                ro = item.read_only
            else:
                host = str(item.get("host_folder") or "")
                sbox = item.get("sandbox_folder")
                ro = bool(item.get("read_only", True))
            check_raw_path_syntax(host)
            resolved_host = str(Path(host))
            lines.append("    <MappedFolder>")
            lines.append(f"      <HostFolder>{escape(resolved_host)}</HostFolder>")
            if sbox:
                check_raw_path_syntax(str(sbox))
                lines.append(f"      <SandboxFolder>{escape(str(sbox))}</SandboxFolder>")
            lines.append(f"      <ReadOnly>{'true' if ro else 'false'}</ReadOnly>")
            lines.append("    </MappedFolder>")
        lines.append("  </MappedFolders>")
    if logon_command:
        lines.append("  <LogonCommand>")
        lines.append(f"    <Command>{escape(str(logon_command))}</Command>")
        lines.append("  </LogonCommand>")
    lines.append("</Configuration>")
    return "\n".join(lines)


def _is_process_elevated_windows() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def check_elevation_boundary(
    *,
    target_elevated: Optional[bool] = None,
    require_admin: bool = False,
) -> Dict[str, Any]:
    """Detect UAC/elevation mismatches so worker actions fail cleanly instead of hanging on UAC."""
    current_elevated = _is_process_elevated_windows() if os.name == "nt" else False
    needs_elev = bool(require_admin) or bool(target_elevated)
    mismatch = needs_elev and not current_elevated
    if mismatch:
        msg = (
            "Elevation boundary mismatch: target operation requires Administrator privileges, "
            "but Sunday worker is running unelevated. Hand off to user or run in elevated/sandbox context."
        )
    else:
        msg = "Elevation context compatible."
    return {
        "current_elevated": current_elevated,
        "target_elevated": bool(target_elevated) if target_elevated is not None else bool(require_admin),
        "elevation_mismatch": mismatch,
        "handoff_required": mismatch,
        "message": msg,
    }
