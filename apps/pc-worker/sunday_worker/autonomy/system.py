"""System diagnostics, Windows services, package managers, notifications, registry, and scheduled tasks."""

from __future__ import annotations

import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import sys
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence

import psutil

from sunday.autonomy.contracts import (
    SystemInfoInput,
    SystemInfoOutput,
    SystemNotifyInput,
    SystemNotifyOutput,
    SystemPackagesInput,
    SystemPackagesOutput,
    SystemServicesInput,
    SystemServicesOutput,
    WindowsRegistryInput,
    WindowsRegistryOutput,
    WindowsTaskScheduleInput,
    WindowsTaskScheduleOutput,
)
from sunday.core.audit import redact_secrets
from sunday.tools.contracts import ToolError
from sunday_worker.files.adapter import _resolve_approved_roots

from .terminal import _scrubbed_env

_SAFE_SERVICE_NAME_RE = re.compile(r"^[A-Za-z0-9_.\- ]{1,256}$")
_SAFE_PKG_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-\[\]=<>!~/@:]{0,255}$")
_SAFE_TASK_NAME_RE = re.compile(r"^[A-Za-z0-9_.\-\\/ ]{1,256}$")
_PROTECTED_REG_PREFIXES = (
    "system\\currentcontrolset\\control\\session manager",
    "system\\currentcontrolset\\services\\winlogon",
    "security",
    "sam",
)


def _offline_locked_for_packages() -> bool:
    try:
        from sunday.core.network_policy import network_policy

        return network_policy.state_store.load().offline_lock.value == "locked"
    except Exception:
        return os.environ.get("SUNDAY_OFFLINE_LOCK", "").lower() in {"1", "true", "on"}


