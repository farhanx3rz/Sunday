"""Phase 7 canonical Pydantic schemas for PC worker autonomy and efficiency tools."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from sunday.browser.contracts import BrowserLocator, ObservedPageState
from sunday.desktop.contracts import WindowIdentity


# ---------------------------------------------------------------------------
# Worker Batch & Checkpoints (3)
# ---------------------------------------------------------------------------


class BatchStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_id: str = Field(..., min_length=1, max_length=64)
    tool_id: str = Field(..., min_length=1, max_length=128)
    arguments: Dict[str, Any] = Field(default_factory=dict)


class BatchStepResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_id: str
    tool_id: str
    success: bool
    output: Dict[str, Any] = Field(default_factory=dict)
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    duration_ms: float = 0.0


class BatchExecuteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    steps: List[BatchStep] = Field(..., min_length=1, max_length=20)
    stop_on_error: bool = True


class BatchExecuteOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    results: List[BatchStepResult] = Field(default_factory=list)
    completed_count: int = 0
    failed_count: int = 0
    all_succeeded: bool = False


class CheckpointEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    existed: bool
    sha256: Optional[str] = None
    size_bytes: int = 0


class CheckpointCreateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paths: List[str] = Field(..., min_length=1, max_length=100)
    label: Optional[str] = Field(default=None, max_length=128)


class CheckpointCreateOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    checkpoint_id: str
    entries: List[CheckpointEntry] = Field(default_factory=list)
    created_at: str


class CheckpointRollbackInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    checkpoint_id: str = Field(..., min_length=1, max_length=128)
    remove_untracked: bool = False


class CheckpointRollbackOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    checkpoint_id: str
    restored_paths: List[str] = Field(default_factory=list)
    removed_paths: List[str] = Field(default_factory=list)
    verified: bool = True


# ---------------------------------------------------------------------------
# Persistent Terminal Sessions (4)
# ---------------------------------------------------------------------------


class TerminalOpenInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cwd: Optional[str] = Field(default=None, max_length=1024)
    shell: Optional[str] = Field(default=None, max_length=64)
    cols: int = Field(default=120, ge=20, le=400)
    rows: int = Field(default=40, ge=5, le=200)


class TerminalOpenOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str
    pid: int
    shell: str
    cwd: str


class TerminalWriteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(..., min_length=1, max_length=128)
    data: str = Field(..., max_length=32768)
    add_newline: bool = True
    wait_ms: int = Field(default=150, ge=0, le=10000)


class TerminalWriteOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str
    written_bytes: int
    output: str = ""
    alive: bool = True
    exit_code: Optional[int] = None


class TerminalReadInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(..., min_length=1, max_length=128)
    max_bytes: int = Field(default=16384, ge=1, le=131072)
    wait_ms: int = Field(default=0, ge=0, le=10000)


class TerminalReadOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str
    output: str = ""
    truncated: bool = False
    alive: bool = True
    exit_code: Optional[int] = None


class TerminalCloseInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(..., min_length=1, max_length=128)
    force: bool = False


class TerminalCloseOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str
    closed: bool = True
    exit_code: Optional[int] = None


# ---------------------------------------------------------------------------
# Managed Background Processes (4)
# ---------------------------------------------------------------------------


class ProcessStartInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    command: str = Field(..., min_length=1, max_length=4096)
    argv: Optional[List[str]] = Field(default=None, max_length=128)
    cwd: Optional[str] = Field(default=None, max_length=1024)
    label: Optional[str] = Field(default=None, max_length=128)


class ProcessStartOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str
    pid: int
    command: str
    cwd: str
    started_at: str


class BackgroundJobInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str
    pid: int
    label: Optional[str] = None
    command: str
    cwd: str
    alive: bool
    exit_code: Optional[int] = None
    started_at: str
    cpu_percent: float = 0.0
    memory_mb: float = 0.0


class ProcessStatusInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: Optional[str] = Field(default=None, max_length=128)


class ProcessStatusOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    jobs: List[BackgroundJobInfo] = Field(default_factory=list)
    running_count: int = 0


class ProcessLogsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str = Field(..., min_length=1, max_length=128)
    tail_lines: int = Field(default=100, ge=1, le=2000)
    stream: Literal["both", "stdout", "stderr"] = "both"


class ProcessLogsOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str
    stdout: str = ""
    stderr: str = ""
    alive: bool = False
    exit_code: Optional[int] = None
    truncated: bool = False


class ProcessKillInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str = Field(..., min_length=1, max_length=128)
    force: bool = True


class ProcessKillOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str
    pid: int
    killed: bool = True
    exit_code: Optional[int] = None


# ---------------------------------------------------------------------------
# Extended Filesystem Power (5)
# ---------------------------------------------------------------------------


class MkdirInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(..., min_length=1, max_length=1024)
    parents: bool = True
    exist_ok: bool = True


class MkdirOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    created: bool
    verified: bool = True


class DeleteDirectoryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(..., min_length=1, max_length=1024)
    recursive: bool = False


class DeleteDirectoryOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    deleted: bool = True
    removed_count: int = 0
    verified: bool = True


class PatchFileEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(..., min_length=1, max_length=1024)
    old_text: str = Field(..., min_length=1)
    new_text: str
    replace_all: bool = False


class ApplyPatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    edits: List[PatchFileEdit] = Field(..., min_length=1, max_length=50)
    encoding: str = Field(default="utf-8", max_length=32)
    preserve_backup: bool = True


class ApplyPatchOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    checkpoint_id: Optional[str] = None
    modified_files: List[str] = Field(default_factory=list)
    total_replacements: int = 0
    verified: bool = True


class ArchiveInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["create", "extract"]
    archive_path: str = Field(..., min_length=1, max_length=1024)
    source_paths: List[str] = Field(default_factory=list, max_length=100)
    output_dir: Optional[str] = Field(default=None, max_length=1024)
    format: Literal["zip", "tar.gz"] = "zip"
    overwrite: bool = False


class ArchiveOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str
    archive_path: str
    format: str
    member_count: int = 0
    members: List[str] = Field(default_factory=list)
    sha256: Optional[str] = None
    verified: bool = True


class WatchPollInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["start", "poll", "stop"]
    watch_id: Optional[str] = Field(default=None, max_length=128)
    root_path: Optional[str] = Field(default=None, max_length=1024)
    pattern: str = Field(default="*", min_length=1, max_length=128)
    recursive: bool = True


class WatchPollOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    watch_id: str
    root_path: str
    added: List[str] = Field(default_factory=list)
    modified: List[str] = Field(default_factory=list)
    removed: List[str] = Field(default_factory=list)
    tracked_count: int = 0
    active: bool = True


# ---------------------------------------------------------------------------
# Extended Windows Desktop & Input (4)
# ---------------------------------------------------------------------------


class ClipboardInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["get", "set"]
    text: Optional[str] = Field(default=None, max_length=131072)
    max_chars: int = Field(default=32768, ge=1, le=131072)


class ClipboardOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str
    text: str = ""
    length: int = 0
    truncated: bool = False


class WindowManageInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hwnd: int
    action: Literal["minimize", "maximize", "restore", "close", "move_resize"]
    binding_token: Optional[str] = Field(default=None, max_length=64)
    expected_pid: Optional[int] = None
    expected_process_name: Optional[str] = Field(default=None, max_length=128)
    x: Optional[int] = None
    y: Optional[int] = None
    width: Optional[int] = Field(default=None, ge=1)
    height: Optional[int] = Field(default=None, ge=1)


class WindowManageOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hwnd: int
    action: str
    applied: bool = True
    window: Optional[WindowIdentity] = None


class PointerActionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hwnd: int
    action: Literal["right_click", "middle_click", "double_click", "move", "drag"]
    x: int
    y: int
    to_x: Optional[int] = None
    to_y: Optional[int] = None
    binding_token: Optional[str] = Field(default=None, max_length=64)
    expected_pid: Optional[int] = None
    expected_process_name: Optional[str] = Field(default=None, max_length=128)


class PointerActionOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hwnd: int
    action: str
    performed: bool = True
    x: int
    y: int
    point_target: Optional[Dict[str, Any]] = None


class GlobalHotkeyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    keys: str = Field(..., min_length=1, max_length=128)
    reason: str = Field(default="", max_length=256)


class GlobalHotkeyOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    keys: str
    sent: bool = True


# ---------------------------------------------------------------------------
# System Diagnostics, Services, Packages, Notify, Registry, Task Schedule (6)
# ---------------------------------------------------------------------------


class SystemInfoInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    include_ports: bool = False
    max_ports: int = Field(default=50, ge=1, le=500)


class SystemInfoOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    os_name: str
    os_version: str
    hostname: str
    cpu_count: int
    cpu_percent: float = 0.0
    memory_total_mb: float = 0.0
    memory_available_mb: float = 0.0
    disks: List[Dict[str, Any]] = Field(default_factory=list)
    battery_percent: Optional[float] = None
    uptime_seconds: float = 0.0
    listening_ports: List[Dict[str, Any]] = Field(default_factory=list)


class SystemServicesInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["list", "status", "start", "stop", "restart"]
    service_name: Optional[str] = Field(default=None, max_length=256)
    filter_text: Optional[str] = Field(default=None, max_length=128)
    limit: int = Field(default=50, ge=1, le=500)


class SystemServicesOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str
    services: List[Dict[str, Any]] = Field(default_factory=list)
    changed: bool = False
    message: str = ""


class SystemPackagesInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    manager: Literal["pip", "npm", "winget"]
    action: Literal["list", "check", "install"]
    package: Optional[str] = Field(default=None, max_length=256)


class SystemPackagesOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    manager: str
    action: str
    package: Optional[str] = None
    return_code: int = 0
    stdout: str = ""
    stderr: str = ""


class SystemNotifyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(..., min_length=1, max_length=128)
    message: str = Field(..., min_length=1, max_length=512)
    duration_seconds: int = Field(default=5, ge=1, le=30)


class SystemNotifyOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    delivered: bool = True
    method: str = "powershell_toast"
    title: str = ""


class WindowsRegistryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["query", "set", "delete"]
    hive: Literal["HKCU", "HKLM", "HKCR", "HKU", "HKCC"] = "HKCU"
    subkey: str = Field(..., min_length=1, max_length=512)
    value_name: Optional[str] = Field(default=None, max_length=256)
    value: Optional[Any] = None
    value_type: Literal["REG_SZ", "REG_EXPAND_SZ", "REG_DWORD", "REG_QWORD", "REG_MULTI_SZ"] = "REG_SZ"


class WindowsRegistryOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str
    hive: str
    subkey: str
    value_name: Optional[str] = None
    value: Optional[Any] = None
    values: Dict[str, Any] = Field(default_factory=dict)
    changed: bool = False


class WindowsTaskScheduleInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["list", "create", "delete"]
    task_name: Optional[str] = Field(default=None, max_length=256)
    command: Optional[str] = Field(default=None, max_length=1024)
    schedule: Optional[Literal["ONCE", "DAILY", "HOURLY", "MINUTE", "ONLOGON"]] = None
    start_time: Optional[str] = Field(default=None, max_length=16)


class WindowsTaskScheduleOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str
    task_name: Optional[str] = None
    return_code: int = 0
    stdout: str = ""
    stderr: str = ""
    changed: bool = False


# ---------------------------------------------------------------------------
# Browser Autonomy Upgrades (4)
# ---------------------------------------------------------------------------


class BrowserWaitForInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(default="default", min_length=1, max_length=64)
    tab_id: Optional[str] = Field(default=None, max_length=64)
    locator: Optional[BrowserLocator] = None
    text: Optional[str] = Field(default=None, max_length=512)
    url_contains: Optional[str] = Field(default=None, max_length=512)
    load_state: Optional[Literal["load", "domcontentloaded", "networkidle"]] = None
    timeout_ms: int = Field(default=10000, ge=100, le=60000)


class BrowserWaitForOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    matched: bool = True
    condition: str
    state: ObservedPageState


class BrowserHandleDialogInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(default="default", min_length=1, max_length=64)
    tab_id: Optional[str] = Field(default=None, max_length=64)
    action: Literal["accept", "dismiss", "inspect"] = "inspect"
    prompt_text: Optional[str] = Field(default=None, max_length=512)


class BrowserHandleDialogOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str
    configured: bool = True
    dialogs: List[Dict[str, Any]] = Field(default_factory=list)


class BrowserNetworkLogInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(default="default", min_length=1, max_length=64)
    limit: int = Field(default=50, ge=1, le=200)
    failed_only: bool = False


class BrowserNetworkLogOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str
    requests: List[Dict[str, Any]] = Field(default_factory=list)
    blocked_requests: List[Dict[str, str]] = Field(default_factory=list)
    total_captured: int = 0


class BrowserPdfExportInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(default="default", min_length=1, max_length=64)
    tab_id: Optional[str] = Field(default=None, max_length=64)
    output_path: Optional[str] = Field(default=None, max_length=1024)
    landscape: bool = False
    print_background: bool = True


class BrowserPdfExportOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    output_path: str
    sha256: str
    size_bytes: int
    verified: bool = True
    state: ObservedPageState