class LocalSystemAutonomyAdapter:
    """Executes system.*, windows.registry, and windows.task_schedule tools."""

    def __init__(
        self,
        *,
        approved_roots: Optional[Sequence[str | Path]] = None,
        staging_dir: Optional[str | Path] = None,
        autonomy_mode: str = "restricted",
    ) -> None:
        try:
            self.approved_roots = [str(r) for r in _resolve_approved_roots(approved_roots, autonomy_mode=autonomy_mode)]
        except Exception:
            self.approved_roots = [os.getcwd()]

    def update_scope(
        self,
        *,
        approved_roots: Optional[Iterable[str | Path]] = None,
        staging_dir: Optional[str | Path] = None,
        autonomy_mode: str = "restricted",
    ) -> None:
        try:
            self.approved_roots = [str(r) for r in _resolve_approved_roots(approved_roots, autonomy_mode=autonomy_mode)]
        except Exception:
            pass

    def _system_info(self, req: SystemInfoInput) -> Dict[str, Any]:
        vm = psutil.virtual_memory()
        disks: List[Dict[str, Any]] = []
        for part in psutil.disk_partitions(all=False):
            try:
                usage = psutil.disk_usage(part.mountpoint)
                disks.append({
                    "device": part.device,
                    "mountpoint": part.mountpoint,
                    "fstype": part.fstype,
                    "total_gb": round(usage.total / (1024**3), 2),
                    "free_gb": round(usage.free / (1024**3), 2),
                    "percent_used": round(float(usage.percent), 1),
                })
            except Exception:
                continue

        battery_pct: Optional[float] = None
        try:
            batt = psutil.sensors_battery()
            if batt is not None:
                battery_pct = round(float(batt.percent), 1)
        except Exception:
            pass

        ports: List[Dict[str, Any]] = []
        if req.include_ports:
            try:
                for conn in psutil.net_connections(kind="inet"):
                    if conn.status == psutil.CONN_LISTEN and conn.laddr:
                        ports.append({
                            "ip": conn.laddr.ip,
                            "port": int(conn.laddr.port),
                            "pid": conn.pid,
                        })
                        if len(ports) >= req.max_ports:
                            break
            except Exception:
                pass

        return SystemInfoOutput(
            os_name=platform.system(),
            os_version=platform.platform()[:128],
            hostname=socket.gethostname(),
            cpu_count=int(psutil.cpu_count(logical=True) or 1),
            cpu_percent=round(float(psutil.cpu_percent(interval=0.05)), 1),
            memory_total_mb=round(vm.total / (1024 * 1024), 1),
            memory_available_mb=round(vm.available / (1024 * 1024), 1),
            disks=disks,
            battery_percent=battery_pct,
            uptime_seconds=round(max(0.0, time.time() - psutil.boot_time()), 1),
            listening_ports=ports,
        ).model_dump(mode="json")

    def _system_services(self, req: SystemServicesInput, autonomy_mode: str) -> Dict[str, Any]:
        if sys.platform != "win32":
            raise ToolError("platform_unsupported", "system.services requires Windows")
        if req.action in {"start", "stop", "restart"} and autonomy_mode != "full_autonomy":
            raise ToolError("permission_denied", f"system.services '{req.action}' requires Full Autonomy mode")

        if req.action == "list":
            flt = (req.filter_text or "").strip().lower()
            items: List[Dict[str, Any]] = []
            for svc in psutil.win_service_iter():
                try:
                    info = svc.as_dict()
                    name = str(info.get("name") or "")
                    disp = str(info.get("display_name") or "")
                    if flt and flt not in name.lower() and flt not in disp.lower():
                        continue
                    items.append({
                        "name": name,
                        "display_name": disp,
                        "status": info.get("status"),
                        "start_type": info.get("start_type"),
                    })
                    if len(items) >= req.limit:
                        break
                except Exception:
                    continue
            return SystemServicesOutput(action="list", services=items, changed=False).model_dump(mode="json")

        svc_name = (req.service_name or "").strip()
        if not svc_name or not _SAFE_SERVICE_NAME_RE.match(svc_name):
            raise ToolError("validation_error", "Invalid or missing service_name")

        if req.action == "status":
            try:
                info = psutil.win_service_get(svc_name).as_dict()
            except Exception as exc:
                raise ToolError("not_found", f"Service '{svc_name}' not found: {exc}") from exc
            return SystemServicesOutput(
                action="status",
                services=[{
                    "name": info.get("name"),
                    "display_name": info.get("display_name"),
                    "status": info.get("status"),
                    "start_type": info.get("start_type"),
                    "pid": info.get("pid"),
                }],
                changed=False,
            ).model_dump(mode="json")

        ps_cmd = {
            "start": f"Start-Service -Name '{svc_name}'",
            "stop": f"Stop-Service -Name '{svc_name}' -Force",
            "restart": f"Restart-Service -Name '{svc_name}' -Force",
        }[req.action]
        proc = subprocess.run(
            ["powershell.exe", "-NoLogo", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=30.0,
            env=_scrubbed_env(),
        )
        if proc.returncode != 0:
            raise ToolError("execution_failed", f"Service {req.action} failed: {(proc.stderr or proc.stdout).strip()[:512]}")
        return SystemServicesOutput(
            action=req.action,
            services=[{"name": svc_name}],
            changed=True,
            message=f"Service '{svc_name}' {req.action} succeeded",
        ).model_dump(mode="json")

    def _system_packages(self, req: SystemPackagesInput, autonomy_mode: str) -> Dict[str, Any]:
        if req.action == "install":
            if autonomy_mode != "full_autonomy":
                raise ToolError("permission_denied", "system.packages install requires Full Autonomy mode")
            if _offline_locked_for_packages():
                raise ToolError("offline_lock_blocked", "OFFLINE LOCK blocks package installation")

        pkg = (req.package or "").strip()
        if req.action in {"check", "install"}:
            if not pkg or not _SAFE_PKG_NAME_RE.match(pkg):
                raise ToolError("validation_error", f"Invalid or missing package specifier: {req.package!r}")

        if req.manager == "pip":
            base = [sys.executable, "-m", "pip"]
            argv = (
                [*base, "list", "--format=json"]
                if req.action == "list"
                else ([*base, "show", "--", pkg] if req.action == "check" else [*base, "install", "--", pkg])
            )
        elif req.manager == "npm":
            npm_bin = shutil.which("npm")
            if not npm_bin:
                raise ToolError("not_found", "npm executable not found on PATH")
            argv = (
                [npm_bin, "list", "--depth=0", "--json"]
                if req.action == "list"
                else ([npm_bin, "view", "--", pkg, "version"] if req.action == "check" else [npm_bin, "install", "--", pkg])
            )
        else:
            winget_bin = shutil.which("winget")
            if not winget_bin:
                raise ToolError("not_found", "winget executable not found on PATH")
            argv = (
                [winget_bin, "list"]
                if req.action == "list"
                else (
                    [winget_bin, "show", "--id", pkg]
                    if req.action == "check"
                    else [winget_bin, "install", "--id", pkg, "--accept-source-agreements", "--accept-package-agreements"]
                )
            )

        proc = subprocess.run(
            argv,
            shell=False,
            capture_output=True,
            text=True,
            timeout=180.0,
            env=_scrubbed_env(),
        )
        return SystemPackagesOutput(
            manager=req.manager,
            action=req.action,
            package=pkg or None,
            return_code=int(proc.returncode),
            stdout=redact_secrets((proc.stdout or "")[:8000]),
            stderr=redact_secrets((proc.stderr or "")[:4000]),
        ).model_dump(mode="json")

    def _system_notify(self, req: SystemNotifyInput) -> Dict[str, Any]:
        if sys.platform != "win32":
            return SystemNotifyOutput(delivered=False, method="unsupported_platform", title=req.title).model_dump(mode="json")
        safe_title = req.title.replace("'", "''")
        safe_msg = req.message.replace("'", "''")
        ps_script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$n = New-Object System.Windows.Forms.NotifyIcon; "
            "$n.Icon = [System.Drawing.SystemIcons]::Information; "
            f"$n.BalloonTipTitle = '{safe_title}'; "
            f"$n.BalloonTipText = '{safe_msg}'; "
            "$n.Visible = $true; "
            f"$n.ShowBalloonTip({int(req.duration_seconds) * 1000}); "
            "Start-Sleep -Milliseconds 300; $n.Dispose()"
        )
        subprocess.Popen(
            ["powershell.exe", "-NoLogo", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS,
        )
        return SystemNotifyOutput(delivered=True, method="powershell_balloon", title=req.title).model_dump(mode="json")

    def _windows_registry(self, req: WindowsRegistryInput, autonomy_mode: str) -> Dict[str, Any]:
        if sys.platform != "win32":
            raise ToolError("platform_unsupported", "windows.registry requires Windows")
        if req.action in {"set", "delete"} and autonomy_mode != "full_autonomy":
            raise ToolError("permission_denied", f"windows.registry '{req.action}' requires Full Autonomy mode")

        import winreg

        hive_map = {
            "HKCU": winreg.HKEY_CURRENT_USER,
            "HKLM": winreg.HKEY_LOCAL_MACHINE,
            "HKCR": winreg.HKEY_CLASSES_ROOT,
            "HKU": winreg.HKEY_USERS,
            "HKCC": winreg.HKEY_CURRENT_CONFIG,
        }
        root_hive = hive_map[req.hive]
        subkey = req.subkey.strip().strip("\\")
        low_subkey = subkey.lower()
        if not subkey or any(low_subkey == p or low_subkey.startswith(p + "\\") for p in _PROTECTED_REG_PREFIXES):
            raise ToolError("permission_denied", f"Access to protected or empty registry subkey '{subkey}' denied")

        if req.action == "query":
            try:
                with winreg.OpenKey(root_hive, subkey, 0, winreg.KEY_READ) as key:
                    if req.value_name is not None:
                        val, _vtype = winreg.QueryValueEx(key, req.value_name)
                        return WindowsRegistryOutput(
                            action="query",
                            hive=req.hive,
                            subkey=subkey,
                            value_name=req.value_name,
                            value=val,
                            changed=False,
                        ).model_dump(mode="json")
                    values: Dict[str, Any] = {}
                    idx = 0
                    while True:
                        try:
                            name, val, _vt = winreg.EnumValue(key, idx)
                            values[name or "(Default)"] = val
                            idx += 1
                        except OSError:
                            break
                    return WindowsRegistryOutput(
                        action="query",
                        hive=req.hive,
                        subkey=subkey,
                        values=values,
                        changed=False,
                    ).model_dump(mode="json")
            except FileNotFoundError as exc:
                raise ToolError("not_found", f"Registry key '{req.hive}\\{subkey}' not found") from exc

        if req.action == "set":
            type_map = {
                "REG_SZ": winreg.REG_SZ,
                "REG_EXPAND_SZ": winreg.REG_EXPAND_SZ,
                "REG_DWORD": winreg.REG_DWORD,
                "REG_QWORD": winreg.REG_QWORD,
                "REG_MULTI_SZ": winreg.REG_MULTI_SZ,
            }
            if req.value_name is None:
                raise ToolError("validation_error", "windows.registry set requires 'value_name'")
            with winreg.CreateKeyEx(root_hive, subkey, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, req.value_name, 0, type_map[req.value_type], req.value)
            return WindowsRegistryOutput(
                action="set",
                hive=req.hive,
                subkey=subkey,
                value_name=req.value_name,
                value=req.value,
                changed=True,
            ).model_dump(mode="json")

        if not req.value_name:
            raise ToolError("validation_error", "windows.registry delete requires 'value_name' (key deletion disabled)")
        with winreg.OpenKey(root_hive, subkey, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, req.value_name)
        return WindowsRegistryOutput(
            action="delete",
            hive=req.hive,
            subkey=subkey,
            value_name=req.value_name,
            changed=True,
        ).model_dump(mode="json")

    def _windows_task_schedule(self, req: WindowsTaskScheduleInput, autonomy_mode: str) -> Dict[str, Any]:
        if sys.platform != "win32":
            raise ToolError("platform_unsupported", "windows.task_schedule requires Windows")
        if req.action in {"create", "delete"} and autonomy_mode != "full_autonomy":
            raise ToolError("permission_denied", f"windows.task_schedule '{req.action}' requires Full Autonomy mode")

        if req.action == "list":
            argv = ["schtasks.exe", "/Query", "/FO", "LIST"]
            if req.task_name:
                if not _SAFE_TASK_NAME_RE.match(req.task_name):
                    raise ToolError("validation_error", "Invalid task_name")
                argv.extend(["/TN", req.task_name])
        elif req.action == "create":
            if not req.task_name or not _SAFE_TASK_NAME_RE.match(req.task_name):
                raise ToolError("validation_error", "windows.task_schedule create requires valid task_name")
            if not req.command or not req.schedule:
                raise ToolError("validation_error", "windows.task_schedule create requires command and schedule")
            argv = [
                "schtasks.exe", "/Create", "/F",
                "/TN", req.task_name,
                "/TR", req.command,
                "/SC", req.schedule,
            ]
            if req.start_time:
                argv.extend(["/ST", req.start_time])
        else:
            if not req.task_name or not _SAFE_TASK_NAME_RE.match(req.task_name):
                raise ToolError("validation_error", "windows.task_schedule delete requires valid task_name")
            argv = ["schtasks.exe", "/Delete", "/F", "/TN", req.task_name]

        proc = subprocess.run(argv, shell=False, capture_output=True, text=True, timeout=30.0, env=_scrubbed_env())
        return WindowsTaskScheduleOutput(
            action=req.action,
            task_name=req.task_name,
            return_code=int(proc.returncode),
            stdout=redact_secrets((proc.stdout or "")[:8000]),
            stderr=redact_secrets((proc.stderr or "")[:4000]),
            changed=(req.action in {"create", "delete"} and proc.returncode == 0),
        ).model_dump(mode="json")

    def execute(self, tool_id: str, arguments: Dict[str, Any], *, autonomy_mode: str = "restricted") -> Dict[str, Any]:
        if tool_id == "system.info":
            return self._system_info(SystemInfoInput.model_validate(arguments))
        if tool_id == "system.services":
            return self._system_services(SystemServicesInput.model_validate(arguments), autonomy_mode)
        if tool_id == "system.packages":
            return self._system_packages(SystemPackagesInput.model_validate(arguments), autonomy_mode)
        if tool_id == "system.notify":
            return self._system_notify(SystemNotifyInput.model_validate(arguments))
        if tool_id == "windows.registry":
            return self._windows_registry(WindowsRegistryInput.model_validate(arguments), autonomy_mode)
        if tool_id == "windows.task_schedule":
            return self._windows_task_schedule(WindowsTaskScheduleInput.model_validate(arguments), autonomy_mode)
        raise ValueError("unregistered tool")
